"""Local-only client kits. The application never starts an optimization through these routes."""
from contextlib import closing
from datetime import datetime
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock, Timer
from zipfile import ZipFile, ZIP_DEFLATED

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

import database
from project_config import get_data_dir, is_desktop_mode
from .api_settings import require_settings_auth
from .task_reuse import _project_key

router = APIRouter(prefix="/api/settings/bo-agent", dependencies=[Depends(require_settings_auth)])
_busy = Lock()


class AccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    project: str | None = Field(default=None, min_length=1, max_length=4096)
    reference: str | None = Field(default=None, max_length=4096)
    history: bool = True
    allow_dataset_import: bool = False


def _client():
    # Use the installed application files. No SDK import in the API process.
    try:
        from tools.bo_mcp import make_client
        return make_client, make_client.runtime_info()
    except (ImportError, AttributeError, OSError, ValueError) as exc:
        raise ValueError(f"外部 Agent 组件不可用，请检查安装是否完整。{exc}") from exc


def _root():
    root = get_data_dir()
    if not is_desktop_mode() and not os.getenv("HPM_DATA_DIR"):
        root = root / "backups"
    return root / "bo-mcp-clients"


def _snapshot(path, dest, project):
    """One committed SQLite read transaction. Only the bound project's reuse tables."""
    from sqlalchemy.dialects.sqlite import dialect
    from sqlalchemy.schema import CreateTable
    key = _project_key(project)
    if not key or not Path(path).is_file():
        raise ValueError("当前数据库不可用。请检查数据目录，或取消包含历史记录。")
    selected = []
    # Do not copy the user's full database, chat, prompts, credentials or checkpoints.
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro", uri=True, timeout=5)) as src, \
            closing(sqlite3.connect(dest)) as dst:
        src.execute("PRAGMA query_only=ON")
        src.execute("BEGIN")
        dst.execute("BEGIN")
        for model in (database.Task, database.Individual, database.Waveform):
            dst.execute(str(CreateTable(model.__table__).compile(dialect=dialect())))
        for tid, name, orig, status, raw, created in src.execute(
                "SELECT id, name, cst_path, status, config_json, created_at FROM tasks"):
            cfg = json.loads(raw or "null")
            if (not isinstance(cfg, dict) or _project_key(cfg.get("cstPath")) != key
                    or (orig and _project_key(orig) != key)):
                continue
            keep = {k: cfg[k] for k in ("cstPath", "projectRevision", "projectEvidence",
                                        "paramsList", "targetsList", "cstDataset")
                    if k in cfg}
            keep["env"] = {k: v for k,v in (cfg.get("env") or {}).items() if k in {"stableTime","useStableTime"}}
            algo = cfg.get("algo") or {}
            bo = {k: v for k, v in (algo.get("bo") or {}).items() if k in
                  {"roles", "customRoles", "roleMode", "cavities", "centeredSlot", "slotParameters", "parameterDecimals", "objective"}}
            keep["algo"] = {"type": algo.get("type"), "bo": bo}
            dst.execute("INSERT INTO tasks(id,name,cst_path,status,config_json,created_at) VALUES(?,?,?,?,?,?)",
                        (tid, name, orig, status, json.dumps(keep, ensure_ascii=False), created))
            selected.append(tid)
        for model in (database.Individual, database.Waveform):
            table = model.__tablename__
            fields = [c.name for c in model.__table__.columns]
            columns = ",".join(fields)
            for tid in selected:
                rows = src.execute(f"SELECT {columns} FROM {table} WHERE task_id=?", (tid,))
                dst.executemany(f"INSERT INTO {table}({columns}) VALUES({','.join('?' for _ in fields)})", rows)
            dst.execute(f"CREATE INDEX idx_{table}_task ON {table}(task_id)")
        dst.commit()
        if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("历史快照完整性检查失败。")
    return len(selected)


def _probe(runtime, project=None, ref=None, *, history_db=None, allow_dataset_import=False):
    """Perform the actual stdio handshake. Never execute a command from a client-edited file."""
    if project is not None:
        return _handshake(runtime, project, ref, history_db, allow_dataset_import)
    # A generated workspace includes --export-dir. Probe its actual tool set in
    # an empty disposable directory, never a user's exports or stored drafts.
    with TemporaryDirectory(prefix="hpm-probe-") as folder:
        return _handshake(runtime, project, ref, history_db, allow_dataset_import, folder)


def _handshake(runtime, project, ref, history_db, allow_dataset_import, exports=None):
    from tools.bo_mcp.make_client import launch_args
    options = ["--project", str(project)] if project else ["--workspace"]
    if runtime["mode"] != "desktop":
        options.extend(["--engine-python", runtime["engine_python"]])
    if history_db:
        options.extend(["--history-db", str(history_db)])
    if allow_dataset_import:
        options.append("--allow-dataset-import")
    if ref:
        options.extend(["--reference", str(ref)])
    if exports:
        options.extend(["--export-dir", exports])
    args = [runtime["python"], *launch_args(runtime, options)]
    env = dict(os.environ, PYTHONUTF8="1")
    with subprocess.Popen(args, cwd=Path(runtime["server"]).parent, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                          encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        timeout = Timer(45, proc.kill)
        timeout.start()
        try:
            def send(method, params, seq=None):
                req = dict(jsonrpc="2.0", method=method, params=params)
                if seq is not None:
                    req["id"] = seq
                proc.stdin.write(json.dumps(req, ensure_ascii=False)+"\n")
                proc.stdin.flush()
                if seq is None:
                    return
                while line := proc.stdout.readline():
                    msg = json.loads(line)
                    if msg.get("id") == seq and isinstance(msg.get("result"), dict):
                        return msg["result"]
                    if msg.get("error"):
                        break
                raise ValueError("MCP 未正常响应，请检查组件、工程路径和本机环境。")
            send("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                                    clientInfo={"name":"HPM-OPT Lab","version":"1"}), 1)
            send("notifications/initialized", {})
            names = {t["name"] for t in send("tools/list", {}, 2).get("tools", [])}
            if not {"inspect_project","get_config_schema","validate_config","export_config"} <= names:
                raise ValueError("MCP 工具不完整，请检查组件版本。")
            if project is None:
                if "check_connection" not in names:
                    raise ValueError("当前 MCP 组件尚不支持通用接入，请检查组件版本。")
                result = send("tools/call", {"name": "check_connection", "arguments": {}}, 3).get("structuredContent") or {}
                if (result.get("status") != "success" or result.get("workspace") is not True
                        or result.get("history") is not bool(history_db)):
                    raise ValueError("；".join(result.get("errors") or ["无法核验通用接入，请检查软件和历史库。"]))
                if (result.get("dataset_import_enabled", False) is not allow_dataset_import or
                        (allow_dataset_import and not {"preview_cst_dataset", "import_cst_dataset"} <= names)):
                    raise ValueError("数据集导入权限与接入设置不符，请检查 MCP 组件版本。")
                if result.get("api_version") == 3 and not {
                        "get_guide", "analyze_variables", "search_result_paths", "analyze_performance",
                        "simulate_history", "recommend_strategy", "save_draft", "list_saved_drafts",
                        "compare_drafts", "restore_draft"} <= names:
                    raise ValueError("当前 MCP 分析工具不完整，请检查组件版本。")
                versions = {key: result[key] for key in ("app_version", "api_version", "skill_version", "skill_sha256", "service_mode")
                            if key in result}
                return dict(tools=len(names), workspace=True, history=bool(history_db), **versions,
                            dataset_import_enabled=allow_dataset_import, warnings=[])
            result = send("tools/call", {"name":"inspect_project","arguments":{}}, 3).get("structuredContent") or {}
            if result.get("status") != "success":
                raise ValueError("；".join(result.get("errors") or ["读取授权工程失败，请检查 CST 工程。"]))
            return dict(tools=len(names), parameters=len(result.get("parameters",{})),
                        paths=len(result.get("paths",[])), warnings=result.get("warnings",[]))
        finally:
            timeout.cancel()
            if proc.poll() is None:
                proc.terminate()


@router.post("/skill")
def download_skill():
    try:
        client, runtime = _client()
        folder = Path(runtime["skill"])
        buf = BytesIO()
        with ZipFile(buf, "w", ZIP_DEFLATED) as archive:
            for file in [folder / "SKILL.md", folder / "agents/openai.yaml",
                         *sorted((folder / "references").glob("*.md"))]:
                if file.is_symlink() or not file.resolve().is_relative_to(folder.resolve()):
                    raise ValueError("Skill 资源异常，请检查安装。")
                archive.write(file, (Path(client.SKILL) / file.relative_to(folder)).as_posix())
        return Response(content=buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="hpm-bo-optimization.zip"'})
    except (OSError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc

def _action(request, generate):
    if not _busy.acquire(blocking=False):
        raise HTTPException(409, "上一个接入操作仍在进行，请稍后再试。")
    try:
        client, runtime = _client()
        if request.project is None and request.reference:
            raise ValueError("参考文件随工程在 Agent 对话中指定。")
        if request.allow_dataset_import and (request.project or not request.history):
            raise ValueError("仅开启历史查询的通用接入可申请导入 CST 数据集。")
        if ((request.project and not Path(request.project).is_absolute())
                or (request.reference and not Path(request.reference).is_absolute())):
            raise ValueError("请使用本机工程和配置的绝对路径。")
        project = client.existing(request.project, ".cst") if request.project else None
        ref = client.existing(request.reference, ".json") if request.reference else None
        # Pin the database at setup. MCP calls have no argument for selecting a database.
        active_db = str(database.DB_PATH)
        live = client.existing(active_db) if not project and request.history else None
        permissions = dict(history_db=live, allow_dataset_import=request.allow_dataset_import)
        result = dict(status="success", mode=runtime["mode"], **_probe(runtime, project, ref, **permissions))
        if active_db != str(database.DB_PATH):
            raise HTTPException(409, "工作区已切换，请重新生成接入提示词。")
        if live:
            result["history_db_path"] = active_db
        if project:
            result["project"] = str(project)
        if generate:
            token = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(5)
            root = _root() / token
            root.mkdir(parents=True, exist_ok=False)
            history = root / "history.db" if project and request.history else None
            try:
                if history:
                    result["tasks"] = _snapshot(database.DB_PATH, history, project)
                kit = client.generate(project, ref, history, root / "client", **permissions)
                result.update(id=token, directory=str(kit), exports=str(kit / "exports"),
                              install_prompt=client.install_prompt(kit, workspace=project is None,
                                                                  history=bool(live or history),
                                                                  allow_dataset_import=request.allow_dataset_import),
                              codex=(kit / "codex.toml").read_text(encoding="utf8"),
                              mcp=(kit / "mcp.json").read_text(encoding="utf8"))
            except Exception:
                # Never leave a private history snapshot in a kit the user did not receive.
                if history:
                    history.unlink(missing_ok=True)
                raise
        return result
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        raise HTTPException(400, f"接入检查未通过。{exc}") from exc
    finally:
        _busy.release()


@router.post("/probe")
def probe(request: AccessRequest):
    return _action(request, False)


@router.post("/generate")
def generate(request: AccessRequest):
    return _action(request, True)


@router.post("/open/{kit_id}")
def open_folder(kit_id: str):
    import re
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{10}", kit_id):
        raise HTTPException(400, "接入包标识无效。")
    folder = _root() / kit_id / "client"
    if not folder.is_dir() or not folder.resolve().is_relative_to(_root().resolve()):
        raise HTTPException(404, "找不到接入包，请重新生成。")
    try:
        os.startfile(str(folder))
    except (OSError, AttributeError) as exc:
        raise HTTPException(400, "请复制目录路径后手动打开。") from exc
    return {"status": "success"}
