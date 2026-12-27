"""Offline CST -> MAGIC input exporter. Run with python -m tools.magic_export."""
import argparse
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from engine.magic_rebuild import export_project, export_task, zipped
from engine.magic_source import Unsupported, require


def saved_task(database, task_id, project=None):
    """Open a read-only SQLite snapshot. Do not initialize, migrate or rebind the app DB."""
    path = Path(database).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN")
        task = con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        require(task is not None, "数据库中没有此任务")
        checkpoint = con.execute("SELECT * FROM checkpoints WHERE task_id=?", (task_id,)).fetchone()
        rows = con.execute("SELECT * FROM individuals WHERE task_id=? ORDER BY gen_index, ind_index",
                           (task_id,)).fetchall()
    return export_task(dict(task), dict(checkpoint) if checkpoint else None, [dict(r) for r in rows], project)


def save_new(path, payload):
    """Publish only a complete archive and never overwrite a pre-existing file."""
    path = Path(path)
    require(path.suffix.lower() == ".zip", "输出文件扩展名应为 .zip")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        src = Path(temp.name)
        try:
            temp.write(payload)
            temp.close()
            if os.name == "nt":
                os.rename(src, path)  # Windows refuses an existing destination.
            else:
                os.link(src, path)
        except FileExistsError as exc:
            raise Unsupported("输出文件已存在，请换一个文件名") from exc
        finally:
            temp.close()
            src.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="从已保存的 CST 工程或 BO 任务生成 MAGIC3D 输入包，不启动任何求解器。")
    parser.add_argument("--project", type=Path, help="源 .cst，随任务指定时须与任务绑定的文件摘要相同")
    parser.add_argument("--database", type=Path, help="仅读取指定的 saea_data.db")
    parser.add_argument("--task", help="已完成的 BO 任务编号")
    parser.add_argument("--output", type=Path, required=True, help="新建 .zip，不覆盖已有文件")
    args = parser.parse_args(argv)
    if bool(args.database) != bool(args.task) or not (args.task or args.project):
        parser.error("请提供 --project，或同时提供 --database 和 --task")
    try:
        bundle = (saved_task(args.database, args.task, args.project) if args.task
                  else export_project(args.project))
        save_new(args.output, zipped(bundle))
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))
    mapping = json.loads(bundle["mapping.json"])
    print(args.output)
    print("静态核对通过，未启动求解。模型族", mapping["source"]["family"],
          "，候选", (mapping["candidate"] or {}).get("index", "工程存档值"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
