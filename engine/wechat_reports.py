"""Read-only status summaries for the desktop preview and WeChat private replies."""
from __future__ import annotations

import math
import re
from datetime import datetime

import psutil
from sqlalchemy import case, func
from sqlalchemy.exc import SQLAlchemyError

from database import begin_read_snapshot, Checkpoint, Individual, SessionLocal, Task
from project_config import get_bo_runs_dir
from . import home_summary, task_runtime
from .bo_cold import COLD_BO_TYPES

_RESULTS = {"best", "trend", "params"}
_FINISHED = {"completed": "已完成", "stopped": "已停止", "error": "出错", "failed": "失败"}
_PHASES = {"reuse": "历史复验", "baseline": "基准", "sensitivity": "开局设计", "search": "BO 选点", "confirmation": "复核"}
_ATTEMPTS = {"feasible": "达标", "infeasible": "未达标", "unavailable": "指标缺失",
             "solve_error": "求解失败", "interrupted": "中断"}
_CST_PROCESSES = {"cst design environment.exe", "cst design environment_amd64.exe"}


def _number(value):
    return value if type(value) is int and 0 <= value <= 10**12 else None


def _clock(value):
    return value.strftime("%Y-%m-%d %H:%M:%S") if value else "时间未知"


def _duration(seconds):
    if 0 < seconds < 1:
        return "不足 1 秒"
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours} 小时 {minutes} 分 {seconds} 秒" if hours else (
        f"{minutes} 分 {seconds} 秒" if minutes else f"{seconds} 秒")


def _system():
    lines = ["电脑状态"]
    try:
        cpu = psutil.cpu_percent(interval=0.1)
        ram = psutil.virtual_memory()
        gib = 1024**3
        lines.extend((f"CPU 占用 {cpu:.1f}%",
                      f"内存占用 {ram.percent:.1f}% · 可用 {ram.available/gib:.1f} / {ram.total/gib:.1f} GiB"))
    except (OSError, psutil.Error):
        lines.append("无法读取 CPU 和内存。")
    try:
        count = sum((p.info["name"] or "").lower() in _CST_PROCESSES
                    for p in psutil.process_iter(["name"]))
        lines.append(f"检测到 {count} 个 CST 主进程，求解状态以任务为准。" if count
                     else "未检测到 CST 主进程。")
    except (OSError, psutil.Error):
        lines.append("无法确认 CST 主进程。")
    lines.append("有任务进行中，发送「进度」查看。" if task_runtime.get_running_task_id()
                 else "当前没有运行中的任务。")
    return lines


def _kind(task):
    if task.id.startswith("nn_"):
        return "神经网络"
    if task.id.startswith("sweep_"):
        return "扫参"
    config = task.config_json if isinstance(task.config_json, dict) else {}
    algo = config.get("algo")
    kind = algo.get("type") if isinstance(algo, dict) else None
    return kind if isinstance(kind, str) and kind in COLD_BO_TYPES | {"SAEA-GA", "PSO", "BO"} else "优化"


def _state(task, kind, live):
    if task.id != live:
        return _FINISHED.get(task.status, "状态待确认")
    if task_runtime.task_status_flags.get(live) == "stopping":
        return "停止中，等待收尾"
    if kind in COLD_BO_TYPES and re.fullmatch(r"sim_[a-zA-Z0-9_-]+", live):
        requested = (get_bo_runs_dir() / live / "pause_requested").is_file()
        if task_runtime.worker_is_paused(live):
            return "已暂停" if requested else "恢复中"
        if requested:
            return "已申请暂停，等待当前点结束"
    return "运行中"


def _nn_live(task_id):
    # Offline evolution has no Task row. Use the same worker counter as the desktop.
    from .nn_service import get_nn_task_metadata
    return get_nn_task_metadata(task_id)


def _progress(task, kind, steps, live):
    """Match the home page's counters, but never substitute a guessed budget for an old task."""
    config = task.config_json if isinstance(task.config_json, dict) else {}
    current = _number(steps.get(task.id, (0,))[0])
    if kind == "扫参":
        variables = config.get("paramsList")
        picks = [p for p in variables if isinstance(p, dict) and p.get("isSweep")] if isinstance(variables, list) else []
        total = 1 if picks else None
        for p in picks:
            points = _number(p.get("points"))
            total = _number(total * points) if points else None
            if not total:
                break
        unit = "组"
    elif kind == "神经网络":
        meta = _nn_live(task.id) if task.id == live else {}
        total, unit = _number(meta.get("totalGen", config.get("n_gen"))), "代"
        if task.status == "completed" and total and task.id != live:
            current = total
        elif "currentGen" in meta:
            current = _number(meta["currentGen"])
    elif kind in COLD_BO_TYPES:
        # nGen counts only search calls, excluding initial design and confirmation.
        total, unit = _number(config.get("bo_total_calls")), "点"
        if task.status == "completed" and task.id != live:
            total = current
    else:
        algo = config.get("algo")
        total = _number(algo.get("nGen")) if isinstance(algo, dict) else None
        unit = "批" if kind == "BO" else "代"
    if current is None:
        return "进度待更新"
    if not total or total < current:
        return f"已记录 {current} {unit}"
    return f"{current}/{total} {unit}（{current / total:.1%}）"


def _attempts(db, task, detail, current, running_age):
    """Only read the phase, status and measured seconds of recorded BO attempts."""
    def extract(key):
        path = "$._bo." + key
        value = func.json_extract(Individual.metrics_json, path)
        if key == "seconds":
            # SQLite's json_extract alone also returns integer 1 for true.
            numeric = func.json_type(Individual.metrics_json, path).in_(("integer", "real"))
            value = case((numeric, value))
        return case((func.json_valid(Individual.metrics_json), value))

    query = db.query(Individual.gen_index, extract("phase"), extract("status"), extract("seconds"))
    query = query.filter(Individual.task_id == task.id).order_by(Individual.gen_index.desc(), Individual.id.desc())
    if not detail:
        query = query.limit(1)
    times = []
    complete = []
    lines = []
    for i, (index, phase, status, duration) in enumerate(query):
        valid = type(duration) in (int, float) and math.isfinite(duration) and 0 < duration <= 10**9
        if i == 0 and _number(index):
            values = [_PHASES.get(phase), _ATTEMPTS.get(status), _duration(duration) if valid else None]
            if any(values):
                lines.append(f"最近记录 · 第 {index} 点 · " + " · ".join(filter(None, values)))
        if valid:
            times.append(duration)
            # Require consecutive, fully evaluated points right up to the displayed counter.
            if (i == len(complete) < 5 and current and index == current - i
                    and phase in ("reuse", "baseline", "sensitivity", "search") and status in ("feasible", "infeasible")):
                complete.append(duration)
    if detail and times:
        lines.append(f"有计时的 {len(times)} 次尝试共用 {_duration(sum(times))}")
        budget = _number(task.config_json.get("bo_total_calls"))
        if (running_age and sum(times) <= running_age and len(complete) >= 3 and budget and budget > current
                and task_runtime.task_status_flags.get(task.id) == "running"):
            remaining = budget - current
            mean = sum(complete) / len(complete)
            lines.append(f"最近 {len(complete)} 个完整点平均 {_duration(mean)}，预算还剩 {remaining} 点。")
            lines.append(f"按上述均值和剩余预算粗估，仿真还需约 {_duration(mean * remaining)}。")
            lines.append("未扣除当前点已用时间，未计入暂停和其他开销。")
        else:
            sample = times[:5]
            lines.append(f"最近 {len(sample)} 次有计时的尝试平均 {_duration(sum(sample) / len(sample))}")
    return lines


def _recent(db, records, live):
    tasks = records.limit(5).all()
    if not tasks:
        return ["暂无已保存的任务。"]
    steps = home_summary._progress(db, tasks)
    lines = ["最近任务 · 按创建时间排列"]
    for i, task in enumerate(tasks, 1):
        kind = _kind(task)
        lines.append(f"{i}. {kind} · {_state(task, kind, live)}")
        lines.append(f"   {_clock(task.created_at)} · {_progress(task, kind, steps, live)}")
    n = min(2, len(tasks))
    lines.append(f"回复「进度 {n}」或「最优结果 {n}」查看详情。")
    return lines


def _summary(db, task, query, live, now, title, *, capture=None):
    kind = _kind(task)
    steps = home_summary._progress(db, [task])
    progress = _progress(task, kind, steps, live)
    state = _state(task, kind, live)
    lines = [f"{title} · {kind} · {state}", f"进度 {progress}",
             f"创建于 {_clock(task.created_at)}"]
    if query in _RESULTS:
        from .wechat_results import render_result
        lines.append(render_result(db, task, query, capture=capture))
        return lines
    age = None
    if task.id == live and task.created_at and task.created_at <= now:
        age = (now - task.created_at).total_seconds()
        lines.append(f"自创建已过 {_duration(age)}（含暂停与续跑间隔）")
    elif query == "time":
        lines.append("未记录完整起止时间，无法核实运行总时长。")
    if query != "time":
        count, valid = db.query(func.count(Individual.id),
                                func.count(case((Individual.is_valid.is_(True), 1)))).filter_by(task_id=task.id).one()
        if count:
            label = "达标" if kind in COLD_BO_TYPES else "标记有效"
            lines.append(f"已保存 {count} 条样本，其中{label} {valid} 条")
    if kind in COLD_BO_TYPES:
        running_age = age if state == "运行中" and task.status == "running" else None
        current = _number(steps.get(task.id, (0,))[0])
        lines.extend(_attempts(db, task, query == "time", current, running_age))
    checkpoint = db.query(Checkpoint.updated_at).filter_by(task_id=task.id).scalar()
    if checkpoint:
        lines.append(f"最近断点 {_clock(checkpoint)}")
    if task.id != live and task.status in ("error", "failed"):
        lines.append("请在电脑端核对任务日志。")
    return lines


def _report(db, query, index, live, now):
    records = db.query(Task).filter(Task.status.notin_(("archived_logs", "imported"))).order_by(Task.created_at.desc(), Task.id.desc())
    if query == "recent":
        return _recent(db, records, live)
    if index:
        task = records.offset(index - 1).first()
        if task is None:
            return [f"没有编号 {index} 的任务，请先发送「最近任务」。"]
        title = f"最近任务 {index}"
    elif query == "last":
        finished = records.filter(Task.status.in_(list(_FINISHED)))
        if live:
            finished = finished.filter(Task.id != live)
        task = finished.first()
        if task is None:
            return ["暂无已结束的任务记录。"]
        title = "最近已结束任务"
    elif live:
        task = db.get(Task, live)
        if task is None:
            # NN offline evolution keeps only worker counters and does not persist results.
            if live.startswith("nn_"):
                ephemeral = Task(id=live, status="running")
                kind = _kind(ephemeral)
                return [f"当前任务 · {kind} · {_state(ephemeral, kind, live)}",
                        f"进度 {_progress(ephemeral, kind, {}, live)}",
                        "任务尚无入库记录，暂时只能查看进度。"]
            return ["当前任务正在初始化，稍后再查。"]
        title = "当前任务"
    else:
        task = records.first()
        if task is None:
            return ["当前无运行任务，也没有可查的历史记录。"]
        title = "当前无运行任务\n最近记录"
    return _summary(db, task, query, live, now, title)


def render(query: str, index: int = 0) -> str:
    """Only use fixed query IDs and optional 1-based positions, never raw user arguments."""
    now = datetime.now()
    if type(index) is not int or not 0 <= index <= 5 or (index and query in {"recent", "last", "system"}):
        return "请发送「最近任务」查看编号，例「进度 2」。"
    try:
        if query == "system":
            lines = _system()
        elif query in _RESULTS | {"recent", "progress", "time", "last"}:
            live = task_runtime.get_running_task_id()
            with SessionLocal() as db:
                begin_read_snapshot(db)
                lines = _report(db, query, index, live, now)
            if live != task_runtime.get_running_task_id():
                lines = ["任务刚刚切换，请重新查询。"]
        else:
            return "发送「帮助」查看可用的只读查询。"
    except (SQLAlchemyError, OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        lines = ["暂时无法读取任务状态，请在电脑端检查数据源。"]
    text = "\n".join([f"HPM-OPT Lab · {_clock(now)}", *lines])
    return text if len(text) <= 800 else text[:779] + "…\n更多内容请在电脑端查看。"
