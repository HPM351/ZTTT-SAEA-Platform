"""已完成任务追加点数或代数：单位口径、可用条件、预算与追加记录。

一个任务跑完（status=completed）之后还能按用户给的增量接着算：混合 BO 的逐点任务追加「点」，
按批的 GA / PSO / BO 追加「代」。本模块只做三件不碰求解器的事：

  unit_of       —— 这个算法按什么单位说（与 main.py 续跑文案同一口径）
  availability  —— 只读地判断能不能追加、原预算多少、已经做了多少、接着算是精确恢复还是安全继承
  extend_config —— 把增量写进配置副本，并在 config["extend"] 里留下每次追加的记录

不在这里做的：改目标后的历史重判（见 task_reuse）、真的把它跑起来（main.py 的路由重新拉起运行器）。
"""
import time
from copy import deepcopy
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from database import Checkpoint, Individual, Task
from .bo_cold import COLD_BO_TYPES
from .task_runtime import ACTIVE_TASK_STATUSES, displayed_task_status, task_status_flags, runner_active

# 状态与界面上同一套叫法（hpm-frontend 的 TASK_STATUS_LABELS）
STATUS_LABELS = {"running": "运行中", "stopping": "正在停止", "completed": "已完成",
                 "stopped": "已停止", "error": "出错"}

# 完成快照之外还能核实的状态：库里保存的逐代记录。三种按批算法各继承什么，照实说。
INHERIT_NOTES = {
    "SAEA-GA": "上一代的种群与适应度排名由已保存的个体记录重建，仿真缓存按原样丢掉（重复设计会重新仿真）",
    "PSO": "末代位置、个体最优与全局最优由已保存的记录重建，速度状态没有保存，按 0 速度继续",
    "BO": "代理模型按已保存的全部记录重新拟合，采集函数的内部状态从记录重建",
}


def algo_of(config) -> Dict[str, Any]:
    """配置里的 algo 一节。读不出来（老任务、坏数据）就是空字典，交给调用方按“没有”处理。"""
    algo = (config or {}).get("algo") if isinstance(config, dict) else None
    return algo if isinstance(algo, dict) else {}


def unit_of(algo_type: str) -> str:
    """逐点选点的混合 BO 按“点”说，按批的 GA / PSO / BO 按“代”说（同 main.py 的续跑文案）。"""
    return "点" if algo_type in COLD_BO_TYPES else "代"


def budget_of(config) -> Optional[int]:
    """原预算：algo.nGen。逐点任务是选点点数，按批的任务是代数（与创建任务时是同一个字段）。"""
    value = algo_of(config).get("nGen")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def completed_of(db: Session, task_id: str, algo_type: str) -> int:
    """已经做了多少：逐点任务按记录条数（一次仿真一条），按批的任务按有记录的最大代号。"""
    if algo_type in COLD_BO_TYPES:
        return int(db.query(func.count(Individual.id)).filter(Individual.task_id == task_id).scalar() or 0)
    value = db.query(func.max(Individual.gen_index)).filter(Individual.task_id == task_id).scalar()
    return int(value or 0)


def total_calls(config, algo_type: str) -> Optional[int]:
    """引擎自己的总调用次数：逐点任务是 复验＋开局＋选点＋复核，按批的任务就是代数。

    读不出来（配置不合法）返回 None，不猜。"""
    if algo_type not in COLD_BO_TYPES:
        return budget_of(config)
    from .bo_cold import ColdBO                # 循环引用：bo_cold 在模块级读 task_reuse
    try:
        return int(ColdBO(config).max_calls)
    except (TypeError, ValueError, KeyError):
        return None


def _last_generation(db: Session, task_id: str) -> Tuple[Optional[int], int]:
    """最后一代的代号和它的记录条数。个体号不全的一代不算完整的种群。"""
    last = db.query(func.max(Individual.gen_index)).filter(Individual.task_id == task_id).scalar()
    if not last:
        return None, 0
    count = int(db.query(func.count(Individual.id))
                .filter(Individual.task_id == task_id, Individual.gen_index == last).scalar() or 0)
    return int(last), count


def batch_state(db: Session, task: Task, algo: Dict[str, Any], completed: int) -> Tuple[str, Optional[str]]:
    """按批任务在完成任务上还能接着算什么：返回 (恢复方式, 说明)。

    完成快照（checkpoints 里的 finished 行）在的话是精确恢复；没有就看库里最后一代够不够重建种群。
    重建不了就说清缺什么，不假装从零开始。"""
    algo_type = algo.get("type") or ""
    try:
        n_pop = int(algo.get("nPop"))
    except (TypeError, ValueError):
        n_pop = None
    if completed <= 0:
        return "none", "任务没有任何记录，无从接着算"
    if n_pop is None:
        return "none", "任务配置里没有可用的种群数量，无法核对最后一代是否完整"
    last, count = _last_generation(db, task.id)
    if last is None:
        return "none", "任务没有任何记录，无从接着算"
    if count < n_pop:
        return "none", f"最后一代（第 {last} 代）只有 {count} 条记录，应为 {n_pop} 条，无法安全重建种群"
    from .task_saea import validate_batch_resume
    try:
        validate_batch_resume(db, task.id, task.config_json, db.get(Checkpoint, task.id))
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        return "none", f"任务记录或断点不完整，无法追加。{exc}"
    return "inherited", INHERIT_NOTES.get(algo_type, "上一代的状态由已保存的记录重建")


def availability(db: Session, task: Task, *, totals: bool = True, plan_out=None) -> Dict[str, Any]:
    """这个任务现在能不能追加、按什么单位、原预算多少、已经做了多少、接着算是怎么恢复的。只读。

    extendable 为假时 reason 一定给出原因（页面照抄给用户）；resume 取 precise / inherited / none。"""
    config = task.config_json if isinstance(task.config_json, dict) else {}
    algo = algo_of(config)
    algo_type = algo.get("type") or ""
    unit = unit_of(algo_type)
    budget = budget_of(config)
    completed = completed_of(db, task.id, algo_type)
    total = total_calls(config, algo_type) if totals else None
    row = db.get(Checkpoint, task.id)
    snapshot = row is not None and bool(row.finished)
    confirmations = 0
    saved = row.state_json if row is not None and isinstance(row.state_json, dict) else {}
    live = runner_active(task.id) or task_status_flags.get(task.id) in ACTIVE_TASK_STATUSES \
        or displayed_task_status(task.id, task.status) in ACTIVE_TASK_STATUSES

    reason, resume, note = None, "none", None
    if task.status == "imported":
        reason = "CST 数据集仅提供历史观测，请带入配置新建 BO 任务"
    elif budget is None:
        reason = "任务配置里没有可用的预算（算法代数），无从追加"
    elif live:
        reason = "任务仍在运行，先停止或等它退出后再追加"
    elif task.status != "completed":
        what = STATUS_LABELS.get(task.status, task.status or "未知")
        reason = (f"任务{what}，没有跑完"
                  + ("；停在半路的任务用「断点续跑」从断点接着算" if row is not None else "，也没有留下断点"))
    elif completed <= 0:
        reason = "任务没有任何记录，无从追加"
    elif not config.get("projectRevision") and not saved.get("work_revision"):
        reason = "旧任务缺少源工程和工作副本摘要，无法确认工程身份，不能在原任务上追加"
    elif algo_type in COLD_BO_TYPES:
        # 逐点任务的搜索状态（信赖域、卡住计数、挑战者会话、开局点表）只在断点里；
        # 记录本身在库里，缺断点时可以按记录重建，但那不是原来那条轨迹。
        from .task_bo import validate_point_history
        try:
            confirmations, effective = validate_point_history(db, task, row)
            if plan_out is not None:
                plan_out["bo_reuse_plan"] = effective
                if (algo.get("bo") or {}).get("confirmationMode") == "magic":
                    last = (saved.get("bo_state") or {}).get("magic_review") or {}
                    plan_out["bo_prior_magic_calls"] = int(config.get("bo_prior_magic_calls", 0)) + int(
                        bool(last.get("charged")))
            if totals:
                total = total_calls({**config, "bo_reuse_plan": effective}, algo_type)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
            reason = f"任务记录或断点不完整，无法追加。{exc}"
        if reason:
            resume = "none"
        elif snapshot:
            resume = "precise"
        elif completed > 0:
            resume = "inherited"
            note = ("这个任务没有留下完成快照（早于追加功能的旧任务）：逐点记录按库里的原始读数重建，"
                    "信赖域半径、卡住计数、挑战者会话和开局点表回到默认，追加的选点不是原来那条轨迹")
        else:
            reason = "任务没有留下任何逐点记录，无从追加"
    else:
        resume, note = batch_state(db, task, algo, completed)
        if resume == "none":
            reason = note
            note = None
        elif snapshot:
            resume = "precise"
            note = None
    return {
        "status": "success", "task_id": task.id, "task_name": task.name,
        "algo_type": algo_type, "unit": unit, "budget": budget, "total": total, "completed": completed,
        "extendable": reason is None, "reason": reason,
        "snapshot": snapshot, "resume": resume, "resume_note": note,
        "confirmations": confirmations,
        "new_magic_limit": 0, "new_confirmation_limit": 0,
    }


def extend_config(config, extra: int, *, resume: str, note: Optional[str] = None,
                  completed: Optional[int] = None) -> Dict[str, Any]:
    """把增量写进配置：algo.nGen 加上增量，并在 config["extend"] 里留下这次追加的记录。

    返回新的配置字典（SQLAlchemy 的 JSON 列要整份赋值才会写库），原配置不动：
    原预算、已完成多少、这次是不是精确恢复都记在案，事后能看到这个任务的预算是怎么长起来的。"""
    added = int(extra)
    updated = deepcopy(config if isinstance(config, dict) else {})
    algo = {**algo_of(updated)}
    before = algo.get("nGen")
    algo["nGen"] = (before if isinstance(before, int) and not isinstance(before, bool) else 0) + added
    if algo.get("type") in COLD_BO_TYPES:
        algo["bo"] = {**(algo.get("bo") or {}), "confirmationMode": "off", "confirmationCount": 0}
    updated["algo"] = algo
    entry = {"at": time.time(), "added": added, "from_budget": before if isinstance(before, int) else None,
             "to_budget": algo["nGen"], "completed": completed, "resume": resume}
    if note:
        entry["resume_note"] = note
    history = [item for item in (updated.get("extend") or []) if isinstance(item, dict)]
    updated["extend"] = [*history, entry]
    return updated


def extension_history(config) -> list:
    """这个任务追加过的每一笔（配置里的 extend 一节）。没有就是空列表。"""
    items = (config or {}).get("extend") if isinstance(config, dict) else None
    return [item for item in (items or []) if isinstance(item, dict)]


def start_message(config, completed: int):
    """这次运行是追加时，给页面和日志的一行：追加多少、原预算与新预算、从第几个接着算。不是追加就是 None。"""
    history = extension_history(config)
    if not history:
        return None
    last = history[-1]
    added = last.get("added")
    if not isinstance(added, int) or isinstance(added, bool):
        return None
    unit = unit_of(algo_of(config).get("type") or "")
    return (f"追加运行：这次加 {added} {unit}，预算 {last.get('from_budget')} → {last.get('to_budget')} {unit}，"
            f"前面已完成 {completed} {unit}，从第 {completed + 1} {unit}接着算")
