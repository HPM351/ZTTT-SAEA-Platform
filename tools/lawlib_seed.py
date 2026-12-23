"""初始化或复核本地规律库，仅同步已知的内置版本。--dry 在内存副本上运行。"""
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))
from engine.law_catalog import CATALOG, reviewed  # noqa: E402

DB = ROOT / "knowledge" / "lawlib.db"


def sync(db):
    """保留自建条目、退役状态、使用记录和自有评分。"""
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS laws (
      law_id TEXT PRIMARY KEY, created_at TEXT, source TEXT, source_ref TEXT,
      vars TEXT, relation TEXT, metric TEXT, statement TEXT, sign_params TEXT,
      status TEXT, alpha REAL, beta REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS law_usage (
      usage_id INTEGER PRIMARY KEY AUTOINCREMENT, law_id TEXT, ts TEXT, task_id TEXT,
      binding TEXT, applied_as TEXT, outcome TEXT DEFAULT 'no_data', evidence TEXT)""")
    changes = []
    for lid, law in CATALOG.items():
        row = db.execute("SELECT * FROM laws WHERE law_id=?", (lid,)).fetchone()
        if row is None:
            db.execute("""INSERT INTO laws (law_id, created_at, source, source_ref, vars, relation,
                         metric, statement, sign_params, status, alpha, beta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (lid, datetime.now().isoformat(timespec="seconds"), law.source, law.source_ref,
                        json.dumps(law.variables), "conditional", law.metric, law.statement, "{}",
                        law.status, law.alpha, law.beta))
        else:
            data = reviewed(row)
            if not data or all(row[k] == v for k, v in data.items()):
                continue
            db.execute("""UPDATE laws SET source=:source, source_ref=:source_ref, relation=:relation,
                          metric=:metric, statement=:statement, sign_params=:sign_params, status=:status
                          WHERE law_id=:law_id""", {**data, "law_id": lid})
        changes.append(lid)
    return changes


def init(path=None, *, dry=False):
    path = Path(path or DB)
    if not dry:
        path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(":memory:" if dry else path)) as db:
        if dry and path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as src:
                src.backup(db)
        with db:
            db.execute("BEGIN IMMEDIATE")
            changes = sync(db)
    print("试运行" if dry else "已同步", path.name, "更新", changes)
    return changes


if __name__ == "__main__":
    init(dry="--dry" in sys.argv)
