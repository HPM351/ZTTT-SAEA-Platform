"""One-shot engine bridge. Only an explicitly confirmed dataset import can write."""

import argparse
import json
import math
import os
import sqlite3
import sys
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def restrict_worker(db_uri, *, import_path=None):
    """Defence in depth for the Python worker. Native libraries must still be trusted."""
    os.environ.update(DB_PATH="sqlite:///:memory:", HPM_DESKTOP_MODE="0", HPM_PRODUCTION="0", HPM_MCP_READONLY="1")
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

    def enable_import():
        # The caller can only switch an import process to the preselected existing DB.
        nonlocal db_uri
        if import_path is None:
            raise PermissionError("本连接未授权导入数据集。")
        db_uri = import_path.as_uri() + "?mode=rw"

    return enable_import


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
    from engine.project_evidence import parameter_stamp
    return dict(status="success", cstPath=str(project), projectRevision=revision,
                projectParameterStamp=parameter_stamp(project, params),
                parameters=params, parameterInfo=info, projectUnits=units, modelVersion=version,
                roleHints=parameter_role_hints(project, params, metadata=(rows, units)),
                paths=paths, history=history, observedRanges=ranges, warnings=warnings)


def inspect_history(project, db):
    """限定到已授权工程，提供选策略前的线索。逐点准入仍由 preview_bo 负责。"""
    from database import Task, Individual
    from engine.bo_cold import COLD_BO_TYPES
    from engine.job_files import project_revision
    from engine.project_evidence import compare_evidence, current_evidence
    from engine.task_reuse import _project_key
    from sqlalchemy import func
    from tools.bo_mcp.analysis import variable_interval

    revision = project_revision(project)
    key = _project_key(project)
    rows = []
    counts = dict(same=0, different=0, unknown=0)
    points = counts.copy()
    matched = {}
    range_candidates = {}
    bo_types = COLD_BO_TYPES | {"BO"}
    comparison = None
    for task in db.query(Task).order_by(Task.created_at.desc(), Task.id.desc()):
        cfg = task.config_json
        if (not isinstance(cfg, dict) or _project_key(cfg.get("cstPath")) != key
                or (task.cst_path and _project_key(task.cst_path) != key)):
            continue
        old = cfg.get("projectRevision")
        match = ("same" if old == revision else "different") if old else "unknown"
        counts[match] += 1
        matched[task.id] = match
        if match == "different" and comparison is None:
            comparison = {"task": task.id, **compare_evidence(cfg.get("projectEvidence"), current_evidence(project))}
        params = cfg.get("paramsList")
        variables = [v for v in params if isinstance(v, dict) and v.get("opt") is True
                     and isinstance(v.get("name"), str)] if isinstance(params, list) else []
        algo = cfg.get("algo")
        if (match == "same" and task.status == "completed" and cfg.get("cstDataset") is None
                and isinstance(algo, dict) and isinstance(algo.get("type"), str) and algo["type"] in bo_types):
            range_candidates[task.id] = variables
        if len(rows) >= 20:
            continue
        rows.append(dict(task=task.id, name=task.name, revision=match, status=task.status,
                         variables=[v["name"] for v in variables], dataset=bool(cfg.get("cstDataset"))))
    # The recent-task limit is a display limit. Count all matching runs, including
    # older revisions, without reading other projects' observations or raw curves.
    sizes, ids = {}, list(matched)
    for start in range(0, len(ids), 500):
        query = db.query(Individual.task_id, func.count(Individual.id))
        for task_id, size in query.filter(Individual.task_id.in_(ids[start:start + 500])).group_by(Individual.task_id):
            sizes[task_id] = size
            points[matched[task_id]] += size
    for row in rows:
        row["points"] = sizes.get(row["task"], 0)
    # Candidates retain descending creation order. Never merge limits from
    # multiple tasks into a larger interval the user may not have approved.
    historical_ranges = {}
    for task_id, variables in range_candidates.items():
        if not sizes.get(task_id):
            continue
        for item in variables:
            name = item["name"]
            if name not in historical_ranges and variable_interval(item):
                historical_ranges[name] = dict(min=item["min"], max=item["max"], task=task_id)
    if not revision or project_revision(project) != revision:
        raise ValueError("读取历史期间工程发生变化，请重新检查工程。")
    reasons = {"different": "同一路径的 .cst 文件内容已变化", "unknown": "旧记录缺少工程版本摘要，无法确认版本"}
    exclusions = [{"revision": k, "tasks": counts[k], "points": points[k], "reason": reason}
                  for k, reason in reasons.items() if counts[k]]
    notice = ("没有查到同路径的历史任务。" if not ids else
              f"同版本有 {counts['same']} 项任务、{points['same']} 条记录。")
    for item in exclusions:
        notice += f"{item['reason']}，排除 {item['tasks']} 项任务、{item['points']} 条记录。"
    if historical_ranges:
        notice += "历史范围取各变量最近有记录的同版本已完成 BO 任务，仅作参考。"
    return dict(status="ok", projectRevision=revision, revision_counts=counts, recent=rows,
                revision_points=points, exclusions=exclusions, comparison=comparison, historicalRanges=historical_ranges,
                notice=notice + "明细仅列最近 20 项。统计包含未达标和重复记录，实际可用数以 validate_config 为准。")


def project_stamp(project):
    from engine.project_evidence import current_evidence
    from tools.bo_mcp.dataset_bridge import evidence_fingerprint
    return evidence_fingerprint(current_evidence(project))


def check_stamp(project, expected):
    if expected and project_stamp(project) != expected:
        raise ValueError("工程参数或建模历史已变化，请保存并重新读取工程。")


def database_identity(path):
    stat = path.stat()
    return [stat.st_dev, stat.st_ino]


def confirm_import(project, path, summary):
    """Local OS approval. Neither the MCP caller nor a field in the project can answer."""
    if sys.platform != "win32":
        raise ValueError("当前环境不支持系统确认窗口，请在软件的数据中心手动导入。")
    import ctypes
    import unicodedata

    def label(value):
        # Reject control characters and bidi overrides in filenames and labels.
        text = str(value)
        if len(text) > 500 or any(unicodedata.category(c).startswith("C") for c in text):
            raise ValueError("名称或路径过长或包含特殊控制字符，请在数据中心核对后导入。")
        return text

    message = (
        f"允许外部 Agent 将这批 CST 结果写入本机数据库吗？\n\n"
        f"工程    {label(project)}\n数据库    {label(path)}\n数据集    {label(summary['name'])}\n\n"
        f"共 {summary['total']} 条，写入 {summary['accepted']} 条，跳过 {summary['skipped']} 条。\n"
        f"其中 {summary['feasible']} 条达标。写入数可能大于最终可复用设计数。\n\n"
        "请确认结果目录属于当前保存的工程。仅新增这一份数据集，不启动仿真。\n"
        "若未请求此操作，请选择「否」。"
    )
    # MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2 | MB_SETFOREGROUND | MB_TOPMOST
    choice = ctypes.windll.user32.MessageBoxW(None, message, "HPM-OPT Lab · 确认导入 CST 数据集", 0x50124)
    if not choice:
        raise ValueError("无法显示本机确认窗口，未导入数据。")
    return choice == 6  # IDYES


def import_dataset(config, path, ticket, enable_import):
    from engine.job_files import check_project_revision
    from tools.bo_mcp.dataset_bridge import commit

    if (not config.get("projectRevision") or not ticket.get("evidence_fingerprint")
            or not ticket.get("fingerprint") or not ticket.get("accepted")
            or ticket.get("duplicate") is not False or ticket.get("db_identity") != database_identity(path)):
        raise ValueError("导入预览不可用或数据库已更换，请重新预览。")
    project = Path(config["cstPath"])
    check_project_revision(config)
    check_stamp(project, ticket["evidence_fingerprint"])
    if not confirm_import(project, path, ticket):
        return {"status": "cancelled", "reason": "用户未确认导入，未写入数据。"}
    # Recheck the database after the user interaction, then reread the observations
    # in commit(). No SQLite transaction or CST handle is held while waiting.
    history_uri(path, live=True)
    if ticket["db_identity"] != database_identity(path):
        raise ValueError("目标数据库已更换，请重新预览。")
    enable_import()
    return commit(config, path, ticket["fingerprint"], expected_evidence=ticket["evidence_fingerprint"],
                  expected_db_identity=ticket["db_identity"])


def run(args):
    live = args.history_db is not None
    path = args.history_db if live else args.db
    uri = history_uri(path, live=live)
    importing = args.action == "dataset-import"
    if importing and not (live and args.allow_dataset_import):
        raise ValueError("当前连接未授权写入软件数据库。")
    enable_import = restrict_worker(None if importing else uri, import_path=path if importing else None)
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
        stamp = project_stamp(args.project)
        result = inspect_project(args.project)
        check_stamp(args.project, stamp)
        return {**result, "projectEvidenceStamp": stamp}
    check_stamp(args.project, args.evidence)
    if args.action == "draft-check":
        from engine.job_files import project_revision
        return {"status": "ok", "projectRevision": project_revision(args.project)}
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

    payload = json.load(sys.stdin)
    config = payload["config"] if importing or args.action in {"performance", "simulate"} else payload
    # llmAssist 仅描述用户将来启动的任务；核验只读运行，禁止加载模型调用入口。
    if config["cstPath"] != str(args.project):
        raise ValueError("草稿与本次授权范围不符。")
    if importing:
        return import_dataset(config, path, payload["ticket"], enable_import)
    if args.action in {"performance", "simulate"}:
        if args.action == "performance":
            from tools.bo_mcp.analysis import analyze_performance
            result = analyze_performance(config, time_unit=payload["time_unit"], units=payload["units"])
        else:
            from tools.bo_mcp.history_trial import simulate
            with history_session(path, uri, live=live) as db:
                result = simulate(config, db)
        check_stamp(args.project, args.evidence)
        return result
    if args.action == "dataset-preview":
        from tools.bo_mcp.dataset_bridge import preview
        identity = database_identity(path) if live else None
        with history_session(path, uri, live=live) as db:
            result = preview(config, db)
        if live and identity != database_identity(path):
            raise ValueError("数据库已更换，请重新预览。")
        if args.evidence and result.get("evidence_fingerprint") != args.evidence:
            raise ValueError("工程参数或建模历史已变化，请重新读取工程。")
        return {**result, "db_identity": identity}
    with history_session(path, uri, live=live) as db:
        # A regular file can never contain a precheck directory. Do not inherit
        # role mappings from an unrelated desktop workspace on the machine.
        report = preview_bo(config, max_calls=config["algo"]["bo"]["maxCalls"], db=db,
                            run_root=args.project, sample_result=True, auto_cold_start=args.auto_history)
        check_stamp(args.project, args.evidence)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=("probe", "inspect", "history", "preview", "dataset-preview",
                                           "dataset-import", "performance", "simulate", "draft-check"))
    parser.add_argument("--evidence")
    parser.add_argument("--auto-history", action="store_true")
    parser.add_argument("--allow-dataset-import", action="store_true")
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
            f"操作失败 ({type(error).__name__})，请检查本地环境和授权文件。")
        print(json.dumps({"status": "blocked", "errors": [reason]}, ensure_ascii=False))
