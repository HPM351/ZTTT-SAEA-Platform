"""Desktop setup wizard, unified settings API, auth guard, CST verification, and workspace migration."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import project_config as paths
from engine import workspace_transfer as transfer
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import database
from engine import addon_installer, chat_docs, desktop_updater, job_files, lawlib, llm_store, task_bo, task_chat
from engine.magic_store import busy as magic_busy
from engine import magic_installation, magic_storage
from engine.task_runtime import admission_busy, cancel_installer, get_running_task_id, guard_task_start, reserve_installer
from project_config import (
    APP_ROOT,
    cst_paths_same_library,
    cst_unverified_trust_covers,
    detect_cst_installations,
    ensure_cst_on_sys_path,
    get_addons_dir,
    get_addons_status,
    get_app_version,
    get_assistant_docs_dir,
    get_bo_runs_dir,
    get_bootstrap_path,
    get_configs_dir,
    get_data_dir,
    get_default_bo_runs_dir,
    get_db_path,
    get_error_packages_dir,
    get_lawlib_db_path,
    get_logs_dir,
    get_models_dir,
    PROJECT_COPY_MODES,
    get_project_copy_dir,
    get_project_copy_mode,
    get_settings_path,
    get_task_projects_dir,
    is_desktop_mode,
    is_production_mode,
    mount_addon_paths,
    normalize_cst_path,
    normalize_http_url,
    normalize_thinking_effort,
    read_bootstrap,
    read_chat_llm_config,
    read_llm_accounts,
    read_llm_config,
    read_settings,
    verify_cst_path,
    write_bootstrap,
    write_settings,
)

settings_router = APIRouter(prefix="/api", tags=["Settings & Setup"])

# ==========================================
# Session Token, Host & Origin Guard (CSRF + DNS Rebinding Protection)
# ==========================================
TRUSTED_ORIGIN_RE = re.compile(
    r"^(https?://(127\.0\.0\.1|localhost)(:\d+)?|tauri://localhost|https?://tauri\.localhost)$",
    re.IGNORECASE,
)
TRUSTED_HOST_RE = re.compile(
    r"^(127\.0\.0\.1|localhost|\[::1\]|testserver)(:\d+)?$",
    re.IGNORECASE,
)
_SESSION_TOKEN = os.getenv("HPM_SESSION_TOKEN", "").strip() or secrets.token_urlsafe(32)


def get_session_token() -> str:
    return _SESSION_TOKEN


def _switch_wechat_workspace():
    from contextlib import nullcontext
    if not is_desktop_mode():
        return nullcontext()
    from engine.api_wechat import assistant
    return assistant.changing_workspace()


def is_trusted_origin(origin: Optional[str]) -> bool:
    if not origin:
        return True
    return bool(TRUSTED_ORIGIN_RE.match(origin.strip()))


def is_trusted_host(host: Optional[str]) -> bool:
    if not host:
        return False
    return bool(TRUSTED_HOST_RE.match(host.strip()))


def _extract_origin_from_referer(referer: str) -> str:
    parsed = urllib.parse.urlsplit(referer.strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def require_settings_auth(request: Request) -> None:
    """Guard all sensitive configuration, verification, file-browser, and migration endpoints."""
    host = request.headers.get("host")
    if not is_trusted_host(host):
        raise HTTPException(status_code=403, detail="拒绝来自不受信任 Host 的请求（防 DNS 重绑定）。")

    origin = request.headers.get("origin")
    if origin and not is_trusted_origin(origin):
        raise HTTPException(status_code=403, detail="拒绝来自不受信任来源的跨站请求。")

    referer = request.headers.get("referer")
    if referer:
        ref_origin = _extract_origin_from_referer(referer)
        if ref_origin and not is_trusted_origin(ref_origin):
            raise HTTPException(status_code=403, detail="拒绝来自不受信任 Referer 的跨站请求。")

    provided = (request.headers.get("x-hpm-token") or "").strip()
    if not provided or not secrets.compare_digest(provided, _SESSION_TOKEN):
        raise HTTPException(
            status_code=403,
            detail="缺少或无效的会话令牌（X-HPM-Token），请刷新页面后重试。",
        )


@settings_router.get("/auth/session")
def api_get_session_token(request: Request):
    """Issue the per-process CSRF/session token only to trusted loopback Host + Origin requests."""
    if not is_trusted_host(request.headers.get("host")):
        raise HTTPException(status_code=403, detail="不受信任的 Host。")
    origin = request.headers.get("origin")
    if origin and not is_trusted_origin(origin):
        raise HTTPException(status_code=403, detail="不受信任的来源。")
    return {"status": "success", "token": _SESSION_TOKEN}


# ==========================================
# CST Probe State (shared with main.py /api/health)
# ==========================================
CST_PROBE_EVERY = 5.0
_cst_probe: Dict[str, Any] = {
    "checked_at": -1e9,
    "alive": None,
    "detail": "还没检测",
    "version": "CST Studio Suite (Unknown)",
    "python_path": "",
    "install_dir": "",
}


def invalidate_cst_probe() -> None:
    _cst_probe["checked_at"] = -1e9


def _run_cst_probe_sync() -> Dict[str, Any]:
    settings = read_settings()
    explicit = (settings.get("cst_python_path") or settings.get("cst_install_dir") or "").strip()
    if explicit:
        res = verify_cst_path(explicit, allow_unverified=cst_unverified_trust_covers(settings, explicit))
        return {
            "alive": bool(res["valid"]),
            "detail": res["detail"],
            "version": res["version"] or "CST Studio Suite (Unknown)",
            "python_path": res["python_path"],
            "install_dir": res["install_dir"],
        }

    resolved = ensure_cst_on_sys_path()
    if resolved:
        res = verify_cst_path(resolved, allow_unverified=cst_unverified_trust_covers(settings, resolved))
        return {
            "alive": bool(res["valid"]),
            "detail": res["detail"],
            "version": res["version"] or "CST Studio Suite (Unknown)",
            "python_path": res["python_path"],
            "install_dir": res["install_dir"],
        }

    try:
        import cst.interface  # noqa: F401, PLC0415

        return {
            "alive": True,
            "detail": "能调用 cst.interface（来自当前 Python 环境）",
            "version": "CST Studio Suite (AMD64)",
            "python_path": "",
            "install_dir": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "alive": False,
            "detail": f"未检测到可用 CST 路径，导入 cst.interface 失败（{type(exc).__name__}: {str(exc)[:80]}）",
            "version": "CST Studio Suite (Not Found)",
            "python_path": "",
            "install_dir": "",
        }


async def get_cst_probe(force: bool = False) -> Dict[str, Any]:
    if force or (time.monotonic() - _cst_probe["checked_at"] > CST_PROBE_EVERY):
        try:
            result = await asyncio.wait_for(asyncio.to_thread(_run_cst_probe_sync), timeout=3.0)
            _cst_probe.update(checked_at=time.monotonic(), **result)
        except Exception:  # noqa: BLE001
            pass
    return dict(_cst_probe)


def _mask_secret(secret: str) -> str:
    text = (secret or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}••••{text[-4:]}"


def _file_size_mb(path: Path) -> float:
    try:
        if path.is_file():
            return round(path.stat().st_size / (1024 * 1024), 2)
    except OSError:
        pass
    return 0.0


def _dir_size_mb(path: Path) -> float:
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file():
                total += item.stat().st_size
    except OSError:
        pass
    return round(total / (1024 * 1024), 2)


def _detect_llm_source(effective: Optional[Dict[str, Any]] = None) -> str:
    """密钥来源按实际生效的配置说；生效配置为空就没有来源。"""
    if effective is None:
        effective = read_llm_config()
    if not effective:
        return "none"
    if os.getenv("HPM_LLM_CONFIG"):
        return "HPM_LLM_CONFIG"
    settings_llm = read_settings().get("llm") or {}
    if settings_llm.get("api_key") and settings_llm.get("base_url"):
        return "settings"
    if os.getenv("LLM_API_KEY"):
        return "env"
    if (Path.home() / ".hpm_llm.json").is_file():
        return "home_json"
    return "none"


# 常见厂商的 OpenAI 兼容地址和各自的常用模型（2026-12-08 按各家文档核对）。
# 内置清单只是拉不到时的兜底：厂商的型号换得快，下拉里以接口实时返回的为准，这里不必勤更新
LLM_PROVIDERS: List[Dict[str, Any]] = [
    {
        "id": "zhipu",
        "label": "智谱 BigModel",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-5.4", "glm-5.3", "glm-5.3-flash", "glm-5", "glm-4.7", "glm-4.7-flash", "glm-4.5-flash"],
    },
    {
        "id": "deepseek",
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "models": ["deepseek-flash", "deepseek-v4-pro"],
    },
    {
        "id": "kimi",
        "label": "Kimi（月之暗面）",
        "base_url": "https://api.moonshot.cn/v1",
        "models": ["kimi-k3.1-pro", "kimi-k3"],
    },
    {
        "id": "minimax",
        "label": "MiniMax",
        "base_url": "https://api.minimaxi.com/v1",
        "models": ["MiniMax-M4", "MiniMax-M3", "MiniMax-M2.7", "MiniMax-M2.5", "MiniMax-M2.1"],
    },
    {
        "id": "zai",
        "label": "Z.ai",
        "base_url": "https://api.z.ai/api/paas/v4",
        "models": ["glm-5.4", "glm-5.3", "glm-5.3-flash"],
    },
]
# 厂商的模型列表里常混着嵌入、语音、图像、视频这些不能对话的型号，下拉里不要它们
_NON_CHAT_MODEL_RE = re.compile(
    r"embed|rerank|tts|speech|audio|whisper|cogview|cogvideo|image|video|moderation|realtime|transcri|voice|music",
    re.IGNORECASE,
)
_REMOTE_MODELS_CACHE: Dict[tuple, Dict[str, Any]] = {}
_REMOTE_MODELS_TTL = 600.0
_REMOTE_MODELS_FAIL_TTL = 60.0


def _cache_key_for_remote(norm_url: str, api_key: str) -> tuple:
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    return (norm_url, key_hash)


def _cache_remote_models(norm_url: str, api_key: str, models: List[str], *, ok: bool = True) -> None:
    if not norm_url or not api_key:
        return
    if ok and not models:
        ok = False
    if len(_REMOTE_MODELS_CACHE) > 64:
        _REMOTE_MODELS_CACHE.clear()
    _REMOTE_MODELS_CACHE[_cache_key_for_remote(norm_url, api_key)] = {
        "ts": time.monotonic(),
        "models": list(models) if ok else [],
        "ok": ok,
    }


def _get_cached_remote_models(norm_url: str, api_key: str) -> Optional[List[str]]:
    """Return cached model list if fresh (empty list if recent failure), or None if cache miss/expired."""
    if not norm_url or not api_key:
        return None
    entry = _REMOTE_MODELS_CACHE.get(_cache_key_for_remote(norm_url, api_key))
    if not entry:
        return None
    ttl = _REMOTE_MODELS_TTL if entry.get("ok") else _REMOTE_MODELS_FAIL_TTL
    if time.monotonic() - float(entry.get("ts") or 0.0) > ttl:
        return None
    return list(entry.get("models") or [])


def _fetch_remote_models_with_cache(
    base_url: str,
    api_key: str,
    *,
    force_refresh: bool = False,
    timeout: float = 5.0,
) -> List[str]:
    if not base_url or not api_key:
        return []
    try:
        norm = normalize_http_url(base_url)
    except ValueError:
        return []
    if not norm:
        return []
    if not force_refresh:
        cached = _get_cached_remote_models(norm, api_key)
        if cached is not None:
            return cached
    try:
        remote = _fetch_remote_models(norm, api_key, timeout=timeout)
        _cache_remote_models(norm, api_key, remote, ok=bool(remote))
        return remote
    except Exception:  # noqa: BLE001
        _cache_remote_models(norm, api_key, [], ok=False)
        return []


def _provider_for_url(normalized_url: str) -> Optional[Dict[str, Any]]:
    for provider in LLM_PROVIDERS:
        try:
            if normalize_http_url(provider["base_url"]) == normalized_url:
                return provider
        except ValueError:
            continue
    return None


def _fetch_remote_models(base_url: str, api_key: str, timeout: float = 12.0) -> List[str]:
    """向厂商要模型列表（OpenAI 兼容的 GET /models），只认 data[].id。"""
    request = urllib.request.Request(
        base_url.rstrip("/") + "/models",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        payload = json.loads(resp.read(8 * 1024 * 1024).decode("utf-8", errors="replace"))
    items = payload.get("data") if isinstance(payload, dict) else None
    names: List[str] = []
    for item in items or []:
        model_id = str(item.get("id") or "").strip() if isinstance(item, dict) else ""
        if model_id and not _NON_CHAT_MODEL_RE.search(model_id):
            names.append(model_id)
    return names


def _sync_live_runtime_paths() -> bool:
    """Refresh live path pointers across modules when no simulation task is active.

    Returns True if live rebinding succeeded, False if a running task requires a restart.
    """
    if get_running_task_id() or magic_busy():
        return False

    job_files.refresh_project_root()
    task_bo.ARCHIVE_ROOT = get_bo_runs_dir()
    lawlib.DB_PATH = get_lawlib_db_path()

    # Uvicorn imports main; the desktop launcher executes main.py as __main__.
    import sys  # noqa: PLC0415

    for name in ("main", "__main__"):
        main_mod = sys.modules.get(name)
        if getattr(main_mod, "settings_router", None) is settings_router:
            main_mod.CONFIG_DIR = str(get_configs_dir())
            main_mod.ARCHIVE_ROOT = task_bo.ARCHIVE_ROOT
    return True


def _inspect_db_target(raw_path: str, *, siblings: bool = True) -> Dict[str, Any]:
    """Inspect an existing database file or legacy project folder and its sibling artifacts."""
    text = (raw_path or "").strip().strip('"')
    if not text:
        return {"exists": False, "is_valid_sqlite": False, "detail": "路径不能为空"}

    p = Path(text).expanduser()
    if p.is_dir():
        base_dir = p.resolve()
        db_file = base_dir / "saea_data.db"
    else:
        db_file = p.resolve() if p.exists() else p
        base_dir = db_file.parent

    info: Dict[str, Any] = {
        "db_path": str(db_file),
        "base_dir": str(base_dir),
        "exists": db_file.is_file(),
        "is_valid_sqlite": False,
        "size_mb": _file_size_mb(db_file),
        "task_count": 0,
        "individual_count": 0,
        "chat_count": 0,
        "llm_call_count": 0,
        "has_data": db_file.is_file(),  # Unknown/unreadable files must never be treated as empty.
        "sibling_bo_runs": "",
        "sibling_bo_runs_count": 0,
        "sibling_bo_runs_mb": 0.0,
        "sibling_configs": "",
        "sibling_configs_count": 0,
        "sibling_lawlib": "",
        "detail": "",
    }

    if db_file.is_file():
        try:
            conn = sqlite3.connect(db_file.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "tasks" in tables:
                    database.legacy_columns(conn)
                    info["task_count"] = int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
                    if "individuals" in tables:
                        info["individual_count"] = int(
                            conn.execute("SELECT COUNT(*) FROM individuals").fetchone()[0]
                        )
                    for table, key in (("task_chat_messages", "chat_count"), ("llm_calls", "llm_call_count")):
                        if table in tables:
                            info[key] = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                    # Include archived/unknown tables, orphan records and document-only conversations.
                    info["has_data"] = any(
                        conn.execute('SELECT 1 FROM "' + name.replace('"', '""') + '" LIMIT 1').fetchone()
                        for name in tables if not name.startswith("sqlite_")
                    )
                    info["is_valid_sqlite"] = True
                    info["detail"] = (
                        f"已识别有效数据库（{info['size_mb']} MB，包含 {info['task_count']} 个任务、"
                        f"{info['individual_count']} 条样本记录）"
                    )
                else:
                    info["detail"] = "该 SQLite 文件不包含 HPM 优化平台数据表（tasks），请选择正确的 saea_data.db。"
            finally:
                conn.close()
        except ValueError as exc:
            info["detail"] = f"数据库结构不兼容：{exc}。请选择其他数据库或先升级旧库。"
        except sqlite3.Error as exc:
            info["detail"] = f"无法作为 SQLite 数据库读取：{exc}"
    else:
        info["detail"] = f"将在该位置新建空数据库：{db_file}"

    if not siblings:
        return info
    # Detect sibling bo_runs, configs, and lawlib.db so historical LLM logs & archived slopes stay intact
    archives = transfer.archive_sources(base_dir)
    counts = {root: {os.path.normcase(d.name) for d in root.iterdir()
                     if d.is_dir() and not d.name.startswith(("_", "."))} for root in archives}
    if archives:
        chosen = max(archives, key=lambda root: len(counts[root]))
        info.update(sibling_bo_runs=str(chosen), sibling_bo_runs_dirs=[str(p) for p in archives],
                    sibling_bo_runs_count=len(set().union(*counts.values())),
                    sibling_bo_runs_link_count=len(counts[chosen]),
                    sibling_bo_runs_mb=round(sum(_dir_size_mb(p) for p in archives), 1))

    cand_configs = base_dir / "configs"
    if cand_configs.is_dir():
        conf_files = [
            f for f in cand_configs.glob("*.json") if f.name.lower() != "app_settings.json"
        ]
        if conf_files:
            info["sibling_configs"] = str(cand_configs)
            info["sibling_configs_count"] = len(conf_files)

    cand_lawlib = base_dir / "knowledge" / "lawlib.db"
    if cand_lawlib.is_file():
        info["sibling_lawlib"] = str(cand_lawlib)
        try:
            transfer.check_lawlib(cand_lawlib)
        except (OSError, sqlite3.Error, ValueError) as exc:
            info["lawlib_problem"] = str(exc)

    return info


def _sqlite_safe_copy(source_db: Path, target_db: Path, *, prepare_import: bool = False) -> None:
    """Safely copy an active SQLite database (including WAL changes) via SQLite online backup API."""
    target_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target_db.with_name(f".{target_db.name}.{secrets.token_hex(6)}.import_tmp")
    src_conn = sqlite3.connect(source_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
    dst_conn = None
    try:
        dst_conn = sqlite3.connect(str(tmp_target), timeout=15)
        deadline = time.monotonic() + 15
        # Python 3.10's sqlite3 wrapper does not expose the SQLite result code names.
        busy_codes = (getattr(sqlite3, "SQLITE_BUSY", 5), getattr(sqlite3, "SQLITE_LOCKED", 6))

        def check_busy(status, remaining, total):
            if status in busy_codes and time.monotonic() > deadline:
                raise sqlite3.OperationalError("数据库被占用，备份超时")

        src_conn.backup(dst_conn, progress=check_busy)
        if dst_conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise sqlite3.DatabaseError("数据库备份未通过完整性检查")
        # Windows 上带开着的连接替换不了，先关再换
        dst_conn.close()
        src_conn.close()
        if prepare_import:
            database.prepare_import(tmp_target)
        tmp_target.replace(target_db)
    except BaseException:
        # 没换成就把半截的临时文件收掉，别在数据目录里留下和源库一样大的垃圾
        for conn in (dst_conn, src_conn):
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
        try:
            tmp_target.unlink()
        except OSError:
            pass
        raise


def _open_tk_dialog(mode: str, title: str, initial_dir: str = "", filetypes=None) -> Dict[str, Any]:
    try:
        import tkinter as tk  # noqa: PLC0415
        from tkinter import filedialog  # noqa: PLC0415
    except ImportError:
        return {
            "status": "error",
            "code": "tkinter_unavailable",
            "message": "当前 Python 运行时不包含 tkinter，请在桌面客户端窗口中浏览或直接粘贴路径。",
        }

    try:
        if platform.system() == "Windows":
            import ctypes  # noqa: PLC0415

            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                try:
                    ctypes.windll.user32.SetProcessDPIAware()
                except Exception:
                    pass

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        kwargs: Dict[str, Any] = {"title": title}
        if initial_dir and os.path.isdir(initial_dir):
            kwargs["initialdir"] = initial_dir

        if mode == "dir":
            selected = filedialog.askdirectory(**kwargs)
        else:
            if filetypes:
                kwargs["filetypes"] = filetypes
            selected = filedialog.askopenfilename(**kwargs)
        root.destroy()

        if selected:
            return {"status": "success", "path": os.path.normpath(selected)}
        return {"status": "cancelled", "message": "用户取消了选择"}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "message": f"弹窗失败: {exc}"}


class PathCheckRequest(BaseModel):
    path: str
    allow_unverified: bool = False
    trust_path: str = ""  # 用户勾选“手动信任”时填的那个目录


class CompleteCstSetupRequest(BaseModel):
    path: str = ""
    skip: bool = False
    allow_unverified: bool = False
    trust_path: str = ""
    db_mode: str = "keep"  # "keep" | "new" | "existing"
    db_path: str = ""
    workspace_root: str = ""
    use_default_db: bool = False
    link_sibling_workspace: bool = True


class ImportWorkspaceRequest(BaseModel):
    source_path: str
    dry_run: bool = False
    archive_preference: str = ""
    magic_runs_dir: str = ""


class BrowseDirRequest(BaseModel):
    title: str = "请选择目录"
    initial_dir: str = ""


class AddonInstallRequest(BaseModel):
    # 要装的选装组件：pytorch / embedding；知识库那组会连带把 PyTorch 带上
    names: List[str] = []


class BrowseFileRequest(BaseModel):
    title: str = "请选择文件"
    initial_dir: str = ""
    extensions: Optional[List[str]] = None


class TestLlmRequest(BaseModel):
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    scope: str = "advisor"
    account_id: str = ""


class ListModelsRequest(BaseModel):
    base_url: str = ""
    api_key: str = ""
    scope: str = "advisor"
    account_id: str = ""


def _cst_unverified_consent(
    allow_flag: Any, trust_path: Any, raw_cst: str, settings: Dict[str, Any]
) -> bool:
    """签名没过时能不能放行：只认用户为这个目录勾过的“手动信任”。

    请求里带的信任目录要和请求的路径解析到同一个库目录；已经保存过、这次没换目录的
    不用重复勾。信任认目录，换一个目录就得重新勾。
    """
    if allow_flag and trust_path and cst_paths_same_library(str(trust_path), raw_cst):
        return True
    return cst_unverified_trust_covers(settings, raw_cst)


def _cst_trust_update(cst_result: Dict[str, Any]) -> Dict[str, Any]:
    """签名有效就不留信任记录；签名没过且用户确认过，记下信任的是哪个库目录。"""
    if cst_result.get("signature_status") == "valid":
        return {"cst_allow_unverified": False, "cst_unverified_trust_path": ""}
    return {"cst_allow_unverified": True, "cst_unverified_trust_path": cst_result.get("python_path") or ""}


_IMPORT_BACKUP_GLOB = "saea_data.db.bak_*"


def _unique_backup_path(path: Path) -> Path:
    """备份名只精确到秒，同一秒内再导入一次会撞名；往后加序号，绝不覆盖已有的备份。"""
    if not path.exists():
        return path
    n = 1
    while path.with_name(f"{path.name}_{n}").exists():
        n += 1
    return path.with_name(f"{path.name}_{n}")


def _import_backups_info() -> Dict[str, Any]:
    """数据目录里导入时自动留下的旧库备份。不自动清理，只在页面上提示占了多少空间。"""
    files = sorted(get_data_dir().glob(_IMPORT_BACKUP_GLOB))
    return {"count": len(files), "size_mb": round(sum(_file_size_mb(p) for p in files), 1)}


@settings_router.get("/setup/status")
async def get_setup_status(force_wizard: bool = False):
    settings = read_settings()
    probe = await get_cst_probe(force=False)
    detected = await asyncio.to_thread(detect_cst_installations, False)
    desktop = is_desktop_mode()
    setup_completed = bool(settings.get("setup_completed", False))
    cst_setup_skipped = bool(settings.get("cst_setup_skipped", False))
    cst_alive = bool(probe.get("alive"))

    needs_cst_setup = bool(force_wizard) or (
        desktop and not cst_setup_skipped and (not setup_completed or not cst_alive)
    )

    return {
        "status": "success",
        "is_desktop_mode": desktop,
        "is_production_mode": is_production_mode(),
        "setup_completed": setup_completed,
        "cst_setup_skipped": cst_setup_skipped,
        "needs_cst_setup": needs_cst_setup,
        "cst_alive": cst_alive,
        "cst_version": probe.get("version") or "",
        "cst_detail": probe.get("detail") or "",
        "cst_install_dir": settings.get("cst_install_dir") or probe.get("install_dir") or "",
        "cst_python_path": settings.get("cst_python_path") or probe.get("python_path") or "",
        "db_mode": settings.get("db_mode") or "new",
        "db_path": str(get_db_path()),
        "default_data_dir": str(get_data_dir()),
        "configured_data_dir": _configured_root(settings),
        "configured_db_path": str(_configured_db(settings)),
        "detected_cst": detected,
    }


@settings_router.post("/setup/detect_cst", dependencies=[Depends(require_settings_auth)])
async def api_detect_cst():
    detected = await asyncio.to_thread(detect_cst_installations, True)
    return {"status": "success", "detected_cst": detected, "count": len(detected)}


@settings_router.post("/setup/verify_cst", dependencies=[Depends(require_settings_auth)])
async def api_verify_cst(req: PathCheckRequest):
    allow = _cst_unverified_consent(req.allow_unverified, req.trust_path, req.path, read_settings())
    result = await asyncio.to_thread(verify_cst_path, req.path, allow)
    return {"status": "success", **result}


@settings_router.post("/setup/inspect_db", dependencies=[Depends(require_settings_auth)])
async def api_inspect_db(req: PathCheckRequest):
    info = await asyncio.to_thread(_inspect_db_target, req.path)
    return {"status": "success", **info}


def _next_data_dir(updates):
    if "data_dir" not in updates:
        return get_data_dir()
    if updates["data_dir"]:
        return Path(updates["data_dir"]).expanduser().resolve()
    return paths._default_desktop_data_dir() if is_desktop_mode() else paths.PROJECT_ROOT


def _configured_root(settings):
    raw = settings.get("data_dir") or (read_bootstrap().get("data_dir") if is_desktop_mode() else "")
    return str(raw or get_data_dir())


def _configured_db(settings):
    return paths.configured_db_path(settings, Path(_configured_root(settings)))


def _root_switch_pending():
    return Path(_configured_root(read_settings())) != get_data_dir()


def _workspace_folder(raw):
    """Only the ordinary workspace picker adds HPM_Data. Advanced paths are exact."""
    value = str(raw or "").strip().strip('"')
    if not value:
        raise ValueError("请选择 HPM_Data 文件夹或它的上级目录。")
    parent = Path(value)
    if parent.suffix.lower() == ".db" or (parent.name.casefold() == "hpm_data" and
                                           parent.parent.name.casefold() == "hpm_data"):
        raise ValueError("请选择存放 HPM_Data 的目录，避免使用数据库文件或重复嵌套。")
    folder = parent if parent.name.casefold() == "hpm_data" else parent / "HPM_Data"
    folder = magic_storage.local(folder, file=False)
    if os.name == "nt" and any(part.endswith((" ", ".")) or Path(part).is_reserved()
                               or any(ch in part for ch in '<>"|?*') for part in folder.parts[1:]):
        raise ValueError("数据目录中含有 Windows 保留名称或字符。")
    install = paths._packaged_install_dir()
    if install and any(install / name in folder.parents for name in ("app", "runtime")):
        raise ValueError("请将 HPM_Data 放在程序的 app 和 runtime 目录之外。")
    if folder.exists() and not folder.is_dir():
        raise ValueError("所选 HPM_Data 位置已被文件占用。")
    for name in ("settings.json", "saea_data.db", "bo_runs", "configs", "task_projects",
                 "magic_runs", "logs", "assistant_docs", "backups"):
        child = magic_storage.local(folder / name, file=False)
        if not child.exists():
            continue
        if name in ("settings.json", "saea_data.db"):
            magic_storage.local(child)
        elif not child.is_dir():
            raise ValueError(f"数据目录中的 {name} 已被文件占用。")
    return folder


def _prepare_workspace_root(updates, current, raw, *, use_default_db=False):
    """Choose a workspace without moving files or overriding advanced locations."""
    target = _workspace_folder(raw)
    if get_running_task_id() or magic_busy():
        raise ValueError("请等仿真和 MAGIC 队列结束后再切换数据目录。")
    if "magic_runs_dir" in updates:
        raise ValueError("请先单独保存 MAGIC 归档目录，再切换 HPM_Data 位置。")
    previous = Path(_configured_root(current))
    updates["data_dir"] = str(target)
    # Older wizards stored a literal path even for the default database.
    configured = current.get("db_path") or (read_bootstrap().get("db_path") if is_desktop_mode() else "")
    if use_default_db or ("db_path" not in updates and
                          (not configured or Path(configured) == previous / "saea_data.db")):
        updates["db_path"] = ""
    return target


def _prepare_settings_db(updates, current, payload):
    """预检待重启路径，运行中的数据库和配套目录保持不变。"""
    if ("data_dir" in updates and "db_path" not in updates and
            not (current.get("db_path") or (read_bootstrap().get("db_path") if is_desktop_mode() else ""))):
        updates["db_path"] = ""
    if "db_path" not in updates:
        return
    requested = updates["db_path"]
    target = Path(requested).expanduser() if requested else _next_data_dir(updates) / "saea_data.db"
    if target.is_dir() or (not target.exists() and not target.suffix):
        target /= "saea_data.db"
    target = target.resolve()
    if target.exists() and not target.is_file():
        raise ValueError("所选数据库路径不是文件")
    if requested:
        updates["db_path"] = str(target)
    if target.is_file() and target.stat().st_size:
        result = _inspect_db_target(str(target))
        if not result["is_valid_sqlite"]:
            raise ValueError(result["detail"])
        updates.update(db_mode="existing", bo_runs_dir=result["sibling_bo_runs"], configs_dir=result["sibling_configs"])
    else:
        if payload.get("db_mode") == "existing":
            raise ValueError("已选择关联已有数据库，但目标不存在或为空")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".db-preflight-"):
            pass
        updates.update(db_mode="new", bo_runs_dir="", configs_dir="")


@contextmanager
def _settings_transaction(updates):
    """活动设置、下次启动的设置副本以及引导指针一起成功或回退。"""
    active = get_settings_path()
    target_root = _next_data_dir(updates) if "data_dir" in updates else None
    boot = get_bootstrap_path()
    desktop = is_desktop_mode() or bool(os.getenv("HPM_BOOTSTRAP_FILE") and boot.is_file())
    previous = read_bootstrap() if desktop else {}
    boot_updates = {k: updates[k] for k in ("data_dir", "db_path") if k in updates} if desktop else {}
    destination = None
    if desktop and ("data_dir" in updates or previous.get("sync_pending_settings")):
        requested = updates.get("data_dir", previous.get("data_dir", ""))
        target = _next_data_dir({"data_dir": requested}) / "settings.json"
        if target.resolve() != active.resolve():
            destination = target
        boot_updates["sync_pending_settings"] = destination is not None
    files = [active] + ([destination] if destination else []) + ([boot] if boot_updates else [])
    with paths.defer_workspace_change(target_root, Path(database.DB_PATH)), transfer.restore_files_on_error(files):
        backup = ""
        if destination:
            merged = paths._deep_merge(read_settings(), updates)
            if destination.exists() and ("data_dir" in updates or not previous.get("sync_pending_settings")):
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                saved = _unique_backup_path(destination.with_name(f"settings.json.bak_{stamp}"))
                transfer.atomic_bytes(saved, destination.read_bytes())
                backup = str(saved)
            transfer.atomic_bytes(destination, json.dumps(merged, ensure_ascii=False, indent=2).encode("utf-8"))
        write_settings(updates)
        if boot_updates:
            write_bootstrap(boot_updates)
            actual = read_bootstrap()
            if any(actual.get(key) != val for key, val in boot_updates.items()):
                raise OSError("引导文件写入后复核不一致")
        yield backup


def _activate_workspace(path, updates):
    previous = str(database.DB_PATH)
    switched = False
    try:
        with _settings_transaction(updates):
            if updates.get("db_mode") == "existing" and not Path(path).is_file():
                raise FileNotFoundError("待关联的数据库已被移动")
            database.rebind_database(str(path))
            switched = True
            if not _sync_live_runtime_paths():
                raise RuntimeError("仍有运行任务，不能切换工作区")
            chat_docs.clear_workspace()
            from engine.task_runtime import task_status_flags
            task_status_flags.clear()
    except BaseException:
        if switched and Path(previous).resolve() != Path(path).resolve():
            database.rebind_database(previous)
        if switched:
            _sync_live_runtime_paths()
        raise


@settings_router.post("/setup/complete_cst", dependencies=[Depends(require_settings_auth)])
@guard_task_start
async def api_complete_cst_setup(req: CompleteCstSetupRequest):
    updates: Dict[str, Any] = {}
    cst_result: Optional[Dict[str, Any]] = None
    rebind_db_to: Optional[str] = None
    linked_items: List[str] = []

    # 1. Database selection (new empty DB or point to existing saea_data.db)
    db_mode = (req.db_mode or "keep").strip().lower()
    if req.workspace_root and (db_mode != "keep" or req.db_path):
        return JSONResponse(status_code=400, content={"status": "error", "message": "数据目录与独立数据库请分开设置。"})
    if db_mode in {"new", "existing"}:
        if _root_switch_pending():
            return JSONResponse(status_code=409, content={"status": "error", "message": "请先重启完成数据目录切换，再关联数据库。"})
        raw_db = (req.db_path or "").strip().strip('"')
        if db_mode == "existing":
            if not raw_db:
                return JSONResponse(
                    status_code=422,
                    content={"status": "error", "message": "请选择已有的 saea_data.db 数据库文件。"},
                )
            inspected = await asyncio.to_thread(_inspect_db_target, raw_db)
            if not inspected["exists"] or not inspected["is_valid_sqlite"]:
                return JSONResponse(
                    status_code=400,
                    content={"status": "error", "message": inspected["detail"] or "所选文件不是有效的 HPM 数据库。"},
                )
            rebind_db_to = inspected["db_path"]
            updates["db_mode"] = "existing"
            updates["db_path"] = inspected["db_path"]
            updates.update(bo_runs_dir="", configs_dir="")
            if req.link_sibling_workspace:
                if inspected["sibling_bo_runs"]:
                    updates["bo_runs_dir"] = inspected["sibling_bo_runs"]
                    linked_items.append(f"归档记录（{inspected['sibling_bo_runs_link_count']} 个任务）")
                    if len(inspected.get("sibling_bo_runs_dirs", [])) > 1:
                        linked_items.append("仅关联任务较多的归档目录，合并两处请用导入旧工作区")
                if inspected["sibling_configs"]:
                    updates["configs_dir"] = inspected["sibling_configs"]
                    linked_items.append(f"页面配置（{inspected['sibling_configs_count']} 份）")
        else:
            # "new": create/initialize a fresh database at user-chosen directory or default data_dir
            if raw_db:
                p = Path(raw_db).expanduser()
                if p.suffix.lower() != ".db":
                    target_db = p / "saea_data.db"
                else:
                    target_db = p
            else:
                target_db = get_data_dir() / "saea_data.db"
            if target_db.is_file() and target_db.stat().st_size:
                existing = await asyncio.to_thread(_inspect_db_target, str(target_db))
                if not existing["is_valid_sqlite"]:
                    return JSONResponse(status_code=400, content={"status": "error", "message": existing["detail"]})
            rebind_db_to = str(target_db)
            updates["db_mode"] = "existing" if target_db.is_file() and target_db.stat().st_size else "new"
            updates["db_path"] = rebind_db_to
            updates["bo_runs_dir"] = ""
            updates["configs_dir"] = ""

    # 2. CST verification or skip
    if req.skip:
        updates["cst_setup_skipped"] = True
    else:
        if not req.path.strip():
            return JSONResponse(
                status_code=422,
                content={"status": "error", "message": "请先选择或输入 CST Studio Suite 安装路径。"},
            )
        consent = _cst_unverified_consent(req.allow_unverified, req.trust_path, req.path, read_settings())
        cst_result = await asyncio.to_thread(verify_cst_path, req.path, consent)
        if not cst_result["valid"]:
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": cst_result["detail"], **cst_result},
            )
        updates["setup_completed"] = True
        updates["cst_setup_skipped"] = False
        updates.update(_cst_trust_update(cst_result))
        updates["cst_install_dir"] = cst_result["install_dir"]
        updates["cst_python_path"] = cst_result["python_path"]

    if req.workspace_root:
        # Only the shell can switch logs, settings and the database together, on restart.
        try:
            current = read_settings()
            target = await asyncio.to_thread(_prepare_workspace_root, updates, current, req.workspace_root,
                                             use_default_db=req.use_default_db)
            await asyncio.to_thread(_prepare_settings_db, updates, current, {})
            with magic_storage.change_root(updates, current, None, switching_workspace=True):
                with _settings_transaction(updates) as backup:
                    pass
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            return JSONResponse(status_code=400, content={"status": "error", "message": f"数据目录未切换。{exc}"})
        if cst_result is not None:
            invalidate_cst_probe()
        return {"status": "success", "skipped": bool(req.skip), "db_path": str(database.DB_PATH),
                "data_dir": str(target), "settings_backup": backup, "restart_required": True,
                "message": "数据目录已保存。请重启应用，数据库与默认归档将一起切换。"}
    if rebind_db_to:
        if get_running_task_id() or magic_busy():
            return JSONResponse(status_code=409, content={
                "status": "error", "message": "当前有运行中的任务，请先停止任务再切换工作区。",
            })
        try:
            with task_chat.switching_workspace(), _switch_wechat_workspace():
                _activate_workspace(rebind_db_to, updates)
        except Exception as exc:
            return JSONResponse(status_code=409, content={
                "status": "error", "message": f"无法启用所选数据库，请核对当前工作区。{exc}",
                "active_db": str(database.DB_PATH),
            })
    else:
        with _settings_transaction(updates):
            pass
    live_rebound = True

    if cst_result is not None:
        invalidate_cst_probe()
        await get_cst_probe(force=True)

    summary_parts = []
    if req.skip:
        summary_parts.append("已跳过 CST 引导")
    elif cst_result:
        summary_parts.append(cst_result["detail"])
    if rebind_db_to:
        mode_text = "已指向已有数据库" if db_mode == "existing" else "已初始化新数据库"
        if linked_items:
            mode_text += f"并自动联动{'、'.join(linked_items)}"
        summary_parts.append(mode_text)

    return {
        "status": "success",
        "skipped": bool(req.skip),
        "db_path": rebind_db_to or str(database.DB_PATH),
        "restart_required": bool(rebind_db_to and not live_rebound),
        "linked_items": linked_items,
        "message": "；".join(summary_parts) or "引导配置完成",
        **(cst_result or {}),
    }


# ==========================================
# 选装组件（PyTorch / 本地知识库）：第一次启动时下载、装到扩展目录
# ==========================================

@settings_router.get("/setup/addons")
def api_get_addon_setup():
    return {"status": "success", **addon_installer.addon_status(), "job": addon_installer.get_installer().snapshot()}


@settings_router.post("/setup/addons/install", dependencies=[Depends(require_settings_auth)])
@guard_task_start
def api_install_addons(req: AddonInstallRequest):
    try:
        job = addon_installer.get_installer().start(req.names)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"status": "error", "message": str(exc)})
    except RuntimeError:
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "已经有一组组件正在安装，等它结束或先取消。"},
        )
    return {"status": "success", "job": job}


@settings_router.post("/setup/addons/cancel", dependencies=[Depends(require_settings_auth)])
def api_cancel_addons():
    addon_installer.get_installer().cancel()
    return {"status": "success", "job": addon_installer.get_installer().snapshot()}


@settings_router.post("/setup/addons/dismiss", dependencies=[Depends(require_settings_auth)])
def api_dismiss_addons(req: AddonInstallRequest):
    """“暂不安装”：对这一份勾选结果不再在启动时问，设置页里还能装。"""
    addon_installer.dismiss(req.names, addon_installer.read_selection())
    return {"status": "success", **addon_installer.addon_status()}


@settings_router.post("/settings/import_workspace", dependencies=[Depends(require_settings_auth)])
@guard_task_start
async def api_import_workspace(req: ImportWorkspaceRequest):
    """Preview or import the DB, BO and MAGIC archives, configs and law library."""
    if _root_switch_pending():
        return JSONResponse(status_code=409, content={"status": "error", "message": "请先重启完成数据目录切换，再导入历史数据。"})
    inspected = await asyncio.to_thread(_inspect_db_target, req.source_path)
    if not inspected["exists"] or not inspected["is_valid_sqlite"]:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": inspected["detail"] or "未找到有效的源数据库 saea_data.db。"},
        )

    target_data_dir = get_data_dir()
    target_db = target_data_dir / "saea_data.db"
    target_bo_runs = get_default_bo_runs_dir()
    target_magic = paths.get_magic_runs_dir()
    target_configs = target_data_dir / "configs"
    target_lawlib = target_data_dir / "knowledge" / "lawlib.db"

    source_db = Path(inspected["db_path"])
    try:
        same_db = target_db.exists() and source_db.resolve() == target_db.resolve()
    except OSError:
        same_db = False

    target_existing = await asyncio.to_thread(_inspect_db_target, str(target_db), siblings=False)

    preview = {
        "source": inspected,
        "target_data_dir": str(target_data_dir),
        "target_db": str(target_db),
        "target_bo_runs": str(target_bo_runs),
        "target_magic_runs": str(target_magic),
        "target_configs": str(target_configs),
        "same_db": same_db,
        "target_existing": {
            "exists": bool(target_existing.get("exists")),
            "has_data": target_existing["has_data"],
            "size_mb": target_existing.get("size_mb", 0.0),
            "task_count": target_existing.get("task_count", 0),
            "individual_count": target_existing.get("individual_count", 0),
            "chat_count": target_existing["chat_count"],
            "llm_call_count": target_existing["llm_call_count"],
        },
        "import_backups": await asyncio.to_thread(_import_backups_info),
    }
    items, duplicate = transfer.input_files(inspected, target_bo_runs, target_configs, req.archive_preference)
    try:
        magic_records, magic_items = await asyncio.to_thread(
            transfer.magic_plan, inspected, target_magic, req.magic_runs_dir)
        items.extend(magic_items)
    except (ValueError, OSError, sqlite3.Error) as exc:
        inspected["magic_problem"] = str(exc)
        if not req.dry_run:
            return JSONResponse(status_code=409, content={"status": "error", "target_replaced": False,
                                "message": f"无法迁移 MAGIC 归档，工作区未变更。{exc}"})
    preview["source_conflicts"] = duplicate
    preview["target_conflicts"] = [str(dst) for _, dst, _ in items if dst.exists()]
    if req.dry_run:
        return {"status": "success", "dry_run": True, **preview}

    if get_running_task_id() or magic_busy():
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "当前有运行中的仿真任务，请先停止任务后再执行数据导入。"},
        )

    if same_db:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "源数据库与当前目标数据库是同一个文件，无需重复导入。"},
        )

    # 给失败善后用：走到哪一步、有没有换成导入的库、刚建的备份在哪
    if duplicate and req.archive_preference not in ("direct", "backups"):
        return JSONResponse(status_code=409, content={"status": "error", "target_replaced": False,
                            "message": "两处源归档含同名任务，请在预览中选择保留哪一处。"})
    if inspected.get("lawlib_problem"):
        return JSONResponse(status_code=409, content={"status": "error", "target_replaced": False,
                            "message": "规律库不兼容，工作区未变更。" + inspected["lawlib_problem"]})

    state = {"step": "准备工作区", "incomplete": False}
    source_lawlib = Path(inspected["sibling_lawlib"]) if inspected["sibling_lawlib"] else None
    copy_lawlib = source_lawlib is not None and source_lawlib.resolve() != target_lawlib.resolve()

    def _do_import():
        target_data_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        staging = Path(tempfile.mkdtemp(prefix=".import-", dir=target_data_dir))
        swap = transfer.WorkspaceSwap(staging, _unique_backup_path(target_data_dir / f"workspace_backup_{ts}"))
        magic_staging = staging
        magic_swap = swap
        db_file = staging / "saea_data.db"
        law_file = staging / "lawlib.db"
        backup_db = backup_law = ""
        succeeded = False
        runs = configs = 0
        try:
            with task_chat.switching_workspace(), _switch_wechat_workspace():
                state["step"] = "备份目标数据库"
                if _inspect_db_target(str(target_db), siblings=False)["has_data"]:
                    saved = _unique_backup_path(target_db.with_name(f"saea_data.db.bak_{ts}"))
                    _sqlite_safe_copy(target_db, saved)
                    backup_db = str(saved)
                if copy_lawlib:
                    if target_lawlib.is_file():
                        saved = _unique_backup_path(target_lawlib.with_name(f"lawlib.db.bak_{ts}"))
                        _sqlite_safe_copy(target_lawlib, saved)
                        backup_law = str(saved)
                    state["step"] = "复核规律库"
                    _sqlite_safe_copy(source_lawlib, law_file)
                    transfer.check_lawlib(law_file)
                state["step"] = "暂存归档和页面配置"
                # Atomic renames and conflict backups must stay on the archive's own volume.
                if magic_items and target_magic != target_data_dir / "magic_runs":
                    target_magic.mkdir(parents=True, exist_ok=True)
                    magic_staging = Path(tempfile.mkdtemp(prefix=".import-", dir=target_magic))
                    magic_swap = transfer.WorkspaceSwap(magic_staging, _unique_backup_path(
                        target_magic / f"workspace_backup_{ts}"))
                for source, target, kind in items:
                    dest = (magic_staging if kind == "magic_runs" else staging) / kind / source.name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if kind == "magic_runs":
                        transfer.stage_magic(source, dest)
                    elif source.is_dir():
                        shutil.copytree(source, dest)
                        runs += 1
                    else:
                        shutil.copy2(source, dest)
                        configs += int(kind == "configs")
                state["step"] = "准备并校验主库"
                _sqlite_safe_copy(source_db, db_file, prepare_import=True)
                calls, interrupted = transfer.prepare_database(db_file, staging / "bo_runs")
                state["step"] = "核验 MAGIC 归档及各次输入摘要"
                transfer.bind_magic_archives(db_file, magic_records, magic_staging / "magic_runs", target_magic)
                state["step"] = "切换工作区"
                if Path(database.DB_PATH).resolve() == target_db.resolve():
                    database.engine.dispose()
                try:
                    for source, target, kind in items:
                        current_swap = magic_swap if kind == "magic_runs" else swap
                        current_swap.install(current_swap.staging / kind / source.name, target, Path(kind) / source.name,
                                             keep_backup=True)
                    if copy_lawlib:
                        swap.install_database(law_file, target_lawlib)
                    swap.install_database(db_file, target_db)
                    _activate_workspace(target_db, {"db_mode": "existing", "db_path": str(target_db),
                                                     "bo_runs_dir": "", "configs_dir": ""})
                except BaseException:
                    try:
                        database.engine.dispose()
                        try:
                            swap.rollback()
                        finally:
                            if magic_swap is not swap:
                                magic_swap.rollback()
                    except BaseException:
                        state["incomplete"] = True
                        raise
                    raise
                succeeded = True
                return {"backup_db_path": backup_db, "backup_lawlib_path": backup_law,
                        "backup_files": swap.conflicts + (magic_swap.conflicts if magic_swap is not swap else []),
                        "stopped_tasks": interrupted,
                        "copied_runs": runs, "copied_magic_runs": len(magic_items),
                        "copied_configs": configs, "copied_lawlib": copy_lawlib,
                        "imported_calls": calls}
        finally:
            if not state["incomplete"] and staging.resolve().parent == target_data_dir.resolve():
                shutil.rmtree(staging, ignore_errors=True)
                if magic_staging != staging and magic_staging.resolve().parent == target_magic.resolve():
                    shutil.rmtree(magic_staging, ignore_errors=True)
                if not succeeded:
                    for path in (backup_db, backup_law):
                        if path:
                            try:
                                Path(path).unlink(missing_ok=True)
                            except OSError:
                                pass

    try:
        stats = await asyncio.to_thread(_do_import)
    except Exception as exc:
        head = "请核对保留的备份和暂存区" if state["incomplete"] else "现有工作区未被改动"
        if isinstance(exc, PermissionError) or getattr(exc, "winerror", 0) in (32, 33):
            head += "，请检查路径权限或文件占用"
        return JSONResponse(status_code=500 if state["incomplete"] else 409, content={
            "status": "error", "message": f"导入中止，{head}。{state['step']}失败，{exc}",
            "target_replaced": state["incomplete"], "active_db": str(database.DB_PATH),
        })
    backup_note = f"；原目标库已自动备份至 {stats['backup_db_path']}" if stats["backup_db_path"] else ""
    if stats["backup_files"]:
        backup_note += f"。同名归档和配置已备份到 {Path(stats['backup_files'][0]).parents[1]}"
    if stats["stopped_tasks"]:
        backup_note += f"。副本里 {stats['stopped_tasks']} 个原运行中任务已标为停止，断点保留"
    return {
        "status": "success",
        "dry_run": False,
        "message": (
            f"数据导入完成：已迁移 {inspected['task_count']} 个任务、"
            f"{stats['copied_runs']} 份 BO 归档、{stats['copied_magic_runs']} 份 MAGIC 归档、"
            f"{stats['copied_configs']} 份页面配置，"
            f"补录 {stats['imported_calls']} 条模型调用{backup_note}，已立即生效。"
        ),
        **preview,
        **stats,
    }


def _addons_status():
    from engine.rag_local import last_search

    addons = get_addons_status()
    embedding = addons.get("embedding")
    if embedding:
        embedding["last_search"] = last_search(embedding.get("model_dir"), embedding.get("kb_dir"))
    return addons


@settings_router.get("/settings")
async def api_get_settings():
    settings = read_settings()
    probe = await get_cst_probe(force=False)
    addons = await asyncio.to_thread(_addons_status)
    effective_llm = read_llm_config()
    llm_cfg = settings.get("llm") or {}
    effective_key = str((effective_llm or {}).get("api_key") or "").strip()

    chat_raw = settings.get("chat_llm") if isinstance(settings.get("chat_llm"), dict) else {}
    chat_mode = str(chat_raw.get("mode") or "shared").strip().lower()
    if chat_mode not in {"shared", "custom"}:
        chat_mode = "shared"
    effective_chat = read_chat_llm_config()
    chat_own_key = str(chat_raw.get("api_key") or "").strip()
    effective_chat_key = str((effective_chat or {}).get("api_key") or "").strip()
    shown_chat_key = chat_own_key if chat_mode == "custom" else effective_chat_key

    safe_accounts: List[Dict[str, Any]] = []
    for acc in read_llm_accounts():
        acc_key = str(acc.get("api_key") or "").strip()
        safe_accounts.append({
            "id": str(acc["id"]),
            "name": str(acc.get("name") or "").strip(),
            "base_url": str(acc.get("base_url") or "").strip(),
            "models": [str(m).strip() for m in (acc.get("models") or []) if str(m).strip()],
            "enabled": acc.get("enabled", True) is not False,
            "api_key": "",
            "has_api_key": bool(acc_key),
            "api_key_masked": _mask_secret(acc_key),
        })

    safe_settings = {
        **settings,
        "db_path": settings.get("db_path") or (read_bootstrap().get("db_path") if is_desktop_mode() else "") or "",
        "data_dir": settings.get("data_dir") or (read_bootstrap().get("data_dir") if is_desktop_mode() else "") or "",
        "llm": {
            "base_url": llm_cfg.get("base_url") or (effective_llm or {}).get("base_url") or "",
            "model": llm_cfg.get("model") or (effective_llm or {}).get("model") or "",
            "fallback_models": llm_cfg.get("fallback_models")
            or (effective_llm or {}).get("fallback_models")
            or [],
            # 有没有密钥、掩码、来源，都按实际生效的那份配置说
            "api_key": "",
            "has_api_key": bool(effective_key),
            "api_key_masked": _mask_secret(effective_key),
            "source": _detect_llm_source(effective_llm),
        },
        "chat_llm": {
            "mode": chat_mode,
            "base_url": str(chat_raw.get("base_url") or ""),
            "model": str(chat_raw.get("model") or ""),
            "fallback_models": [
                str(m).strip() for m in (chat_raw.get("fallback_models") or []) if str(m).strip()
            ],
            "thinking_effort": normalize_thinking_effort(chat_raw.get("thinking_effort"), default="auto"),
            "api_key": "",
            "has_api_key": bool(shown_chat_key),
            "has_own_api_key": bool(chat_own_key),
            "api_key_masked": _mask_secret(shown_chat_key),
            "effective_base_url": str((effective_chat or {}).get("base_url") or ""),
            "effective_model": str((effective_chat or {}).get("model") or ""),
            "source": ("settings" if chat_own_key else "none")
            if chat_mode == "custom"
            else ("shared" if effective_chat else "none"),
        },
        "llm_accounts": safe_accounts,
    }

    active_db = Path(database.DB_PATH)
    configured_db = _configured_db(settings)
    return {
        "status": "success",
        "settings": safe_settings,
        "addons": addons,
        "llm_providers": LLM_PROVIDERS,
        "update_sources": desktop_updater.UPDATE_SOURCE_PRESETS,
        "runtime": {
            "app_version": get_app_version(),
            "is_desktop_mode": is_desktop_mode(),
            "is_production_mode": is_production_mode(),
            "app_root": str(APP_ROOT),
            "data_dir": str(get_data_dir()),
            "configured_data_dir": _configured_root(settings),
            "path_restart_pending": (Path(_configured_root(settings)) != get_data_dir()
                                     or configured_db.resolve() != active_db.resolve()),
            "db_path": str(active_db),
            "configured_db_path": str(configured_db),
            "db_size_mb": _file_size_mb(active_db),
            "import_backups": _import_backups_info(),
            "project_copy_mode": get_project_copy_mode(),
            "project_copy_dir": str(get_project_copy_dir() or ""),
            "work_dir": str(get_task_projects_dir()),
            "bo_runs_dir": str(get_bo_runs_dir()),
            "magic_runs_dir": str(paths.get_magic_runs_dir()),
            "magic_default_dir": str(get_data_dir() / "magic_runs"),
            "magic_exports_dir": str(paths.get_magic_runs_dir() / "exports"),
            "configs_dir": str(get_configs_dir()),
            "logs_dir": str(get_logs_dir()),
            "error_packages_dir": str(get_error_packages_dir()),
            "models_dir": str(get_models_dir()),
            "addons_dir": str(get_addons_dir()),
            "assistant_docs_dir": str(get_assistant_docs_dir()),
            "settings_file": str(get_settings_path()),
            "bootstrap_file": str(get_bootstrap_path()),
            "cst_alive": bool(probe.get("alive")),
            "cst_version": probe.get("version") or "",
            "cst_detail": probe.get("detail") or "",
            "cst_python_path": probe.get("python_path") or "",
            "cst_install_dir": probe.get("install_dir") or "",
        },
    }


@settings_router.post("/settings", dependencies=[Depends(require_settings_auth)])
@guard_task_start
async def api_save_settings(payload: Dict[str, Any]):
    current = read_settings()
    updates: Dict[str, Any] = {}
    restart_fields: List[str] = []
    cst_verification: Optional[Dict[str, Any]] = None

    # 1. CST path (structure + real PE binary required; unverified offline signature supports explicit user confirm)
    if "cst_install_dir" in payload or "cst_python_path" in payload:
        raw_cst = str(
            payload.get("cst_python_path") or payload.get("cst_install_dir") or ""
        ).strip()
        if raw_cst:
            consent = _cst_unverified_consent(
                payload.get("cst_allow_unverified"), payload.get("cst_trust_path"), raw_cst, current
            )
            cst_verification = await asyncio.to_thread(verify_cst_path, raw_cst, consent)
            if not cst_verification["valid"]:
                return JSONResponse(
                    status_code=400,
                    content={
                        "status": "error",
                        "message": cst_verification["detail"],
                        "requires_confirm": bool(cst_verification.get("requires_confirm")),
                        "cst_verification": cst_verification,
                    },
                )
            updates["cst_install_dir"] = cst_verification["install_dir"]
            updates["cst_python_path"] = cst_verification["python_path"]
            updates.update(_cst_trust_update(cst_verification))
            updates["setup_completed"] = True
            updates["cst_setup_skipped"] = False
        else:
            updates["cst_install_dir"] = ""
            updates["cst_python_path"] = ""
            updates["cst_allow_unverified"] = False
            updates["cst_unverified_trust_path"] = ""

    # 2. Only validate changed fields. A moved solver must not block unrelated settings.
    for key in ("magic_exe_path", "magic_template_dir", "magic_runs_dir"):
        if key not in payload:
            continue
        raw = str(payload.get(key) or "").strip().strip('"')
        if raw == str(current.get(key) or "").strip():
            continue
        if key != "magic_template_dir" and magic_busy():
            return JSONResponse(status_code=409, content={"status": "error", "message":
                                "MAGIC 正在排队或运行，结束后才能修改求解器和归档目录。"})
        try:
            if raw and key == "magic_exe_path":
                raw = (await asyncio.to_thread(magic_installation.verify, raw))["path"]
            elif raw and key == "magic_template_dir":
                if not magic_storage.local(raw, file=False).is_dir():
                    raise ValueError("旧版 MAGIC 模板目录不存在，如不使用可清空")
            updates[key] = raw
        except (ValueError, OSError) as exc:
            return JSONResponse(status_code=400, content={"status": "error", "message": f"设置未保存。{exc}"})

    # 3. Storage & database paths
    if "work_dir" in payload:
        updates["work_dir"] = str(payload.get("work_dir") or "").strip()
    if "bo_runs_dir" in payload:
        updates["bo_runs_dir"] = str(payload.get("bo_runs_dir") or "").strip()
    if "configs_dir" in payload:
        updates["configs_dir"] = str(payload.get("configs_dir") or "").strip()
    # 工程副本：复制并保留 / 复制、任务成功结束后删除 / 不复制。任务启动时现读，不用重启
    if "project_copy_mode" in payload:
        mode = str(payload.get("project_copy_mode") or "").strip()
        if mode not in PROJECT_COPY_MODES:
            return JSONResponse(status_code=400, content={"status": "error", "message": "工程副本的取值不合法"})
        updates["project_copy_mode"] = mode
    # AI 助手“存为文档”的位置：每次保存时现读，所以不用重启。只存路径本身，是不是本地盘上的绝对路径等到真存的时候再核
    if "assistant_docs_dir" in payload:
        updates["assistant_docs_dir"] = str(payload.get("assistant_docs_dir") or "").strip()

    if "workspace_root" in payload:
        try:
            target = await asyncio.to_thread(_prepare_workspace_root, updates, current, payload["workspace_root"])
            if target != get_data_dir():
                restart_fields.append("data_dir")
        except (OSError, ValueError, RuntimeError) as exc:
            return JSONResponse(status_code=400, content={"status": "error", "message": f"设置未保存。{exc}"})
    elif "data_dir" in payload:
        new_data_dir = str(payload.get("data_dir") or "").strip().strip('"')
        old_dir = current.get("data_dir") or (read_bootstrap().get("data_dir") if is_desktop_mode() else "")
        if new_data_dir != str(old_dir or "").strip():
            updates["data_dir"] = str(Path(new_data_dir).expanduser().resolve()) if new_data_dir else ""
            if _next_data_dir(updates).resolve() != get_data_dir().resolve():
                restart_fields.append("data_dir")

    if "db_path" in payload:
        new_db_path = str(payload.get("db_path") or "").strip().strip('"')
        if new_db_path:
            p = Path(new_db_path)
            if p.is_dir() or (not p.suffix and new_db_path.endswith(("\\", "/"))):
                new_db_path = str(p / "saea_data.db")
        previous_db = current.get("db_path") or (read_bootstrap().get("db_path") if is_desktop_mode() else "")
        if new_db_path != str(previous_db or "").strip():
            updates["db_path"] = new_db_path
            if not new_db_path:
                updates["db_mode"] = "new"

    if ("data_dir" not in updates and ("db_path" in updates or "magic_runs_dir" in updates)
            and _root_switch_pending()):
        return JSONResponse(status_code=409, content={"status": "error", "message": "请先重启完成数据目录切换，再单独更改数据库或 MAGIC 归档。"})
    # 4. Optional embedding overrides
    if "embedding_model_dir" in payload:
        updates["embedding_model_dir"] = str(payload.get("embedding_model_dir") or "").strip()
    if "embedding_kb_dir" in payload:
        updates["embedding_kb_dir"] = str(payload.get("embedding_kb_dir") or "").strip()

    # 5. LLM config (bind stored API key strictly to its base_url; block 2-step key exfiltration)
    def _merge_llm_block(
        llm_in: Dict[str, Any],
        current_block: Dict[str, Any],
        label: str = "LLM",
    ) -> tuple:
        llm_out = dict(current_block or {})
        old_raw_url = str(llm_out.get("base_url") or "").strip()
        old_key = str(llm_out.get("api_key") or "").strip()
        old_norm_url = ""
        if old_raw_url:
            try:
                old_norm_url = normalize_http_url(old_raw_url)
            except ValueError:
                old_norm_url = ""

        new_raw_url = (
            str(llm_in.get("base_url") or "").strip() if "base_url" in llm_in else old_raw_url
        )
        new_norm_url = ""
        if new_raw_url:
            try:
                new_norm_url = normalize_http_url(new_raw_url)
            except ValueError as exc:
                return None, f"{label} Base URL 格式无效：{exc}"

        new_key_input = str(llm_in.get("api_key") or "").strip()
        clear_key = bool(llm_in.get("clear_api_key"))
        url_cleared = "base_url" in llm_in and not new_raw_url

        # 旧密钥只对它当初绑定的地址有效；早期数据没有绑定字段，按旧地址算
        key_norm_url = old_norm_url
        bound_raw_url = str(llm_out.get("api_key_base_url") or "").strip()
        if bound_raw_url:
            try:
                key_norm_url = normalize_http_url(bound_raw_url)
            except ValueError:
                key_norm_url = ""

        url_unchanged = "base_url" not in llm_in or new_raw_url == old_raw_url
        url_changed = bool(new_norm_url and old_key and not url_unchanged and new_norm_url != key_norm_url)
        if url_changed and not new_key_input and not clear_key:
            return (
                None,
                f"修改 {label} 的 API Base URL 时必须重新输入对应的 API Key（或先清空已存密钥），禁止保留旧密钥供新地址使用。",
            )
        stale_key = bool(old_key and not url_changed and not url_cleared and key_norm_url != new_norm_url)

        if "base_url" in llm_in:
            llm_out["base_url"] = new_raw_url
        if "model" in llm_in:
            llm_out["model"] = str(llm_in.get("model") or "").strip()
        if "fallback_models" in llm_in:
            raw_fb = llm_in.get("fallback_models")
            if isinstance(raw_fb, str):
                llm_out["fallback_models"] = [s.strip() for s in raw_fb.split(",") if s.strip()]
            elif isinstance(raw_fb, list):
                llm_out["fallback_models"] = [str(s).strip() for s in raw_fb if str(s).strip()]

        if clear_key:
            llm_out["api_key"] = ""
            llm_out["api_key_base_url"] = ""
        elif new_key_input:
            llm_out["api_key"] = new_key_input
            llm_out["api_key_base_url"] = new_norm_url
        elif url_cleared or url_changed or stale_key:
            llm_out["api_key"] = ""
            llm_out["api_key_base_url"] = ""

        return llm_out, ""

    if isinstance(payload.get("llm"), dict):
        llm_out, err = _merge_llm_block(payload["llm"], current.get("llm") or {}, "LLM")
        if err:
            return JSONResponse(status_code=400, content={"status": "error", "message": err})
        updates["llm"] = llm_out

    if isinstance(payload.get("chat_llm"), dict):
        chat_in = payload["chat_llm"]
        current_chat = current.get("chat_llm") if isinstance(current.get("chat_llm"), dict) else {}
        chat_mode = str(chat_in.get("mode") or current_chat.get("mode") or "shared").strip().lower()
        if chat_mode not in {"shared", "custom"}:
            chat_mode = "shared"
        if chat_mode == "custom":
            chat_out, err = _merge_llm_block(chat_in, current_chat, "前端助手")
            if err:
                return JSONResponse(status_code=400, content={"status": "error", "message": err})
        else:
            chat_out = dict(current_chat)
            # Only explicit shared settings can override the advisor. Older forms also
            # sent the hidden custom fields, which must remain scoped to their own URL.
            shared_override = not chat_in.get("base_url") and not current_chat.get("base_url")
            if shared_override and "model" in chat_in:
                chat_out["model"] = str(chat_in.get("model") or "").strip()
            if shared_override and "fallback_models" in chat_in:
                raw_fb = chat_in.get("fallback_models")
                if isinstance(raw_fb, str):
                    chat_out["fallback_models"] = [s.strip() for s in raw_fb.split(",") if s.strip()]
                elif isinstance(raw_fb, list):
                    chat_out["fallback_models"] = [str(s).strip() for s in raw_fb if str(s).strip()]
            if bool(chat_in.get("clear_api_key")):
                chat_out["api_key"] = ""
                chat_out["api_key_base_url"] = ""
        chat_out["mode"] = chat_mode
        if "thinking_effort" in chat_in or "thinking_effort" not in chat_out:
            chat_out["thinking_effort"] = normalize_thinking_effort(
                chat_in.get("thinking_effort", chat_out.get("thinking_effort")),
                default="auto",
            )
        updates["chat_llm"] = chat_out

    if isinstance(payload.get("llm_accounts"), list):
        existing_map = {
            str(acc["id"]): acc for acc in read_llm_accounts() if isinstance(acc, dict) and acc.get("id")
        }
        accounts_out: List[Dict[str, Any]] = []
        seen_ids: set = set()
        for idx, raw_acc in enumerate(payload["llm_accounts"]):
            if not isinstance(raw_acc, dict):
                continue
            acc_id = str(raw_acc.get("id") or "").strip()
            if not acc_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", acc_id):
                acc_id = f"prov_{secrets.token_hex(4)}"
            while acc_id in seen_ids:
                acc_id = f"prov_{secrets.token_hex(4)}"
            seen_ids.add(acc_id)
            name = str(raw_acc.get("name") or "").strip() or f"厂商 {idx + 1}"
            prev_acc = existing_map.get(acc_id) or {}
            merged_acc, err = _merge_llm_block(raw_acc, prev_acc, f"厂商「{name}」")
            if err:
                return JSONResponse(status_code=400, content={"status": "error", "message": err})
            raw_models = raw_acc.get("models")
            models: List[str] = []
            if isinstance(raw_models, list):
                for m in raw_models:
                    ms = str(m or "").strip()
                    if ms and ms not in models:
                        models.append(ms)
            elif isinstance(raw_models, str):
                for m in raw_models.split(","):
                    ms = m.strip()
                    if ms and ms not in models:
                        models.append(ms)
            elif isinstance(prev_acc.get("models"), list):
                models = [str(m).strip() for m in prev_acc["models"] if str(m).strip()]
            accounts_out.append({
                "id": acc_id,
                "name": name,
                "base_url": str(merged_acc.get("base_url") or ""),
                "api_key": str(merged_acc.get("api_key") or ""),
                "api_key_base_url": str(merged_acc.get("api_key_base_url") or ""),
                "models": models,
                "enabled": raw_acc.get("enabled", True) is not False,
            })
        updates["llm_accounts"] = accounts_out

    # 6. Desktop & addon toggles
    if isinstance(payload.get("desktop"), dict):
        desktop_in = payload["desktop"]
        desktop_out = dict(current.get("desktop") or {})
        for key in ("minimize_to_tray", "notify_on_finish", "auto_check_update"):
            if key in desktop_in:
                desktop_out[key] = bool(desktop_in[key])
        if "update_channel" in desktop_in:
            channel = str(desktop_in.get("update_channel") or "stable").strip()
            desktop_out["update_channel"] = channel if channel in {"stable", "beta"} else "stable"
        if "update_url" in desktop_in:
            raw_url = str(desktop_in.get("update_url") or "").strip()
            if raw_url:
                try:
                    normalize_http_url(raw_url)
                except ValueError as exc:
                    return JSONResponse(
                        status_code=400,
                        content={"status": "error", "message": f"更新源地址格式无效：{exc}"},
                    )
            desktop_out["update_url"] = raw_url
        updates["desktop"] = desktop_out

    if isinstance(payload.get("addons"), dict):
        addons_in = payload["addons"]
        addons_out = dict(current.get("addons") or {})
        for key in ("pytorch_enabled", "embedding_enabled"):
            if key in addons_in:
                addons_out[key] = bool(addons_in[key])
        updates["addons"] = addons_out

    try:
        await asyncio.to_thread(_prepare_settings_db, updates, current, payload)
        def save_and_rebind():
            with magic_storage.change_root(updates, current, payload.get("magic_plan_id"),
                                           switching_workspace="workspace_root" in payload) as change:
                with _settings_transaction(updates) as backup:
                    if change:
                        change[1].commit()
                    return backup, change[0] if change else None
        settings_backup, magic_change = await asyncio.to_thread(save_and_rebind)
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
        return JSONResponse(status_code=400, content={"status": "error", "message": f"设置未保存。{exc}"})

    if "db_path" in updates and _configured_db(read_settings()).resolve() != Path(database.DB_PATH).resolve():
        restart_fields.append("db_path")

    # Apply immediate hot-reloadable effects when safe; notify restart if a task is currently active
    hot_path_keys = [k for k in ("work_dir", "bo_runs_dir", "configs_dir") if k in updates and updates[k] != str(current.get(k) or "").strip()]
    deferred_due_to_running_task = False
    if hot_path_keys and "db_path" not in restart_fields and "data_dir" not in restart_fields:
        if not _sync_live_runtime_paths():
            deferred_due_to_running_task = True
            for key in hot_path_keys:
                if key not in restart_fields:
                    restart_fields.append(key)
    if "addons" in updates:
        mount_addon_paths()
    if "cst_install_dir" in updates or "cst_python_path" in updates:
        invalidate_cst_probe()
        await get_cst_probe(force=True)

    if deferred_due_to_running_task:
        msg = "设置已保存（当前有仿真任务正在运行，路径更改将在重启应用后生效）"
    elif restart_fields:
        msg = "设置已保存（部分路径更改将在重启应用后生效）"
    else:
        msg = "设置已保存"

    if settings_backup:
        msg += f"。目标目录原设置已备份到 {settings_backup}"
    if magic_change and magic_change["files"]:
        msg += f"。已核验 {magic_change['records']} 条 MAGIC 记录和 {magic_change['exports']} 份导出，原文件已保留"
    return {
        "status": "success",
        "message": msg,
        "settings_backup": settings_backup,
        "magic_change": magic_change,
        "restart_required": bool(restart_fields),
        "restart_fields": restart_fields,
        "cst_verification": cst_verification,
    }


def _saved_llm_for_scope(scope: str = "advisor", account_id: str = "") -> Dict[str, Any]:
    sc = str(scope or "advisor").strip().lower()
    if sc == "account" and account_id:
        for acc in read_llm_accounts():
            if str(acc.get("id") or "") == str(account_id).strip():
                return acc
        return {}
    if sc == "chat":
        raw_chat = read_settings().get("chat_llm")
        if isinstance(raw_chat, dict) and str(raw_chat.get("mode") or "shared").strip().lower() == "custom":
            return raw_chat
        return read_chat_llm_config() or {}
    return read_llm_config() or {}


def _resolve_llm_target(
    raw_req_url: str,
    raw_req_key: str,
    scope: str = "advisor",
    account_id: str = "",
) -> tuple:
    """这次请求该用哪个地址、哪把密钥，返回 (规范化地址, 密钥, 不能用时的原因)。

    已存的密钥只发给它绑定的那个地址：请求里没带密钥时，只有地址和已存的完全一样才借用。
    """
    saved = _saved_llm_for_scope(scope, account_id)
    try:
        target_url = normalize_http_url((raw_req_url or "").strip() or str(saved.get("base_url") or "").strip())
    except ValueError as exc:
        return "", "", str(exc)
    if not target_url:
        return "", "", "请先填写 Base URL 和 API Key。"
    if raw_req_key:
        return target_url, raw_req_key, ""
    saved_norm = ""
    bound_or_saved_url = str(saved.get("api_key_base_url") or saved.get("base_url") or "").strip()
    if bound_or_saved_url:
        try:
            saved_norm = normalize_http_url(bound_or_saved_url)
        except ValueError:
            saved_norm = ""
    if not saved_norm or target_url != saved_norm:
        return target_url, "", (
            "修改 API Base URL 时必须重新输入对应的 API Key"
            "（出于安全策略，不会将已保存的密钥发送至其他地址）。"
        )
    return target_url, str(saved.get("api_key") or "").strip(), ""


def build_chat_llm_options(*, fetch_remote: bool = True, force_refresh: bool = False) -> Dict[str, Any]:
    """Build safe model & effort options for the frontend AI assistant composer (never leaks keys).

    When fetch_remote=True, automatically fetches live GET /models from configured endpoints
    (cached for 10 min) so users sharing Advisor's key or adding providers without manually
    selecting models in Settings can immediately pick any available model directly in the frontend.
    """
    groups: List[Dict[str, Any]] = []
    chat_cfg = read_chat_llm_config()
    advisor_cfg = read_llm_config()
    raw_chat = read_settings().get("chat_llm") if isinstance(read_settings().get("chat_llm"), dict) else {}
    chat_mode = str(raw_chat.get("mode") or "shared").strip().lower()
    default_effort = normalize_thinking_effort(raw_chat.get("thinking_effort"), default="auto")

    # Collect enabled valid accounts up front so we can warm remote model lists concurrently
    valid_accounts: List[Dict[str, Any]] = []
    for acc in read_llm_accounts():
        if acc.get("enabled", True) is False:
            continue
        acc_key = str(acc.get("api_key") or "").strip()
        acc_url = str(acc.get("base_url") or "").strip()
        if not acc_key or not acc_url:
            continue
        try:
            norm_url = normalize_http_url(acc_url)
        except ValueError:
            continue
        bound_raw = str(acc.get("api_key_base_url") or "").strip()
        if bound_raw:
            try:
                if normalize_http_url(bound_raw) != norm_url:
                    continue
            except ValueError:
                continue
        valid_accounts.append(acc)

    if fetch_remote:
        targets: Dict[tuple, tuple] = {}

        def _register_target(cfg: Optional[Dict[str, Any]], *, skip_if_explicit: bool = False) -> None:
            if not isinstance(cfg, dict):
                return
            if skip_if_explicit and any(str(m).strip() for m in (cfg.get("models") or [])):
                return
            u = str(cfg.get("base_url") or "").strip()
            k = str(cfg.get("api_key") or "").strip()
            if not u or not k:
                return
            try:
                nu = normalize_http_url(u)
            except ValueError:
                return
            if not nu:
                return
            ck = _cache_key_for_remote(nu, k)
            if force_refresh or _get_cached_remote_models(nu, k) is None:
                targets[ck] = (nu, k)

        _register_target(chat_cfg)
        if chat_mode == "custom":
            _register_target(advisor_cfg)
        for acc in valid_accounts:
            _register_target(acc, skip_if_explicit=True)

        if len(targets) == 1:
            nu, k = next(iter(targets.values()))
            _fetch_remote_models_with_cache(nu, k, force_refresh=force_refresh)
        elif len(targets) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
                futs = [
                    pool.submit(_fetch_remote_models_with_cache, nu, k, force_refresh=force_refresh)
                    for nu, k in targets.values()
                ]
                for fut in futs:
                    try:
                        fut.result(timeout=6.0)
                    except Exception:  # noqa: BLE001
                        pass

    def _models_for_cfg(cfg: Dict[str, Any], *, explicit_only: bool = False) -> List[str]:
        out: List[str] = []
        explicit_models = [str(m).strip() for m in (cfg.get("models") or []) if str(m).strip()]
        if explicit_only and explicit_models:
            return list(dict.fromkeys(explicit_models))
        primary = str(cfg.get("model") or "").strip()
        if primary:
            out.append(primary)
        for fb in cfg.get("fallback_models") or []:
            s = str(fb or "").strip()
            if s and s not in out:
                out.append(s)
        for extra in explicit_models:
            if extra not in out:
                out.append(extra)
        try:
            norm = normalize_http_url(str(cfg.get("base_url") or ""))
        except ValueError:
            norm = ""
        api_key = str(cfg.get("api_key") or "").strip()
        for m in (_get_cached_remote_models(norm, api_key) or []):
            if m not in out:
                out.append(m)
        provider = _provider_for_url(norm) if norm else None
        for m in (provider or {}).get("models") or []:
            if m not in out:
                out.append(m)
        return out

    def _provider_name(base_url: str, fallback: str) -> str:
        try:
            norm = normalize_http_url(str(base_url or ""))
        except ValueError:
            norm = ""
        provider = _provider_for_url(norm) if norm else None
        return str((provider or {}).get("label") or fallback)

    default_provider_id = ""
    default_model = ""

    if chat_cfg:
        pname = _provider_name(chat_cfg.get("base_url", ""), "自定义接口")
        label = f"助手默认（共用顾问 · {pname}）" if chat_mode != "custom" else f"助手默认（独立 · {pname}）"
        models = _models_for_cfg(chat_cfg)
        groups.append({
            "provider_id": "chat_default",
            "label": label,
            "models": models,
        })
        default_provider_id = "chat_default"
        default_model = str(chat_cfg.get("model") or (models[0] if models else ""))

    # When chat uses custom config, also expose Advisor's provider as an option if configured
    if chat_mode == "custom" and advisor_cfg:
        pname = _provider_name(advisor_cfg.get("base_url", ""), "自定义接口")
        adv_models = _models_for_cfg(advisor_cfg)
        if adv_models:
            groups.append({
                "provider_id": "advisor",
                "label": f"后端顾问（{pname}）",
                "models": adv_models,
            })

    # Multi-provider pool entries
    for acc in valid_accounts:
        acc_url = str(acc.get("base_url") or "").strip()
        models = _models_for_cfg(acc, explicit_only=True)
        if not models:
            continue
        groups.append({
            "provider_id": str(acc["id"]),
            "label": str(acc.get("name") or _provider_name(acc_url, str(acc["id"]))),
            "models": models,
        })
        if not default_provider_id:
            default_provider_id = str(acc["id"])
            default_model = models[0]

    return {
        "available": bool(groups),
        "default_provider_id": default_provider_id,
        "default_model": default_model,
        "default_effort": default_effort,
        "efforts": [
            {"value": "auto", "label": "默认"},
            {"value": "off", "label": "关闭"},
            {"value": "low", "label": "低"},
            {"value": "high", "label": "高"},
            {"value": "max", "label": "极高"},
        ],
        "groups": groups,
    }


@settings_router.post("/settings/test_llm", dependencies=[Depends(require_settings_auth)])
async def api_test_llm(req: TestLlmRequest):
    base_url, api_key, problem = _resolve_llm_target(req.base_url, req.api_key, req.scope, req.account_id)
    if problem:
        return JSONResponse(status_code=400, content={"status": "error", "message": problem})

    if not api_key:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "请先填写 API Key。"},
        )

    saved_scope = _saved_llm_for_scope(req.scope, req.account_id)
    saved_models = saved_scope.get("models") if isinstance(saved_scope.get("models"), list) else []
    fallback_m = saved_scope.get("model") or (saved_models[0] if saved_models else "") or "gpt-4o-mini"
    model = (req.model or fallback_m).strip()

    def _probe_llm():
        url = base_url.rstrip("/") + "/chat/completions"
        body = json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 8,
        }).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        t0 = time.monotonic()
        with urllib.request.urlopen(request, timeout=12) as resp:
            status_code = getattr(resp, "status", 200)
            resp.read(512)
        return status_code, round((time.monotonic() - t0) * 1000)

    try:
        code, latency_ms = await asyncio.to_thread(_probe_llm)
        return {
            "status": "success",
            "message": f"LLM 接口连接成功（HTTP {code}，耗时 {latency_ms} ms，模型：{model}）",
            "latency_ms": latency_ms,
        }
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(300).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        return JSONResponse(
            status_code=400,
            content={
                "status": "error",
                "message": f"接口返回 HTTP {exc.code}：{detail or exc.reason}",
            },
        )
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": f"连接失败：{exc}"},
        )


@settings_router.post("/settings/list_models", dependencies=[Depends(require_settings_auth)])
async def api_list_models(req: ListModelsRequest):
    """模型下拉框的选项：先向厂商要（GET /models），要不到就只剩内置的常用型号。

    密钥的用法和“测试连通”一样，只发给它绑定的地址。返回的 models 是并集，去重、排好序。
    """
    target_url, api_key, problem = _resolve_llm_target(req.base_url, req.api_key, req.scope, req.account_id)
    if problem and not target_url:
        return JSONResponse(status_code=400, content={"status": "error", "message": problem})

    provider = _provider_for_url(target_url) if target_url else None
    merged = sorted(set((provider or {}).get("models") or []), key=str.lower)
    no_key = {
        "status": "success",
        "base_url": target_url,
        "remote": False,
        "remote_count": 0,
        "models": merged,
        "reason": "这个地址还没有可用的 API Key，填好后再点“刷新列表”",
    }
    if problem or not api_key:
        return no_key

    try:
        remote = await asyncio.to_thread(_fetch_remote_models, target_url, api_key)
    except urllib.error.HTTPError as exc:
        return {
            **no_key,
            "reason": f"厂商接口返回 HTTP {exc.code}（密钥不对，或这家厂商不支持列出模型）",
        }
    except Exception as exc:  # noqa: BLE001
        return {**no_key, "reason": f"连不上厂商接口（{type(exc).__name__}）"}

    _cache_remote_models(target_url, api_key, remote)
    merged = sorted(set(remote) | set(merged), key=str.lower)
    return {
        "status": "success",
        "base_url": target_url,
        "remote": True,
        "remote_count": len(remote),
        "models": merged,
        "reason": "",
    }


@settings_router.post("/browse_dir", dependencies=[Depends(require_settings_auth)])
def api_browse_dir(req: BrowseDirRequest):
    return _open_tk_dialog("dir", req.title, req.initial_dir)


@settings_router.post("/browse_file", dependencies=[Depends(require_settings_auth)])
def api_browse_file(req: BrowseFileRequest):
    filetypes = None
    if req.extensions:
        patterns = " ".join(f"*.{ext.lstrip('.')}" for ext in req.extensions)
        filetypes = [("Supported Files", patterns), ("All Files", "*.*")]
    return _open_tk_dialog("file", req.title, req.initial_dir, filetypes=filetypes)


# A WebView may open Settings while the startup request is still running.
# Share only release information. Installation always fetches a fresh manifest.
_UPDATE_CACHE_SECONDS = 60
_recent_updates = {}
_checking_updates = {}
_update_generation = 0


async def _check_desktop_feed(version, source, fallback):
    key = (version, source, fallback)
    now = time.monotonic()
    cached = _recent_updates.get(key)
    if cached and now - cached[0] < _UPDATE_CACHE_SECONDS:
        return {**cached[1], "cached": True}

    generation = _update_generation
    loop_key = (asyncio.get_running_loop(), key, generation)
    pending = _checking_updates.get(loop_key)
    if pending is None:
        async def run():
            try:
                result = await asyncio.to_thread(desktop_updater.check_for_update, version, source, fallback)
                if generation == _update_generation and result.get("status") == "success" and source in (
                        desktop_updater.GITHUB_UPDATE_URL, desktop_updater.GITEE_UPDATE_URL):
                    _recent_updates[key] = (time.monotonic(), result)
                return result
            finally:
                _checking_updates.pop(loop_key, None)
        pending = _checking_updates[loop_key] = asyncio.create_task(run())
    return await asyncio.shield(pending)


@settings_router.post("/desktop/check_update", dependencies=[Depends(require_settings_auth)])
async def api_desktop_check_update(payload: Optional[Dict[str, Any]] = None):
    body = payload if isinstance(payload, dict) else {}
    settings = read_settings()
    desktop_cfg = settings.get("desktop") or {}
    startup = body.get("startup") is True
    # The WebView opts in. A development shell can share the regular local backend.
    if startup and desktop_cfg.get("auto_check_update") is False:
        return {"status": "skipped", "has_update": False}
    preferred_url = str(
        body.get("update_url")
        if not startup and body.get("update_url") is not None
        else desktop_cfg.get("update_url") or ""
    ).strip() or desktop_updater.GITHUB_UPDATE_URL
    allow_fallback = bool(body.get("allow_fallback", True))
    current_version = get_app_version()
    if startup or body.get("reuse_recent") is True:
        return await _check_desktop_feed(current_version, preferred_url, allow_fallback)
    return await asyncio.to_thread(desktop_updater.check_for_update, current_version, preferred_url, allow_fallback)


@settings_router.get("/desktop/exit_state", dependencies=[Depends(require_settings_auth)])
def api_exit_state():
    # 保留桌面现有 running 协议。独立的 MAGIC 队列不占用 CST runner_slot。
    if admission_busy() or addon_installer.get_installer().snapshot().get("running"):
        return {"state": "busy"}
    task_id = get_running_task_id()
    if magic_busy():
        task_id = f"{task_id}、MAGIC 复核" if task_id else "MAGIC 复核"
    return {"state": "running", "task_id": task_id} if task_id else {"state": "idle"}


def _update_conflict():
    if not is_desktop_mode():
        return JSONResponse(status_code=409, content={"status": "error", "message": "请在桌面应用中安装更新。"})
    if addon_installer.get_installer().snapshot().get("running"):
        return JSONResponse(status_code=409, content={"status": "error", "message": "组件正在安装，请等待完成或先取消组件安装。"})
    if get_running_task_id() or magic_busy():
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "当前仍有正在运行的仿真任务，请先停止或等待完成后再安装更新。"},
        )


@settings_router.post("/desktop/install_update", dependencies=[Depends(require_settings_auth)])
async def api_desktop_install_update(payload: Dict[str, Any]):
    # The worker owns the reservation even if the HTTP client disconnects mid-download.
    @guard_task_start
    def download():
        conflict = _update_conflict()
        if conflict:
            return conflict
        if "download_url" in payload:
            raise ValueError("不接受指定文件地址，请重新检查更新。")
        return desktop_updater.download_update(
            get_app_version(),
            str(payload.get("source_url") or ""),
            str(payload.get("version") or ""),
            str(payload.get("kind") or ""),
            str(payload.get("sha256") or ""),
        )

    try:
        return await asyncio.to_thread(download)
    except ValueError as exc:
        # 下载前二次核验失败，旧的启动预取和仍在途的检查结果均不能重新填入缓存。
        global _update_generation
        _update_generation += 1
        _recent_updates.clear()
        return JSONResponse(status_code=400, content={"status": "error", "message": str(exc)})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            status_code=502,
            content={"status": "error", "message": f"下载更新包失败：{exc}"},
        )


@settings_router.post("/desktop/reserve_update", dependencies=[Depends(require_settings_auth)])
@guard_task_start
def api_desktop_reserve_update():
    # Tauri calls this immediately before launch. A new task may have started after staging.
    conflict = _update_conflict()
    if conflict:
        return conflict
    return {"status": "success", "reservation": reserve_installer()}


@settings_router.post("/desktop/cancel_update", dependencies=[Depends(require_settings_auth)])
def api_desktop_cancel_update(payload: Dict[str, Any]):
    if not is_desktop_mode() or not cancel_installer(str(payload.get("reservation") or "")):
        return JSONResponse(status_code=409, content={"status": "error", "message": "更新保留凭证已失效。"})
    return {"status": "success"}
