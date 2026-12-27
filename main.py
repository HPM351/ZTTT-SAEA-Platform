import argparse
import os
import sys


def _bootstrap_cli_mode():
    """Parse --desktop / --production before importing project_config, database, or engine.*."""
    argv0 = os.path.basename(sys.argv[0]).lower() if sys.argv else ""
    if __name__ == "__main__" or argv0 in {"main.py", "main"}:
        if "--desktop" in sys.argv[1:]:
            os.environ.setdefault("HPM_DESKTOP_MODE", "1")
            os.environ.setdefault("HPM_PRODUCTION", "1")
        elif "--production" in sys.argv[1:]:
            os.environ.setdefault("HPM_PRODUCTION", "1")


_bootstrap_cli_mode()

import io
import asyncio
from functools import partial
from weakref import WeakValueDictionary
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
from sqlalchemy.exc import SQLAlchemyError
import socket
import threading
import re
import time
import uuid
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
import psutil
from database import init_db, begin_read_snapshot
import platform  # 引入系统判断库
from PIL import Image
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, Response, JSONResponse
from pydantic import BaseModel, Field
from project_config import (
    get_addons_status,
    get_configs_dir,
    get_data_dir,
    get_logs_dir,
    is_desktop_mode,
    is_production_mode,
)
from engine.nn_service import get_nn_task_metadata, nn_router
from engine.api_data_center import router as data_center_router
from engine.api_settings import (
    CST_PROBE_EVERY,
    _cst_probe,
    _open_tk_dialog,
    _run_cst_probe_sync,
    get_cst_probe,
    is_trusted_host,
    settings_router,
)
from engine.api_chat_docs import chat_docs_router
from engine import api_wechat, agent_access
from database import SessionLocal, Task, Generation, Individual, Checkpoint
from schemas import BoPreviewRequest, OptimizationConfig
from engine.task_saea import run_optimization_task
from engine.bo_cold import COLD_BO_TYPES, ColdBO, validate_cst_targets, required_number
from engine.task_bo import ARCHIVE_ROOT, repair_baseline, run_cold_bo_task, validate_resume
from engine import bo_first_run
from engine.checkpoint_manager import load_checkpoint
from engine.precheck import advisor as precheck_advisor, run as run_precheck
from engine import home_summary, llm_store
from engine import bo_planning, task_extend
from typing import Dict, Any, List, Optional
from engine.task_sweep import run_sweep_task
from engine.job_files import project_revision, check_project_revision, check_resume_project
from engine.project_evidence import record_evidence
from engine.task_runtime import get_running_task_id, guard_task_start, task_status_flags, worker_is_paused
from engine.task_runtime import run_guarded, runner_active
from fastapi import Query


class _TeeStream:
    """Mirror stdout/stderr (including print() calls) into the rotating file logger safely."""

    _ERR_PREFIXES = ("ERROR:", "CRITICAL:", "FATAL:", "TRACEBACK", "EXCEPTION:")
    _WARN_PREFIXES = ("WARNING:", "WARN:")
    _EXC_LINE_RE = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception|Exit|Interrupt)\b")
    _WARN_LINE_RE = re.compile(r"^[A-Za-z_][\w.]*Warning\b")
    # 连着抛两次异常时，两段回溯之间由 Python 插入的说明行（不缩进）
    _CHAIN_LINE_RE = re.compile(
        r"^(During handling of the above exception, another exception occurred"
        r"|The above exception was the direct cause of the following exception)"
    )

    def __init__(self, wrapped, file_logger: logging.Logger, default_level: int, classify_stderr: bool = False):
        self._wrapped = wrapped
        self._logger = file_logger
        self._default_level = default_level
        self._classify_stderr = classify_stderr
        self._in_traceback = False
        self._buf = ""
        self._lock = threading.Lock()

    def _level_for_line(self, line: str) -> int:
        if not self._classify_stderr:
            return self._default_level
        stripped = line.lstrip()
        upper = stripped.upper()

        if "TRACEBACK (MOST RECENT CALL LAST)" in upper:
            self._in_traceback = True
            return logging.ERROR

        # 连着抛第二次时两段回溯之间的说明行：前一段刚结束、后一段还没开始
        if self._CHAIN_LINE_RE.match(stripped):
            return logging.ERROR

        if self._in_traceback:
            # Indented stack frames ("  File ...", source line, caret pointers) stay inside traceback
            if line[:1] in (" ", "\t"):
                return logging.ERROR
            # Non-indented line immediately after frames is the exception summary (e.g. "ValueError: ...")
            self._in_traceback = False
            return logging.ERROR

        if upper.startswith(self._ERR_PREFIXES) or self._EXC_LINE_RE.match(stripped):
            return logging.ERROR
        if upper.startswith(self._WARN_PREFIXES) or self._WARN_LINE_RE.match(stripped):
            return logging.WARNING
        return logging.INFO

    @property
    def encoding(self):
        return getattr(self._wrapped, "encoding", "utf-8")

    def isatty(self):
        return bool(self._wrapped and hasattr(self._wrapped, "isatty") and self._wrapped.isatty())

    def fileno(self):
        if self._wrapped and hasattr(self._wrapped, "fileno"):
            return self._wrapped.fileno()
        raise io.UnsupportedOperation("fileno")

    def write(self, text):
        if not text:
            return 0
        written = 0
        if self._wrapped is not None:
            try:
                written = self._wrapped.write(text)
            except Exception:
                written = len(text)
        else:
            written = len(text)

        lines_to_log = []
        with self._lock:
            self._buf += str(text)
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                cleaned = line.rstrip("\r")
                if cleaned:
                    lines_to_log.append(cleaned)
        for line in lines_to_log:
            try:
                self._logger.log(self._level_for_line(line), "%s", line)
            except Exception:
                pass
        return written

    def flush(self):
        if self._wrapped is not None:
            try:
                self._wrapped.flush()
            except Exception:
                pass
        remaining = ""
        with self._lock:
            if self._buf.strip():
                remaining = self._buf.rstrip("\r\n")
                self._buf = ""
        if remaining:
            try:
                self._logger.log(self._level_for_line(remaining), "%s", remaining)
            except Exception:
                pass


def _configure_runtime_io():
    """Prevent Windows GBK console encoding crashes and capture both logging and print() into backend.log."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if is_desktop_mode() or os.getenv("HPM_LOG_FILE", "").strip().lower() in {"1", "true", "yes"}:
        try:
            logs_dir = get_logs_dir()
            logs_dir.mkdir(parents=True, exist_ok=True)
            log_file = logs_dir / "backend.log"
            root_logger = logging.getLogger()
            handler = next(
                (
                    h
                    for h in root_logger.handlers
                    if isinstance(h, RotatingFileHandler)
                    and getattr(h, "baseFilename", "") == str(log_file)
                ),
                None,
            )
            if handler is None:
                handler = RotatingFileHandler(
                    log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
                )
                handler.setFormatter(
                    logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
                )
                root_logger.addHandler(handler)
                if root_logger.level == logging.NOTSET:
                    root_logger.setLevel(logging.INFO)

            # Non-propagating loggers dedicated to print()/stderr mirroring (avoids recursive loops)
            stdout_logger = logging.getLogger("hpm.stdout")
            stdout_logger.setLevel(logging.INFO)
            stdout_logger.propagate = False
            if handler not in stdout_logger.handlers:
                stdout_logger.addHandler(handler)

            stderr_logger = logging.getLogger("hpm.stderr")
            stderr_logger.setLevel(logging.INFO)
            stderr_logger.propagate = False
            if handler not in stderr_logger.handlers:
                stderr_logger.addHandler(handler)

            if not isinstance(sys.stdout, _TeeStream):
                sys.stdout = _TeeStream(sys.stdout, stdout_logger, logging.INFO, classify_stderr=False)
            if not isinstance(sys.stderr, _TeeStream):
                sys.stderr = _TeeStream(sys.stderr, stderr_logger, logging.INFO, classify_stderr=True)
        except OSError:
            pass


_configure_runtime_io()


def _is_loopback_bind(host: str) -> bool:
    return str(host or "").strip().lower() in {"127.0.0.1", "localhost", "::1"}


# 只听本机回环时，所有接口（含 WebSocket）都拒绝非本机的 Host，防域名重绑定。
# 显式 --host 0.0.0.0 等对外监听时不启用，否则局域网里按 IP 访问会被拦。
# 开发模式带热重载时工作进程靠 HPM_EFFECTIVE_HOST 知道监听地址。
ENFORCE_LOOPBACK_HOST = _is_loopback_bind(
    os.getenv("HPM_EFFECTIVE_HOST") or os.getenv("HPM_HOST") or "127.0.0.1"
)


class _LoopbackHostGuard:
    """见 ENFORCE_LOOPBACK_HOST。没带 Host 的请求（个别本机工具）放行。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if ENFORCE_LOOPBACK_HOST and scope["type"] in ("http", "websocket"):
            raw_host = dict(scope.get("headers") or []).get(b"host") or b""
            host = raw_host.decode("latin-1").strip()
            if host and not is_trusted_host(host):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse(
                        status_code=403,
                        content={"detail": "拒绝来自不受信任 Host 的请求（防 DNS 重绑定）。"},
                    )(scope, receive, send)
                return
        await self.app(scope, receive, send)


app = FastAPI(title="ZTTT SAEA Backend Engine")
CONFIG_DIR = str(get_configs_dir())
# ==========================================
# 🌐 环境切换开关
# ==========================================
# 开发时默认 False (PyCharm + npm run dev)
# 桌面端/打包部署时通过 HPM_PRODUCTION=1 或 HPM_DESKTOP_MODE=1 自动切为 True
IS_PRODUCTION_MODE = is_production_mode()

# ==========================================
# 1. 核心基建与中间件（严格限制为本机回环及桌面 WebView 源，杜绝外网跨站访问本机服务）
# ==========================================
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^(https?://(127\.0\.0\.1|localhost)(:\d+)?|tauri://localhost|https?://tauri\.localhost)$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-HPM-Token"],
)
app.add_middleware(_LoopbackHostGuard)  # 后加的在最外层，先于跨域处理

# 注册业务模块
app.include_router(nn_router)
app.include_router(data_center_router)
from engine import api_magic
app.include_router(api_magic.router)
app.include_router(settings_router)
app.include_router(chat_docs_router)
app.include_router(api_wechat.router)
app.include_router(agent_access.router)


@app.on_event("startup")
def on_startup():
    init_db()
    task_status_flags.clear()
    db = SessionLocal()
    try:
        # 进程重启后旧后台线程不可能仍存活，避免数据库遗留永久 running 状态。
        db.query(Task).filter(Task.status == "running").update(
            {"status": "stopped"},
            synchronize_session=False,
        )
        db.commit()
    finally:
        db.close()
    if api_magic.store.busy():
        api_magic.dispatcher.start()
    if api_wechat.enabled():
        api_wechat.assistant.startup()
    print("📦 数据库与 SAEA 引擎初始化完成")


@app.on_event("shutdown")
def stop_wechat_assistant():
    api_magic.dispatcher.stop()
    api_wechat.assistant.shutdown()


@app.get("/api/env_info")  # 如果你用的是 router，这里就是 @router.get
async def get_system_env_info():
    try:
        # 1. 侦测 Python 环境
        py_version = sys.version.split(' ')[0]
        is_conda = os.path.exists(os.path.join(sys.prefix, 'conda-meta')) or "conda" in sys.version.lower()
        env_type = "Desktop Embedded" if is_desktop_mode() else ("Conda" if is_conda else "Native")

        # 2. 侦测可选组件（PyTorch / 本地 Embedding）
        addons = await asyncio.to_thread(get_addons_status)
        pt = addons["pytorch"]
        if pt["installed"]:
            if not pt["enabled"]:
                torch_info = f"{pt['version']} (Disabled)"
            elif pt["cuda"]:
                torch_info = f"{pt['version']} (CUDA)"
            else:
                clean_version = pt["version"].split('+')[0]
                torch_info = f"{clean_version}+cpu (CPU Only)"
        else:
            torch_info = "Not Installed"

        emb = addons["embedding"]
        if emb["ready"]:
            embedding_info = "Ready (Qwen3-Embedding)"
        elif not emb["enabled"]:
            embedding_info = "Disabled"
        elif emb["installed"]:
            embedding_info = "KB Missing"
        else:
            embedding_info = "Not Installed"

        # 3. 侦测 CST 版本（与真实 CST 探针与设置页共享单一事实源）
        probe = await get_cst_probe(force=False)
        cst_info = probe.get("version") or "CST Studio Suite (Unknown)"
        if cst_info == "CST Studio Suite (Unknown)":
            for key, value in os.environ.items():
                if "CST" in key.upper() or "CST" in value.upper():
                    match = re.search(r'(?:CST Studio Suite|CST).*?(\d{4})', value, re.IGNORECASE)
                    if not match:
                        match = re.search(r'(?:CST Studio Suite|CST).*?(\d{4})', key, re.IGNORECASE)
                    if match:
                        cst_info = f"CST Studio Suite {match.group(1)} (AMD64)"
                        break

        return {
            "status": "success",
            "data": {
                "python": f"{py_version} ({env_type})",
                "pytorch": torch_info,
                "embedding": embedding_info,
                "cst": cst_info,
                "mode": "desktop" if is_desktop_mode() else ("production" if IS_PRODUCTION_MODE else "development"),
                "data_dir": str(get_data_dir()),
            }
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}
def get_config_filename(cst_path: str, config_type: Optional[str] = None):
    """根据路径生成唯一且固定的配置文件名，并存入专属文件夹"""
    # 如果 configs 文件夹不存在，系统自动帮你建一个
    if not os.path.exists(CONFIG_DIR):
        os.makedirs(CONFIG_DIR)

    if not cst_path:
        return os.path.join(CONFIG_DIR, "conf_unknown.json")

    norm_path = os.path.normpath(cst_path.strip()).lower()
    normalized_type = (config_type or "").strip().lower()
    hash_source = f"{norm_path}|{normalized_type}" if normalized_type else norm_path
    path_hash = hashlib.md5(hash_source.encode('utf-8')).hexdigest()
    pure_name = os.path.splitext(os.path.basename(cst_path))[0]

    # 拼装文件名
    filename = f"conf_{pure_name}_{path_hash[:8]}.json"

    # 返回带 configs 文件夹前缀的绝对路径
    return os.path.join(CONFIG_DIR, filename)

@app.post("/api/save_config")
async def api_save_config(config: Dict[str, Any]):
    """保存优化或扫参页面的动态配置，不丢弃业务专属字段。"""
    try:
        cst_path = str(config.get("cstPath", "")).strip()
        if not cst_path:
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": "cstPath 不能为空"},
            )

        config_dict = dict(config)
        try:
            revision = await asyncio.to_thread(check_project_revision, config_dict)
        except (ValueError, OSError) as exc:
            return JSONResponse(status_code=409, content={"status": "error", "message": str(exc)})
        config_dict.pop("_savedProjectRevision", None)
        if revision and not config_dict.get("projectRevision"):
            config_dict["_savedProjectRevision"] = revision
        filename = get_config_filename(cst_path, config_dict.get("configType"))
        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(config_dict, f, indent=4, ensure_ascii=False)
        return {"status": "success", "message": f"配置已保存至 {filename}", "projectRevision": revision}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

class LoadConfigRequest(BaseModel):
    cstPath: str
    configType: Optional[str] = None


def _monitor_config(config):
    """仅回显本次受理的编辑字段，避免在恢复响应重复发送归档样本与模型数据。"""
    return {key: config[key] for key in ("taskName", "algo", "cstPath", "env", "paramsList", "targetsList",
                                        "projectRevision", "projectParameterStamp") if key in config}


@app.get("/api/get_task_data/{task_id}")
async def get_task_data(task_id: str, include_waveforms: bool = True):
    """供前端刷新页面时，一键恢复所有历史数据（动态 JSON 版）"""
    from collections import Counter
    from engine.api_data_center import task_waveforms, task_magic_review
    from engine.result_readings import display_metrics

    db = SessionLocal()
    try:
        begin_read_snapshot(db)
        task = db.query(Task).filter(Task.id == task_id).first()
        if not task:
            return {"status": "error", "message": "任务不存在"}

        # 1. 提取所有个体的散点数据 (修复核心：填补缺失的 scatter_data)
        inds = db.query(Individual).filter(Individual.task_id == task_id).all()
        waves = task_waveforms(db, task_id, inds, include_payload=include_waveforms)

        cfg = task.config_json if isinstance(task.config_json, dict) else {}
        read_cfg = (cfg.get("online") or {}) if task_id.startswith("nn_") else cfg
        scatter_data = [{
            "id": ind.id,
            "gen": ind.gen_index,
            "ind": ind.ind_index,
            "score": ind.score,
            "metrics": display_metrics(read_cfg, ind.metrics_json),
            "params": ind.params_json or {},
            "has_waveform": ind.id in waves,
            "is_valid": ind.is_valid,
        } for ind in inds]

        #  2. 按需提取波形池数据；轻量历史恢复时保持为空。
        all_data_pool = {}
        if include_waveforms:
            counts = Counter((ind.gen_index, ind.ind_index) for ind in inds)
            for ind in inds:
                position = (ind.gen_index, ind.ind_index)
                # Old clients key this pool by position. A duplicated position is only
                # addressable through the individual-ID endpoint.
                if counts[position] == 1:
                    all_data_pool.setdefault(str(ind.gen_index), {})[str(ind.ind_index)] = {
                        **waves.get(ind.id, {}), "params": ind.params_json or {},
                    }

        algo = (task.config_json or {}).get("algo", {})
        cold_bo = algo.get("type") in COLD_BO_TYPES

        # 3. 提取收敛趋势数据 (动态多目标自适应)
        gens = db.query(Generation).filter(Generation.task_id == task_id).order_by(Generation.gen_index).all()
        trend_data = {"axis": [g.gen_index for g in gens]}

        # 根据配置 JSON 动态初始化目标的空列表 (如 "效率": [], "频率": [])
        targets = []
        if task.config_json and "targetsList" in task.config_json:
            targets = [t["name"] for t in task.config_json["targetsList"]]

        for t_name in targets:
            trend_data[t_name] = []

        # 遍历代数，将对应的指标填入
        for g in gens:
            metrics = display_metrics(read_cfg, g.best_metrics_json)
            for t_name in targets:
                trend_data[t_name].append(metrics.get(t_name))

        # 提取总代数兜底
        total_gen = 50
        if algo:
            total_gen = algo.get("nGen", 50)
        if cold_bo:
            total_gen = len(gens) if task.status == "completed" else task.config_json.get("bo_total_calls", total_gen)

        return {
            "status": "success",
            "config_json": task.config_json,
            "total_gen": getattr(task, "total_gen", total_gen),
            "scatter_data": scatter_data,
            "trend_data": trend_data,
            "all_data_pool": all_data_pool,
            "magic_review": task_magic_review(db, task),
        }
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"status": "error", "message": f"后端解析数据异常: {str(e)}"}
    finally:
        db.close()

@app.post("/api/load_config")
async def api_load_config(req: LoadConfigRequest):
    """优先加载业务类型专属配置，并兼容旧版仅按路径保存的文件。"""
    filenames = [get_config_filename(req.cstPath, req.configType)]
    if req.configType:
        filenames.append(get_config_filename(req.cstPath))

    for filename in filenames:
        if not os.path.exists(filename):
            continue
        try:
            with open(filename, 'r', encoding='utf-8') as f:
                saved_config = json.load(f)
            saved_path = saved_config.get("cstPath")
            if saved_path and os.path.normcase(os.path.abspath(saved_path)) != os.path.normcase(os.path.abspath(req.cstPath)):
                continue
            if req.configType and saved_config.get("configType") not in (None, req.configType):
                continue
            revision = await asyncio.to_thread(project_revision, req.cstPath)
            saved = saved_config.pop("_savedProjectRevision", None) or saved_config.get("projectRevision")
            if saved and revision != saved:
                return {"status": "project_changed", "projectRevision": revision,
                        "message": "当前工程内容已变化，已跳过旧配置。请重新读取变量并核对目标。"}
            return {"status": "success", "config": saved_config, "projectRevision": revision,
                    "legacyConfig": bool(revision and not saved)}
        except Exception as e:
            return {"status": "error", "message": f"读取损坏: {str(e)}"}
    try:
        revision = await asyncio.to_thread(project_revision, req.cstPath)
    except (ValueError, OSError) as exc:
        return {"status": "error", "message": str(exc)}
    return {"status": "not_found", "message": "未找到历史配置", "projectRevision": revision}
# ==========================================
# 2. WebSocket 连接管理器 (实时通信枢纽)
# ==========================================
class _RunPublisher:
    """The worker keeps this publisher for its own run, including queued sends."""
    def __init__(self, manager):
        self.manager = manager

    async def send_to_task(self, message: str, task_id: str):
        await self.manager.send_to_task(message, task_id, publisher=self)


class ConnectionManager:
    def __init__(self):
        # 字典结构: {"sim_12345": [ws1, ws2], "sim_67890": [ws3]}
        self.active_connections: dict[str, list[WebSocket]] = {}
        self.pending_terminal_messages: dict[str, str] = {}
        self._publishers = WeakValueDictionary()

    def begin_run(self, task_id: str):
        self.pending_terminal_messages.pop(task_id, None)
        publisher = _RunPublisher(self)
        self._publishers[task_id] = publisher
        return publisher

    async def connect(self, websocket: WebSocket, task_id: str):
        await websocket.accept()
        if task_id not in self.active_connections:
            self.active_connections[task_id] = []
        self.active_connections[task_id].append(websocket)
        pending_message = self.pending_terminal_messages.get(task_id)
        if pending_message:
            try:
                await websocket.send_text(pending_message)
            except (Exception, asyncio.CancelledError):
                self.disconnect(websocket, task_id)
                raise
            if (websocket in self.active_connections.get(task_id, ())
                    and self.pending_terminal_messages.get(task_id) is pending_message):
                self.pending_terminal_messages.pop(task_id)

    def disconnect(self, websocket: WebSocket, task_id: str):
        if task_id in self.active_connections:
            if websocket in self.active_connections[task_id]:
                self.active_connections[task_id].remove(websocket)
            # 如果房间里没前端了，就把房间销毁防内存泄漏
            if not self.active_connections[task_id]:
                del self.active_connections[task_id]

    async def send_to_task(self, message: str, task_id: str, publisher=None):
        """精准推送：只发给订阅了当前 task_id 的浏览器网页"""
        if publisher is not None and self._publishers.get(task_id) is not publisher:
            return
        try:
            message_type = json.loads(message).get("type")
        except (TypeError, ValueError, AttributeError):
            message_type = None
        terminal = message_type in {"error", "finish", "stopped"}
        if terminal:
            # A reconnect can replay immediately while a slow old subscriber is still sending.
            self.pending_terminal_messages[task_id] = message
        delivered = False
        attempted = set()
        while True:
            connections = [ws for ws in self.active_connections.get(task_id, ()) if ws not in attempted]
            if not connections:
                break
            for connection in connections:
                if publisher is not None and self._publishers.get(task_id) is not publisher:
                    return
                attempted.add(connection)
                try:
                    await connection.send_text(message)
                    if connection in self.active_connections.get(task_id, ()):
                        delivered = True
                except Exception as e:
                    self.disconnect(connection, task_id)
                    print(f"WS 发送异常 [任务 {task_id}]: {e}")

            # New subscribers obtain a terminal frame in connect(); ordinary live
            # messages can be handed directly to peers that joined during this send.
            if terminal:
                break
        if terminal and delivered and self.pending_terminal_messages.get(task_id) is message:
            self.pending_terminal_messages.pop(task_id)


# 实例化全局管理器
manager = ConnectionManager()

class CstPathRequest(BaseModel):
    cstPath: str

@app.get("/api/get_running_task")
def get_running_task():
    """新增：供前端刷新重连使用，检查是否有正在运行的后台任务"""
    task_id = get_running_task_id()
    if task_id:
        # A worker can acknowledge pause while the SQL queries are running.
        control = _control_status(task_id)
        summary = _running_task_summary(task_id)
        updated = _control_status(task_id)
        if updated != control:
            control = updated
            summary = _running_task_summary(task_id)
        if get_running_task_id() != task_id:
            return {"status": "none"}
        return {
            "status": "success",
            "task_id": task_id,
            # 顶栏胶囊显示用的任务名、工程路径和进度：任务自己的页面不在前台时靠它更新
            **summary,
            **get_nn_task_metadata(task_id),
            **control,
        }
    return {"status": "none"}


def _control_status(task_id: str) -> dict:
    """Report the request and worker acknowledgement separately for reconnecting clients."""
    requested = (ARCHIVE_ROOT / task_id / "pause_requested").is_file() and not _pause_rejection(task_id)
    waiting = worker_is_paused(task_id)
    status = task_status_flags.get(task_id)
    if status != "running":
        requested = waiting = False
    if waiting:
        phase = "paused" if requested else "resuming"
    else:
        phase = "pending" if requested else "none"
    return {"task_status": status, "pause_requested": requested, "paused": waiting, "pause_state": phase}


def _running_task_summary(task_id: str) -> dict:
    """任务库里记着的任务名、工程路径和进度；读不到（没有记录、数据库出错）就给空的，不影响其余字段。"""
    db = SessionLocal()
    try:
        return home_summary.running_task(db, task_id) or {}
    except Exception as e:
        print(f"读取运行中任务 {task_id} 的信息失败: {e}")
        return {}
    finally:
        db.close()


@app.post("/api/stop_optimization/{task_id}")
async def stop_optimization(task_id: str):
    """前端调用此接口强制停止指定任务"""
    if task_status_flags.get(task_id) == "publishing":
        return {"status": "error", "task_status": "publishing", "message": "微调模型已进入发布阶段，不能再停止"}
    if task_status_flags.get(task_id) == "running":
        # stopping 仍属于占用态，直到后台线程中止当前这次求解、收尾并确认退出。
        task_status_flags[task_id] = "stopping"
        return {"status": "success", "task_status": "stopping", "message": "已提交终止请求，正在等待后台任务停止并完成收尾"}
    if task_status_flags.get(task_id) == "stopping":
        return {"status": "success", "task_status": "stopping", "message": "终止指令已发送，正在等待底层安全退出"}
    # 任务不在运行队列（可能已完成/已停止/后端重启清理）：不返回 404，
    # 与旧版行为对齐，避免前端把"任务已结束"误报成"后端连接异常"
    return {"status": "success", "message": "任务不在运行队列，可能已结束或已被清理"}


# ==========================================
# 软暂停（点间隙等待，CST 保持打开，Agent 可实时调参）
# ==========================================
# 暂停标记的路径和引擎里是同一个（engine/task_bo.py 的 ARCHIVE_ROOT）

def _pause_rejection(task_id: str) -> str:
    status = task_status_flags.get(task_id)
    if status == "stopping":
        return "任务正在停止，无法更改暂停请求"
    if status != "running":
        return "任务不在运行中"
    if not task_id.startswith("sim_"):
        return "此任务不支持软暂停"
    try:
        with SessionLocal() as db:
            task = db.get(Task, task_id)
            if task is None or task.status != "running":
                return "任务不在运行中"
            config = task.config_json
            algo = config.get("algo") if isinstance(config, dict) else None
            if not isinstance(algo, dict) or algo.get("type") not in COLD_BO_TYPES:
                return "此任务不支持软暂停"
    except SQLAlchemyError:
        logging.getLogger(__name__).exception("读取任务暂停状态失败：%s", task_id)
        return "无法读取任务状态，请稍后重试"
    return ""


@app.post("/api/pause_optimization/{task_id}")
async def pause_optimization(task_id: str):
    """请求软暂停：当前 CST 点算完后暂停，等用户在页面上点“继续运行”后恢复。"""
    reason = _pause_rejection(task_id)
    if reason:
        return {"status": "error", "message": reason}
    pause_file = ARCHIVE_ROOT / task_id / "pause_requested"
    pause_file.parent.mkdir(parents=True, exist_ok=True)
    pause_file.write_text("paused", encoding="utf-8")
    # A worker can finish and clean its archive while this request is reading the task.
    if task_status_flags.get(task_id) != "running":
        pause_file.unlink(missing_ok=True)
        return {"status": "error", "message": "任务已进入收尾，暂停请求已撤销"}
    return {"status": "success", "message": "暂停指令已发送，当前点算完后进入等待状态", **_control_status(task_id)}


@app.post("/api/resume_pause/{task_id}")
async def resume_pause(task_id: str):
    """移除暂停请求，实际离开等待状态由工作线程报告。"""
    reason = _pause_rejection(task_id)
    if reason:
        return {"status": "error", "message": reason}
    pause_file = ARCHIVE_ROOT / task_id / "pause_requested"
    try:
        pause_file.unlink()
    except FileNotFoundError:
        return {"status": "success", "message": "当前没有暂停请求", **_control_status(task_id)}
    return {"status": "success", "message": "已撤销暂停请求", **_control_status(task_id)}

@app.post("/api/parse_cst_params")
async def api_parse_cst_params(req: CstPathRequest):
    """供前端调用的提取变量接口"""
    from engine.cst_wrapper import parse_cst_parameters
    from engine.tube_describe import parameter_role_hints
    try:
        revision = await asyncio.to_thread(project_revision, req.cstPath)
        params = await asyncio.to_thread(parse_cst_parameters, req.cstPath)
        hints = await asyncio.to_thread(parameter_role_hints, req.cstPath, params) if params else []
        if revision != await asyncio.to_thread(project_revision, req.cstPath):
            raise ValueError("读取期间工程发生变化，请重新读取变量")
    except (OSError, ValueError) as exc:
        return {"status": "error", "message": str(exc)}
    if params:
        from engine.project_evidence import parameter_stamp
        return {"status": "success", "params": params, "projectRevision": revision, "roleHints": hints,
                "projectParameterStamp": parameter_stamp(req.cstPath, params)}
    else:
        return {"status": "error", "message": "未找到有效变量或目录不存在"}


@app.get("/api/browse_cst")
def browse_cst_file():
    """
    唤起 Windows 原生资源管理器，获取 .cst 文件绝对路径（延迟加载 tkinter，兼容无 Tk 嵌入式 Python）
    """
    return _open_tk_dialog(
        "file",
        title="请选择 CST 项目文件",
        filetypes=[("CST Studio Files", "*.cst"), ("All Files", "*.*")],
    )


# ==========================================
# 3. HTTP 路由: 任务控制与状态
# ==========================================
def _probe_cst():
    result = _run_cst_probe_sync()
    _cst_probe.update(
        version=result.get("version") or _cst_probe.get("version", ""),
        python_path=result.get("python_path") or "",
        install_dir=result.get("install_dir") or "",
    )
    return bool(result.get("alive")), str(result.get("detail") or "")


# 轮询时最多等探测这么久；用户点了“重新检测”时多等一会儿，也要等到一个真结论
CST_PROBE_TIMEOUT = 2.0
CST_RECHECK_TIMEOUT = 15.0


@app.get("/api/health")
async def health_check(force: int = 0):
    """健康检查：这个接口能应答就是后台在线；CST 在线指任务启动时要做的那个导入能成。
    cst_alive 是 true / false；还没试出来（第一次导入超过 2 秒）是 null，前端保持上一次的显示。
    force=1 是用户点了“重新检测”：不用缓存里的结论，现在就真试一次，多等一会儿也要等到结果。"""
    forced = bool(force)
    if forced or time.monotonic() - _cst_probe["checked_at"] > CST_PROBE_EVERY:
        try:
            alive, detail = await asyncio.wait_for(
                asyncio.to_thread(_probe_cst),
                timeout=CST_RECHECK_TIMEOUT if forced else CST_PROBE_TIMEOUT,
            )
        except Exception:  # noqa: BLE001 这次没试出来：沿用上一次的结论，一次卡顿不等于离线
            alive, detail = _cst_probe["alive"], _cst_probe["detail"]
        _cst_probe.update(checked_at=time.monotonic(), alive=alive, detail=detail)
    return {
        "status": "ok",
        "cst_alive": _cst_probe["alive"],
        "cst_detail": _cst_probe["detail"],
        "cst_version": _cst_probe.get("version") or "",
    }


@app.get("/api/system_status")
def get_system_status():
    """实时读取当前服务器硬件占用 (真实探针)"""
    try:
        # interval=0.1 防止第一次获取为0，用极短的阻塞换取真实的瞬时 CPU 负载
        return {
            "status": "success",
            "cpu": psutil.cpu_percent(interval=0.1),
            "ram": psutil.virtual_memory().percent
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.get("/api/recent_tasks")
def get_recent_tasks(
    task_type: str = Query("all", description="任务类型: all, opt, sweep 或 nn"),
    days: int = Query(0, description="只看最近几天；0 表示不限时间"),
    limit: int = Query(5, description="最多几条；0 表示不限条数"),
):
    """从数据库读取任务及其真实进度。首页要最近 7 天的全部（days=7&limit=0）；别的页面不带参数，还是最新的 5 个。
    时间窗口里一个任务都没有时退回给最新的 5 个，返回里 fallback 为 true。"""
    db = SessionLocal()
    try:
        begin_read_snapshot(db)
        return {"status": "success", **home_summary.recent_tasks(db, task_type, days, limit)}
    except Exception as e:
        return {"status": "error", "message": str(e)}
    finally:
        db.close()


@app.get("/api/tube_records")
def get_tube_records():
    """这根管子的纪录：最近一个任务那根管子上，混合 BO 的达标点里最高的效率和最大的功率（首页用）。"""
    db = SessionLocal()
    try:
        begin_read_snapshot(db)
        return {"status": "success", **home_summary.tube_records(db)}
    except Exception as e:
        return {"status": "error", "message": str(e)}
    finally:
        db.close()


@app.post("/api/start_sweep")
@guard_task_start
async def start_sweep(config: Dict[str, Any], background_tasks: BackgroundTasks):
    """
    接收前端发来的配置，准备启动网格化扫参引擎
    """
    try:
        if not isinstance(config.get("cstPath"), str) or not config["cstPath"].strip():
            return JSONResponse(
                status_code=422,
                content={"status": "error", "message": "CST 项目路径不能为空"},
            )
        try:
            from engine.task_sweep import validate_sweep_config
            validate_sweep_config(config)
            from engine.cst_wrapper import validate_project_parameters
            await asyncio.to_thread(validate_project_parameters, config)
            config["projectRevision"] = await asyncio.to_thread(check_project_revision, config)
        except (ValueError, TypeError, OSError) as exc:
            return JSONResponse(status_code=422, content={"status": "error", "message": str(exc)})

        running_task_id = get_running_task_id()
        if running_task_id:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "error",
                    "message": f"任务 {running_task_id} 仍在运行，请先停止并等待其安全退出",
                    "task_id": running_task_id,
                },
            )

        # 获取当前事件循环
        loop = asyncio.get_running_loop()

        # 生成唯一的扫参任务 ID
        task_id = f"sweep_{uuid.uuid4().hex[:12]}"

        # 提前在数据库中建立 Task 档案
        db = SessionLocal()
        try:
            new_task = Task(
                id=task_id,
                name=config.get('taskName', 'Unnamed_Sweep'),
                cst_path=config.get('cstPath', ''),
                config_json={**config, "task_type": "sweep"},  # 打上 sweep 烙印
                status="running"
            )
            db.add(new_task)
            db.commit()
        except Exception as db_e:
            db.rollback()
            print(f"创建扫参任务记录失败: {db_e}")
            return Response(status_code=500, content=f"Database error: {str(db_e)}")
        finally:
            db.close()

        # 更新全局状态字典
        task_status_flags[task_id] = "running"
        print(f"收到扫参任务: {config.get('taskName')} | 分配 ID: {task_id}")

        # 投递到后台异步执行，绝不阻塞当前 HTTP 响应
        background_tasks.add_task(partial(run_guarded, run_sweep_task), task_id, config, manager, loop, task_status_flags)

        return {"status": "success", "task_id": task_id, "message": "网格扫参引擎已成功启动..."}
    except Exception as e:
        return Response(status_code=500, content=f"Failed to start sweep task: {str(e)}")


@app.post("/api/precheck")
def precheck_config(config: OptimizationConfig):
    """开跑前的物理体检（混合 BO、大模型助手开着时，前端在点“启动”之后、建任务之前调）：大模型认参数的物理角色，
    脚本算上下界的次序、电压范围够不够得着工作比窗口、基准值贴不贴边。只报告：不建任务、不仿真、不改配置。
    没跑成时 state 是 unavailable、原因在 reason 里，前端照常启动。"""
    empty = {"state": "unavailable", "roles": [], "findings": [], "notes": []}
    try:
        config_dict = config.model_dump()
        llm_cfg = (config_dict["algo"].get("bo") or {}).get("llmAssist") or {}
        if config.algo.type not in COLD_BO_TYPES:
            return {"status": "success", "precheck": {**empty, "reason": "只有混合 BO 做体检"}}
        if not llm_cfg.get("enabled") or not llm_cfg.get("precheck", True):
            return {"status": "success", "precheck": {**empty, "reason": "大模型助手或开跑前体检没有打开"}}
        config_dict["projectRevision"] = check_project_revision(config_dict)
        report = run_precheck(config_dict, advisor=precheck_advisor(config.cstPath, ARCHIVE_ROOT), run_root=ARCHIVE_ROOT)
        return {"status": "success", "precheck": report}
    except Exception as exc:
        logging.getLogger(__name__).exception("开跑前体检出错")
        return {"status": "success", "precheck": {**empty, "reason": f"体检出错：{exc}"}}


@app.post("/api/bo/preview")
def preview_bo(request: BoPreviewRequest):
    """只读核对逐点 BO 的工程、预算和历史准入，不占用任务名额。"""
    with SessionLocal() as db:
        return bo_planning.preview_bo(request.config, request.maxCalls, db=db, run_root=ARCHIVE_ROOT,
                                     sample_result=request.sampleResult)


@app.post("/api/start_optimization")
@guard_task_start
async def start_optimization(config: OptimizationConfig, background_tasks: BackgroundTasks):
    """
    接收前端发来的配置，准备启动 SAEA 算法引擎
    """
    try:
        try:
            bo_planning.validate_request(config)
        except ValueError as exc:
            return JSONResponse(status_code=422, content={"status": "error", "message": str(exc)})

        running_task_id = get_running_task_id()
        if running_task_id:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "error",
                    "message": f"任务 {running_task_id} 仍在运行，请先停止并等待其安全退出",
                    "task_id": running_task_id,
                },
            )

        # 获取当前事件循环
        loop = asyncio.get_running_loop()

        # 将 Pydantic 对象转换为字典
        config_dict = config.model_dump()
        cold_bo = config.algo.type in COLD_BO_TYPES
        try:
            from engine.cst_wrapper import validate_project_parameters
            await asyncio.to_thread(validate_project_parameters, config_dict)
            config_dict["projectRevision"] = await asyncio.to_thread(check_project_revision, config_dict)
        except (ValueError, OSError) as exc:
            return JSONResponse(status_code=409, content={"status": "error", "message": str(exc)})
        if config.algo.type == "BO":
            try:
                validate_cst_targets(config_dict["targetsList"])
                names = [p.name.strip() for p in config.paramsList]
                if not all(names) or len(names) != len(set(names)):
                    raise ValueError("CST 参数名称必须非空且唯一")
                for p in config.paramsList:
                    if p.opt:
                        if required_number(p.min, p.name + "下限") >= required_number(p.max, p.name + "上限"):
                            raise ValueError(f"{p.name} 下限必须小于上限")
                    else:
                        required_number(p.val, p.name)
                if not any(t.get("mode") != "display_only" for t in config.targetsList):
                    raise ValueError("批次 BO 至少需要一个计分目标")
                for t in config.targetsList:
                    if t.get("mode", "maximize") not in {"maximize", "minimize", "target", "display_only"}:
                        raise ValueError(f"{t['name']} 的目标模式无效")
                    if t.get("mode") != "display_only" and (not (t.get("path") or "").strip()
                            or required_number(t.get("reference_scale", 1), "参考尺度") <= 0
                            or required_number(t.get("weight", 1), "权重") < 0):
                        raise ValueError(f"{t['name']} 需填结果路径、正参考尺度及非负权重")
                from engine.task_reuse import batch_dataset_history
                with SessionLocal() as db:
                    observations = batch_dataset_history(config_dict, db)
                if observations:
                    config_dict["bo_imports"] = observations
            except (TypeError, ValueError, AttributeError) as exc:
                return JSONResponse(status_code=422, content={"status": "error", "message": str(exc)})
        if cold_bo:
            try:
                await asyncio.to_thread(bo_planning.prepare_start, config_dict,
                                        factory=SessionLocal, run_root=ARCHIVE_ROOT)
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError) as exc:
                return JSONResponse(status_code=422, content={"status": "error", "message": str(exc)})
        runner = run_cold_bo_task if cold_bo else run_optimization_task
        # Keep diagnostic evidence out of the precheck hash and the solver input.
        stored_config = config_dict.copy()
        if cold_bo or config.algo.type == "BO":
            try:
                await asyncio.to_thread(record_evidence, stored_config)
            except (ValueError, OSError) as exc:
                return JSONResponse(status_code=409, content={"status": "error", "message": str(exc)})

        # 生成唯一任务 ID
        task_id = f"sim_{uuid.uuid4().hex[:12]}"

        # 核心修复：必须在此处提前建立 Task 档案！
        db = SessionLocal()
        try:
            new_task = Task(
                id=task_id,
                name=config.taskName,
                cst_path=config.cstPath,
                config_json=stored_config,
                status="running"
            )
            db.add(new_task)
            db.commit()
        except Exception as db_e:
            db.rollback()
            print(f"创建任务记录失败: {db_e}")
            return Response(status_code=500, content=f"Database error: {str(db_e)}")
        finally:
            db.close()

        task_status_flags[task_id] = "running"
        print(f"收到优化任务: {config.taskName} | 分配 ID: {task_id}")

        # 将核心计算任务扔给后台执行
        background_tasks.add_task(partial(run_guarded, runner), task_id, config_dict, manager.begin_run(task_id), loop, task_status_flags)

        return {"status": "success", "task_id": task_id, "message": "引擎指令已下发...",
                "total_gen": config_dict.get("bo_total_calls", config.algo.nGen)}
    except Exception as e:
        return Response(status_code=500, content=f"Failed to start task: {str(e)}")


class BaselineCorrection(BaseModel):
    """恢复基准时只允许修正未能提取的路径，不接受整份配置。"""
    model_config = {"extra": "forbid"}
    paths: Dict[str, str]


@app.get("/api/bo/baseline_review/{task_id}")
def baseline_review(task_id: str):
    with SessionLocal() as db:
        row = db.get(Checkpoint, task_id)
        task = db.get(Task, task_id)
        review = None
        if task and row and not row.finished and task.status != "running" and row.algo_type in COLD_BO_TYPES:
            review = bo_first_run.describe(task.config_json, row.state_json, task_id, ARCHIVE_ROOT)
    return {"status": "ok", "baseline_review": review}


@app.post("/api/resume_optimization/{task_id}")
@guard_task_start
async def resume_optimization(task_id: str, background_tasks: BackgroundTasks,
                              correction: Optional[BaselineCorrection] = None):
    """
    断点续跑入口：用原始 task_id 重新拉起优化，自动从 checkpoint 恢复
    """
    db = None
    try:
        running_task_id = get_running_task_id(exclude_task_id=task_id)
        if running_task_id:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "error",
                    "message": f"任务 {running_task_id} 仍在运行，请先停止并等待其安全退出",
                    "task_id": running_task_id,
                },
            )

        loop = asyncio.get_running_loop()

        # 1. 校验 checkpoint 是否存在
        try:
            ckpt = load_checkpoint(task_id)
        except RuntimeError as exc:
            return JSONResponse(status_code=409, content={"status": "error", "message": str(exc)})
        if not ckpt:
            return Response(status_code=404, content="无可恢复的断点")

        # 2. 从 DB 读回原始任务
        db = SessionLocal()
        task = db.query(Task).filter(Task.id == task_id).first()
        if not task:
            return Response(status_code=404, content="任务不存在")

        # 3. 重置状态
        if runner_active(task_id) or task.status in {"running", "stopping", "completed"} or task_status_flags.get(task_id) in {"running", "stopping"}:
            return JSONResponse(status_code=409, content={"status": "error", "message": "运行中、正在停止或已完成的任务不能从断点续跑"})

        config_dict = task.config_json
        task_name = task.name
        try:
            kind = config_dict["algo"]["type"]
            if ckpt.get("algo_type") != kind:
                raise ValueError("断点的算法与原任务不一致，已保留历史记录")
            if kind in COLD_BO_TYPES:
                validate_cst_targets(config_dict["targetsList"])
                validate_resume(ColdBO(config_dict), ckpt)
            else:
                from engine.task_saea import validate_ga_checkpoint
                validate_ga_checkpoint(config_dict, ckpt, db, task_id)
            resume_revision = await asyncio.to_thread(check_resume_project, config_dict, ckpt, task_id,
                                                      ARCHIVE_ROOT if kind in COLD_BO_TYPES else None)
            waiting = kind in COLD_BO_TYPES and (ckpt.get("bo_state") or {}).get("baseline_review")
            if waiting:
                if correction is None:
                    raise ValueError(waiting["message"])
                config_dict, raw = await asyncio.to_thread(
                    bo_first_run.recheck, config_dict, ckpt, task_id, ARCHIVE_ROOT, correction.paths)
                repair_baseline(db, task, ckpt, config_dict, raw)
            elif correction is not None:
                raise ValueError("此任务没有待修正的基准结果，无法修改路径")
        except (TypeError, ValueError, KeyError, AttributeError, OSError) as exc:
            return JSONResponse(status_code=409, content={"status": "error", "message": str(exc)})
        changed = db.query(Task).filter(Task.id == task_id, Task.status == task.status).update({"status": "running"})
        if changed != 1:
            db.rollback()
            return JSONResponse(status_code=409, content={"status": "error", "message": "任务已删除或状态已改变，请刷新"})
        db.commit()

        # 4. 用同一个 task_id 重新拉起（load_checkpoint 会匹配）
        task_status_flags[task_id] = "running"
        print(f"恢复优化任务: {task_name} | ID: {task_id} | 从 gen={ckpt['gen']+1} 继续")

        runner = run_cold_bo_task if ckpt["algo_type"] in COLD_BO_TYPES else run_optimization_task
        background_tasks.add_task(partial(run_guarded, runner), task_id, config_dict, manager.begin_run(task_id), loop, task_status_flags,
                                  resume_revision=resume_revision, previous_owner=ckpt.get("work_owner"))

        # 逐点选点的 BO 按点号说，按批的 GA / PSO 按代说（断点里记的是已经做完几个，接着跑的是下一个）
        unit = "点" if ckpt["algo_type"] in COLD_BO_TYPES else "代"
        return {
            "status": "success",
            "task_id": task_id,
            "task_name": task_name,
            "config_json": _monitor_config(config_dict),
            "resume_gen": ckpt["gen"] + 1,
            "message": f"任务 [{task_name}] 已从第 {ckpt['gen']+1} {unit}恢复运行"
        }
    except Exception as e:
        return Response(status_code=500, content=f"恢复失败: {str(e)}")
    finally:
        if db is not None:
            db.close()


# ==========================================
# 已完成任务追加点数或代数（见 engine/task_extend.py）
# ==========================================
class ExtendRequest(BaseModel):
    """追加多少：正整数。逐点任务是点数，按批的任务是代数。"""
    extra: int = Field(gt=0, le=1000)


def _extend_targets(task_id: str, plan_out=None):
    """这个任务的记录与配置。任务不存在返回 (None, None)。"""
    db = SessionLocal()
    try:
        task = db.get(Task, task_id)
        if not task:
            return None, None
        info = task_extend.availability(db, task, plan_out=plan_out)
        if api_magic.store.busy(db, task_id):
            info.update(extendable=False, reason="该任务还有待完成的 MAGIC 复核，请结束或取消后追加")
        return info, task
    finally:
        db.close()


@app.get("/api/extend_optimization/{task_id}")
@guard_task_start
def extend_availability(task_id: str):
    """已完成任务能不能追加、按什么单位、原预算与已完成多少、接着算是精确恢复还是安全继承。只读。"""
    report, task = _extend_targets(task_id)
    if task is None:
        return JSONResponse(status_code=404, content={"status": "error", "message": "任务不存在"})
    return report


@app.post("/api/extend_optimization/{task_id}")
@guard_task_start
async def extend_optimization(task_id: str, request: ExtendRequest, background_tasks: BackgroundTasks):
    """给跑完的任务追加点数或代数：改的是这个任务自己的预算，原记录一条不动，新的从第 N+1 个接着算。

    与断点续跑同一套生命周期：独占名额、沿用原任务 ID 和原配置、完成后重新写完成快照。"""
    try:
        inherited = {}
        report, task = _extend_targets(task_id, inherited)
        if task is None:
            return JSONResponse(status_code=404, content={"status": "error", "message": "任务不存在"})
        running_task_id = get_running_task_id(exclude_task_id=task_id)
        if running_task_id:
            return JSONResponse(status_code=409, content={
                "status": "error", "task_id": running_task_id,
                "message": f"任务 {running_task_id} 仍在运行，请先停止并等待其安全退出"})
        if not report["extendable"]:
            return JSONResponse(status_code=409, content={
                "status": "error", "task_id": task_id, "message": report["reason"] or "这个任务不能追加"})

        loop = asyncio.get_running_loop()
        extra = int(request.extra)
        config_dict = task_extend.extend_config(task.config_json, extra, resume=report["resume"],
                                                note=report["resume_note"], completed=report["completed"])
        kind = config_dict["algo"]["type"]
        cold_bo = kind in COLD_BO_TYPES
        if cold_bo:
            config_dict.update(inherited)
            config_dict["bo_prior_confirmations"] = report["confirmations"]
        try:
            validate_cst_targets(config_dict["targetsList"])
            if cold_bo:
                if not os.path.isfile(config_dict["cstPath"]) or not config_dict["cstPath"].lower().endswith(".cst"):
                    raise ValueError("请选择存在的 .cst 项目文件")
                policy = ColdBO(config_dict)
                # 追加的选点也要在固定精度网格里放得下：放不下就说清还差几个坐标
                policy.validate_grid_budget()
                if policy.reuse_report is not None:
                    config_dict["bo_reuse_plan"] = policy.reuse_report
                config_dict["bo_total_calls"] = policy.max_calls
                new_total = policy.max_calls
                # 仅已完成任务的显式追加允许增加锁定上限。
                bo = config_dict["algo"].get("bo") or {}
                if bo.get("maxCalls") is not None:
                    bo["maxCalls"] = max(bo["maxCalls"], policy.total_solves)
            else:
                new_total = task_extend.total_calls(config_dict, kind)
        except (TypeError, ValueError, KeyError) as exc:
            return JSONResponse(status_code=422, content={"status": "error", "message": str(exc)})

        ckpt = load_checkpoint(task_id) or {}
        try:
            resume_revision = await asyncio.to_thread(check_resume_project, config_dict, ckpt, task_id,
                                                      ARCHIVE_ROOT if cold_bo else None)
        except (TypeError, ValueError, KeyError, AttributeError, OSError) as exc:
            return JSONResponse(status_code=409, content={"status": "error", "message": str(exc)})

        with SessionLocal.begin() as db:
            changed = db.query(Task).filter(Task.id == task_id, Task.status == "completed").update(
                {"status": "running", "config_json": config_dict})
            if changed != 1:
                return JSONResponse(status_code=409, content={"status": "error", "message": "任务状态已改变，请刷新"})
            checkpoint = db.get(Checkpoint, task_id)
            if checkpoint is not None:
                checkpoint.finished = False
                if cold_bo:
                    envelope = checkpoint.state_json or {}
                    state = dict(envelope.get("bo_state") or {})
                    prior = state.pop("magic_review", None)
                    if prior is not None:
                        state["previous_magic_reviews"] = [*state.get("previous_magic_reviews", []), prior]
                        checkpoint.state_json = {**envelope, "bo_state": state}
        task_status_flags[task_id] = "running"
        print(f"追加优化任务: {task.name} | ID: {task_id} | 追加 {extra} {report['unit']}"
              f"（{report['budget']} → {config_dict['algo']['nGen']}）")
        runner = run_cold_bo_task if cold_bo else run_optimization_task
        background_tasks.add_task(partial(run_guarded, runner), task_id, config_dict, manager.begin_run(task_id), loop,
                                  task_status_flags, resume_revision=resume_revision, previous_owner=ckpt.get("work_owner"))
        return {
            "status": "success", "task_id": task_id, "task_name": task.name, "unit": report["unit"],
            "config_json": _monitor_config(config_dict),
            "added": extra, "budget": report["budget"], "new_budget": config_dict["algo"]["nGen"],
            "total": report["total"], "new_total": new_total, "resume": report["resume"],
            "resume_note": report["resume_note"],
            "message": (f"任务 [{task.name}] 已追加 {extra} {report['unit']}，"
                        f"从第 {report['completed'] + 1} {report['unit']}接着算"
                        + (f"（{report['resume_note']}）" if report["resume_note"] else "")),
        }
    except Exception as e:
        return Response(status_code=500, content=f"追加失败: {str(e)}")


# ==========================================
# AI Agent 对话接口（侧栏/命令面板共用）
# ==========================================
class LlmDiscussRequest(BaseModel):
    task_id: str
    message: str
    permission: str = "report_only"  # report_only / confirm_each / auto_adjust
    provider_id: Optional[str] = None
    model: Optional[str] = None
    thinking_effort: Optional[str] = None
    # 工作模式（12-12）：task = 只读快照，对着 task_ids 里选中的一个或几个任务；docs = 文档模式（上传的文档，选了任务也附上）。
    # 对话记在哪个键下由这里定：文档模式是固定的那条；只读快照按选中的任务（task_chat.conversation_key），不看 task_id
    mode: str = "task"
    task_ids: Optional[List[str]] = None

class LlmDiscussResponse(BaseModel):
    reply: str
    actions: List[dict] = []
    history_count: int = 0
    error: bool = False

def _round_compact_dict(raw, limit: int = 12):
    from engine.chat_context import snapshot_number
    if not isinstance(raw, dict):
        return {}
    out = {}
    for idx, (k, v) in enumerate(raw.items()):
        if idx >= limit:
            break
        if isinstance(v, float):
            out[str(k)] = snapshot_number(v)
        elif isinstance(v, (int, str, bool)) or v is None:
            out[str(k)] = v
    return out


def _build_task_chat_snapshot(db, task) -> dict:
    """Build a compact, factual read-only snapshot of a task for LLM discussion."""
    from engine.chat_context import _config, comparison_settings, rank_samples, snapshot_number, variable_params
    from engine.result_readings import display_metrics, review_links
    all_inds = (
        db.query(Individual)
        .filter_by(task_id=task.id)
        .order_by(Individual.id.asc())
        .all()
    )
    gen_count = db.query(Generation).filter_by(task_id=task.id).count()
    valid_inds = [ind for ind in all_inds if ind.is_valid]

    snapshot = {
        "任务 ID": task.id,
        "名称": task.name,
        "状态": task_status_flags.get(task.id, task.status),
        "已保存的样本数": len(all_inds),
        "有效样本数": len(valid_inds),
        "已保存的批次数": gen_count,
    }

    cfg = _config(task)
    algo_cfg = cfg.get("algo") if isinstance(cfg.get("algo"), dict) else {}
    sweep = task.id.startswith("sweep_")
    cold_bo = not sweep and algo_cfg.get("type") in COLD_BO_TYPES
    objective, minimize = home_summary.bo_objective(cfg) if cold_bo else (None, False)
    if cfg:
        params_cfg = variable_params(task)
        targets_cfg = cfg.get("targetsList") if isinstance(cfg.get("targetsList"), list) else []
        opt_params = [
            {
                "name": p.get("name"),
                "min": p.get("min"),
                "max": p.get("max"),
                "mode": "sweep" if sweep else "opt",
                "val": p.get("val"),
            }
            for p in params_cfg[:16]
            if isinstance(p, dict) and p.get("name")
        ]
        targets_summary = [
            {
                "name": t.get("name") or t.get("display"),
                "mode": t.get("extractMethod") if sweep else t.get("mode") or t.get("extractMethod"),
                **({"weight": t["weight"]} if not (cold_bo or sweep) and "weight" in t else {}),
                **({"outputUnit": t["outputUnit"]} if t.get("outputUnit") else {}),
                **({"target_val": t.get("target_val"), "tolerance": t.get("tolerance")}
                   if not sweep and t.get("mode") == "target" else {}),
                **({"constraints": t["constraints"]}
                   if not sweep and isinstance(t.get("constraints"), dict) else {}),
            }
            for t in targets_cfg[:8]
            if isinstance(t, dict)
        ]
        snapshot["算法与配置摘要"] = {
            "算法": "联合扫参" if sweep else algo_cfg.get("type") or cfg.get("optimizer") or "",
            **comparison_settings(task, cfg),
            "优化变量": opt_params,
            "目标指标": targets_summary,
        }
        if objective:
            snapshot["算法与配置摘要"].update({"主目标": objective, "优化方向": "最小化" if minimize else "最大化"})

    links = review_links(cfg, all_inds) if cold_bo else {}

    def sample(ind):
        metrics = display_metrics(cfg, ind.metrics_json)
        item = {
            "记录ID": ind.id,
            **links.get(ind.id, {}),
            "gen": ind.gen_index,
            "ind": ind.ind_index,
            "valid": bool(ind.is_valid),
            "params": _round_compact_dict(ind.params_json),
            "metrics": _round_compact_dict(metrics),
        }
        # BO 的内部 score 可能取了相反数，扫参的 score 是占位值。
        if cold_bo:
            item["主目标值"] = snapshot_number(metrics.get(objective)) if objective else None
            audit = metrics.get("_bo")
            if isinstance(audit, dict):
                item.update({"阶段": audit.get("phase"), "结果状态": audit.get("status")})
        elif not sweep:
            item["score"] = snapshot_number(ind.score)
        return item

    if links:
        snapshot["复核与历史来源"] = [{"点号": ind.gen_index, **links[ind.id]} for ind in all_inds if ind.id in links][-30:]
    ranked, _ = rank_samples(task, valid_inds)
    if ranked:
        snapshot["最优样本 Top 5"] = [sample(ind) for _, ind in ranked[:5]]
    if all_inds:
        snapshot["最近 5 条评估记录"] = [sample(ind) for ind in all_inds[-5:]]

    return snapshot


def _chat_mode(req: "LlmDiscussRequest") -> str:
    from engine import task_chat
    return req.mode if req.mode in task_chat.CHAT_MODES else "task"


def _chat_task_ids(req: "LlmDiscussRequest") -> List[str]:
    """这一问对着哪些任务：请求里的 task_ids，去重、保持次序，最多 chat_context.MAX_TASKS 个。
    没带 task_ids 的老请求退回 task_id（一个任务）；带了空的 task_ids 就是没选任务。"""
    from engine import chat_context
    raw = req.task_ids if req.task_ids is not None else [req.task_id]
    ids = list(dict.fromkeys(str(task_id).strip() for task_id in raw if str(task_id or "").strip()))
    return ids[:chat_context.MAX_TASKS]


def _chat_key(req: "LlmDiscussRequest") -> str:
    """这一问记在哪个对话下：文档模式是那条固定的对话；只读快照按选中的任务定，一个任务就是它自己的对话。"""
    from engine import chat_context, task_chat
    if _chat_mode(req) == "docs":
        return task_chat.DOCS_CONVERSATION
    return task_chat.conversation_key(_chat_task_ids(req))


def _chat_context(db, req: "LlmDiscussRequest"):
    """这一问附给模型的上下文，按工作模式取（12-12）：只读快照 = 选中的一个或几个任务，每个一段概览加一份详细快照；
    文档模式 = 上传的文档，选了任务就附上任务的快照。选的任务一个都不存在时只读快照返回 None。"""
    from engine import chat_context, chat_docs

    def detail(task):
        return _build_task_chat_snapshot(db, task)

    wanted = _chat_task_ids(req)
    begin_read_snapshot(db)
    tasks = [task for task in (db.get(Task, task_id) for task_id in wanted) if task is not None]
    snapshot = chat_context.build_tasks_snapshot(db, tasks, detail) if tasks else None
    if _chat_mode(req) == "docs":
        from engine import task_chat
        key = req.task_id if req.task_id == task_chat.DOCS_CONVERSATION else task_chat.DOCS_CONVERSATION
        return chat_docs.build_docs_snapshot(key, snapshot)
    return snapshot


@app.post("/api/llm/discuss", response_model=LlmDiscussResponse)
def llm_discuss(req: LlmDiscussRequest):
    """Run blocking model I/O in FastAPI's worker pool, with this task's saved facts."""
    import database
    from engine.task_chat import discuss
    try:
        workspace = database.engine
        with SessionLocal() as db:
            snapshot = _chat_context(db, req)
        if snapshot is None:
            return LlmDiscussResponse(reply="任务不存在。", error=True)
        return LlmDiscussResponse(**discuss(
            _chat_key(req),
            snapshot,
            req.message,
            provider_id=req.provider_id,
            model=req.model,
            thinking_effort=req.thinking_effort,
            mode=req.mode,
            workspace=workspace,
        ))
    except Exception as e:
        return LlmDiscussResponse(reply=f"内部错误: {str(e)}", error=True)


def _format_sse_event(event: str, data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


@app.post("/api/llm/discuss/stream")
async def llm_discuss_stream(req: LlmDiscussRequest):
    """Stream AI task discussion over SSE without blocking the FastAPI event loop."""
    import database
    from engine.task_chat import discuss_stream
    workspace = database.engine

    def _load_snapshot():
        with SessionLocal() as db:
            return _chat_context(db, req)

    try:
        snapshot = await asyncio.to_thread(_load_snapshot)
    except Exception as exc:
        err_stream = iter([_format_sse_event("error", {"message": f"读取任务快照失败：{exc}"})])
        return StreamingResponse(err_stream, media_type="text/event-stream")

    if snapshot is None:
        err_stream = iter([_format_sse_event("error", {"message": "任务不存在。"})])
        return StreamingResponse(err_stream, media_type="text/event-stream")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    stop_flag = threading.Event()
    sentinel = object()

    def _producer():
        try:
            for item in discuss_stream(
                _chat_key(req),
                snapshot,
                req.message,
                provider_id=req.provider_id,
                model=req.model,
                thinking_effort=req.thinking_effort,
                mode=req.mode,
                workspace=workspace,
            ):
                if stop_flag.is_set():
                    break
                loop.call_soon_threadsafe(queue.put_nowait, item)
        except Exception as exc:  # noqa: BLE001
            loop.call_soon_threadsafe(
                queue.put_nowait,
                {"event": "error", "data": {"message": f"内部错误：{exc}"}},
            )
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, sentinel)

    worker = threading.Thread(target=_producer, daemon=True)
    worker.start()

    async def _event_generator():
        try:
            while True:
                item = await queue.get()
                if item is sentinel:
                    break
                yield _format_sse_event(item.get("event", "token"), item.get("data") or {})
        except asyncio.CancelledError:
            stop_flag.set()
            raise
        finally:
            stop_flag.set()

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/llm/chat_tasks")
def llm_chat_tasks():
    """AI 面板里选任务用的清单（12-12）：存了点的任务，新的在前。页面当前有任务时面板默认对着它；用户可以在这里另选，一个或几个。"""
    from engine import chat_context
    try:
        with SessionLocal() as db:
            rows = chat_context.chat_task_rows(db)
        return {"status": "success", "tasks": rows, "total": len(rows)}
    except Exception as e:
        return {"status": "error", "message": str(e), "tasks": []}


@app.get("/api/llm/history/{task_id}")
async def llm_history(task_id: str):
    """获取某个任务的 AI 对话历史（供前端侧栏恢复）。"""
    try:
        from engine.task_chat import history
        messages = history(task_id)
        return {"status": "success", "messages": messages, "count": len(messages)}
    except Exception as e:
        return {"status": "error", "message": str(e), "messages": []}


@app.delete("/api/llm/history/{task_id}")
async def llm_clear_history(task_id: str):
    """清空某个任务的 AI 对话历史。"""
    try:
        from engine.task_chat import clear_history
        cleared = await asyncio.to_thread(clear_history, task_id)
        return {"status": "success", "cleared": cleared}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def _llm_folder(task_id: str):
    """任务归档里放 LLM 调用记录的目录。任务编号只允许字母、数字、下划线，不能带着路径。"""
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", task_id):
        return None
    return ARCHIVE_ROOT / task_id / "llm"


def _read_review(path):
    """复盘报告文件：旧路径存的是报告 JSON；代理路径存的是 {agent_reply, tool_calls}，只留回复和用过的工具名。
    facts_check 是两份报告共有的“对照事实清单核出来的”条目（engine/review_facts.py），代理路径转成中文键，
    旧路径原样带着，检查台的“任务记录”抽屉和数据中心因此看的是同一份结论。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None, ""
    if isinstance(data, dict) and "agent_reply" in data:
        tools = [str(call.get("tool")) for call in data.get("tool_calls") or [] if isinstance(call, dict)]
        text = str(data.get("agent_reply") or "")
        payload = {"复盘报告": text, "用过的工具": tools}
        notes = [str(note.get("text")) for note in data.get("facts_check") or []
                 if isinstance(note, dict) and note.get("text")]
        if notes:
            payload["对照事实核对"] = notes
        return payload, text
    summary = str(data.get("summary") or "") if isinstance(data, dict) else ""
    return data, summary


@app.get("/api/llm/options")
def llm_options():
    """后端配置里的大模型名字（不带密钥），名额的“模型”“思考强度”下拉框用。
    思考强度只列接口认的三档：z.ai 文档里 GLM-5.4、GLM-5.3 系列只支持 low / high / max。"""
    from engine.llm_advisor import LLMAdvisor
    from engine.tube_archive import cross_tube_options
    advisor = LLMAdvisor()
    return {"available": advisor.available, "model": advisor.model, "fallback": advisor.fallback_models,
            "efforts": ["low", "high", "max"], "windowTubes": cross_tube_options()}


@app.get("/api/llm/chat_options")
async def llm_chat_options(refresh: bool = False):
    """前端 AI 优化助手的可用模型分组（默认配置 + 多厂商模型池）与思考强度选项（不含任何密钥）。"""
    from engine.api_settings import build_chat_llm_options
    return await asyncio.to_thread(build_chat_llm_options, fetch_remote=True, force_refresh=refresh)


@app.get("/api/llm/records/{task_id}")
def llm_records(task_id: str):
    """某个任务归档里大模型的调用记录（开局设计、体检、名额建议、复盘）。这里只给目录，正文按条取。"""
    folder = _llm_folder(task_id)
    if folder is None:
        return {"status": "error", "message": "任务编号不合法", "records": []}
    records = []
    log = folder / "llm_log.jsonl"
    if log.is_file():
        for index, line in enumerate(log.read_text(encoding="utf-8").splitlines()):
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # 任务还在跑时最后一行可能没写完
            if isinstance(entry, dict):
                response = str(entry.get("response") or entry.get("text") or "")
                usage = entry.get("usage") or {}
                records.append({
                    "id": f"log-{index}", "source": "log", "tag": entry.get("tag"), "ts": entry.get("ts"),
                    "model": entry.get("model"), "thinking": entry.get("thinking"),
                    "latency_s": entry.get("latency_s"), "fell_back": entry.get("fell_back"),
                    "tokens": usage.get("total_tokens"), "preview": response[:160].strip(),
                    "has_reasoning": bool(entry.get("reasoning")),
                })
    review = folder / "review.json"
    if review.is_file():
        _, preview = _read_review(review)
        records.append({
            "id": "review", "version": hashlib.sha256(review.read_bytes()).hexdigest(), "source": "review", "tag": "review_file", "ts": review.stat().st_mtime,
            "model": None, "thinking": None, "latency_s": None, "fell_back": None, "tokens": None,
            "preview": preview[:160].strip(), "has_reasoning": False,
        })
    return {"status": "success", "task_id": task_id, "records": records}


@app.get("/api/llm/records/{task_id}/{record_id}")
def llm_record(task_id: str, record_id: str):
    """取一条记录的正文：回复、推理过程（有的话）、提示词。"""
    folder = _llm_folder(task_id)
    if folder is None:
        return JSONResponse(status_code=404, content={"status": "error", "message": "任务编号不合法"})
    if record_id == "review":
        path = folder / "review.json"
        if not path.is_file():
            return JSONResponse(status_code=404, content={"status": "error", "message": "这个任务没有复盘报告"})
        payload, _ = _read_review(path)
        if payload is None:
            return JSONResponse(status_code=404, content={"status": "error", "message": "复盘报告文件读不出来"})
        return {"status": "success", "id": record_id, "tag": "review_file", "model": None,
                "response": json.dumps(payload, ensure_ascii=False, indent=2), "reasoning": "", "prompt": ""}
    match = re.fullmatch(r"log-(\d+)", record_id)
    log = folder / "llm_log.jsonl"
    entry = None
    if match and log.is_file():
        try:
            entry = json.loads(log.read_text(encoding="utf-8").splitlines()[int(match.group(1))])
        except (ValueError, IndexError):
            entry = None
    if not isinstance(entry, dict):
        return JSONResponse(status_code=404, content={"status": "error", "message": "没有这条记录"})
    return {"status": "success", "id": record_id, "tag": entry.get("tag"), "model": entry.get("model"),
            "response": str(entry.get("response") or entry.get("text") or ""), "reasoning": str(entry.get("reasoning") or ""),
            "prompt": str(entry.get("prompt") or "")}


@app.get("/api/llm_calls/{task_id}")
def llm_calls(task_id: str):
    """任务库里这个任务的大模型调用目录（12-09 起每次调用入库：给了它什么、它怎么想、回了什么、结果怎么被采用）。
    这里不带提示词、推理、回复的正文，正文按条取。task_id 也可以是体检的暂存编号（_precheck_…）。"""
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", task_id):
        return JSONResponse(status_code=404, content={"status": "error", "message": "任务编号不合法"})
    return {"status": "success", "task_id": task_id, "calls": llm_store.calls(task_id)}


@app.get("/api/llm_calls/{task_id}/{call_id}")
def llm_call(task_id: str, call_id: int):
    """一条调用的全文：系统提示词、用户提示词、推理过程、回复、用量、怎么被采用。"""
    row = llm_store.call(call_id)
    if row is None or row["task_id"] != task_id:
        return JSONResponse(status_code=404, content={"status": "error", "message": "没有这条记录"})
    return {"status": "success", **row}


@app.get("/api/get_model_image")
async def get_model_image(cst_path: str):
    """
    提取 CST 结构预览图
    """
    try:
        cst_dir = os.path.dirname(cst_path)
        pure_name = os.path.splitext(os.path.basename(cst_path))[0]
        dib_path = os.path.join(cst_dir, pure_name, "Model", "3D", "Model.dib")

        if os.path.exists(dib_path):
            buf = io.BytesIO()
            with Image.open(dib_path) as img:
                img.save(buf, format="PNG")
            buf.seek(0)
            return StreamingResponse(buf, media_type="image/png")
        else:
            return Response(status_code=404, content="Model.dib not found")
    except Exception as e:
        return Response(status_code=500, content=f"Image parse error: {str(e)}")


# ==========================================
# 4. WebSocket 路由: 实时日志与图表数据流
# ==========================================
@app.websocket("/ws/progress/{task_id}")
async def websocket_endpoint(websocket: WebSocket, task_id: str):
    """前端通过传入专属的 task_id 建立连接"""
    await manager.connect(websocket, task_id)
    print(f"🟢 前端已连入专属频道: {task_id}")
    try:
        while True:
            # 保持连接不断开，等待前端可能发来的指令（例如中断任务）
            data = await websocket.receive_text()
            print(f"📩 收到频道 {task_id} 消息: {data}")
    except WebSocketDisconnect:
        manager.disconnect(websocket, task_id)
        print(f"🔴 前端断开频道连接: {task_id}")


# ==========================================
# 5. 生产环境静态文件托管
# 必须最后注册，避免 SPA fallback 抢先匹配 /api 的 GET 路由。
# ==========================================
_FRONTEND_MOUNTED = False


def mount_production_frontend():
    global _FRONTEND_MOUNTED
    if _FRONTEND_MOUNTED:
        return
    dist_path = os.path.join(os.path.dirname(__file__), "dist")

    if os.path.exists(dist_path):
        assets_dir = os.path.join(dist_path, "assets")
        if os.path.isdir(assets_dir):
            app.mount(
                "/assets",
                StaticFiles(directory=assets_dir),
                name="assets",
            )

        @app.get("/{catchall:path}", include_in_schema=False)
        async def serve_vue_app(catchall: str):
            if catchall.split("/", 1)[0] in {"api", "ws"}:
                return JSONResponse(status_code=404, content={"detail": "接口不存在"})
            dist_real_path = os.path.realpath(dist_path)
            full_path = os.path.realpath(os.path.join(dist_real_path, catchall))
            try:
                is_inside_dist = os.path.commonpath(
                    [dist_real_path, full_path]
                ) == dist_real_path
            except ValueError:
                is_inside_dist = False
            if not is_inside_dist:
                return FileResponse(os.path.join(dist_path, "index.html"))
            if os.path.exists(full_path) and os.path.isfile(full_path):
                return FileResponse(full_path)
            return FileResponse(os.path.join(dist_path, "index.html"))

        _FRONTEND_MOUNTED = True
    else:
        print("⚠️ 警告: 未找到 dist 文件夹，请先执行 npm run build")


if IS_PRODUCTION_MODE:
    mount_production_frontend()


def _bind_listening_socket(host: str, port: int) -> socket.socket:
    """Bind and hold the listening socket cleanly (Windows uses SO_EXCLUSIVEADDRUSE to block duplicate binds)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.set_inheritable(True)
    return sock


def _parse_cli_args():
    parser = argparse.ArgumentParser(description="ZTTT SAEA Backend Engine")
    parser.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (0 = auto free port)")
    parser.add_argument("--production", action="store_true", help="Enable production mode (serve dist/)")
    parser.add_argument("--desktop", action="store_true", help="Enable desktop mode (production + isolated data)")
    return parser.parse_args()


if __name__ == "__main__":
    import uvicorn

    class _ReadyNotifyingServer(uvicorn.Server):
        """Emit HPM_READY_PORT=<port> only after sockets are listening and FastAPI startup finished."""

        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if not self.started:
                return
            bound_port = None
            for srv in getattr(self, "servers", []) or []:
                for sock in getattr(srv, "sockets", []) or []:
                    try:
                        bound_port = int(sock.getsockname()[1])
                        break
                    except OSError:
                        continue
                if bound_port is not None:
                    break
            if bound_port is not None:
                print(f"HPM_READY_PORT={bound_port}", flush=True)

    args = _parse_cli_args()
    prod = is_production_mode() or args.production or args.desktop
    IS_PRODUCTION_MODE = prod
    if prod:
        mount_production_frontend()

    # Bind loopback by default in both dev and desktop modes so settings/file-browser/LLM
    # endpoints are never unintentionally exposed on LAN. Pass --host 0.0.0.0 explicitly if needed.
    host = args.host or os.getenv("HPM_HOST") or "127.0.0.1"
    os.environ["HPM_EFFECTIVE_HOST"] = host
    ENFORCE_LOOPBACK_HOST = _is_loopback_bind(host)

    raw_port = args.port
    if raw_port is None:
        env_port = os.getenv("HPM_PORT", "").strip()
        raw_port = int(env_port) if env_port else 8000

    if prod or raw_port == 0:
        # Hold the bound socket into uvicorn.Server so the port cannot be stolen before listen(),
        # and print HPM_READY_PORT only after FastAPI startup completes and sockets accept traffic.
        sock = _bind_listening_socket(host, raw_port)
        actual_port = int(sock.getsockname()[1])
        config = uvicorn.Config(app, host=host, port=actual_port, reload=False)
        server = _ReadyNotifyingServer(config)
        try:
            server.run(sockets=[sock])
        finally:
            try:
                sock.close()
            except OSError:
                pass
    else:
        uvicorn.run("main:app", host=host, port=raw_port, reload=True)
