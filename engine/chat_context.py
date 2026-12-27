"""AI 助手“只读快照”读的东西（只读任务库，不读波形）。

- chat_task_rows：面板里选任务用的清单，有点的任务一行一个，新的在前；
- task_summary：一个任务的概览（管子、算法、点数、可行点、最佳点），同一口径，几个任务放在一起好横向比；
- build_tasks_snapshot：用户选中的一个或几个任务的概览加详细快照。概览一行两三百字；逐点细节每个任务都给，
  由调用方用单任务快照的函数出。"""
from __future__ import annotations

import math
import os
from typing import Any, Callable, Dict, List, Optional, Sequence

from sqlalchemy import func

from database import Individual, Task, begin_read_snapshot
from .result_readings import display_metrics
from .bo_cold import COLD_BO_TYPES
from .home_summary import METRIC_KEYWORDS, _metric_label, _metric_name, bo_objective, missing_objective
from .task_runtime import displayed_task_status

MAX_TASKS = 6          # 一次对话最多带几个任务（每个详细快照几千字，带多了提示词太长）
KINDS = ("efficiency", "power", "frequency")
SWEEP = "联合扫参"


def _config(task) -> Dict[str, Any]:
    cfg = task.config_json if isinstance(task.config_json, dict) else {}
    if not task.id.startswith("nn_"):
        return cfg
    online = cfg.get("online") if isinstance(cfg.get("online"), dict) else {}
    bounds = cfg.get("bounds") or []
    inputs = []
    for i, name in enumerate(cfg.get("param_names") or []):
        pair = bounds[i] if i < len(bounds) else None
        lo, hi = pair if isinstance(pair, (list, tuple)) and len(pair) == 2 else (None, None)
        inputs.append({"name": name, "min": lo, "max": hi, "opt": True})
    return {**cfg, "paramsList": inputs, "targetsList": online.get("targetsList") or [],
            "algo": {"type": "神经网络在线验证" if online.get("enable") is True else "神经网络（未确认在线验证）"},
            "env": online}


def comparison_settings(task, config):
    env = config.get("env") if isinstance(config.get("env"), dict) else {}
    enabled = env.get("useStableTime", True)
    start = _number(env.get("stableTime", 20.0))
    settings = {"统计起点(ns)": start if enabled else None, "启用统计起点": enabled}
    if task.id.startswith("nn_"):
        settings["模型版本"] = config.get("model_id") or "未记录"
        settings["训练后版本"] = config.get("saved_model_id")
    if (config.get("algo") or {}).get("type") in COLD_BO_TYPES:
        from decimal import Decimal
        bands = {}
        for t in config.get("targetsList") or []:
            if not isinstance(t, dict) or t.get("mode") != "target" or not t.get("name"):
                continue
            center, tol = _number(t.get("target_val")), _number(t.get("tolerance"))
            if center is None or tol is None:
                continue
            bounds = t.get("constraints") if isinstance(t.get("constraints"), dict) else {}
            limits = bounds if bounds.get("enable") else {}
            width = _number(limits.get("max_diff"))
            tol = min(tol, width) if width is not None else tol
            lo, hi = (float(Decimal(str(center)) + sign * Decimal(str(tol))) for sign in (-1, 1))
            low, high = _number(limits.get("min")), _number(limits.get("max"))
            bands[t["name"]] = {"下限": max(lo, low) if low is not None else lo,
                               "上限": min(hi, high) if high is not None else hi,
                               "单位": _metric_label(config, t["name"])[1]}
        if bands:
            settings["实际允许区间"] = bands
        if missing_objective(config):
            settings["排名说明"] = "存档主目标与指标不匹配，不推断排名或方向"
    return settings


def _number(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def snapshot_number(value) -> Optional[float]:
    """概览和逐点快照用同一显示精度，保留小量级读数。排名仍用原值。"""
    number = _number(value)
    return float(f"{number:.8g}") if number is not None else None


def _tube(task) -> str:
    return os.path.splitext(os.path.basename(str(task.cst_path or "")))[0] or "未记录"


def _algorithm(config: Dict[str, Any]) -> str:
    algo = config.get("algo") if isinstance(config.get("algo"), dict) else {}
    kind = str(algo.get("type") or "")
    if kind in COLD_BO_TYPES:
        # 大模型总开关在 algo.bo.llmAssist 里（schemas.BoConfig）；开了就是混合 BO
        bo = algo.get("bo") if isinstance(algo.get("bo"), dict) else {}
        llm = bo.get("llmAssist") if isinstance(bo.get("llmAssist"), dict) else {}
        return "混合 BO" if llm.get("enabled") else "普通 BO"
    return kind or "未记录"


def _frequency_target(config: Dict[str, Any]) -> Optional[str]:
    """定值模式的频率目标，写成“5.8 ± 0.05”；没有就是 None。"""
    selected = _metric_name(config, "frequency")
    for target in config.get("targetsList") or []:
        if not isinstance(target, dict) or target.get("mode") != "target":
            continue
        name = str(target.get("name") or "")
        if name != selected:
            continue
        center, tolerance = _number(target.get("target_val")), _number(target.get("tolerance"))
        if center is not None:
            text = f"{center:g} ± {tolerance:g}" if tolerance is not None else f"{center:g}"
            unit = _metric_label(config, name)[1]
            return f"{text} {unit}" if unit else text
    return None


def _summary_name(config, kind):
    """仅没有指标清单的旧档可按中文键回退，避免覆盖新任务的显式物理量。"""
    return _metric_name(config, kind) if config.get("targetsList") else METRIC_KEYWORDS[kind][0]


def _measured(metrics: Dict[str, Any], names: Dict[str, Optional[str]]) -> Dict[str, float]:
    """保留任务中已完成换算的原读数。"""
    measured: Dict[str, float] = {}
    for kind in KINDS:
        value = snapshot_number(metrics.get(names[kind])) if names[kind] else None
        if value is not None:
            measured[METRIC_KEYWORDS[kind][0]] = value
    return measured


def variable_params(task):
    """Sweep inputs carry isSweep, even when a shared configuration also contains opt."""
    sweep = task.id.startswith("sweep_")
    return [p for p in _config(task).get("paramsList") or []
            if isinstance(p, dict) and p.get("name") and (p.get("isSweep") if sweep else p.get("opt", True))]


def rank_samples(task, rows):
    """Use the same unrounded measurement, eligibility and order for both chat views."""
    config = _config(task)
    sweep = task.id.startswith("sweep_")
    is_bo = not sweep and (config.get("algo") or {}).get("type") in COLD_BO_TYPES
    objective, minimize = bo_objective(config)
    if task.id.startswith("nn_") and (config.get("online") or {}).get("enable") is not True:
        return [], []
    efficiency = _summary_name(config, "efficiency")
    ranked, feasible = [], []
    for row in rows:
        if not row.is_valid:
            continue
        metrics = display_metrics(config, row.metrics_json)
        info = metrics.get("_bo") or {}
        if is_bo:
            if not isinstance(info, dict) or info.get("status") != "feasible":
                continue
            feasible.append(row.gen_index)
            if info.get("phase") == "confirmation":
                continue
            value = None if missing_objective(config) else _number(metrics.get(objective or efficiency))
        elif sweep:
            value = _number(metrics.get(efficiency))
        else:
            value = _number(row.score)
        if value is not None:
            ranked.append((value, row))
    direction = 1 if is_bo and minimize else -1
    ranked.sort(key=lambda item: (direction * item[0], item[1].gen_index or 0, item[1].ind_index or 0))
    return ranked, feasible


def task_summary(db, task, points: int) -> Dict[str, Any]:
    """按任务的实际记录格式生成概览，复算点计入可行点数，不参与设计排名。"""
    config = _config(task)
    is_sweep = task.id.startswith("sweep_")
    is_bo = not is_sweep and (config.get("algo") or {}).get("type") in COLD_BO_TYPES
    names = {kind: _summary_name(config, kind) for kind in KINDS}
    objective = bo_objective(config)[0] if is_bo else None
    rows = db.query(Individual.id, Individual.gen_index, Individual.ind_index, Individual.score,
                    Individual.is_valid, Individual.metrics_json).filter(Individual.task_id == task.id).all()
    ranked, feasible = rank_samples(task, rows)
    summary: Dict[str, Any] = {
        "任务": task.id,
        "名称": task.name or "",
        "管子": _tube(task),
        "算法": SWEEP if is_sweep else _algorithm(config),
        "状态": displayed_task_status(task.id, task.status),
        "时间": str(task.created_at or "")[:16],
        "点数": len(rows), **comparison_settings(task, config),
        "频率目标": None if is_sweep else _frequency_target(config),
        "优化变量": [p["name"] for p in variable_params(task)],
    }
    units = {METRIC_KEYWORDS[kind][0]: _metric_label(config, name)[1] for kind, name in names.items() if name}
    if objective:
        units["主目标"] = _metric_label(config, objective)[1]
    if any(units.values()):
        summary["指标单位"] = {key: unit for key, unit in units.items() if unit}
    if is_bo:
        summary["可行点"] = len(feasible)
        summary["首次可行点"] = min(feasible) if feasible else None
    summary["最佳点"] = None
    if ranked:
        value, row = ranked[0]
        metrics = display_metrics(config, row.metrics_json)
        info = metrics.get("_bo") or {}
        summary["最佳点"] = {
            **({"第几组": row.ind_index} if is_sweep else {"第几个点": row.gen_index} if is_bo else
               {"代号": row.gen_index, "个体号": row.ind_index, "记录ID": row.id, "得分": snapshot_number(value)}),
            "来源": info.get("label") if isinstance(info, dict) else None,
            **({"主目标": objective, "值": snapshot_number(value)} if is_bo and objective else {}),
            **_measured(metrics, names),
        }
    return summary


def point_counts(db) -> Dict[str, int]:
    return dict(db.query(Individual.task_id, func.count(Individual.id)).group_by(Individual.task_id).all())


def chat_task_rows(db) -> List[Dict[str, Any]]:
    """面板里选任务用的清单：存了点的任务，新的在前。没有点的任务没有可聊的快照，不列。"""
    counts = point_counts(db)
    tasks = db.query(Task).filter(Task.status.notin_(("archived_logs", "imported"))).order_by(Task.created_at.desc()).all()
    rows = []
    for task in tasks:
        if task.id not in counts:
            continue
        is_sweep = task.id.startswith("sweep_")
        rows.append({
            "id": task.id, "name": task.name or task.id, "status": displayed_task_status(task.id, task.status),
            "type": "sweep" if is_sweep else "nn" if task.id.startswith("nn_") else "opt", "points": counts[task.id],
            "created_at": str(task.created_at or "")[:16], "tube": _tube(task),
            "algorithm": SWEEP if is_sweep else _algorithm(_config(task)),
        })
    return rows


def build_tasks_snapshot(db, tasks: Sequence[Any], detail: Callable[[Any], Dict[str, Any]]) -> Dict[str, Any]:
    """只读快照的上下文：用户选中的一个或几个任务，先各一段概览，再各一份详细快照，两处次序相同（detail 把任务对象
    变成单任务快照）。超过 MAX_TASKS 的只带前几个。"""
    tasks = list(tasks)[:MAX_TASKS]
    begin_read_snapshot(db)
    summaries = []
    projects, versions = {}, {}
    for task in tasks:
        summary = task_summary(db, task, 0)
        path = os.path.normcase(os.path.abspath(str(task.cst_path))) if task.cst_path else None
        digest = _config(task).get("projectRevision")
        group = projects.setdefault(path, len(projects) + 1) if path else None
        version = versions.setdefault((path, str(digest)), len(versions) + 1) if digest and path else None
        summary.update({"工程组": group, "工程版本组": version})
        summaries.append(summary)
    return {
        "说明": ("下面是用户选中的任务，可以是一个，也可以是几个：先每个任务一段概览，后面每个任务一份详细快照，次序相同。"
                 "混合 BO 和普通 BO 的“可行点”是约束全部通过的点，“最佳点”只在这些可行点里按主目标挑；"
                 "遗传算法、粒子群按有效样本的最高分挑，扫参按效率最高的点挑。各项读数沿用任务输出单位，效率单位 1 表示比值。"
                 "工程组和版本组仅供本次比较，缺失时无法确认相同。统计起点只对采用该时窗的读数生效。比较任务前核对“管子”“指标单位”“频率目标”“优化变量”的口径。没有单位时不猜换算关系。"),
        "任务数": len(tasks),
        "任务概览": summaries,
        "任务详细快照": [detail(task) for task in tasks],
    }
