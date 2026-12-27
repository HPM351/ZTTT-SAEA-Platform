"""首页的两块数据（只读任务库）：最近几天的任务、这根管子的纪录。"""
import math
import os
import re
from datetime import datetime, timedelta

from sqlalchemy import case, desc, func

from database import Generation, Individual, NnOnlineLog, Task
from .bo_cold import COLD_BO_TYPES, UNIT_SCALES, default_objective
from .result_readings import display_metrics
from .task_runtime import displayed_task_status

FALLBACK = 5        # 时间窗口里一个任务都没有时，退回给最新的几个
# 仅接受明确的量名。功率损耗、频率偏差和 effective radius 不能当作输出功率、载频和效率。
METRIC_KEYWORDS = {"efficiency": ("效率", "eff", "efficiency", "电子效率", "转换效率", "输出效率"),
                   "power": ("功率", "power", "输出功率", "平均功率", "output power", "output_power"),
                   "frequency": ("频率", "freq", "frequency", "主频", "载频", "工作频率")}


def _measured_targets(config):
    targets = [t for t in config.get("targetsList") or [] if isinstance(t, dict)]
    # Older archives may not store result paths at all.
    return [t for t in targets if str(t.get("path") or "").strip()] or targets


def bo_objective(config):
    """混合 BO 这次的 BO 主目标 (名字, 是不是最小化)；不是混合 BO 或认不出时返回 (None, False)。
    取法同 ColdBO（bo_cold.py）：配置里指定了就用它，没指定先找效率、再取第一个最大/最小化目标。"""
    algo = config.get("algo") or {}
    if algo.get("type") not in COLD_BO_TYPES:
        return None, False
    targets = [t for t in _measured_targets(config) if t.get("mode") in ("maximize", "minimize")]
    named = (algo.get("bo") or {}).get("objective")
    targets = [t for t in targets if isinstance(t.get("name"), str) and t["name"]]
    if not named:
        named = default_objective(targets)
    chosen = next((t for t in targets if t["name"] == named), None)
    return (chosen["name"], chosen["mode"] == "minimize") if chosen else (None, False)


def missing_objective(config):
    algo = config.get("algo") or {}
    return (algo.get("type") in COLD_BO_TYPES and bool((algo.get("bo") or {}).get("objective"))
            and bo_objective(config)[0] is None)


def _progress(db, tasks):
    """Aggregate only the listed tasks. Keep the SELECT count independent of list size."""
    groups = {"opt": [], "nn": [], "sweep": []}
    for task in tasks:
        kind = "sweep" if task.id.startswith("sweep_") else "nn" if task.id.startswith("nn_") else "opt"
        groups[kind].append(task.id)
    out = {}
    if groups["opt"]:
        from sqlalchemy import select
        # 整代进度与逐个写入的成绩分开聚合。只有 Generation 的旧库仍可显示已保存的代最优。
        generations = (select(Generation.task_id.label("tid"), func.max(Generation.gen_index).label("gen"),
                              func.max(Generation.best_score).label("best"))
                       .where(Generation.task_id.in_(groups["opt"])).group_by(Generation.task_id).subquery())
        batch = [t.id for t in tasks if t.id in groups["opt"]
                 and ((t.config_json or {}).get("algo") or {}).get("type") not in COLD_BO_TYPES]
        samples = (select(Individual.task_id.label("tid"),
                          func.max(case((Individual.is_valid.is_(True), Individual.score), else_=None)).label("best"))
                   .where(Individual.task_id.in_(batch)).group_by(Individual.task_id).subquery())
        query = (db.query(Task.id, generations.c.gen, generations.c.best, samples.c.tid, samples.c.best)
                 .outerjoin(generations, generations.c.tid == Task.id)
                 .outerjoin(samples, samples.c.tid == Task.id).filter(Task.id.in_(groups["opt"])))
        for tid, gen, finished_best, has_samples, best in query:
            out[tid] = (gen or 0, best if has_samples else finished_best)
    if groups["sweep"]:
        rows = db.query(Individual.task_id, func.max(Individual.ind_index))
        for tid, step in rows.filter(Individual.task_id.in_(groups["sweep"])).group_by(Individual.task_id):
            out[tid] = (step or 0, None)
    if groups["nn"]:
        rows = db.query(Individual.task_id, func.max(Individual.gen_index),
                        func.max(case((Individual.is_valid.is_(True), Individual.score), else_=None)))
        for tid, gen, score in rows.filter(Individual.task_id.in_(groups["nn"])).group_by(Individual.task_id):
            out[tid] = (gen or 0, score)
        logs = db.query(NnOnlineLog.task_id, func.max(NnOnlineLog.gen_index))
        for tid, gen in logs.filter(NnOnlineLog.task_id.in_(groups["nn"])).group_by(NnOnlineLog.task_id):
            current, score = out.get(tid, (0, None))
            out[tid] = (max(current, gen or 0), score)
    return out


def _task_row(task, progress):
    """一个任务的类型、进度和最高分。"""
    is_sweep = task.id.startswith("sweep_")
    is_nn = task.id.startswith("nn_")
    current, max_score = progress.get(task.id, (0, None))
    total = 50
    config = task.config_json if isinstance(task.config_json, dict) else {}
    if config:
        if is_sweep:
            total = 1
            for variable in config.get("paramsList", []):
                if variable.get("isSweep"):
                    total *= int(variable.get("points", 1))
        elif is_nn and "n_gen" in config:
            total = config["n_gen"]
            if task.status == "completed":
                current = total
        elif "algo" in config:
            total = config["algo"].get("nGen", 50)
            if config["algo"].get("type") in COLD_BO_TYPES:
                total = current if task.status == "completed" else config.get("bo_total_calls", total)
    # 混合 BO 的最高分不是综合分，是最优可行点的主目标（最小化目标在库里记的是相反数）：行里带上是哪个目标
    objective, objective_minimize = bo_objective(config)
    if missing_objective(config):
        max_score = None
    return {"id": task.id, "name": task.name, "status": displayed_task_status(task.id, task.status),
            "type": "sweep" if is_sweep else ("nn" if is_nn else "opt"),
            "currentGen": current, "totalGen": total,
            "bestEff": f"Score: {max_score:.2e}" if max_score is not None else "--",
            "objective": objective, "objectiveMinimize": objective_minimize}


def running_task(db, task_id):
    """正在运行的那个任务给顶栏胶囊用的信息：任务名、工程路径、已完成和总步数（算法和上面一样）。
    任务自己的页面不在前台时，顶栏靠这个更新进度。任务记录找不到时返回 None。"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if task is None:
        return None
    row = _task_row(task, _progress(db, [task]))
    return {"task_name": task.name, "cst_path": task.cst_path,
            "currentGen": row["currentGen"], "totalGen": row["totalGen"]}


def recent_tasks(db, task_type="all", days=0, limit=FALLBACK):
    """任务及其真实进度。days 大于 0 时只看最近几天；limit 是条数上限，0 表示不限条数。
    时间窗口里一个任务都没有时退回给最新的 FALLBACK 个，并标明 fallback。
    返回 {tasks, total, days, fallback}，total 是给出的任务总数。"""
    query = db.query(Task).filter(Task.status.notin_(("archived_logs", "imported")))
    if task_type == "sweep":
        query = query.filter(Task.id.like("sweep_%"))
    elif task_type == "opt":
        query = query.filter(Task.id.like("sim_%"))
    elif task_type == "nn":
        query = query.filter(Task.id.like("nn_%"))
    query = query.order_by(desc(Task.created_at))
    tasks, fallback = [], False
    if days > 0:
        window = query.filter(Task.created_at >= datetime.now() - timedelta(days=days))
        tasks = (window if limit <= 0 else window.limit(limit)).all()
        fallback = not tasks
    if not tasks and (days <= 0 or fallback):
        # 退回时最多给 FALLBACK 个（就算调用方平时不限条数）
        cap = FALLBACK if limit <= 0 else limit
        tasks = query.limit(cap).all()
    progress = _progress(db, tasks)
    return {"tasks": [_task_row(task, progress) for task in tasks], "total": len(tasks), "days": days, "fallback": fallback}


def _same_tube(path, key):
    try:
        return os.path.normcase(os.path.abspath(str(path))) == key
    except (TypeError, ValueError):
        return False


def _metric_name(config, kind):
    """优先按声明的物理量识别。旧目标才看名字，多列同类指标无法区分时留空。"""
    targets = [t for t in _measured_targets(config) if isinstance(t.get("name"), str)
               and t["name"] and (not t.get("quantity") or t["quantity"] == kind)]
    options = (config.get("algo") or {}).get("bo") or {}
    if kind == "frequency":
        carriers = [t.get("name") for t in targets if t.get("mode") == "target"
                    and t.get("extractMethod") in ("freq_peak", "time_fft") and t.get("name")]
        if carriers:
            explicit = options.get("frequencyMetric")
            return explicit if explicit in carriers else carriers[0]
    declared = [t["name"] for t in targets if t.get("quantity") == kind]
    legacy = [t["name"] for t in targets if not t.get("quantity")
              and _split_unit(t["name"])[0].strip().casefold() in METRIC_KEYWORDS[kind]]
    objective = options.get("objective") or bo_objective(config)[0]
    if objective in declared or objective in legacy:
        return objective
    possible = declared or legacy
    return possible[0] if len(possible) == 1 else None


def _split_unit(name):
    """“功率 (GW)” → (“功率”, “GW”)；名字后面没有带括号的单位时，单位是空串。"""
    match = re.search(r"\s*[（(\[]([^（）()\[\]]*)[）)\]]\s*$", name)
    return (name[:match.start()], match.group(1).strip()) if match else (name, "")


def _metric_label(config, name):
    """读数入库前已乘过倍率，只能按输出单位解释。保留探针名等非单位的括号。"""
    target = next((t for t in _measured_targets(config) if t.get("name") == name), {})
    label, unit = _split_unit(name)
    if target.get("quantity"):
        units = UNIT_SCALES.get(str(target["quantity"]), {})
        output = str(target.get("outputUnit") or "")
        return (label if unit in units else name), (output if output in units else "")
    return label, str(target.get("outputUnit") or target.get("unit") or unit).strip()


def _comparison_group(kind, name, config):
    """Only convert explicit compatible units. Keep unlabelled scales separate."""
    label, unit = _metric_label(config, name)
    unit = {"KW": "kW", "％": "%", "ratio": "1"}.get(unit, unit)
    if unit in UNIT_SCALES[kind]:
        return (kind, "physical"), UNIT_SCALES[kind][unit]
    target = next((t for t in config.get("targetsList") or []
                   if isinstance(t, dict) and t.get("name") == name), {})
    multiplier = target.get("multiplier", 1)
    try:
        scale = float(multiplier)
    except (TypeError, ValueError, OverflowError):
        scale = str(multiplier)
    return (kind, label, unit, scale), 1.0


def _record_label(config, name, kind):
    """首页会把单位直接排在数值后面，避免显示成两个相邻的数。"""
    label, unit = _metric_label(config, name)
    return label, ("比值" if kind == "efficiency" and unit == "1" else unit)


def tube_records(db):
    """最近一个任务那根管子的纪录：同一个工程文件的混合 BO 任务里，达标点当中的最高效率和最大功率。
    只有混合 BO 记了“达标”（约束全过），遗传算法和粒子群的点不算进来。
    返回 {cst_path, tube, tasks, points, records}；records 里每条是
    {kind, label, unit, value, task_id, task_name, index, with}，with 是同一个点上的另外两个物理量。"""
    empty = {"cst_path": None, "tube": "", "tasks": 0, "points": 0, "records": []}
    latest = db.query(Task).filter(Task.status.notin_(("archived_logs", "imported"))).order_by(desc(Task.created_at)).first()
    if latest is None or not latest.cst_path:
        return empty
    key = os.path.normcase(os.path.abspath(str(latest.cst_path)))
    revision = latest.config_json.get("projectRevision") if isinstance(latest.config_json, dict) else None
    best = {}
    n_tasks = n_points = 0
    for task in db.query(Task).filter(Task.status != "imported").order_by(desc(Task.created_at)).all():
        if not _same_tube(task.cst_path, key):
            continue
        config = task.config_json if isinstance(task.config_json, dict) else {}
        if config.get("projectRevision") != revision:
            continue
        if (config.get("algo") or {}).get("type") not in COLD_BO_TYPES:
            continue
        names = {kind: _metric_name(config, kind) for kind in METRIC_KEYWORDS}
        if not (names["efficiency"] or names["power"]):
            continue
        n_tasks += 1
        wanted = {kind: name for kind, name in names.items() if name}
        groups = {k: _comparison_group(k, name, config) for k, name in wanted.items() if k != "frequency"}
        rows = db.query(Individual.gen_index, Individual.metrics_json).filter(
            Individual.task_id == task.id, Individual.is_valid.is_(True)).all()
        for index, metrics in rows:
            metrics = display_metrics(config, metrics)
            audit = metrics.get("_bo")
            if isinstance(audit, dict) and audit.get("phase") == "confirmation":
                continue
            numbers = {}
            for kind, name in wanted.items():
                value = metrics.get(name)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    numbers[kind] = float(value)
            if not numbers:
                continue
            n_points += 1
            for kind, value in numbers.items():
                if kind not in groups:
                    continue
                group, scale = groups[kind]
                comparable = value * scale
                if group not in best or comparable > best[group]["comparable"]:
                    best[group] = {"value": value, "task": task, "index": index,
                                   "comparable": comparable, "names": wanted,
                                   "with": {other: v for other, v in numbers.items() if other != kind}}
    records = []
    for group, record in sorted(best.items(), key=lambda pair: pair[0][0]):
        kind = group[0]
        task = record["task"]
        label, unit = _record_label(task.config_json, record["names"][kind], kind)
        companions = {}
        for other, value in record["with"].items():
            other_label, other_unit = _record_label(task.config_json, record["names"][other], other)
            companions[other] = {"label": other_label, "unit": other_unit, "value": value}
        records.append({"kind": kind, "label": label, "unit": unit, "value": record["value"],
                        "task_id": task.id, "task_name": task.name, "index": record["index"], "with": companions})
    return {"cst_path": latest.cst_path, "tube": os.path.basename(str(latest.cst_path)) or str(latest.cst_path),
            "tasks": n_tasks, "points": n_points, "records": records}
