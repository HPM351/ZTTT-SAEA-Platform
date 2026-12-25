"""CST datasets for the isolated MCP engine worker. Never use the app's default database."""

from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from database import Task
from engine import cst_dataset
from engine.bo_cold import COLD_BO_TYPES
from engine.job_files import check_project_revision
from schemas import OptimizationConfig


def evidence_fingerprint(evidence):
    if evidence is None:
        return None
    return sha256(json.dumps(evidence, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _read(config):
    # Apply the same defaults as the data-center route. Work on a fresh object so
    # its dataset metadata and task label never leak into the optimization draft.
    try:
        request = OptimizationConfig.model_validate(config)
    except ValidationError:
        raise ValueError("导入配置不完整，请重新检查 BO 草稿。") from None
    if not request.projectRevision or request.algo.type not in COLD_BO_TYPES:
        raise ValueError("请先读取工程并完成包含工程摘要的逐点 BO 草稿。")
    # A regular file cannot have a precheck subdirectory. As with preview_bo,
    # use only roles from this draft, independent of other desktop workspaces.
    report, prepared, data = cst_dataset.inspect_dataset(request.model_dump(), run_root=request.cstPath, row_limit=None)
    report["evidence_fingerprint"] = evidence_fingerprint(prepared.get("projectEvidence"))
    return report, prepared, data


def is_duplicate(db, fingerprint):
    if db is None:
        return None
    try:
        with db.no_autoflush:
            existing = db.get(Task, cst_dataset.dataset_id(fingerprint))
        if existing is None:
            return False
        metadata = (existing.config_json or {}).get("cstDataset") or {}
        if existing.status != "imported" or metadata.get("fingerprint") != fingerprint:
            raise ValueError("编号冲突")
        return True
    except (ValueError, TypeError, AttributeError, SQLAlchemyError):
        raise ValueError("无法核对已有数据集，请在数据中心检查历史库。") from None


def preview(config, db):
    """Bound the MCP response, keeping counts and fingerprints over *all* saved runs."""
    report, _, data = _read(config)
    duplicate = is_duplicate(db, report["fingerprint"])
    feasible = sum(bool(row["valid"]) for row in data)
    rows = report.pop("rows")
    # Show a valid and a skipped example whenever both are present.
    samples = rows[:5]
    if report["skipped"] and data:
        for skipped in (True, False):
            if not any(bool(r["reason"]) == skipped for r in samples):
                samples[-1] = next(r for r in rows if bool(r["reason"]) == skipped)
    result = dict(report, status="ok", duplicate=duplicate, feasible=feasible,
                  infeasible=len(data) - feasible, rows=samples,
                  notice="仅展示最多 5 条样例。可入库数包含未达标记录，BO 可复用点数以 validate_config 为准。")
    # Normalize numpy scalar types returned by CST. Waveform payloads stay local.
    return json.loads(cst_dataset._canonical(result))


_TABLES = {"tasks", "individuals", "waveforms"}


def _authorize(action, arg, value, schema, origin):
    """Only direct reads and inserts needed by persist(). No triggers or DDL."""
    if origin is None:
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
            return sqlite3.SQLITE_OK
        if action in (sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT) and schema == "main" and arg in _TABLES:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_PRAGMA and arg == "read_uncommitted" and value is None:
            return sqlite3.SQLITE_OK  # SQLAlchemy's initial isolation-level check
    return sqlite3.SQLITE_DENY


def _identity(path):
    if (not path.is_absolute() or path.as_posix().startswith("//")
            or path.resolve(strict=True) != path or not path.is_file()):
        raise ValueError("仅能导入接入时指定的本机数据库。")
    info = path.stat()
    return info.st_dev, info.st_ino


def _connect(path, identity):
    # mode=rw prevents SQLite from creating an empty database if the file moved.
    if _identity(path) != identity:
        raise ValueError("历史库已更换，请重新预览。")
    conn = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5)
    try:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA foreign_keys=ON")
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND rootpage>0"
            " AND name IN ('tasks','individuals','waveforms')"
        )
        if {name for name, in tables} != _TABLES or _identity(path) != identity:
            raise ValueError("历史库已更换或缺少数据表，请在软件中检查后重新预览。")
        conn.set_authorizer(_authorize)
        return conn
    except BaseException:
        conn.close()
        raise


def commit(config, path: Path, expected: str, expected_evidence=None, expected_db_identity=None):
    """Only called after local consent. Re-read observations, never accept rows from the client."""
    try:
        identity = _identity(path)
        if expected_db_identity is not None and tuple(expected_db_identity) != identity:
            raise ValueError("历史库已更换，请重新预览。")
        report, prepared, data = _read(config)
        if report["fingerprint"] != expected or report["evidence_fingerprint"] != expected_evidence:
            raise ValueError("工程、配套目录、结果或提取配置已改变，请重新预览后再导入。")
        if not data:
            raise ValueError("没有可入库的 CST 记录，请检查预览中的跳过原因。")
        engine = create_engine("sqlite://", creator=lambda: _connect(path, identity), poolclass=NullPool)
        try:
            with Session(engine, autoflush=False) as db:
                check_project_revision(prepared)
                try:
                    result = cst_dataset.persist(db, prepared, data)
                except (ValueError, TypeError, AttributeError, KeyError):
                    # Date/JSON conversion errors can include raw values from the database.
                    raise ValueError("无法导入，请检查历史库是否缺少数据表或已有数据集编号冲突。") from None
                return dict(result, status="imported")
        finally:
            engine.dispose()
    except (RuntimeError, OSError, sqlite3.Error, SQLAlchemyError):
        raise ValueError("数据集导入失败，请检查数据库路径、权限、表结构和占用状态。") from None
