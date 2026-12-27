"""同一工程改了目标之后，把先前任务里的原始观测按当前口径重判一遍（只读，不改旧任务的记录）。

工程身份沿用 job_files 的口径（源工程的绝对路径 + 工程文件摘要），变量与边界、指标的单位与提取口径、
工况（稳态窗口）和评价配置的兼容性判据沿用 engine/archived_slopes.py 的 _same_setup / matching_metric。
不兼容的点或任务隔离掉，只留排除理由；旧任务的记录、判定和分数一个字节都不动。

三档口径：
  只读重判  候选点 = 按当前目标方向、约束、单位与容差重新判定后仍可用的观测（policy.assess）。
            旧判定原样留在 previous 里，不用旧分数或旧预测充当新的观测。
  模型可用  observations() 把候选点变成记录形状，交给逐模型准入（bo_cold._admission_rows）与拟合；
            点号写成 H<源任务点号>，与本次运行的点号分得开。
  真正新增  verify 个点排进本次开局之前复验（policy.adopt_reuse → propose），跑一次真实仿真才成为本次的记录。

排序按“有潜力且兼容”：当前口径下达标的排前面（主目标越好越前），其次是超限量最小的，最后是没有完整
读数的；同一个设计只留较新的那次读数（任务从新到旧、点号从大到小），其余记成复测。
"""

import os
from math import isclose

import database
import numpy as np
from numpy import asarray

from database import Individual, Task, Waveform

from .archived_slopes import _same_setup, matching_metric
from .bo_cold import metric_label, number

# 一条观测为什么没用上（与 hpm-frontend/src/utils/boPointAnalysis.js 的 REUSE_CAUSE_LABELS 一一对应）
REUSE_CAUSES = {
    "project": "工程不同", "variables": "变量或边界不兼容", "units": "指标口径不同",
    "objective": "主目标不可重算", "data": "源数据不足", "failed": "那次求解没跑完",
    "duplicate": "同一设计已复用",
}
VERDICT_LABELS = {"feasible": "达标", "infeasible": "未达标", "unavailable": "指标缺失"}
REUSE_LABEL = "历史复验"
NO_HISTORY = "没有找到同一工程的历史任务"


def _project_key(path):
    """工程身份的规范写法：只认原工程的绝对路径（任务副本、结果和日志都不算）。"""
    return os.path.normcase(os.path.abspath(str(path))) if path else None


def dataset_metric(t):
    """以读数的提取方式比较。带回页面时自动填充的其他提取器默认参数无关。"""
    method = t.get("extractMethod", "time_mean")
    common = ("name", "quantity", "sourceUnit", "outputUnit", "unit", "freqUnit")
    key = {k: t.get(k) for k in common}
    key.update(path=(t.get("path") or "").strip(), multiplier=number(t.get("multiplier", 1)),
               extractMethod=method)
    if method in ("freq_peak", "time_fft"):
        key.update(sourceFrequencyUnit=t.get("sourceFrequencyUnit", "GHz"))
    elif method == "freq_point":
        key.update(target_freq=t.get("target_freq"), freq_interp=t.get("freq_interp", True),
                   require_extremum=t.get("require_extremum", False))
        if key["require_extremum"]:
            key.update(extremum_type=t.get("extremum_type", "min"))
    elif method == "bandwidth":
        key.update(bw_threshold=t.get("bw_threshold", -10), bw_compare=t.get("bw_compare", "less"),
                   bw_freq_range=t.get("bw_freq_range"))
    return key


def dataset_mismatch(source, current):
    """外部数据没有搜索策略。以工程、全部参数名和截取口径识别，固定值与联动逐点验算。"""
    if (not current.get("cstPath") or _project_key(source.get("cstPath")) != _project_key(current["cstPath"])
            or not current.get("projectRevision") or source.get("projectRevision") != current["projectRevision"]):
        return "CST 源路径或工程摘要不同"
    old, now = source.get("env") or {}, current.get("env") or {}
    if (not old.get("useStableTime", True) or not now.get("useStableTime", True)
            or old.get("stableTime") is None or old.get("stableTime") != now.get("stableTime")):
        return "起振时间（统计起点）不同，请按新时间重新导入"
    if {p["name"] for p in source["paramsList"]} != {p["name"] for p in current["paramsList"]}:
        return "工程参数表不一致，请重新读取 CST 变量"
    return None


def parameter_mismatch(config, parameters, policy=None):
    """验证当前任务能否真实生成这组参数。不能把原始扫描读数四舍五入到另一个设计上。"""
    for p in config["paramsList"]:
        name = p["name"]
        value = number(parameters.get(name))
        if value is None:
            return f"缺少参数 {name} 的有效数值"
        if p["opt"]:
            if not p["min"] <= value <= p["max"]:
                return f"{name}={value:g} 超出当前范围 [{p['min']:g}, {p['max']:g}]"
        elif not (policy and policy.centered_slot and name == policy.slot_start):
            if not isclose(value, p["val"], rel_tol=1e-12, abs_tol=1e-12):
                return f"固定参数 {name}={value:g} 与当前 {p['val']:g} 不同，若为扫描变量请勾选优化"
    if policy:
        x = _coordinates(policy, parameters)
        if x is None or any(v < -1e-10 or v > 1 + 1e-10 for v in x):
            return "设计不在当前参数精度可用范围内"
        for name, expected in policy.physical(asarray(x)).items():
            if not isclose(parameters[name], expected, rel_tol=1e-12, abs_tol=1e-12):
                return f"{name}={parameters[name]:g} 与当前参数精度或耦合缝联动不符"
    return None


def batch_dataset_history(config, db):
    """原批次 BO 用当前规则重新计分。把被采用的点随任务保存，追加时沿用同一份初始数据。"""
    from .cst_wrapper import _target_band
    from .evaluator import score_and_validity

    options = config["algo"].get("bo") or {}
    if (config["algo"]["type"] != "BO" or not config.get("projectRevision")
            or not (options.get("reuse") or {}).get("enabled", True)):
        return []
    targets = [t for t in config["targetsList"] if t.get("mode") != "display_only"]
    variables = [p["name"] for p in config["paramsList"] if p["opt"]]
    seen = {}
    tasks = db.query(Task).filter_by(status="imported").order_by(Task.created_at.desc(), Task.id.desc())
    for task in tasks:
        source = task.config_json or {}
        if (not source.get("cstDataset") or _project_key(task.cst_path) != _project_key(config["cstPath"])
                or dataset_mismatch(source, config)):
            continue
        old = {t["name"]: t for t in source["targetsList"]}
        if not all(t["name"] in old and dataset_metric(old[t["name"]]) == dataset_metric(t) and (
                t.get("extractMethod") not in ("freq_peak", "time_fft") or
                _target_band(t, 1) == _target_band(old[t["name"]], 1)) for t in targets):
            continue
        for point in db.query(Individual).filter_by(task_id=task.id).order_by(Individual.gen_index.desc()):
            params, metrics = point.params_json or {}, point.metrics_json or {}
            if parameter_mismatch(config, params) or any(number(metrics.get(t["name"])) is None for t in targets):
                continue
            score, usable = score_and_validity(metrics, targets, "BO", distinguish_missing=True)
            if score is None or not usable:
                continue
            x = tuple(params[name] for name in variables)
            seen.setdefault(x, {"source": task.id, "source_index": point.gen_index,
                                "x": list(x), "y": -float(score)})
    return list(seen.values())


def setup_causes(cfg, policy):
    """这个历史任务与当前工程可比吗：返回 [(原因, 说明)]，空列表就是可比。

    工程路径与摘要、优化变量与固定参数、物理角色、腔数、耦合缝开关、稳态窗口逐条给理由；
    这些之外还有差别时（_same_setup 认得、这里没单列的联动关系，例如耦合缝的起点终点高度）
    统一说成“参数联动或评价配置不同”。"""
    current = policy.config
    path = _project_key(current.get("cstPath"))
    if not path:
        return [("project", "当前任务没有源工程路径")]
    if _project_key(cfg.get("cstPath")) != path:
        return [("project", "源工程不是这一份（路径不同）")]
    old, new = cfg.get("projectRevision") or None, current.get("projectRevision") or None
    causes = []
    if not old or not new:
        missing = "历史任务和当前工程均" if not old and not new else "历史任务" if not old else "当前工程"
        causes.append(("project", missing + "缺少工程摘要，无法确认工程版本一致"))
    elif old != new:
        causes.append(("project", "工程文件摘要不同，是同一根管子的另一份工程"))
    params = cfg.get("paramsList") or []
    active = [p for p in params if isinstance(p, dict) and p.get("opt", True)]
    names = [p.get("name") for p in active]
    if set(names) != set(policy.names):
        causes.append(("variables", "优化变量不同。历史任务选了 "
                       + ("、".join(str(name) for name in names) or "无")
                       + "，当前选了 " + "、".join(policy.names)))
    fixed = {}
    for p in params:
        if isinstance(p, dict) and not p.get("opt", True):
            value = number(p.get("val"))
            if value is not None:
                fixed[p.get("name")] = value
    differs = {k: (fixed[k], policy.fixed[k]) for k in fixed
               if k in policy.fixed and abs(fixed[k] - policy.fixed[k]) > 1e-9}
    unknown = sorted(set(fixed) - set(policy.fixed))
    if differs:
        causes.append(("variables", "固定参数取值不同，" + "、".join(
            f"{k} 原为 {a:g}（当前 {b:g}）" for k, (a, b) in differs.items())))
    if unknown:
        causes.append(("variables", "当前固定参数中缺少 " + "、".join(unknown)))
    bo = (cfg.get("algo") or {}).get("bo") or {}
    options = (current.get("algo") or {}).get("bo") or {}
    if bo.get("roleMode") != options.get("roleMode"):
        causes.append(("variables", "物理角色的识别方式不同（仅用本工程 / 兼容旧模板）"))
    if bool(bo.get("centeredSlot")) != policy.centered_slot:
        causes.append(("variables", "耦合缝是否保持中心不同"))
    if bo.get("cavities") and policy.cavities and bo["cavities"] != policy.cavities:
        causes.append(("variables", "腔数不同"))
    roles = bo.get("roles") or {}
    if any(value and role in policy.roles and policy.named(role) and policy.named(role) != value
           for role, value in roles.items()):
        causes.append(("variables", "物理角色对应到了不同的参数"))
    env, now = cfg.get("env") or {}, current.get("env") or {}
    if (env.get("useStableTime", True) != now.get("useStableTime", True)
            or (env.get("useStableTime", True) and env.get("stableTime", 20) != now.get("stableTime", 20))):
        causes.append(("variables", "起振时间或稳态统计设置不同"))
    if not causes and not _same_setup(cfg, policy):
        causes.append(("variables", "参数联动或评价配置不同"))
    return causes


def row_causes(policy, cfg, metrics, params):
    """一条历史观测能不能按当前口径重判：返回 (原因, 说明)，能重判时返回 (None, None)。"""
    attempt = metrics.get("_bo") if isinstance(metrics.get("_bo"), dict) else {}
    failed = attempt.get("error") or metrics.get("error")
    if failed or attempt.get("status") in {"solve_error", "interrupted"}:
        return "failed", f"那次尝试没有跑完：{failed or attempt.get('status')}"
    params = params if isinstance(params, dict) else {}
    targets = {t.get("name"): t for t in (cfg.get("targetsList") or []) if isinstance(t, dict)}
    needed = [policy.objective] + [b.parent for b in policy.limits if b.parent != policy.objective]
    for name in needed:
        source = targets.get(name)
        if source is None:
            return ("objective" if name == policy.objective else "units",
                    f"{name} 在那次任务里不是带结果路径的目标")
        current = policy.targets.get(name) or {}
        if current.get("extractMethod") in ("freq_peak", "time_fft"):
            # 主峰提取与目标中心无关。依赖频带的读数在 update_band 单独重判。
            source = {**source, "target_val": current.get("target_val")}
        matches = (dataset_metric(source) == dataset_metric(current) if cfg.get("cstDataset")
                   else matching_metric(source, current))
        if not matches:
            return "units", f"{name} 的结果路径、提取方式或单位与这次不同"
    values = [number(params.get(name)) for name in policy.names]
    if any(value is None for value in values):
        return "variables", "参数记录不全，认不出这个设计"
    outside = [(name, value) for name, value, low, high in zip(policy.names, values, policy.low, policy.high)
               if value < low - 1e-9 or value > high + 1e-9]
    if outside:
        return "variables", "、".join(f"{name} {value:g} 超出当前的取值范围" for name, value in outside)
    if policy.metric(metrics, policy.objective) is None:
        return "data", f"{metric_label(policy.objective)} 没有读数"
    return None, None


def _missing_readings(policy, metrics):
    """哪几条约束的主读数没留在记录里（缺了这条约束就算不出达标）。"""
    missing = [bound.metric for bound in policy.limits
               if metrics.get(bound.parent) is None and number(metrics.get(bound.metric)) is None]
    return "、".join(metric_label(name) for name in missing) or None


def _readings(metrics):
    """原始读数：去掉那次的运行记录（波形本来就不在里面），字典（信号诊断）原样带着，认不出的丢掉。"""
    out = {}
    for name, value in (metrics or {}).items():
        if name == "_bo":
            continue
        value = value if isinstance(value, dict) else number(value)
        if value is not None:
            out[name] = value
    return out


def _previous(metrics, individual):
    """旧判定：那次运行自己的状态、试算标签、达标结论、得分与约束读数。读不到的留 None，不补默认值。"""
    attempt = metrics.get("_bo") if isinstance(metrics.get("_bo"), dict) else {}
    values = attempt.get("constraints")
    return {"status": attempt.get("status"), "label": attempt.get("label"),
            "feasible": (attempt.get("feasible") if isinstance(attempt.get("feasible"), bool)
                         else getattr(individual, "is_valid", None)),
            "score": number(getattr(individual, "score", None)),
            "constraints": values if isinstance(values, dict) else None}


def _band_changes(policy, cfg):
    from .cst_wrapper import _target_band
    old = {t.get("name"): t for t in cfg.get("targetsList") or [] if isinstance(t, dict)}
    for name, target in policy.targets.items():
        if target.get("extractMethod") not in ("freq_peak", "time_fft"):
            continue
        factor = number(target.get("multiplier", 1)) or 1.0
        band = _target_band(target, factor)
        if band != _target_band(old.get(name, {}), factor):
            yield name, band, factor


def update_band(policy, cfg, readings, curves):
    """只使用完整线性频谱重算带外比。旧预览达到抽稀上限时无法确认峰是否保全。"""
    from scipy.signal import find_peaks
    from .evaluator import _side_ratio
    from .signal_diagnosis import diagnose_spectrum
    notes = []
    for name, band, factor in _band_changes(policy, cfg):
        readings.pop(name + "_side_ratio", None)
        prior = readings.pop(name + "_signal", None)
        if isinstance(prior, dict):
            independent = prior.get("peaks") or {}
            if prior.get("kind") in {"weak", "flat", "monotone"} or independent.get("ambiguous"):
                readings[name + "_signal"] = {
                    "kind": prior.get("kind") if not independent.get("ambiguous") else "anomalous_peak",
                    "snr": prior.get("snr"), "peaks": {"ambiguous": independent.get("ambiguous")},
                    "reasons": ["目标频带已更改，保留旧频谱的独立信号诊断"]}
        if band is None:
            continue
        curve = (curves or {}).get(name + "_curve") or {}
        try:
            x, y = (np.asarray(curve[axis], dtype=float) for axis in ("x", "y"))
            if (x.ndim != 1 or x.shape != y.shape or len(x) < 3
                    or (len(x) >= 3998 and curve.get("downsampled") is not False)
                    or not np.isfinite(x).all() or not np.isfinite(y).all()
                    or not np.all(np.diff(x) > 0) or curve.get("downsampled")):
                raise ValueError
            indices = find_peaks(y)[0]
            indices = indices[(x[indices] > 0) & (y[indices] > 0)]
            if not len(indices):
                raise ValueError
            main = int(np.argmax(y[indices]))
            frequencies = x[indices].copy()
            observed = number(readings.get(name))
            if observed is None or observed <= 0:
                raise ValueError
            # time_fft 的载频已做峰值插值。沿用当时的实测频率。
            peak = indices[main]
            if not x[peak - 1] <= observed / factor <= x[peak + 1]:
                raise ValueError
            frequencies[main] = observed / factor
            ratio = _side_ratio(frequencies, y[indices], y[peak], *band)
            axis = x.copy()
            axis[peak] = observed / factor
            diagnostic = diagnose_spectrum(axis, y, band=band, side_ratio=ratio)
        except (KeyError, ValueError, TypeError, IndexError, OverflowError):
            notes.append(f"{name} 频带已变，缺少完整频谱，杂模比和峰诊断不可用")
            continue
        readings[name + "_side_ratio"] = ratio
        readings[name + "_signal"] = diagnostic
    return notes


def plan(policy, *, verify=None, exclude=None, db=None, factory=None):
    """按当前配置重判同一工程的历史观测，返回一份可序列化的结论。

    verify 不给就用配置里的 bo.reuse.verify；exclude 是本次任务自己的编号（续跑时它已经在库里）。
    db 给了就用它查库（测试传临时库），不给用 factory（默认 database.SessionLocal，运行时取，
    换库与测试替身都跟着走）。只读：不写库、不仿真、不动旧任务。"""
    options = getattr(policy, "reuse", None) or {"enabled": True, "verify": 0}
    asked = options["verify"] if verify is None else verify
    if type(asked) is not int or not 0 <= asked <= 12:
        raise ValueError("历史复验点数必须为 0 到 12 的整数")
    budget = {"verify": asked, "verify_used": 0, "opening": len(policy.initial),
              "search": policy.search_calls, "confirm": policy.confirm_calls}
    budget["total"] = budget["opening"] + budget["search"] + budget["confirm"]
    report = {"enabled": bool(options.get("enabled", True)), "reason": None, "objective": policy.objective,
              "tasks": [], "candidates": [], "excluded": [], "duplicates": 0, "verify": [], "budget": budget}
    if not report["enabled"]:
        report["reason"] = "配置里关了历史复用（bo.reuse.enabled 为 false）"
        return report
    opened = db is None
    if opened:
        db = (factory or database.SessionLocal)()
    try:
        _screen(policy, report, exclude, db)
    finally:
        if opened and hasattr(db, "close"):
            db.close()
    if not report["tasks"]:
        report["reason"] = NO_HISTORY
    candidates = _rank(policy, report["candidates"])
    for order, item in enumerate(candidates, 1):
        item["priority"] = order
    report["candidates"] = candidates
    report["verify"] = candidates[:asked]
    report["budget"]["verify_used"] = len(report["verify"])
    report["budget"]["total"] += len(report["verify"])
    for item in report["verify"]:
        item["reverify"] = True
    return report


def _screen(policy, report, exclude, db):
    def points(task):
        individuals = (db.query(Individual).filter(Individual.task_id == task.id)
                       .order_by(Individual.gen_index.desc(), Individual.id.desc()).all())
        covered = {(row[0], row[1]) for row in db.query(Waveform.gen_index, Waveform.ind_index)
                   .filter(Waveform.task_id == task.id).all()}
        return individuals, covered

    def curves(individual):
        return (db.query(Waveform.waves_json)
                .filter(Waveform.individual_id == individual.id).scalar())

    tasks = db.query(Task).order_by(Task.created_at.desc(), Task.id.desc()).all()
    _screen_tasks(policy, report, exclude, tasks, points, curves)


def screen_history(policy, db):
    """仅筛选指定历史库。此时还未决定开局数量，不生成开局点，也不分配复验名额。"""
    if db is None:
        raise ValueError("历史试算需要显式提供只读会话。")
    report = {"tasks": [], "excluded": [], "duplicates": 0}
    _screen(policy, report, None, db)
    return report


def screen_dataset(policy, task_id, config, data):
    """只在内存重判拟导入数据，沿用 persist 的点号与查询时的倒序，绝不打开数据库。"""
    task = Task(id=task_id, status="imported", config_json=config, name=config["taskName"],
                cst_path=config["cstPath"])

    def points(_task):
        rows = (Individual(task_id=task_id, gen_index=i, ind_index=1,
                           params_json=data[i - 1]["params"], metrics_json=data[i - 1]["metrics"],
                           score=data[i - 1]["score"], is_valid=data[i - 1]["valid"])
                for i in range(len(data), 0, -1))
        covered = {(i, 1) for i, row in enumerate(data, 1) if row["waves"]}
        return rows, covered

    report = {"tasks": [], "excluded": [], "duplicates": 0}
    _screen_tasks(policy, report, None, [task], points, lambda row: data[row.gen_index - 1]["waves"])
    return report


def _screen_tasks(policy, report, exclude, tasks, points, load_curves):
    """筛工程、读观测、逐条重判。任务从新到旧、点号从大到小：同一个设计留下较新的那次读数。"""
    seen = {}
    for task in tasks:
        if exclude is not None and task.id == exclude:
            continue
        cfg = task.config_json if isinstance(task.config_json, dict) else {}
        path = _project_key(policy.config.get("cstPath"))
        if (not path or _project_key(cfg.get("cstPath")) != path
                or (task.cst_path and _project_key(task.cst_path) != path)):
            report["other_projects"] = report.get("other_projects", 0) + 1
            continue
        external = task.status == "imported" and cfg.get("cstDataset")
        if external:
            reason = dataset_mismatch(cfg, policy.config)
            causes = [("project", reason)] if reason else []
        else:
            causes = setup_causes(cfg, policy)
        entry = {"task": task.id, "name": task.name, "status": task.status,
                 "created_at": str(task.created_at) if task.created_at else None,
                 "reason": "；".join(reason for _cause, reason in causes) or None,
                 "points": 0, "reused": 0, "excluded": 0}
        report["tasks"].append(entry)
        if causes:
            continue
        individuals, covered = points(task)
        changed_band = any(_band_changes(policy, cfg))
        batch = not external and (cfg.get("algo") or {}).get("type") in {"BO", "PSO", "SAEA-GA"}
        for individual in individuals:
            source_index = (f"{individual.gen_index}-{individual.ind_index}" if batch else individual.gen_index)
            entry["points"] += 1
            metrics = individual.metrics_json if isinstance(individual.metrics_json, dict) else {}
            parameters = individual.params_json if isinstance(individual.params_json, dict) else {}
            shown = {name: parameters.get(name) for name in policy.names}
            cause, reason = row_causes(policy, cfg, metrics, parameters)
            if cause is None:
                reason = parameter_mismatch(policy.config, parameters, policy)
                if reason:
                    cause = "variables"
            if cause is None:
                missing = _missing_readings(policy, metrics)
                cause, reason = ("data", f"{missing} 没有读数") if missing else (None, None)
            if cause is None:
                x = _coordinates(policy, parameters)
                cause, reason = ((None, None) if x is not None
                                 else ("variables", "参数按当前取值范围换不出坐标"))
            if cause is not None:
                report["excluded"].append({"source": task.id, "source_index": source_index,
                                           "parameters": shown, "cause": cause, "reason": reason})
                entry["excluded"] += 1
                continue
            key = policy._point_key(x)
            if key in seen:
                earlier = seen[key]
                report["duplicates"] += 1
                report["excluded"].append({"source": task.id, "source_index": source_index,
                                           "parameters": shown, "cause": "duplicate",
                                           "reason": f"与 {earlier['source']} 第 {earlier['source_index']} 点"
                                                     "是同一个设计，保留较新的那次读数"})
                entry["excluded"] += 1
                continue
            readings = _readings(metrics)
            notes = []
            if changed_band:
                notes = update_band(policy, cfg, readings, load_curves(individual))
            judged = policy.assess(readings)
            if judged["status"] == "unavailable":
                trial = {"x": x, "index": source_index, "metrics": readings, **judged}
                if not any(model["rows"] for model in policy._admission_rows([trial], include_history=False).values()):
                    missing = [b.metric for b in policy.limits if number(judged["constraints"].get(b.metric)) is None]
                    report["excluded"].append({"source": task.id, "source_index": source_index,
                                               "parameters": shown, "cause": "data",
                                               "reason": "没有可入模读数，请核对约束 " + "、".join(missing)})
                    entry["excluded"] += 1
                    continue
            seen[key] = {"source": task.id, "source_index": source_index, "x": x,
                         "parameters": shown, "objective": judged["objective"], "feasible": judged["feasible"],
                         "status": judged["status"], "constraints": judged["constraints"],
                         "metrics": readings, "previous": _previous(metrics, individual),
                         "waveform": (individual.gen_index, individual.ind_index) in covered,
                         "reason": "；".join([_verdict_text(policy, judged), *notes]),
                         "reverify": False, "priority": None}
            entry["reused"] += 1
    report["candidates"] = list(seen.values())


def _coordinates(policy, parameters):
    """历史参数换到当前的归一化坐标；换不出（越界或认不出）时返回 None。"""
    values = [number(parameters.get(name)) for name in policy.names]
    if any(value is None for value in values) or not bool((policy.width > 0).all()):
        return None
    return policy._snap((asarray(values) - policy.low) / policy.width).tolist()


def _rank(policy, candidates):
    """有潜力且兼容的排前面：当前口径下达标的按主目标从好到坏，其次超限量最小的，最后读数不全的。"""
    ready = [item for item in candidates if item["feasible"]]
    measured = [item for item in candidates if not item["feasible"] and _complete(policy, item)]
    known = {id(item) for item in ready} | {id(item) for item in measured}
    rest = [item for item in candidates if id(item) not in known]
    ready.sort(key=lambda item: -policy.sign * (item["objective"] or 0.0))
    ranked = policy._constraint_ranking(measured)
    ordered = [gap.record for gap in ranked]
    picked = {id(item) for item in ordered}
    return ready + ordered + [item for item in measured if id(item) not in picked] + rest


def _complete(policy, item):
    measured = item.get("constraints") or {}
    return all(number(measured.get(bound.metric)) is not None for bound in policy.limits)


def _verdict_text(policy, judged):
    """重判后的结论一句话：达标就说主目标读数，未达标点名是哪几项超限。"""
    measured = judged["constraints"]
    if judged["feasible"]:
        value = judged["objective"]
        return f"重判后达标（{metric_label(policy.objective)} {value:g}）" if value is not None else "重判后达标"
    over = [f"{metric_label(bound.metric)} 超限 {bound.violation(measured[bound.metric]):g}"
            for bound in policy.limits
            if number(measured.get(bound.metric)) is not None and bound.violation(measured[bound.metric]) > 0]
    if over:
        return "重判后未达标：" + "、".join(over)
    blank = [metric_label(bound.metric) for bound in policy.limits if measured.get(bound.metric) is None]
    return "重判后指标缺失：" + "、".join(blank) if blank else "重判后指标缺失"


def blank(policy, reason):
    """读不出历史时的结论：一个点都不加，保持原启动行为，reason 说明为什么。"""
    budget = {"verify": 0, "verify_used": 0, "opening": len(policy.initial),
              "search": policy.search_calls, "confirm": policy.confirm_calls}
    budget["total"] = budget["opening"] + budget["search"] + budget["confirm"]
    return {"enabled": True, "reason": reason, "objective": policy.objective, "tasks": [],
            "candidates": [], "excluded": [], "duplicates": 0, "verify": [], "budget": budget}


def observations(report):
    """候选点的记录形状：交给逐模型准入与拟合（bo_cold._admission_rows）。

    点号写成 H<源任务点号>，与本次运行的点号分得开；origin/source 写清来源；信号诊断随读数一并带着，
    所以每个模型的可信度判据照旧生效。"""
    rows = []
    for item in (report or {}).get("candidates") or []:
        rows.append({"x": item["x"], "index": f"H{item['source_index']}", "source": item["source"],
                     "source_index": item["source_index"], "origin": "reuse", "phase": "reuse",
                     "label": "历史复用", "metrics": item.get("metrics") or {},
                     "constraints": item.get("constraints") or {}, "objective": item.get("objective"),
                     "feasible": bool(item.get("feasible")), "status": item.get("status"), "error": None,
                     "waveform": bool(item.get("waveform"))})
    return rows


def archive(report):
    """进 summary.json 的那一份：不带逐点读数（体量随记录数线性增长），结论、来源和排除理由都在。"""
    if not report:
        return None
    out = {key: value for key, value in report.items() if key != "candidates"}
    out["candidates"] = [{key: value for key, value in item.items() if key != "metrics"}
                         for item in report.get("candidates") or []]
    return out


def message(report):
    """启动时给页面和日志的一行：来源、数量、排除理由、复验和预算。没有可说的返回 None。"""
    if not report or not report.get("enabled"):
        return None
    tasks = report.get("tasks") or []
    if not tasks:
        return None
    budget = report.get("budget") or {}
    candidates = report.get("candidates") or []
    usable = sum(1 for item in candidates if item.get("feasible"))
    causes = {}
    for item in report.get("excluded") or []:
        causes[item.get("cause")] = causes.get(item.get("cause"), 0) + 1
    points = sum(item.get("points") or 0 for item in tasks)
    rejected = [item["reason"] for item in tasks if item.get("reason")]
    head = (f"历史复用：同路径 {len(tasks)} 个历史任务，兼容 {len(tasks) - len(rejected)} 个，"
            f"{points} 条观测按当前口径重判——"
            f"可用 {len(candidates)} 个设计（达标 {usable}、未达标 {len(candidates) - usable}）")
    if rejected:
        head += f"，任务级排除 {len(rejected)} 个（" + "、".join(dict.fromkeys(rejected)) + "）"
    if causes:
        head += "，排除 " + "、".join(
            f"{REUSE_CAUSES.get(cause, cause)} {count}" for cause, count in causes.items())
    sources = "、".join(item["task"] for item in tasks if item.get("reused"))
    if sources:
        head += f"；来源 {sources}"
    used = budget.get("verify_used") or 0
    head += (f"；复验 {used} 点（预算 {budget.get('verify')}，本次共 {budget.get('total')} 次仿真）" if used
             else f"；复验 0 点（预算 {budget.get('verify')}，本次共 {budget.get('total')} 次仿真）")
    if report.get("reason"):
        head += f"。{report['reason']}"
    return head
