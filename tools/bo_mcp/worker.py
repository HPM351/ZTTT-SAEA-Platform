"""One-shot, local, read-only bridge to the application's engine environment."""

import argparse
import json
import math
import os
import sqlite3
import sys
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read_only(db_uri):
    """Defence in depth for the Python worker. Native libraries must still be trusted."""
    os.environ.update(DB_PATH="sqlite:///:memory:", HPM_DESKTOP_MODE="0", HPM_PRODUCTION="0")
    sys.dont_write_bytecode = True
    blocked = {
        "os.remove", "os.rmdir", "os.rename", "os.mkdir", "os.link", "os.symlink",
        "os.truncate", "os.chmod", "os.utime", "os.system", "os.startfile",
        "subprocess.Popen", "os.exec", "os.spawn", "socket.connect", "socket.bind",
        "socket.getaddrinfo", "socket.sendto",
    }
    writes = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def guard(event, args):
        if event == "open" and (args[2] or 0) & writes and args[0] != os.devnull:
            raise PermissionError("核验进程禁止写入")
        if event in blocked:
            raise PermissionError("核验进程禁止操作 " + event)
        if event == "sqlite3.connect" and (not db_uri or os.fsdecode(args[0]) != db_uri):
            raise PermissionError("禁止连接其他数据库")
        if event == "import" and args[0] in {"main", "engine.task_bo", "engine.llm_advisor", "cst.interface"}:
            raise PermissionError("核验进程禁止载入求解或大模型入口")

    sys.addaudithook(guard)


def snapshot_stamp(path):
    # immutable SQLite ignores live updates. Never silently skip pending WAL writes.
    for suffix in ("-journal", "-wal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError("历史库有活动日志，请指定已关闭的一致 SQLite 备份。")
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def history_uri(path, *, live):
    if path is None:
        return None
    if not path.is_absolute() or path.as_posix().startswith("//"):
        raise ValueError("历史库须使用本机绝对路径。")
    try:
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("历史库路径已变更，请检查接入设置。")
    except (OSError, RuntimeError):
        raise ValueError("历史库无法访问，请检查接入设置或关闭历史复用。") from None
    # immutable would silently miss committed records still in the application's WAL.
    return path.as_uri() + ("?mode=ro" if live else "?mode=ro&immutable=1")


@contextmanager
def history_session(path, uri, *, live=False):
    if path is None:
        yield None
        return

    from sqlalchemy import create_engine
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool

    before = None if live else snapshot_stamp(path)
    with path.open("rb") as stream:
        if stream.read(16) != b"SQLite format 3\0":
            raise ValueError("指定的历史库不是 SQLite 数据库。")

    def connect():
        connection = sqlite3.connect(uri, uri=True, timeout=1)
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA trusted_schema=OFF")
            return connection
        except BaseException:
            connection.close()
            raise

    engine = create_engine("sqlite://", creator=connect, poolclass=NullPool)
    try:
        with Session(engine, autoflush=False) as db:
            if live:
                # Python's sqlite3 does not necessarily BEGIN for SELECT. Pin one
                # committed version before the first ORM query, including WAL rows.
                conn = db.connection()
                conn.exec_driver_sql("BEGIN")
                tables = set(conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('tasks','individuals','waveforms')"
                ).scalars())
                if tables != {"tasks", "individuals", "waveforms"}:
                    raise ValueError("当前历史库缺少仿真记录表，请在软件中检查数据库。")
            yield db
    except (sqlite3.Error, SQLAlchemyError):
        raise ValueError("历史库暂时无法只读访问，请检查软件数据库后重试，或关闭历史复用。") from None
    finally:
        engine.dispose()
    if not live and before != snapshot_stamp(path):
        raise ValueError("历史快照在核验中发生变化，请重新核验。")


def observed_ranges(tree, names, history):
    ids = sorted({rid for rid in tree.get_all_run_ids() if rid > 0})
    history.update(runCount=len(ids), readCount=0)
    ranges = {}
    for rid in ids:
        try:
            values = tree.get_parameter_combination(rid)
        except Exception:
            continue
        if not isinstance(values, dict):
            continue
        history["readCount"] += 1
        for name in names:
            raw = values.get(name)
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError):
                continue
            if isinstance(raw, bool) or not math.isfinite(value):
                continue
            item = ranges.setdefault(name, {"min": value, "max": value, "count": 0})
            item.update(min=min(item["min"], value), max=max(item["max"], value), count=item["count"] + 1)
    missing = [k for k in names if ranges.get(k, {}).get("count", 0) != len(ids)]
    history["status"] = "empty" if not ids else ("partial" if missing else "available")
    if missing:
        history["incompleteParameters"] = missing
    return ranges


def inspect_project(project):
    from engine.cst_external import _open_project, _tree_and_paths
    from engine.cst_wrapper import parse_cst_parameters
    from engine.job_files import project_revision
    from engine.tube_describe import PROJECT_FILES, _project_texts, parameter_role_hints, role_metadata

    revision = project_revision(project)
    params = parse_cst_parameters(str(project))
    if not revision or not params:
        raise ValueError("未读取到工程摘要或可编辑数值变量，请检查工程存档及同名目录。")
    rows, units = role_metadata(project)
    warnings = []
    version = None
    try:
        key = PROJECT_FILES[1]
        text = _project_texts(project, (key,), partial=True).get(key)
        general = json.loads(text).get("general", {}) if text else {}
        version = general.get("version")
        for name, field in (("geometry", "length"), ("frequency", "frequency"), ("time", "time")):
            raw = general.get(field)
            if isinstance(raw, dict):
                raw = raw.get("unit")
            if isinstance(raw, str) and raw.strip():
                units.setdefault(name, raw.strip())
    except (OSError, TypeError, ValueError, AttributeError):
        warnings.append("工程建模历史中的单位信息未能完全解析。")
    if not units.get("time"):
        warnings.append("未确定工程时间单位，请核对曲线横轴。")
    info = {}
    for name in params:
        row = rows.get(name, {})
        description = next((row[k].strip() for k in ("description", "desc", "descr", "comment")
                            if isinstance(row.get(k), str) and row[k].strip()), None)
        info[name] = {"unit": row.get("unit"), "description": description}
    history = {"status": "unavailable", "runCount": None, "readCount": 0,
               "note": "仅统计 CST 已保存的编号 Run，不含 Run 0。实测极值不代表许可范围或入模数量。"}
    paths, ranges = [], {}
    try:
        owner = _open_project(str(project))
        tree, entries = _tree_and_paths(owner)
        paths = sorted(entries, key=lambda p: (not p.replace("/", "\\").casefold().startswith("tables\\"), p.casefold()))
        ranges = observed_ranges(tree, params, history)
        if history["status"] == "partial":
            warnings.append("部分 Run 参数缺失，范围仅统计已读到的有限值。")
    except Exception as exc:
        warnings.append(f"结果树或历史范围未核实。{str(exc)[:240]}")
    if project_revision(project) != revision:
        raise ValueError("检查期间工程发生变化，请保存关闭后重新读取。")
    return dict(status="success", cstPath=str(project), projectRevision=revision,
                parameters=params, parameterInfo=info, projectUnits=units, modelVersion=version,
                roleHints=parameter_role_hints(project, params, metadata=(rows, units)),
                paths=paths, history=history, observedRanges=ranges, warnings=warnings)


def inspect_history(project, db):
    """限定到已授权工程，提供选策略前的线索。逐点准入仍由 preview_bo 负责。"""
    from database import Task, Individual
    from engine.job_files import project_revision
    from engine.task_reuse import _project_key
    from sqlalchemy import func

    revision = project_revision(project)
    key = _project_key(project)
    rows = []
    counts = dict(same=0, different=0, unknown=0)
    for task in db.query(Task).order_by(Task.created_at.desc(), Task.id.desc()):
        cfg = task.config_json
        if (not isinstance(cfg, dict) or _project_key(cfg.get("cstPath")) != key
                or (task.cst_path and _project_key(task.cst_path) != key)):
            continue
        old = cfg.get("projectRevision")
        match = ("same" if old == revision else "different") if old else "unknown"
        counts[match] += 1
        if len(rows) >= 20:
            continue
        names = [v["name"] for v in cfg.get("paramsList") or []
                 if isinstance(v, dict) and v.get("opt") and isinstance(v.get("name"), str)]
        size = db.query(func.count(Individual.id)).filter(Individual.task_id == task.id).scalar()
        rows.append(dict(task=task.id, name=task.name, revision=match, status=task.status,
                         points=size, variables=names, dataset=bool(cfg.get("cstDataset"))))
    if not revision or project_revision(project) != revision:
        raise ValueError("读取历史期间工程发生变化，请重新检查工程。")
    return dict(status="ok", projectRevision=revision, revision_counts=counts, recent=rows,
                notice="只列同路径最近 20 项任务，点数包含未达标和重复记录。实际可用数以 validate_config 为准。")


def run(args):
    live = args.history_db is not None
    path = args.history_db if live else args.db
    uri = history_uri(path, live=live)
    read_only(uri)
    sys.path.insert(0, str(ROOT))
    if (args.action != "history" and ROOT.name.lower() == "app"
            and Path(sys.executable).resolve() == ROOT.parent / "runtime/python.exe"):
        import project_config
        from tools.bo_mcp.desktop_server import cst_preferences

        # One-shot process only. Keep all other desktop settings out of engine defaults.
        project_config.DEFAULT_SETTINGS.update(cst_preferences(project_config, ROOT.parent))
    if args.action == "probe":
        # No project or business records are needed to check this installation.
        from engine import bo_planning  # noqa: F401
        with history_session(path, uri, live=live):
            return {"status": "success"}
    if args.action == "inspect":
        return inspect_project(args.project)
    if args.action == "history":
        if not path:
            return dict(status="not_configured", reason="未配置历史库。")
        with history_session(path, uri, live=live) as db:
            try:
                return inspect_history(args.project, db)
            except ValueError:
                # ORM conversion errors (e.g. malformed dates) may contain raw field values.
                raise ValueError("历史记录无法解析或工程已变化，请检查数据库并重新读取工程。") from None

    from engine.bo_planning import preview_bo

    config = json.load(sys.stdin)
    # llmAssist 仅描述用户将来启动的任务；核验只读运行，禁止加载模型调用入口。
    if config["cstPath"] != str(args.project):
        raise ValueError("草稿与本次授权范围不符。")
    with history_session(path, uri, live=live) as db:
        # A regular file can never contain a precheck directory. Do not inherit
        # role mappings from an unrelated desktop workspace on the machine.
        return preview_bo(config, max_calls=config["algo"]["bo"]["maxCalls"], db=db,
                          run_root=args.project, sample_result=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=("probe", "inspect", "history", "preview"))
    parser.add_argument("--project", type=Path)
    history = parser.add_mutually_exclusive_group()
    history.add_argument("--db", type=Path, help="已关闭的静态历史快照")
    history.add_argument("--history-db", type=Path, help="软件接入时指定的只读数据库")
    options = parser.parse_args()
    if options.action != "probe" and options.project is None:
        parser.error("--project is required for this action")
    try:
        with redirect_stdout(sys.stderr):
            result = run(options)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except Exception as error:
        # Never echo SQL statements, database parameters or application settings.
        reason = str(error)[:350] if isinstance(error, (ValueError, PermissionError, ImportError)) else (
            f"只读核验失败 ({type(error).__name__})，请检查本地环境和授权文件。")
        print(json.dumps({"status": "blocked", "errors": [reason]}, ensure_ascii=False))
