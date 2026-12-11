"""首页的两块数据（只读任务库）：最近几天的任务、这根管子的纪录。"""
import math
import os
import re
from datetime import datetime, timedelta

from sqlalchemy import desc, func

from database import Generation, Individual, NnOnlineLog, Task
from .bo_cold import COLD_BO_TYPES
from .task_runtime import displayed_task_status

FALLBACK = 5        # 时间窗口里一个任务都没有时，退回给最新的几个
# 目标的名字里出现哪个词就算哪个物理量（英文不分大小写）
METRIC_KEYWORDS = {"efficiency": ("效率", "eff"), "power": ("功率", "power"), "frequency": ("频率", "freq")}


def bo_objective(config):
    """混合 BO 这次的 BO 主目标 (名字, 是不是最小化)；不是混合 BO 或认不出时返回 (None, False)。
    取法同 ColdBO（bo_cold.py）：配置里指定了就用它，没指定先找效率、再取第一个最大/最小化目标。"""
    algo = config.get("algo") or {}
    if algo.get("type") not in COLD_BO_TYPES:
        return None, False
    targets = [t for t in config.get("targetsList") or []
               if isinstance(t, dict) and t.get("mode") in ("maximize", "minimize")]
    named = (algo.get("bo") or {}).get("objective")
    chosen = (next((t for t in targets if t.get("name") == named), None)
              or next((t for t in targets if "效率" in str(t.get("name", "")) or "efficien" in str(t.get("name", "")).lower()), None)
              or (targets[0] if targets else None))
    return (chosen["name"], chosen["mode"] == "minimize") if chosen else (None, False)


def _task_row(db, task):
    """一个任务的类型、进度和最高分。"""
    is_sweep = task.id.startswith("sweep_")
    is_nn = task.id.startswith("nn_")
    if is_sweep:
        # 扫参任务没有 Generation，进度等于跑完的个体数
        current = db.query(func.max(Individual.ind_index)).filter(Individual.task_id == task.id).scalar() or 0
        max_score = None
    elif is_nn:
        # Online runs store verified samples and per-generation training logs, not Generation rows.
        current, max_score = db.query(func.max(Individual.gen_index), func.max(Individual.score)).filter_by(task_id=task.id).one()
        log_gen = db.query(func.max(NnOnlineLog.gen_index)).filter_by(task_id=task.id).scalar()
        current = max(current or 0, log_gen or 0)
    else:
        # 优化任务按已保存的代数汇总。
        current = db.query(func.max(Generation.gen_index)).filter(Generation.task_id == task.id).scalar() or 0
        max_score = db.query(func.max(Generation.best_score)).filter(Generation.task_id == task.id).scalar()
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
    row = _task_row(db, task)
    return {"task_name": task.name, "cst_path": task.cst_path,
            "currentGen": row["currentGen"], "totalGen": row["totalGen"]}


def recent_tasks(db, task_type="all", days=0, limit=FALLBACK):
    """任务及其真实进度。days 大于 0 时只看最近几天；limit 是条数上限，0 表示不限条数。
    时间窗口里一个任务都没有时退回给最新的 FALLBACK 个，并标明 fallback。
    返回 {tasks, total, days, fallback}，total 是给出的任务总数。"""
    query = db.query(Task).filter(Task.status != "archived_logs")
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
    return {"tasks": [_task_row(db, task) for task in tasks], "total": len(tasks), "days": days, "fallback": fallback}


def _same_tube(path, key):
    try:
        return os.path.normcase(os.path.abspath(str(path))) == key
    except (TypeError, ValueError):
        return False


def _metric_name(config, kind):
    """这个任务的目标里哪一个是对应的物理量；没有返回 None。"""
    for target in config.get("targetsList") or []:
        name = str((target or {}).get("name") or "")
        if any(word in name or word in name.lower() for word in METRIC_KEYWORDS[kind]):
            return name
    return None


def _split_unit(name):
    """“功率 (GW)” → (“功率”, “GW”)；名字后面没有带括号的单位时，单位是空串。"""
    match = re.search(r"\s*[（(]([^（）()]*)[）)]\s*$", name)
    return (name[:match.start()], match.group(1).strip()) if match else (name, "")


def tube_records(db):
    """最近一个任务那根管子的纪录：同一个工程文件的混合 BO 任务里，达标点当中的最高效率和最大功率。
    只有混合 BO 记了“达标”（约束全过），遗传算法和粒子群的点不算进来。
    返回 {cst_path, tube, tasks, points, records}；records 里每条是
    {kind, label, unit, value, task_id, task_name, index, with}，with 是同一个点上的另外两个物理量。"""
    empty = {"cst_path": None, "tube": "", "tasks": 0, "points": 0, "records": []}
    latest = db.query(Task).filter(Task.status != "archived_logs").order_by(desc(Task.created_at)).first()
    if latest is None or not latest.cst_path:
        return empty
    key = os.path.normcase(os.path.abspath(str(latest.cst_path)))
    best, labels = {}, {}
    n_tasks = n_points = 0
    for task in db.query(Task).order_by(desc(Task.created_at)).all():
        if not _same_tube(task.cst_path, key):
            continue
        config = task.config_json if isinstance(task.config_json, dict) else {}
        if (config.get("algo") or {}).get("type") not in COLD_BO_TYPES:
            continue
        names = {kind: _metric_name(config, kind) for kind in METRIC_KEYWORDS}
        for kind, name in names.items():
            if name:
                labels.setdefault(kind, name)          # 叫法取最近一个任务的
        if not (names["efficiency"] or names["power"]):
            continue
        n_tasks += 1
        wanted = {kind: name for kind, name in names.items() if name}
        rows = db.query(Individual.gen_index, Individual.metrics_json).filter(
            Individual.task_id == task.id, Individual.is_valid.is_(True)).all()
        for index, metrics in rows:
            metrics = metrics if isinstance(metrics, dict) else {}
            numbers = {}
            for kind, name in wanted.items():
                value = metrics.get(name)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    numbers[kind] = float(value)
            if not numbers:
                continue
            n_points += 1
            for kind, value in numbers.items():
                if kind in ("efficiency", "power") and (kind not in best or value > best[kind]["value"]):
                    best[kind] = {"value": value, "task": task, "index": index,
                                  "with": {other: v for other, v in numbers.items() if other != kind}}
    records = []
    for kind in ("efficiency", "power"):
        if kind not in best:
            continue
        label, unit = _split_unit(labels.get(kind) or METRIC_KEYWORDS[kind][0])
        record, task = best[kind], best[kind]["task"]
        companions = {}
        for other, value in record["with"].items():
            other_label, other_unit = _split_unit(labels.get(other) or METRIC_KEYWORDS[other][0])
            companions[other] = {"label": other_label, "unit": other_unit, "value": value}
        records.append({"kind": kind, "label": label, "unit": unit, "value": record["value"],
                        "task_id": task.id, "task_name": task.name, "index": record["index"], "with": companions})
    return {"cst_path": latest.cst_path, "tube": os.path.basename(str(latest.cst_path)) or str(latest.cst_path),
            "tasks": n_tasks, "points": n_points, "records": records}
