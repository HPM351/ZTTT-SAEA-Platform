from contextlib import contextmanager
from typing import Dict, Optional


# CST 扫参、联合优化和神经网络演化共用同一份任务状态，
# 以维持 CST COM 单任务串行约束并提供统一的停止/恢复入口。
task_status_flags: Dict[str, str] = {}
ACTIVE_TASK_STATUSES = {"running", "stopping"}
_waiting_tasks = set()


@contextmanager
def waiting_at_pause(task_id: str):
    """The worker owns this acknowledgement for exactly the time spent in its pause block."""
    _waiting_tasks.add(task_id)
    try:
        yield
    finally:
        _waiting_tasks.discard(task_id)


def worker_is_paused(task_id: str) -> bool:
    return task_id in _waiting_tasks


def displayed_task_status(task_id: str, stored_status: str) -> str:
    """A worker still stopping owns the task until cleanup writes its final status."""
    live = task_status_flags.get(task_id)
    return live if live in ACTIVE_TASK_STATUSES else stored_status


def get_running_task_id(exclude_task_id: Optional[str] = None) -> Optional[str]:
    """返回当前运行中的任务；断点恢复时可排除原任务自身。"""
    for task_id, status in task_status_flags.items():
        if task_id != exclude_task_id and status in ACTIVE_TASK_STATUSES:
            return task_id
    return None
