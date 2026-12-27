"""只读访问已有 CST 工程中的 BO 观测。始终按 Run ID 绑定参数和结果。"""

import json
from math import isclose, isfinite
from pathlib import Path

from .cst_wrapper import RunResults, _extract_target, _run_parameters
from .tube_describe import PROJECT_FILES, _packed_entries


def _check_saved_model(source):
    """包内与配套目录都保存了模型定义时，拒绝同名旧目录或配错的目录。

    这里只核对存档的模型定义。Run 0 的当前参数不能拿来判断其它扫描点。
    旧格式可能没有这些 JSON，仍由 CST 接口和逐条结果身份核对决定能否读取。
    """
    for name, packed in _packed_entries(source, PROJECT_FILES).items():
        table = source.with_suffix("") / name
        if not table.is_file():
            continue
        try:
            same = json.loads(packed) == json.loads(table.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"无法核对配套目录的模型定义 {name}：{exc}") from exc
        if not same:
            raise ValueError(f"源工程与配套目录的 {name} 不一致，请核对是否为同一份已保存的工程")


def _open_project(cst_path):
    source = Path(cst_path or "")
    if source.suffix.lower() != ".cst" or not source.is_file():
        raise ValueError("请选择已有的 .cst 源工程文件")
    results_dir = source.with_suffix("") / "Result"
    if not results_dir.is_dir():
        raise ValueError(f"找不到配套结果目录 {results_dir}，请保留源工程和同名文件夹")
    _check_saved_model(source)
    try:
        import cst.results
    except (ImportError, OSError) as exc:
        raise ValueError("无法加载 CST 结果读取接口，请检查软件中的 CST 安装路径") from exc
    try:
        # 禁用交互访问，防止读到正在编辑或计算中的工程。此接口不创建 CST 实例。
        return cst.results.ProjectFile(str(source), allow_interactive=False)
    except Exception as exc:
        raise ValueError(f"无法读取 CST 工程，请先保存并关闭工程，检查结果目录是否完整：{exc}") from exc


class NoSavedResults(ValueError):
    """工程可读，但尚未生成任何可用曲线。"""


def _tree_and_paths(project):
    try:
        tree = project.get_3d()
        paths = tree.get_tree_items()
    except Exception as exc:
        raise ValueError(f"无法读取 CST 结果树：{exc}") from exc
    if not paths:
        raise NoSavedResults("源工程中没有可读取的 0D/1D 结果")
    return tree, paths


def cst_result_paths(cst_path):
    """供选择目标时列出工程中实际保存的 0D/1D 路径。"""
    project = _open_project(cst_path)
    return _tree_and_paths(project)[1]


def _read_run(tree, run_id, required, targets, start):
    view = RunResults(tree, run_id, required)
    metrics = {}
    for target in targets:
        name = target["name"]
        extracted = _extract_target(view, target, start, raise_read_errors=True)
        value = extracted.get(name)
        if value is None or not isfinite(value):
            raise ValueError(f"{name} 没有有效读数，请核对结果路径、提取方式和统计起点")
        if target.get("extractMethod") in ("freq_peak", "time_fft") and value <= 0:
            raise ValueError(f"{name} 没有可用频谱峰，请核对信号和统计起点")
        metrics.update(extracted)
    return {"run_id": run_id, "params": view.params, "metrics": metrics}


def _common_ids(tree, selected):
    ids = set(tree.get_all_run_ids())
    for path in selected:
        ids.intersection_update(tree.get_run_ids(path))
    if not ids:
        raise ValueError("找不到同时包含所选目标的已保存运行记录")
    return ids


def baseline_differences(baseline, params):
    """匹配全部可编辑常量。派生表达式的求值不参与基准判断。"""
    return {name: {"base": value, "observed": params[name]} for name, value in baseline.items()
            if not isclose(value, params[name], rel_tol=1e-12, abs_tol=1e-12)}


def sample_cst_run(config, targets, baseline):
    """先核对实际求解基准。参考扫描点只能代替不存在的基准，不能掩盖基准提取失败。"""
    tree, paths = _tree_and_paths(_open_project(config["cstPath"]))
    return _sample(tree, paths, config, targets, baseline)


def sample_digest(run):
    from .project_evidence import _digest
    return _digest({"run_id": int(run["run_id"]), "params": run["params"],
                    "metrics": {k: v for k, v in run["metrics"].items() if not k.endswith("_curve")}})


def _sample(tree, paths, config, targets, baseline):
    selected = {t["path"] for t in targets}
    missing = selected.difference(paths)
    if missing:
        raise ValueError("工程中没有以下结果路径：" + "、".join(sorted(missing)))
    ids = _common_ids(tree, selected)
    matched, fallback, skipped = [], [], []
    required = {p["name"] for p in config["paramsList"]}
    for run_id in sorted(ids, key=lambda i: (i == 0, i)):
        try:
            params = _run_parameters(tree.get_parameter_combination(run_id), required)
        except Exception:
            skipped.append(f"Run {run_id} 参数不完整")
            continue
        if baseline and not baseline_differences(baseline, params):
            matched.append(run_id)
        else:
            fallback.append(run_id)
    start = config["env"].get("stableTime") if config["env"].get("useStableTime", True) else None
    for run_id in matched or fallback:
        try:
            run = _read_run(tree, run_id, required, targets, start)
        except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
            skipped.append(f"Run {run_id} 无法提取，{str(exc)[:160]}")
            continue
        return {**run, "skipped": skipped[:5], "matched": bool(matched)}
    raise ValueError("没有可核对的完整运行记录。" + "；".join(skipped[:3]))


def preview_cst_results(config, targets, *, sample_result=False):
    """核对实际参与策略的路径。显式要求抽查时只读取一条共同的已保存记录。"""
    selected = {t["path"] for t in targets}
    if sample_result:
        project = _open_project(config["cstPath"])
        tree, paths = _tree_and_paths(project)
    else:
        paths = cst_result_paths(config["cstPath"])
    missing = sorted(selected.difference(paths))
    result = {"status": "missing" if missing else "ok", "checked": len(selected),
              "missing": missing, "runs_checked": 0}
    if not missing and sample_result:
        from .bo_cold import COLD_BO_TYPES, ColdBO
        policy = ColdBO(config) if (config.get("algo") or {}).get("type") in COLD_BO_TYPES else None
        baseline = policy.physical(policy.anchor) if policy else None
        run = _sample(tree, paths, config, targets, baseline)
        if policy:
            from .bo_first_run import _failures
            failures = _failures(policy, run["metrics"])
            if failures:
                raise ValueError("；".join(f"{item['name']} {item['reason']}" for item in failures))
        result.update(sample_run_id=int(run["run_id"]), runs_checked=1, matches_baseline=run["matched"],
                      sample_digest=sample_digest(run), skipped=run["skipped"])
    return result


def read_cst_runs(config):
    """以当前 BO 目标和固定统计窗提取历史观测，返回 runs、skipped 和 paths。

    params 是当次 CST 保存的完整数值参数。固定值、联动关系、优化边界及
    数据集兼容性由调用方判断。metrics 包含与新仿真一致的指标和绘图预览。
    """
    env = config.get("env") or {}
    start = env.get("stableTime")
    if (not env.get("useStableTime", True) or isinstance(start, bool)
            or not isinstance(start, (float, int)) or not isfinite(start) or start < 0):
        raise ValueError("请填写非负、有限的起振时间（统计起点）")
    targets = config.get("targetsList") or []
    if not targets or any(not (t.get("path") or "").strip() for t in targets):
        raise ValueError("请为每个导入目标指定结果路径")
    required = {p["name"] for p in config.get("paramsList") or []}
    if not required:
        raise ValueError("请先选择 BO 优化参数")
    project = _open_project(config.get("cstPath"))
    tree, paths = _tree_and_paths(project)
    selected = {t["path"].strip() for t in targets}
    missing = selected.difference(paths)
    if missing:
        raise ValueError("工程中没有以下结果路径：" + "、".join(sorted(missing)))
    try:
        # CST 默认仅返回每次自适应网格的最后一遍，防止把中间网格计作新观测。
        final_ids = set(tree.get_all_run_ids())
        by_path = {path: set(tree.get_run_ids(path)) & final_ids for path in sorted(selected)}
    except Exception as exc:
        raise ValueError(f"无法读取 CST 运行编号：{exc}") from exc
    ids = set().union(*by_path.values())
    if not ids:
        raise ValueError("选定的结果路径没有保存可读取的运行记录")
    runs, skipped = [], []
    # Run 0 是当前结果的视图，常常与某一编号运行相同。保留原始编号，
    # 仅在参数和全部提取结果都相同时跳过 0，不合并不同编号的真实复测。
    for run_id in sorted(ids, key=lambda i: (i == 0, i)):
        missing = [path for path, available in by_path.items() if run_id not in available]
        if missing:
            skipped.append({"run_id": run_id, "reason": "本次运行缺少结果：" + "、".join(missing)})
            continue
        try:
            run = _read_run(tree, run_id, required, targets, start)
        except Exception as exc:
            skipped.append({"run_id": run_id, "reason": f"无法提取本次运行：{exc}"})
            continue
        if run_id == 0:
            duplicate = next((r for r in runs if r["params"] == run["params"]
                              and r["metrics"] == run["metrics"]), None)
            if duplicate is not None:
                skipped.append({"run_id": 0, "reason": f"当前结果与 Run {duplicate['run_id']} 重复"})
                continue
        runs.append(run)
    return {"runs": runs, "skipped": skipped, "paths": paths}
