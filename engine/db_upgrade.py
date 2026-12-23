"""Protect the active SQLite database before the first 0.8.0 schema upgrade."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path


def _check_integrity(db):
    if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise sqlite3.DatabaseError("数据库完整性检查失败")


def _snapshot(path: Path, progress):
    # The migration connection holds BEGIN IMMEDIATE, excluding concurrent writers.
    # Use a second read-only connection: backup() on the writer itself would block.
    directory = path.parent / "backups" / "db_upgrades"
    directory.mkdir(parents=True, exist_ok=True)
    prefix = f"{path.name}.pre-0.8.0-{datetime.now():%Y%m%d-%H%M%S}-"
    with tempfile.NamedTemporaryFile(dir=directory, prefix=prefix, suffix=".partial", delete=False) as temp:
        pending = Path(temp.name)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(pending)) as dst:
            last_ok = time.monotonic()

            def on_page(status, remaining, total):
                nonlocal last_ok
                # SQLite BUSY and LOCKED codes are not exposed in Python 3.10.
                if status not in (5, 6):
                    last_ok = time.monotonic()
                elif time.monotonic() - last_ok > 15:
                    raise sqlite3.OperationalError("数据库被占用，升级备份已停止")
                progress()

            src.backup(dst, pages=1024, progress=on_page)
            # Even a WAL-mode source must yield one independently restorable file.
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.set_progress_handler(progress, 20000)
            _check_integrity(dst)
        pending.rename(pending.with_suffix(".db"))
    finally:
        pending.unlink(missing_ok=True)


def _tables(db):
    return {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not name.startswith("sqlite_")}


def _counts(db, names):
    # Only names known to the application's metadata are passed here.
    return {table: db.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in names}


@contextmanager
def protect_upgrade(db, known_tables, additions, *, detached):
    """Run under the caller's write transaction. Verify before it can commit."""
    existing = _tables(db)
    if existing and "tasks" not in existing:
        raise ValueError("数据库不含 HPM 任务表，已停止初始化")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    # Official versions through 0.7.5 leave user_version at zero. Keep any
    # third-party revision intact and always check the actual schema as well.
    upgrading = bool(existing and (not version or additions or set(known_tables) - existing))
    last_sent = -float("inf")

    def progress():
        nonlocal last_sent
        if os.getenv("HPM_DESKTOP_MODE") == "1" and time.monotonic() - last_sent >= 5:
            print("HPM_DB_UPGRADE=ACTIVE", flush=True)
            last_sent = time.monotonic()
        return 0

    before = None
    try:
        if upgrading:
            progress()
            db.set_progress_handler(progress, 20000)
            filename = db.execute("PRAGMA database_list").fetchone()[2]
            # An imported copy is still disposable and the original is untouched.
            if filename and not detached:
                _snapshot(Path(filename), progress)
            before = _counts(db, existing.intersection(known_tables))
        yield before
        if before is not None:
            if set(known_tables) - _tables(db) or _counts(db, before) != before:
                raise sqlite3.DatabaseError("迁移后数据表或历史记录数量不匹配")
            _check_integrity(db)
        if version == 0:
            db.execute("PRAGMA user_version=800")
    finally:
        if upgrading:
            db.set_progress_handler(None, 0)
