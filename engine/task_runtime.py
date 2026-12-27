import logging
import secrets
from contextlib import contextmanager
from functools import wraps
from inspect import iscoroutinefunction, signature
from threading import Lock
from typing import Dict, Optional

from fastapi.responses import JSONResponse


# CST 扫参、联合优化和神经网络演化共用同一份任务状态，
# 以维持 CST COM 单任务串行约束并提供统一的停止/恢复入口。
task_status_flags: Dict[str, str] = {}
ACTIVE_TASK_STATUSES = {"running", "stopping"}
_waiting_tasks = set()
_admission = Lock()
_runner_lock = Lock()
_runners = set()


def runner_active(task_id):
    with _runner_lock:
        return task_id in _runners


@contextmanager
def runner_slot(task_id):
    """完成状态先于复盘和文件清理写入，整个收尾期间仍要独占任务 ID。"""
    with _runner_lock:
        if task_id in _runners:
            raise RuntimeError("该任务仍在运行或收尾")
        _runners.add(task_id)
    try:
        yield
    finally:
        if task_status_flags.get(task_id) in ACTIVE_TASK_STATUSES:
            task_status_flags[task_id] = 'error'
            logging.getLogger(__name__).error('[%s] 运行器已退出，未完成终态写入，请检查任务库', task_id)
        with _runner_lock:
            _runners.discard(task_id)


def run_guarded(runner, task_id, *args, **kwargs):
    with runner_slot(task_id):
        return runner(task_id, *args, **kwargs)


async def run_async_guarded(runner, task_id, *args, **kwargs):
    with runner_slot(task_id):
        return await runner(task_id, *args, **kwargs)


def finish_task(factory, task_id, status, flags, update_checkpoint=None):
    """用独立事务重试一次，断点和终态同时提交。两次都失败时释放运行名额，并由调用者报告。"""
    from database import Task, Checkpoint
    for attempt in range(2):
        try:
            with factory.begin() as db:
                db.query(Task).filter_by(id=task_id).update({"status": status})
                if update_checkpoint is not None:
                    row = db.get(Checkpoint, task_id)
                    if row is not None:
                        update_checkpoint(row)
                        row.finished = status == "completed"
            flags[task_id] = status
            return
        except Exception:
            logging.getLogger(__name__).exception("[%s] 写入任务状态 %s 失败", task_id, status)
            if attempt:
                flags[task_id] = "error"
                raise


_installer_reservation = ""


def guard_task_start(fn):
    """Serialize task admission, workspace changes and update installation across threads.

    Task routes release this lock when returning, before Starlette runs background jobs.
    A launched installer needs the app to exit, so no new work may start until restart.
    """
    def blocked():
        if _admission.acquire(blocking=False):
            if not _installer_reservation:
                return None
            _admission.release()
        return JSONResponse(status_code=409, content={
            "status": "error", "message": "任务正在启动、工作区正在切换或应用正在更新，请稍后重试。",
        })

    if iscoroutinefunction(fn):
        @wraps(fn)
        async def guarded(*args, **kwargs):
            conflict = blocked()
            if conflict is not None:
                return conflict
            try:
                return await fn(*args, **kwargs)
            finally:
                _admission.release()
    else:
        @wraps(fn)
        def guarded(*args, **kwargs):
            conflict = blocked()
            if conflict is not None:
                return conflict
            try:
                return fn(*args, **kwargs)
            finally:
                _admission.release()

    guarded.__signature__ = signature(fn, eval_str=True)
    return guarded


def admission_busy() -> bool:
    """无需连接任务库即可判断是否正在启动、切换或准备更新。"""
    return _admission.locked()


def reserve_installer() -> str:
    """Called under guard_task_start, after the shell has verified the update."""
    global _installer_reservation
    _installer_reservation = secrets.token_hex(32)
    return _installer_reservation


def cancel_installer(reservation: str) -> bool:
    """Only the shell holding this reservation may release a failed launch."""
    global _installer_reservation
    with _admission:
        if not reservation or not reservation.isascii() or not secrets.compare_digest(_installer_reservation, reservation):
            return False
        _installer_reservation = ""
        return True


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
    if stored_status in ACTIVE_TASK_STATUSES and live == "error":
        return "error"
    return live if live in ACTIVE_TASK_STATUSES else stored_status


def get_running_task_id(exclude_task_id: Optional[str] = None) -> Optional[str]:
    """返回当前运行中的任务；断点恢复时可排除原任务自身。"""
    with _runner_lock:
        busy = next((key for key in _runners if key != exclude_task_id), None)
    if busy:
        return busy
    for task_id, status in list(task_status_flags.items()):
        if task_id != exclude_task_id and status in ACTIVE_TASK_STATUSES:
            return task_id
    return None
