"""新工程首次提取检查。失败只允许在同一份已保存的基准仿真上更正目标路径。"""

from math import isclose
from pathlib import Path

from . import cst_external, job_files
from .bo_cold import ColdBO, validate_cst_targets
from .cst_wrapper import RunResults, _extract_target, _run_parameters


def _failures(policy, raw):
    """只核对读数能否提取。频率偏离、波动超限等物理不可行仍属于有效观测。"""
    metadata = (raw.get("_bo") or {}).get("baseline") or {}
    failed = []
    for name, target in policy.targets.items():
        limits = [b for b in policy.limits if b.parent == name]
        if not limits and target.get("mode") == "display_only":
            continue
        reason = (metadata.get("read_errors") or {}).get(name)
        if not reason and policy.metric(raw, name) is None:
            reason = raw.get("error") or "未能提取有效读数，请检查结果路径、提取方式和统计起点"
        if not reason:
            absent = [b.metric for b in limits if policy.metric(raw, b.metric, name) is None]
            if absent:
                reason = "缺少约束读数 " + "、".join(absent)
                if raw.get(name) == 0 and name + "_fluc_rel" in absent:
                    reason += "（均值为零，相对波动无定义，不能据此判断路径错误）"
        if reason:
            failed.append({"name": name, "path": target["path"], "reason": str(reason)[:240]})
    return failed


def _message(failed):
    return "基准仿真已保存，后续求解暂停。请核对结果路径后继续，重读基准不再求解。" + "；".join(
        f"{item['name']}（{item['path']}）{item['reason']}" for item in failed)


def capture(policy, raw, work):
    evidence = (raw.get("_bo") or {}).get("baseline") or {}
    if "error" in raw and "run_id" not in evidence:
        return None  # 不把没有求解完成依据的异常当成路径问题。
    failed = _failures(policy, raw)
    if not failed:
        return None
    return {"targets": failed, "message": _message(failed), "run_id": evidence.get("run_id", 0),
            "evaluated": evidence.get("evaluated"), "saved_pic": bool(evidence.get("saved_pic")),
            "work": str(Path(work).resolve())}


def public_review(review):
    return {"message": review["message"], "targets": review["targets"]}


def _work(config, checkpoint, task_id, root):
    """只使用原工作工程，不能因复制设置改变而从源文件或别的 Run 猜测基准。"""
    review = checkpoint["bo_state"]["baseline_review"]
    source = Path(config["cstPath"])
    path = job_files.copy_location(task_id, source, root) if job_files.copies_enabled() else source
    saved = checkpoint.get("work_revision")
    if not saved or str(path.resolve()) != review["work"] or job_files.project_revision(path) != saved:
        raise ValueError("基准工作工程已变更或缺失，请恢复原副本、原复制设置及结果目录")
    return path


def describe(config, checkpoint, task_id, root):
    review = (checkpoint.get("bo_state") or {}).get("baseline_review")
    if not review:
        return None
    result = public_review(review)
    try:
        path = _work(config, checkpoint, task_id, root)
        result["paths"] = sorted(set(cst_external.cst_result_paths(path)))
    except (ValueError, OSError) as exc:
        result.update(paths=[], message=result["message"] + "。暂时无法列出路径。" + str(exc))
    return result


def recheck(config, checkpoint, task_id, root, paths):
    """先只读核验候选路径和完整指标。调用方验证绑定后才可原子替换任务里的第一点。"""
    state = checkpoint["bo_state"]
    review = state["baseline_review"]
    records = state["records"]
    if (not config.get("bo_verify_baseline") or not records
            or any(r.get("phase") != "baseline" or r.get("status") not in ("solve_error", "interrupted")
                   for r in records[:-1])
            or records[-1]["phase"] != "baseline" or state["pending"] is not None):
        raise ValueError("此任务不是待核验的首次基准，无法更正路径")
    allowed = {t["name"] for t in review["targets"]}
    if set(paths) - allowed or any(not v.strip() or len(v) > 2048 for v in paths.values()):
        raise ValueError("仅允许修改基准核验中有问题的目标，路径须为非空文本")
    targets = [{**t, "path": paths[t["name"]].strip()} if t["name"] in paths else t
               for t in config["targetsList"]]
    validate_cst_targets(targets)
    corrected = {**config, "targetsList": targets}
    if targets != config["targetsList"]:
        corrected.pop("bo_reuse_plan", None)
    policy = ColdBO(corrected)
    if records[-1]["x"] != list(policy.anchor):
        raise ValueError("基准参数与原始配置不一致，无法沿用结果")
    path = _work(config, checkpoint, task_id, root)
    project = cst_external._open_project(path)
    tree, available = cst_external._tree_and_paths(project)
    params = policy.physical(records[-1]["x"])
    run_id = review["run_id"]
    try:
        view = RunResults(tree, run_id, params.keys())
        values = [view.params]
        if run_id and not review.get("saved_pic"):
            values.append(_run_parameters(tree.get_parameter_combination(0), params.keys()))
        for saved in values:
            if any(not isclose(saved[name], value, rel_tol=1e-10) for name, value in params.items()):
                raise ValueError("已保存结果参数与基准不一致")
    except Exception as exc:
        raise ValueError(f"无法核对基准 Run {run_id}，请恢复原结果。{exc}") from exc
    env = config["env"]
    start = env["stableTime"] if env.get("useStableTime", True) else None
    raw, errors = {}, {}
    if review.get("evaluated") is not None and not any(
            t["path"].replace("/", "\\").casefold().startswith("tables\\") for t in policy.targets.values()):
        raise ValueError("该轮求解须以已完成的 PIC 模板交叉核验，缺少可核验的目标模板")
    for name, target in policy.targets.items():
        item = target["path"]
        try:
            ids = set(tree.get_run_ids(item)) if item in available else set()
            if run_id not in ids:
                raise ValueError(f"基准 Run {run_id} 没有该路径")
            if run_id and not review.get("saved_pic") and 0 not in ids:
                raise ValueError("当前 Run 与基准编号 Run 缺少共同的结果路径")
            if review.get("evaluated") is not None and item.replace("/", "\\").casefold().startswith("tables\\"):
                template = item.replace("/", "\\").rsplit("\\", 1)[-1].casefold()
                if template not in review["evaluated"]:
                    raise ValueError("基准后处理未记录该模板完成")
            raw.update(_extract_target(view, target, start, raise_read_errors=True))
        except Exception as exc:
            errors[name] = str(exc)[:240]
    raw["_bo"] = {"baseline": {"read_errors": errors}}
    failed = _failures(policy, raw)
    if failed:
        raise ValueError(_message(failed))
    _work(config, checkpoint, task_id, root)
    return corrected, raw
