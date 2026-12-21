"""Single-process operation gates for the bundled local server."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock, RLock

_state_lock = Lock()
_users = 0
_maintenance = False
_business_depth = ContextVar("business_depth", default=0)
_maintenance_owner = ContextVar("maintenance_owner", default=False)
_submission_locks: dict[int, RLock] = {}


def reserve_business_operation():
    """Reserve work before handing it to a worker; release can be cross-thread."""
    global _users
    with _state_lock:
        if _maintenance and not _maintenance_owner.get():
            raise ValueError("系统正在备份、恢复或清理数据，请稍后重试。")
        _users += 1
    released = False

    def release():
        nonlocal released
        global _users
        with _state_lock:
            if not released:
                _users -= 1
                released = True
    return release


@contextmanager
def business_operation():
    if _business_depth.get() or _maintenance_owner.get():
        yield
        return
    release = reserve_business_operation()
    token = _business_depth.set(1)
    try:
        yield
    finally:
        _business_depth.reset(token)
        release()


@contextmanager
def maintenance_operation():
    global _maintenance
    if _maintenance_owner.get():
        yield
        return
    with _state_lock:
        if _maintenance or _users:
            raise ValueError("系统仍有请求或批改任务正在执行，请等待完成或停止批量任务后再恢复/清空数据。")
        _maintenance = True
    token = _maintenance_owner.set(True)
    try:
        yield
    finally:
        _maintenance_owner.reset(token)
        with _state_lock:
            _maintenance = False


@contextmanager
def submission_operation(submission_id: int):
    with business_operation():
        with _state_lock:
            lock = _submission_locks.setdefault(int(submission_id), RLock())
        if not lock.acquire(blocking=False):
            raise ValueError("该报告正在评分、保存或解析，请等待当前操作完成。")
        try:
            yield
        finally:
            lock.release()


def assert_task_active(task_id: int) -> dict:
    from app.db.database import fetch_one
    task = fetch_one("SELECT * FROM grading_tasks WHERE id = ?", (task_id,))
    if not task:
        raise ValueError("未找到批改任务。")
    if task.get("status") not in {None, "", "草稿", "进行中"}:
        raise ValueError("该批改任务已结束或已归档，请先恢复为进行中再修改。")
    return task
