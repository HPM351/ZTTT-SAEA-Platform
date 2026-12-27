"""Local configuration, path separation, CST discovery, and addon detection.

Design goals:
- PyCharm / dev mode (default): zero behavior change; all paths stay under PROJECT_ROOT.
- Desktop / packaged mode (HPM_DESKTOP_MODE=1 or HPM_PRODUCTION=1): read-only APP_ROOT
  is separated from writable DATA_DIR (configured by the installer via bootstrap.json
  or HPM_DATA_DIR / DB_PATH), with optional addons loaded from ADDONS_DIR.
"""

from __future__ import annotations

import copy
import ctypes
import importlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import string
import sys
import tempfile
import time
import urllib.parse
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from dotenv import dotenv_values, load_dotenv

APP_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = APP_ROOT
ENV_FILE = PROJECT_ROOT / ".env"

_DOTENV_VALUES: Dict[str, Optional[str]] = (
    dotenv_values(ENV_FILE, interpolate=False) if ENV_FILE.is_file() else {}
)
load_dotenv(ENV_FILE, override=False, interpolate=False)

APP_NAME = "HPM_Opt"
_TRUTHY = {"1", "true", "yes", "on"}
_CST_SYS_PATH_ENTRIES: List[str] = []
_DLL_DIR_HANDLES: Dict[str, Any] = {}
_CST_DETECT_CACHE: Dict[str, Any] = {"ts": -1e9, "items": []}
_CST_DETECT_TTL = 60.0


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in _TRUTHY


def is_desktop_mode() -> bool:
    return _env_flag("HPM_DESKTOP_MODE", False)


def is_production_mode() -> bool:
    return is_desktop_mode() or _env_flag("HPM_PRODUCTION", False)


def _default_user_app_dir() -> Path:
    if os.name == "nt":
        local_app_data = os.getenv("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / APP_NAME
    return Path.home() / f".{APP_NAME.lower()}"


def _folder_in_use(path: Path) -> bool:
    # bootstrap.json is always written at the default location, whatever data folder is in use, so it alone
    # does not count.
    try:
        return any(entry.name not in {"bootstrap.json", "bo-mcp-clients"} for entry in path.iterdir())
    except PermissionError:
        # Do not treat another user's temporarily inaccessible workspace as empty.
        return True
    except OSError:
        return False


def _packaged_install_dir() -> Optional[Path]:
    # The folder a packaged program is installed in: <install>\app is this file's folder and runtime\ sits
    # next to it. The development layouts get None and keep their data where they always did.
    if APP_ROOT.name.lower() != "app":
        return None
    install_dir = APP_ROOT.parent
    if (install_dir / "runtime" / "python.exe").is_file():
        return install_dir
    return None


def _can_write_in(path: Path) -> bool:
    # Create the folder when missing and make sure a file can be written and removed in it. A folder created
    # here is taken away again when the probe fails, so an install folder that cannot be written is left as
    # it was.
    created = False
    try:
        path.mkdir()
        created = True
    except FileExistsError:
        pass
    except OSError:
        return False
    probe = path / f".write-probe-{os.getpid()}"
    try:
        probe.write_bytes(b"probe")
        probe.unlink()
    except OSError:
        if created:
            try:
                path.rmdir()
            except OSError:
                pass
        return False
    return True


_DEFAULT_DESKTOP_DATA_DIR: Optional[Path] = None


def existing_desktop_data_dir(install_dir: Optional[Path], legacy_dir: Path) -> Optional[Path]:
    """Read-only lookup shared with the MCP launcher. Keep in sync with backend.rs."""
    if _folder_in_use(legacy_dir):
        fallback = legacy_dir / "HPM_Data"
        if fallback.is_dir() and not any((legacy_dir / name).exists() for name in
                                         ("settings.json", "saea_data.db", "bo_runs", "magic_runs")):
            return fallback
        return legacy_dir
    if install_dir is not None:
        for name in ("data", "HPM_Data"):
            if _folder_in_use(install_dir / name):
                return install_dir / name
    return None


def _default_desktop_data_dir() -> Path:
    """Preserve older workspaces, including read-only ones. Only a new install gets HPM_Data."""
    global _DEFAULT_DESKTOP_DATA_DIR
    if _DEFAULT_DESKTOP_DATA_DIR is None:
        legacy_dir = _default_user_app_dir()
        install_dir = _packaged_install_dir()
        chosen = existing_desktop_data_dir(install_dir, legacy_dir)
        if chosen is None:
            chosen = legacy_dir
            if install_dir is not None:
                candidate = install_dir / "HPM_Data"
                chosen = candidate if _can_write_in(candidate) else legacy_dir / "HPM_Data"
        _DEFAULT_DESKTOP_DATA_DIR = chosen
    return _DEFAULT_DESKTOP_DATA_DIR


def get_bootstrap_path() -> Path:
    custom = os.getenv("HPM_BOOTSTRAP_FILE", "").strip()
    if custom:
        return Path(custom).expanduser()
    return _default_user_app_dir() / "bootstrap.json"


def read_bootstrap() -> Dict[str, Any]:
    path = get_bootstrap_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_bootstrap(updates: Dict[str, Any]) -> Path:
    path = get_bootstrap_path()
    current = read_bootstrap()
    for key, value in updates.items():
        if value is None:
            continue
        current[key] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def _clean_path(raw: Optional[str]) -> Optional[Path]:
    if not raw or not str(raw).strip():
        return None
    text = str(raw).strip()
    if text.lower().startswith("sqlite:///"):
        text = text[len("sqlite:///") :]
    return Path(text).expanduser()


def _read_json_dict(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _dev_settings_path() -> Path:
    env_file = _clean_path(os.getenv("HPM_SETTINGS_FILE"))
    if env_file is not None:
        return env_file
    return PROJECT_ROOT / "configs" / "app_settings.json"


class _ActiveWorkspace(NamedTuple):
    source: Path
    root: Path
    database: Path
    bo: Path
    configs: Path


_active_workspace: Optional[_ActiveWorkspace] = None


def _workspace_source() -> Path:
    # The desktop shell fixes both paths in the environment. The web server has a fixed settings file.
    return (_clean_path(os.getenv("HPM_SETTINGS_FILE")) or _clean_path(os.getenv("HPM_DATA_DIR"))
            or (get_bootstrap_path() if is_desktop_mode() else _dev_settings_path()))


def _pending_workspace() -> Optional[_ActiveWorkspace]:
    current = _active_workspace
    if current and current.source == _workspace_source():
        return current
    return None


@contextmanager
def defer_workspace_change(target: Optional[Path], active_db: Path):
    """Keep the open database paired with its current archives until restart, even during writes."""
    global _active_workspace
    if target is None:
        yield
        return
    previous = _active_workspace
    root = get_data_dir()
    _active_workspace = _ActiveWorkspace(_workspace_source(), root, active_db, get_bo_runs_dir(), get_configs_dir())
    try:
        yield
    except BaseException:
        _active_workspace = previous
        raise
    if target == root:
        _active_workspace = None


def get_data_dir() -> Path:
    env_dir = _clean_path(os.getenv("HPM_DATA_DIR"))
    if env_dir is not None:
        return env_dir
    current = _pending_workspace()
    if current:
        return current.root
    if is_desktop_mode():
        bootstrap = read_bootstrap()
        boot_dir = _clean_path(bootstrap.get("data_dir"))
        if boot_dir is not None:
            return boot_dir
        return _default_desktop_data_dir()
    # Non-desktop mode: honor user-configured data_dir from the fixed dev settings file
    settings_file = _dev_settings_path()
    dev_settings = _read_json_dict(settings_file)
    configured_dir = _clean_path(dev_settings.get("data_dir"))
    if configured_dir is not None:
        return configured_dir
    return PROJECT_ROOT


def get_settings_path() -> Path:
    env_file = _clean_path(os.getenv("HPM_SETTINGS_FILE"))
    if env_file is not None:
        return env_file
    if is_desktop_mode() or os.getenv("HPM_DATA_DIR"):
        return get_data_dir() / "settings.json"
    return PROJECT_ROOT / "configs" / "app_settings.json"


DEFAULT_GITHUB_UPDATE_URL = (
    "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/latest/download/latest.json"
)
DEFAULT_GITEE_UPDATE_URL = (
    "https://gitee.com/api/v5/repos/HPM-ZTTT/ZTTT-SAEA-Platform/releases/latest"
)


def get_app_version() -> str:
    """Return the current app version from VERSION (falling back to tauri.conf.json)."""
    version_file = APP_ROOT / "VERSION"
    try:
        text = version_file.read_text(encoding="utf-8-sig").strip()
        if text:
            return text
    except OSError:
        pass
    tauri_conf = APP_ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
    try:
        data = json.loads(tauri_conf.read_text(encoding="utf-8-sig"))
        ver = str(data.get("version") or "").strip()
        if ver:
            return ver
    except (OSError, ValueError, TypeError):
        pass
    return "0.0.0"  # 未带版本元数据，不能伪报为某个已发布版本


DEFAULT_SETTINGS: Dict[str, Any] = {
    "setup_completed": False,
    "cst_setup_skipped": False,
    "cst_allow_unverified": False,
    "cst_unverified_trust_path": "",
    "cst_install_dir": "",
    "cst_python_path": "",
    "magic_exe_path": "",
    "magic_template_dir": "",
    "magic_runs_dir": "",
    "data_dir": "",
    "db_mode": "new",
    "db_path": "",
    "work_dir": "",
    # 工程副本：keep 复制并保留 / clean 复制、任务成功结束后删除 / none 不复制，直接在源工程上跑（12-13）
    "project_copy_mode": "keep",
    "bo_runs_dir": "",
    "configs_dir": "",
    "embedding_model_dir": "",
    "embedding_kb_dir": "",
    "llm": {
        "base_url": "",
        "api_key": "",
        "api_key_base_url": "",
        "model": "",
        "fallback_models": [],
    },
    "desktop": {
        "minimize_to_tray": True,
        "notify_on_finish": True,
        "auto_check_update": True,
        "update_channel": "stable",
        "update_url": DEFAULT_GITHUB_UPDATE_URL,
    },
    "addons": {
        "pytorch_enabled": True,
        "embedding_enabled": True,
    },
}


def normalize_http_url(raw: Optional[str]) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL 必须以 http:// 或 https:// 开头并包含有效主机地址。")
    return urllib.parse.urlunsplit((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        parsed.path.rstrip("/"),
        "",
        "",
    ))


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def read_settings() -> Dict[str, Any]:
    path = get_settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            return _deep_merge(DEFAULT_SETTINGS, raw)
    except (OSError, ValueError):
        pass
    return copy.deepcopy(DEFAULT_SETTINGS)


def write_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    merged = _deep_merge(read_settings(), updates)
    path = get_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return merged


def get_db_path() -> Path:
    current = _pending_workspace()
    return current.database if current else configured_db_path(read_settings(), get_data_dir())


def configured_db_path(settings: Dict[str, Any], root: Path) -> Path:
    """Resolve a database for a specific root without changing the running one."""
    env_db = _clean_path(os.getenv("DB_PATH"))
    if env_db is not None:
        return env_db
    settings_db = _clean_path(settings.get("db_path"))
    if settings_db is not None:
        return settings_db
    if is_desktop_mode():
        bootstrap = read_bootstrap()
        boot_db = _clean_path(bootstrap.get("db_path"))
        if boot_db is not None:
            return boot_db
    return root / "saea_data.db"


def _uses_custom_data_dir() -> bool:
    if is_desktop_mode() or os.getenv("HPM_DATA_DIR"):
        return True
    try:
        return get_data_dir().resolve() != PROJECT_ROOT.resolve()
    except OSError:
        return str(get_data_dir()) != str(PROJECT_ROOT)


def get_configs_dir() -> Path:
    current = _pending_workspace()
    if current:
        return current.configs
    custom = _clean_path(read_settings().get("configs_dir"))
    if custom is not None:
        return custom
    return get_data_dir() / "configs"


def get_task_projects_dir() -> Path:
    env_work = _clean_path(os.getenv("HPM_WORK_DIR"))
    if env_work is not None:
        return env_work
    settings_work = _clean_path(read_settings().get("work_dir"))
    if settings_work is not None:
        return settings_work
    if _uses_custom_data_dir():
        return get_data_dir() / "task_projects"
    return PROJECT_ROOT / "backups" / "task_projects"


# 工程副本怎么处理（设置页“工程副本”）
PROJECT_COPY_MODES = ("keep", "clean", "none")


def get_project_copy_mode() -> str:
    """工程副本怎么处理：keep 复制并保留（默认）；clean 复制、任务成功结束后删除；none 不复制，直接在源工程上跑。
    设置里写了认不出的值按 keep。任务启动时现读，改了不用重启。"""
    mode = str(read_settings().get("project_copy_mode") or "keep")
    return mode if mode in PROJECT_COPY_MODES else "keep"


def get_project_copy_dir() -> Optional[Path]:
    """设置页填的工程副本目录（环境变量 HPM_WORK_DIR 优先）。填了，所有任务的副本都放在它的 <任务号> 子目录；
    没填返回 None，各任务用自己的默认位置。"""
    env_dir = _clean_path(os.getenv("HPM_WORK_DIR"))
    if env_dir is not None:
        return env_dir
    return _clean_path(read_settings().get("work_dir"))


def get_bo_runs_dir() -> Path:
    current = _pending_workspace()
    if current:
        return current.bo
    custom = _clean_path(read_settings().get("bo_runs_dir"))
    return custom if custom is not None else get_default_bo_runs_dir()


def get_magic_runs_dir(data_dir: Optional[Path] = None) -> Path:
    """Use the selected directory itself. Empty retains the 1.0 archive location."""
    raw = str(read_settings().get("magic_runs_dir") or "").strip()
    return Path(raw) if raw else (data_dir or get_data_dir()) / "magic_runs"


def get_default_bo_runs_dir() -> Path:
    """Destination used when importing a workspace and resetting the linked path."""
    if _uses_custom_data_dir():
        return get_data_dir() / "bo_runs"
    return PROJECT_ROOT / "backups" / "bo_runs"


def get_error_packages_dir() -> Path:
    env_out = _clean_path(os.getenv("ERRPACK_OUT_DIR"))
    if env_out is not None:
        return env_out
    return get_data_dir() / "error_packages"


def get_assistant_docs_dir() -> Path:
    """AI 助手“存为文档”写到哪：设置页“数据与存储 → 高级设置”里定的，每次保存时现读；留空就是数据目录下的 assistant_docs。"""
    custom = _clean_path(read_settings().get("assistant_docs_dir"))
    if custom is not None:
        return custom
    return get_data_dir() / "assistant_docs"


def get_logs_dir() -> Path:
    return get_data_dir() / "logs"


def get_models_dir() -> Path:
    env_models = _clean_path(os.getenv("HPM_MODELS_DIR"))
    if env_models is not None:
        return env_models
    if _uses_custom_data_dir():
        return get_data_dir() / "models"
    return PROJECT_ROOT / "models"


def get_addons_dir() -> Path:
    env_addons = _clean_path(os.getenv("HPM_ADDONS_DIR"))
    if env_addons is not None:
        return env_addons
    if is_desktop_mode():
        bootstrap = read_bootstrap()
        boot_addons = _clean_path(bootstrap.get("addons_dir"))
        if boot_addons is not None:
            return boot_addons
        app_addons = APP_ROOT / "addons"
        if app_addons.exists():
            return app_addons
        return get_data_dir() / "addons"
    return PROJECT_ROOT / "addons"


def get_lawlib_db_path() -> Path:
    target = get_data_dir() / "knowledge" / "lawlib.db"
    if target.exists() or os.environ.get("HPM_MCP_READONLY") == "1":
        return target
    seed = APP_ROOT / "knowledge" / "lawlib.seed.db"
    if not seed.is_file() and is_desktop_mode():
        # The desktop build ships the immutable snapshot under its runtime name.
        seed = APP_ROOT / "knowledge" / "lawlib.db"
    if seed.is_file() and seed != target:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # Publish only a complete copy, and never replace an existing user file.
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".seed-") as staging:
                staged = Path(staging) / target.name
                shutil.copyfile(seed, staged)
                if os.name == "nt":
                    os.rename(staged, target)  # On Windows this fails if target exists.
                else:
                    os.link(staged, target)
        except OSError:
            # Optional data: never let callers open the packaged snapshot for writes.
            pass
    return target


def get_rag_kb_dir() -> Path:
    settings_kb = _clean_path(read_settings().get("embedding_kb_dir"))
    if settings_kb is not None:
        return settings_kb
    env_kb = _clean_path(os.getenv("HPM_KB_DIR"))
    if env_kb is not None:
        return env_kb
    candidates = [
        get_addons_dir() / "embedding" / "kb_data",
        get_data_dir() / "knowledge" / "kb_data",
        APP_ROOT / "knowledge" / "kb_data",
    ]
    for path in candidates:
        if path.exists():
            return path
    return candidates[1] if (is_desktop_mode() or os.getenv("HPM_DATA_DIR")) else candidates[2]


def get_rag_model_dir() -> Path:
    settings_model = _clean_path(read_settings().get("embedding_model_dir"))
    if settings_model is not None:
        return settings_model
    env_model = _clean_path(os.getenv("HPM_EMBEDDING_MODEL_DIR"))
    if env_model is not None:
        return env_model
    candidates = [
        get_addons_dir() / "embedding" / "Qwen3-Embedding-0.6B",
        get_data_dir() / "models" / "embedding" / "Qwen3-Embedding-0.6B",
        APP_ROOT / "models" / "embedding" / "Qwen3-Embedding-0.6B",
    ]
    for path in candidates:
        if path.exists():
            return path
    return candidates[0] if is_desktop_mode() else candidates[2]


def get_magic_config() -> Dict[str, str]:
    settings = read_settings()
    exe = (settings.get("magic_exe_path") or os.getenv("MAGIC_EXE") or "").strip()
    template_dir = (
        settings.get("magic_template_dir") or os.getenv("MAGIC_TEMPLATE_DIR") or ""
    ).strip()
    return {"exe": exe, "template_dir": template_dir}


def _register_dll_directory(directory: Path) -> None:
    """Register a Windows DLL search directory once per normalized path (no handle leaks)."""
    if not hasattr(os, "add_dll_directory") or not directory.is_dir():
        return
    norm_key = os.path.normcase(os.path.normpath(str(directory)))
    if norm_key in _DLL_DIR_HANDLES:
        return
    try:
        _DLL_DIR_HANDLES[norm_key] = os.add_dll_directory(str(directory))
    except OSError:
        pass


def _recover_interrupted_addons(root):
    """恢复在旧目录改名后、接管前中断的安装，仅在本机后端启动执行。"""
    if os.environ.get("HPM_MCP_READONLY") == "1":
        return
    for name in ("pytorch", "embedding"):
        site = Path(root) / name / "site-packages"
        old = site.with_name("site-packages.old")
        if old.is_dir() and not site.exists():
            try:
                old.replace(site)
            except OSError:
                # 另一个进程仍占用时保留旧目录，组件修复也会在切换前再次核对。
                continue


def mount_addon_paths() -> List[str]:
    """Attach optional addon site-packages directories (PyTorch / Embedding) to sys.path."""
    mounted: List[str] = []
    settings = read_settings()
    addon_flags = settings.get("addons") or {}
    roots = [get_addons_dir()]
    data_addons = get_data_dir() / "addons"
    if data_addons != roots[0]:
        roots.append(data_addons)

    addon_names = []
    if addon_flags.get("pytorch_enabled", True):
        addon_names.append("pytorch")
    if addon_flags.get("embedding_enabled", True):
        addon_names.append("embedding")

    for root in roots:
        for addon in addon_names:
            for candidate in (root / addon / "site-packages", root / addon):
                if not candidate.is_dir():
                    continue
                path_str = str(candidate)
                if path_str not in sys.path:
                    sys.path.append(path_str)
                    mounted.append(path_str)
                _register_dll_directory(candidate / "torch" / "lib")
    return mounted


def is_addon_enabled(name: str) -> bool:
    addons = read_settings().get("addons") or {}
    return bool(addons.get(f"{name}_enabled", True))


def get_addons_status() -> Dict[str, Any]:
    mount_addon_paths()
    settings = read_settings()
    addon_flags = settings.get("addons") or {}
    addons_dir = get_addons_dir()

    # PyTorch addon status
    torch_spec = importlib.util.find_spec("torch")
    torch_installed = torch_spec is not None
    torch_version = ""
    torch_cuda = False
    torch_location = ""
    if torch_installed:
        try:
            import torch  # noqa: PLC0415

            torch_version = str(getattr(torch, "__version__", ""))
            torch_cuda = bool(torch.cuda.is_available() and getattr(torch.version, "cuda", None))
            torch_location = str(Path(torch.__file__).resolve().parent)
        except Exception as exc:  # noqa: BLE001
            torch_installed = False
            torch_version = f"加载异常: {exc}"

    # Local embedding RAG addon status
    has_st = importlib.util.find_spec("sentence_transformers") is not None
    has_chroma = importlib.util.find_spec("chromadb") is not None
    model_dir = get_rag_model_dir()
    kb_dir = get_rag_kb_dir()
    from engine.addon_installer import damaged_model_files
    custom = bool(settings.get("embedding_model_dir") or os.getenv("HPM_EMBEDDING_MODEL_DIR"))
    if custom:
        # 自定义模型与内置模型清单不一定相同。状态查询不导入代码、不加载权重。
        issues = [name for name in ("config.json", "tokenizer.json") if not (model_dir / name).is_file()]
        if not any(path.is_file() and path.stat().st_size for path in model_dir.glob("*.safetensors")):
            issues.append("*.safetensors")
    else:
        issues = damaged_model_files(model_dir)
    model_ready = not issues
    kb_ready = (kb_dir / "chroma.sqlite3").is_file()
    packages_ready = bool(torch_installed and has_st and has_chroma)

    return {
        "addons_dir": str(addons_dir),
        "pytorch": {
            "installed": torch_installed,
            "enabled": bool(addon_flags.get("pytorch_enabled", True)),
            "ready": bool(torch_installed and addon_flags.get("pytorch_enabled", True)),
            "version": torch_version,
            "cuda": torch_cuda,
            "location": torch_location,
        },
        "embedding": {
            "installed": bool(packages_ready and model_ready),
            "enabled": bool(addon_flags.get("embedding_enabled", True)),
            "ready": bool(packages_ready and model_ready and kb_ready and addon_flags.get("embedding_enabled", True)),
            "packages_ready": packages_ready,
            "has_sentence_transformers": has_st,
            "has_chromadb": has_chroma,
            "model_ready": model_ready,
            "model_custom": custom,
            "model_issues": issues,
            "kb_ready": kb_ready,
            "model_dir": str(model_dir),
            "kb_dir": str(kb_dir),
        },
    }


def _extract_cst_version(text: str) -> str:
    match = re.search(r"CST\s+Studio\s+Suite\s*(\d{4})", text, re.IGNORECASE)
    if match:
        return f"CST Studio Suite {match.group(1)}"
    match = re.search(r"(?:CST)[^\d]{0,12}(\d{4})", text, re.IGNORECASE)
    if match:
        return f"CST Studio Suite {match.group(1)}"
    return "CST Studio Suite"


_CST_PRIORITY_BINARIES = (
    "CST DESIGN ENVIRONMENT.exe",
    "CSTInfo_AMD64.dll",
    "CSTApplicationSettings_AMD64.dll",
    "CSTLogging_AMD64.dll",
    "CST DESIGN ENVIRONMENT_AMD64.exe",
)
_CST_TRUSTED_SIGNERS = (
    "dassault systemes",
    "dassault systèmes",
    "computer simulation technology",
    "cst ag",
    "cst gmbh",
)
_SIGNATURE_CACHE: Dict[Tuple[str, int, int], bool] = {}


def _is_valid_pe_file(binary_path: Path, min_size: int = 16384) -> bool:
    """Verify binary_path is a genuine non-empty Windows PE executable/DLL (blocks 0-byte / stub files)."""
    try:
        st = binary_path.stat()
        if st.st_size < min_size:
            return False
        with open(binary_path, "rb") as fp:
            dos = fp.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return False
            pe_offset = int.from_bytes(dos[60:64], "little")
            if pe_offset < 64 or pe_offset + 4 > st.st_size:
                return False
            fp.seek(pe_offset)
            return fp.read(4) == b"PE\x00\x00"
    except OSError:
        return False


def _extract_embedded_signer_names(path_str: str) -> List[str]:
    if os.name != "nt":
        return []
    from ctypes import wintypes  # noqa: PLC0415

    crypt32 = ctypes.windll.crypt32
    hstore = wintypes.HANDLE()
    hmsg = wintypes.HANDLE()
    ok = crypt32.CryptQueryObject(
        1,  # CERT_QUERY_OBJECT_FILE
        ctypes.c_wchar_p(path_str),
        1 << 10,  # CERT_QUERY_CONTENT_FLAG_PKCS7_SIGNED_EMBED
        2,  # CERT_QUERY_FORMAT_FLAG_BINARY
        0,
        None,
        None,
        None,
        ctypes.byref(hstore),
        ctypes.byref(hmsg),
        None,
    )
    if not ok:
        return []
    names: List[str] = []
    try:
        crypt32.CertEnumCertificatesInStore.restype = ctypes.c_void_p
        crypt32.CertEnumCertificatesInStore.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        crypt32.CertGetNameStringW.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        pctx = None
        while True:
            pctx = crypt32.CertEnumCertificatesInStore(hstore, pctx)
            if not pctx:
                break
            buf = ctypes.create_unicode_buffer(256)
            if crypt32.CertGetNameStringW(pctx, 4, 0, None, buf, 256) > 1:
                names.append(buf.value)
    finally:
        if hstore:
            crypt32.CertCloseStore(hstore, 0)
        if hmsg:
            crypt32.CryptMsgClose(hmsg)
    return names


def _verify_cst_binary_signature(binary_path: Path) -> bool:
    """Verify via Windows Authenticode that a CST binary is validly signed by Dassault / CST.

    Runs offline (~7-30ms per file) using wintrust.WinVerifyTrust + crypt32.CryptQueryObject.
    """
    if not _is_valid_pe_file(binary_path):
        return False
    st = binary_path.stat()
    cache_key = (os.path.normcase(str(binary_path)), st.st_size, st.st_mtime_ns)
    if cache_key in _SIGNATURE_CACHE:
        return _SIGNATURE_CACHE[cache_key]

    if os.name != "nt":
        _SIGNATURE_CACHE[cache_key] = True
        return True

    from ctypes import wintypes  # noqa: PLC0415

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _WINTRUST_FILE_INFO(ctypes.Structure):
        _fields_ = [
            ("cbStruct", wintypes.DWORD),
            ("pcwszFilePath", wintypes.LPCWSTR),
            ("hFile", wintypes.HANDLE),
            ("pgKnownSubject", ctypes.POINTER(_GUID)),
        ]

    class _WINTRUST_DATA(ctypes.Structure):
        _fields_ = [
            ("cbStruct", wintypes.DWORD),
            ("pPolicyCallbackData", ctypes.c_void_p),
            ("pSIPClientData", ctypes.c_void_p),
            ("dwUIChoice", wintypes.DWORD),
            ("fdwRevocationChecks", wintypes.DWORD),
            ("dwUnionChoice", wintypes.DWORD),
            ("pFile", ctypes.POINTER(_WINTRUST_FILE_INFO)),
            ("dwStateAction", wintypes.DWORD),
            ("hWVTStateData", wintypes.HANDLE),
            ("pwszURLReference", wintypes.LPCWSTR),
            ("dwProvFlags", wintypes.DWORD),
            ("dwUIContext", wintypes.DWORD),
            ("pSignatureSettings", ctypes.c_void_p),
        ]

    path_str = str(binary_path)
    action = _GUID(
        0x00AAC56B,
        0xCD44,
        0x11D0,
        (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
    )
    fi = _WINTRUST_FILE_INFO(ctypes.sizeof(_WINTRUST_FILE_INFO), path_str, None, None)
    wd = _WINTRUST_DATA()
    wd.cbStruct = ctypes.sizeof(_WINTRUST_DATA)
    wd.dwUIChoice = 2  # WTD_UI_NONE
    wd.fdwRevocationChecks = 0  # WTD_REVOKE_NONE
    wd.dwUnionChoice = 1  # WTD_CHOICE_FILE
    wd.pFile = ctypes.pointer(fi)
    wd.dwProvFlags = 0x1000  # WTD_CACHE_ONLY_URL_RETRIEVAL (offline fast)

    try:
        status = ctypes.windll.wintrust.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(wd))
    except OSError:
        _SIGNATURE_CACHE[cache_key] = False
        return False
    if status != 0:
        _SIGNATURE_CACHE[cache_key] = False
        return False

    signer_names = _extract_embedded_signer_names(path_str)
    matched_signer = any(
        any(token in name.lower() for token in _CST_TRUSTED_SIGNERS)
        for name in signer_names
    )
    _SIGNATURE_CACHE[cache_key] = matched_signer
    return matched_signer


def _inspect_cst_library_dir(lib_dir: Path) -> Dict[str, Any]:
    """Inspect a candidate `python_cst_libraries` directory.

    Returns:
      {
        "structure_ok": bool,          # valid python_cst_libraries/cst layout + real PE CST binary
        "signature_status": str,       # "valid" | "signed_unverified" | "unsigned" | "invalid"
        "signed_binary": str,
        "detail": str,
      }
    """
    invalid = {
        "structure_ok": False,
        "signature_status": "invalid",
        "signed_binary": "",
        "detail": "未在所选目录中找到真实的 CST 安装程序文件或 AMD64\\python_cst_libraries\\cst。",
    }
    if not lib_dir.is_dir() or lib_dir.name.lower() != "python_cst_libraries":
        return invalid

    cst_pkg = lib_dir / "cst"
    has_interface = (
        (cst_pkg / "__init__.py").is_file()
        and (
            (cst_pkg / "interface.py").is_file()
            or (cst_pkg / "interface" / "__init__.py").is_file()
            or any(cst_pkg.glob("interface*.pyd"))
            or (any((cst_pkg / "interface").glob("*.pyd")) if (cst_pkg / "interface").is_dir() else False)
        )
    )
    if not has_interface:
        return invalid

    try:
        resolved_lib = lib_dir.resolve()
        resolved_pkg = cst_pkg.resolve()
        if os.path.commonpath([str(resolved_lib), str(resolved_pkg)]) != str(resolved_lib):
            return invalid
    except (OSError, ValueError):
        return invalid

    parent = resolved_lib.parent
    install_root = parent.parent if parent.name.lower() == "amd64" else parent

    checked = set()
    candidates: List[Path] = []
    for base in (install_root, parent):
        for name in _CST_PRIORITY_BINARIES:
            cand = base / name
            key = os.path.normcase(str(cand))
            if key not in checked and cand.is_file():
                checked.add(key)
                candidates.append(cand)
    for base in (install_root, parent):
        try:
            for pattern in ("CST*.exe", "CST*.dll"):
                for cand in base.glob(pattern):
                    key = os.path.normcase(str(cand))
                    if key not in checked and cand.is_file():
                        checked.add(key)
                        candidates.append(cand)
                    if len(candidates) >= 16:
                        break
        except OSError:
            continue

    pe_binaries = [b for b in candidates[:16] if _is_valid_pe_file(b)]
    if not pe_binaries:
        return {
            "structure_ok": False,
            "signature_status": "invalid",
            "signed_binary": "",
            "detail": "所选目录下未检测到真实的 CST 可执行程序或动态库（空文件或伪造文件已拦截）。",
        }

    # Check Authenticode signature; valid signature passes directly, otherwise surface advisory warning
    embedded_official = ""
    for binary in pe_binaries:
        if _verify_cst_binary_signature(binary):
            return {
                "structure_ok": True,
                "signature_status": "valid",
                "signed_binary": str(binary),
                "detail": "已通过 CST 官方数字签名与目录结构校验。",
            }
        if not embedded_official and os.name == "nt":
            names = _extract_embedded_signer_names(str(binary))
            if any(any(tok in n.lower() for tok in _CST_TRUSTED_SIGNERS) for n in names):
                embedded_official = str(binary)

    if embedded_official:
        return {
            "structure_ok": True,
            "signature_status": "signed_unverified",
            "signed_binary": embedded_official,
            "detail": "目录结构有效且检测到 Dassault/CST 签名证书，但离线签名链未通过（常见于断网机器未缓存证书链或补丁版本）。确认该目录为本机真实 CST 后可选择“仍然使用”。",
        }
    return {
        "structure_ok": True,
        "signature_status": "unsigned",
        "signed_binary": str(pe_binaries[0]),
        "detail": "目录结构有效，但未检测到通过离线校验的 CST 官方数字签名。确认该目录为本机真实 CST 后可选择“仍然使用”。",
    }


def _is_valid_cst_library_dir(lib_dir: Path, require_signature: bool = True) -> bool:
    info = _inspect_cst_library_dir(lib_dir)
    if not info["structure_ok"]:
        return False
    if require_signature:
        return info["signature_status"] == "valid"
    return True


def _same_path(left: Optional[str], right: Optional[str]) -> bool:
    """两个路径写法是否指向同一位置（不分大小写、斜杠方向、末尾斜杠）。"""
    a = str(left or "").strip().strip('"')
    b = str(right or "").strip().strip('"')
    if not a or not b:
        return False
    return os.path.normcase(os.path.abspath(os.path.expanduser(a))) == os.path.normcase(
        os.path.abspath(os.path.expanduser(b))
    )


def cst_paths_same_library(raw_a: Optional[str], raw_b: Optional[str]) -> bool:
    """两种写法（安装根目录 / AMD64 / python_cst_libraries / 包目录 / 程序文件）是否解析到同一个库目录。"""
    _, lib_a = normalize_cst_path(raw_a, allow_unverified=True)
    _, lib_b = normalize_cst_path(raw_b, allow_unverified=True)
    return bool(lib_a) and bool(lib_b) and _same_path(lib_a, lib_b)


def cst_unverified_trust_covers(settings: Dict[str, Any], raw_path: Optional[str]) -> bool:
    """用户手动信任过的是哪一个库目录；请求的路径解析到同一个目录时这份信任才有效。"""
    trust = str(settings.get("cst_unverified_trust_path") or "").strip()
    if not trust or not settings.get("cst_allow_unverified"):
        return False
    _, lib_dir = normalize_cst_path(raw_path, allow_unverified=True)
    return bool(lib_dir) and _same_path(lib_dir, trust)


def normalize_cst_path(raw_path: Optional[str], allow_unverified: bool = False) -> Tuple[str, str]:
    """Normalize any user-picked CST path into (install_dir, python_cst_libraries_dir).

    When allow_unverified=False (default), requires a valid Authenticode signature.
    When allow_unverified=True (explicit user override for offline/patched CST), requires
    valid directory layout + real non-empty PE CST binary.
    """
    if not raw_path or not str(raw_path).strip():
        return "", ""
    path = Path(str(raw_path).strip().strip('"')).expanduser()
    if path.is_file():
        path = path.parent

    candidates: List[Path] = []
    lower_name = path.name.lower()
    if lower_name == "cst":
        candidates.append(path.parent)
    if lower_name == "python_cst_libraries":
        candidates.append(path)
    candidates.extend([
        path / "AMD64" / "python_cst_libraries",
        path / "python_cst_libraries",
        path / "Library" / "python_cst_libraries",
    ])
    for parent in list(path.parents)[:4]:
        if parent.name.lower() == "python_cst_libraries":
            candidates.append(parent)
        elif (parent / "python_cst_libraries").is_dir():
            candidates.append(parent / "python_cst_libraries")
        elif (parent / "AMD64" / "python_cst_libraries").is_dir():
            candidates.append(parent / "AMD64" / "python_cst_libraries")

    seen = set()
    for cand in candidates:
        key = str(cand).lower()
        if key in seen:
            continue
        seen.add(key)
        if _is_valid_cst_library_dir(cand, require_signature=not allow_unverified):
            lib_dir = cand.resolve()
            if lib_dir.parent.name.lower() == "amd64":
                install_dir = lib_dir.parent.parent
            else:
                install_dir = lib_dir.parent
            return str(install_dir), str(lib_dir)

    return str(path), ""


def inspect_cst_candidate(raw_path: Optional[str]) -> Dict[str, Any]:
    """Return both structure/PE validity and Authenticode signature status without importing."""
    install_dir, python_path = normalize_cst_path(raw_path, allow_unverified=True)
    if not python_path:
        return {
            "structure_ok": False,
            "signature_status": "invalid",
            "install_dir": install_dir,
            "python_path": "",
            "version": "",
            "detail": "未在所选目录中找到真实 CST 程序文件及 AMD64\\python_cst_libraries\\cst，请选择 CST Studio Suite 安装根目录。",
        }
    info = _inspect_cst_library_dir(Path(python_path))
    return {
        **info,
        "install_dir": install_dir,
        "python_path": python_path,
        "version": _extract_cst_version(install_dir or python_path),
    }


def _scan_registry_cst_dirs() -> List[str]:
    if os.name != "nt":
        return []
    found: List[str] = []
    try:
        import winreg  # noqa: PLC0415
    except ImportError:
        return found

    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\CST AG"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\CST AG"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Dassault Systemes"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                sub_count, val_count, _ = winreg.QueryInfoKey(key)
                for i in range(val_count):
                    try:
                        _, value, _ = winreg.EnumValue(key, i)
                        if isinstance(value, str) and "cst" in value.lower() and (":\\" in value):
                            found.append(value)
                    except OSError:
                        continue
                for i in range(sub_count):
                    try:
                        name = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, name) as child:
                            is_cst = "cst" in name.lower() or "cst" in subkey.lower()
                            display = ""
                            install_loc = ""
                            for field in ("DisplayName", "InstallLocation", "INSTALLDIR", "Path", "InstallPath"):
                                try:
                                    val, _ = winreg.QueryValueEx(child, field)
                                    if isinstance(val, str):
                                        if field == "DisplayName":
                                            display = val
                                        elif val.strip():
                                            install_loc = val.strip()
                                except OSError:
                                    continue
                            if (is_cst or "cst studio suite" in display.lower()) and install_loc:
                                found.append(install_loc)
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def detect_cst_installations(force_refresh: bool = False) -> List[Dict[str, str]]:
    """Discover installed CST Studio Suite copies from settings, env, registry, and drives."""
    now = time.monotonic()
    if not force_refresh and (now - _CST_DETECT_CACHE["ts"] < _CST_DETECT_TTL):
        return copy.deepcopy(_CST_DETECT_CACHE["items"])

    raw_candidates: List[Tuple[str, str]] = []
    settings = read_settings()
    for field in ("cst_python_path", "cst_install_dir"):
        val = (settings.get(field) or "").strip()
        if val:
            raw_candidates.append((val, "settings"))

    env_cst = os.getenv("CST_PYTHON_PATH", "").strip()
    if env_cst:
        raw_candidates.append((env_cst, "env"))

    for key, value in os.environ.items():
        if "CST" not in key.upper() and "CST" not in value.upper():
            continue
        for chunk in value.split(os.pathsep):
            if "cst" in chunk.lower():
                raw_candidates.append((chunk.strip(), "env"))

    for reg_path in _scan_registry_cst_dirs():
        raw_candidates.append((reg_path, "registry"))

    if os.name == "nt":
        for drive in string.ascii_uppercase[2:8]:  # C..H
            root = Path(f"{drive}:\\")
            if not root.exists():
                continue
            search_bases = [
                root,
                root / "Program Files",
                root / "Program Files (x86)",
                root / "Program Files" / "Dassault Systemes",
                root / "Program Files (x86)" / "Dassault Systemes",
            ]
            for base in search_bases:
                if not base.is_dir():
                    continue
                try:
                    for entry in base.iterdir():
                        if entry.is_dir() and "cst studio suite" in entry.name.lower():
                            raw_candidates.append((str(entry), "scan"))
                except OSError:
                    continue

    results: List[Dict[str, str]] = []
    seen = set()
    for raw, source in raw_candidates:
        info = inspect_cst_candidate(raw)
        python_path = info["python_path"]
        install_dir = info["install_dir"]
        if not python_path:
            continue
        norm_key = os.path.normcase(os.path.normpath(python_path))
        if norm_key in seen:
            continue
        seen.add(norm_key)
        version = info["version"] or _extract_cst_version(install_dir or python_path)
        year_match = re.search(r"(\d{4})", version)
        sort_year = int(year_match.group(1)) if year_match else 0
        results.append({
            "install_dir": install_dir,
            "python_path": python_path,
            "version": version,
            "source": source,
            "signature_status": info["signature_status"],
            "_year": str(sort_year),
        })

    results.sort(
        key=lambda item: (
            item["signature_status"] == "valid",
            int(item["_year"]),
            item["source"] == "settings",
        ),
        reverse=True,
    )
    for item in results:
        item.pop("_year", None)
    _CST_DETECT_CACHE["ts"] = now
    _CST_DETECT_CACHE["items"] = copy.deepcopy(results)
    return results


def _inject_cst_sys_path(python_path: str, allow_unverified: bool = False) -> None:
    lib_dir = Path(python_path)
    if not _is_valid_cst_library_dir(lib_dir, require_signature=not allow_unverified):
        raise ValueError(f"非法的 CST Python 库目录，拒绝加入模块搜索路径: {python_path}")
    norm = os.path.normpath(str(lib_dir.resolve()))
    for old in list(_CST_SYS_PATH_ENTRIES):
        if old != norm:
            if old in sys.path:
                try:
                    sys.path.remove(old)
                except ValueError:
                    pass
            old_amd64 = os.path.normcase(os.path.normpath(str(Path(old).parent)))
            handle = _DLL_DIR_HANDLES.pop(old_amd64, None)
            if handle is not None and hasattr(handle, "close"):
                try:
                    handle.close()
                except OSError:
                    pass
            _CST_SYS_PATH_ENTRIES.remove(old)
    if norm not in sys.path:
        sys.path.append(norm)
    if norm not in _CST_SYS_PATH_ENTRIES:
        _CST_SYS_PATH_ENTRIES.append(norm)

    amd64_dir = Path(norm).parent
    if amd64_dir.name.lower() == "amd64" and amd64_dir.is_dir():
        amd64_str = str(amd64_dir)
        current_path = os.environ.get("PATH", "")
        if amd64_str.lower() not in current_path.lower():
            os.environ["PATH"] = amd64_str + os.pathsep + current_path
        _register_dll_directory(amd64_dir)


def ensure_cst_on_sys_path(explicit_path: Optional[str] = None) -> Optional[str]:
    """Resolve CST python libraries path by priority and inject into sys.path."""
    settings = read_settings()
    candidates: List[str] = []
    if explicit_path:
        candidates.append(explicit_path)
    for field in ("cst_python_path", "cst_install_dir"):
        val = (settings.get(field) or "").strip()
        if val:
            candidates.append(val)
    env_cst = os.getenv("CST_PYTHON_PATH", "").strip()
    if env_cst:
        candidates.append(env_cst)

    # 签名有效的直接用
    for raw in candidates:
        _, python_path = normalize_cst_path(raw)
        if python_path:
            _inject_cst_sys_path(python_path, allow_unverified=False)
            return python_path

    # 签名没过的，只有用户明确信任过这个目录才用（信任认目录，不跟着别的路径走）
    for raw in candidates:
        if cst_unverified_trust_covers(settings, raw):
            _, python_path = normalize_cst_path(raw, allow_unverified=True)
            if python_path:
                _inject_cst_sys_path(python_path, allow_unverified=True)
                return python_path

    detected = detect_cst_installations()
    for item in detected:
        if item.get("signature_status") == "valid":
            _inject_cst_sys_path(item["python_path"], allow_unverified=False)
            return item["python_path"]
    return None


def verify_cst_path(raw_path: Optional[str], allow_unverified: bool = False) -> Dict[str, Any]:
    """Validate a CST install/library path and verify `import cst.interface` succeeds.

    If directory layout & PE binaries are valid but offline Authenticode verification did not
    succeed, returns `requires_confirm=True` (without importing) unless allow_unverified=True.
    """
    info = inspect_cst_candidate(raw_path)
    install_dir = info["install_dir"]
    python_path = info["python_path"]
    sig_status = info["signature_status"]

    if not info["structure_ok"] or not python_path:
        return {
            "valid": False,
            "requires_confirm": False,
            "signature_status": "invalid",
            "install_dir": install_dir,
            "python_path": "",
            "version": "",
            "detail": info["detail"],
        }

    if sig_status != "valid" and not allow_unverified:
        return {
            "valid": False,
            "requires_confirm": True,
            "signature_status": sig_status,
            "install_dir": install_dir,
            "python_path": python_path,
            "version": info["version"],
            "detail": info["detail"],
        }

    existing_cst = sys.modules.get("cst")
    existing_file = getattr(existing_cst, "__file__", "") if existing_cst else ""
    if existing_cst is not None and python_path.lower() not in str(existing_file).lower():
        for mod_name in [k for k in list(sys.modules) if k == "cst" or k.startswith("cst.")]:
            sys.modules.pop(mod_name, None)

    _inject_cst_sys_path(python_path, allow_unverified=allow_unverified)
    importlib.invalidate_caches()
    try:
        import cst.interface  # noqa: F401, PLC0415
    except Exception as exc:  # noqa: BLE001
        return {
            "valid": False,
            "requires_confirm": False,
            "signature_status": sig_status,
            "install_dir": install_dir,
            "python_path": python_path,
            "version": info["version"],
            "detail": f"找到库目录但导入 cst.interface 失败（{type(exc).__name__}: {exc}）。请确认 CST 与当前 Python 架构匹配。",
        }

    version = info["version"] or _extract_cst_version(install_dir or python_path)
    warning = "" if sig_status == "valid" else "（已由用户手动信任，离线签名未校验）"
    return {
        "valid": True,
        "requires_confirm": False,
        "signature_status": sig_status,
        "install_dir": install_dir,
        "python_path": python_path,
        "version": f"{version} (AMD64)",
        "detail": f"已成功识别 {version}，可正常调用 cst.interface{warning}",
    }


def read_llm_config(config_path=None):
    """Keep the endpoint, model and credential from the same configuration source."""
    config_path = config_path or os.getenv("HPM_LLM_CONFIG")
    if config_path:
        path = Path(config_path).expanduser()
        try:
            config = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        if isinstance(config, dict) and config.get("api_key") and config.get("base_url"):
            return config
        return None

    # Explicit environment override (e.g., process env or unit tests overriding .env)
    env_key = os.getenv("LLM_API_KEY")
    dotenv_key = _DOTENV_VALUES.get("LLM_API_KEY")
    if env_key and env_key != dotenv_key:
        return {
            "api_key": env_key,
            "base_url": os.getenv("LLM_BASE_URL") or "https://api.openai.com/v1",
            "model": os.getenv("LLM_MODEL") or "gpt-4o-mini",
        }

    # User settings saved from the Settings page
    llm_settings = read_settings().get("llm") or {}
    raw_settings_url = str(llm_settings.get("base_url") or "").strip()
    raw_settings_key = str(llm_settings.get("api_key") or "").strip()
    settings_norm_url = ""

    def _adopt_source(config: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """密钥来自 .env 或用户主目录的配置文件时，按设置页里填的地址和选的模型来核对、补全。

        设置页没填过地址：原样生效。填了地址却没有密钥：只有这个来源的地址和设置页的一模一样
        才借用它的密钥，模型和备用模型按设置页里选的来；地址对不上的一律不用。
        """
        if not config or not settings_norm_url:
            return config
        try:
            if normalize_http_url(config.get("base_url")) != settings_norm_url:
                return None
        except ValueError:
            return None
        picked_model = str(llm_settings.get("model") or "").strip()
        if picked_model:
            config["model"] = picked_model
        if "fallback_models" in llm_settings:
            config["fallback_models"] = [
                str(m).strip() for m in (llm_settings.get("fallback_models") or []) if str(m).strip()
            ]
        return config

    if raw_settings_url:
        # Once the user explicitly configured a settings base_url, never silently fall back
        # to a different provider's key in .env or ~/.hpm_llm.json.
        try:
            settings_norm_url = normalize_http_url(raw_settings_url)
        except ValueError:
            return None
        if not settings_norm_url:
            return None
        if raw_settings_key:
            bound_url = str(llm_settings.get("api_key_base_url") or "").strip()
            try:
                norm_bound = normalize_http_url(bound_url) if bound_url else ""
            except ValueError:
                return None
            if norm_bound and norm_bound != settings_norm_url:
                return None
            result = {
                "api_key": raw_settings_key,
                "base_url": raw_settings_url,
                "model": str(llm_settings.get("model") or "gpt-4o-mini").strip(),
            }
            fallbacks = llm_settings.get("fallback_models")
            if isinstance(fallbacks, list) and fallbacks:
                result["fallback_models"] = [str(m).strip() for m in fallbacks if str(m).strip()]
            return result

    # Fallback to .env loaded key (only when settings.json has no custom LLM base_url)
    if env_key:
        return _adopt_source({
            "api_key": env_key,
            "base_url": os.getenv("LLM_BASE_URL") or "https://api.openai.com/v1",
            "model": os.getenv("LLM_MODEL") or "gpt-4o-mini",
        })

    # Legacy home JSON fallback
    path = Path.home() / ".hpm_llm.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if isinstance(config, dict) and config.get("api_key") and config.get("base_url"):
        return _adopt_source(config)
    return None


CHAT_THINKING_EFFORTS: Tuple[str, ...] = ("auto", "off", "low", "high", "max")


def normalize_thinking_effort(raw: Any, default: str = "auto") -> str:
    val = str(raw or "").strip().lower()
    if val in CHAT_THINKING_EFFORTS:
        return val
    if val in {"disabled", "none", "false"}:
        return "off"
    if val == "medium":
        return "high"
    return default if default in CHAT_THINKING_EFFORTS else "auto"


def _bound_entry_config(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return usable {base_url, api_key, model, fallback_models} if key is strictly bound to base_url."""
    if not isinstance(entry, dict):
        return None
    raw_url = str(entry.get("base_url") or "").strip()
    raw_key = str(entry.get("api_key") or "").strip()
    if not raw_url or not raw_key:
        return None
    try:
        norm_url = normalize_http_url(raw_url)
    except ValueError:
        return None
    if not norm_url:
        return None
    bound_url = str(entry.get("api_key_base_url") or "").strip()
    if bound_url:
        try:
            norm_bound = normalize_http_url(bound_url)
        except ValueError:
            return None
        if norm_bound != norm_url:
            return None
    out: Dict[str, Any] = {
        "base_url": raw_url,
        "api_key": raw_key,
        "model": str(entry.get("model") or "").strip(),
    }
    fallbacks = entry.get("fallback_models")
    if isinstance(fallbacks, list) and fallbacks:
        out["fallback_models"] = [str(m).strip() for m in fallbacks if str(m).strip()]
    models = entry.get("models")
    if isinstance(models, list) and models:
        out["models"] = [str(m).strip() for m in models if str(m).strip()]
    return out


def read_chat_llm_config() -> Optional[Dict[str, Any]]:
    """Read the default effective configuration for the frontend AI chat assistant.

    - mode == "custom": uses settings["chat_llm"] exclusively (never falls back to Advisor key).
    - mode == "shared" (default): use the Advisor's settings. A saved custom provider's
      model names remain private to it. Legacy explicit shared overrides have no custom URL.
    """
    settings = read_settings()
    chat_cfg = settings.get("chat_llm") if isinstance(settings.get("chat_llm"), dict) else {}
    mode = str(chat_cfg.get("mode") or "shared").strip().lower()
    if mode not in {"shared", "custom"}:
        mode = "shared"
    default_effort = normalize_thinking_effort(chat_cfg.get("thinking_effort"), default="auto")

    if mode == "custom":
        bound = _bound_entry_config(chat_cfg)
        if not bound:
            return None
        bound["model"] = bound.get("model") or "gpt-4o-mini"
        bound["mode"] = "custom"
        bound["thinking_effort"] = default_effort
        return bound

    advisor = read_llm_config()
    if not advisor:
        return None
    result = dict(advisor)
    shared = {} if chat_cfg.get("base_url") else chat_cfg
    custom_model = str(shared.get("model") or "").strip()
    if custom_model:
        result["model"] = custom_model
    custom_fb = shared.get("fallback_models")
    if isinstance(custom_fb, list) and any(str(m).strip() for m in custom_fb):
        result["fallback_models"] = [str(m).strip() for m in custom_fb if str(m).strip()]
    result["mode"] = "shared"
    result["thinking_effort"] = default_effort
    return result


def read_llm_accounts() -> List[Dict[str, Any]]:
    """Return raw saved multi-provider accounts from settings.json."""
    raw = read_settings().get("llm_accounts")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict) and str(item.get("id") or "").strip()]


def resolve_chat_llm_config(
    provider_id: Optional[str] = None,
    model: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Resolve effective {base_url, api_key, model, provider_id, thinking_effort} for a chat turn."""
    pid = str(provider_id or "").strip()
    requested_model = str(model or "").strip()

    if not pid or pid == "chat_default":
        cfg = read_chat_llm_config()
        if not cfg:
            # If default chat config isn't set, allow falling back to the first usable multi-provider account
            for acc in read_llm_accounts():
                if acc.get("enabled", True) is False:
                    continue
                bound = _bound_entry_config(acc)
                if bound:
                    models = bound.get("models") or []
                    chosen = requested_model or bound.get("model") or (models[0] if models else "gpt-4o-mini")
                    return {
                        "base_url": bound["base_url"],
                        "api_key": bound["api_key"],
                        "model": chosen,
                        "provider_id": str(acc["id"]),
                        "provider_name": str(acc.get("name") or acc["id"]),
                        "thinking_effort": "auto",
                    }
            return None
        resolved = dict(cfg)
        if requested_model:
            resolved["model"] = requested_model
        resolved["provider_id"] = "chat_default"
        return resolved

    if pid == "advisor":
        adv = read_llm_config()
        if not adv:
            return None
        resolved = dict(adv)
        if requested_model:
            resolved["model"] = requested_model
        resolved["provider_id"] = "advisor"
        resolved["thinking_effort"] = "auto"
        return resolved

    for acc in read_llm_accounts():
        if str(acc.get("id") or "").strip() != pid:
            continue
        if acc.get("enabled", True) is False:
            return None
        bound = _bound_entry_config(acc)
        if not bound:
            return None
        models = bound.get("models") or []
        chosen = requested_model or bound.get("model") or (models[0] if models else "gpt-4o-mini")
        return {
            "base_url": bound["base_url"],
            "api_key": bound["api_key"],
            "model": chosen,
            "provider_id": pid,
            "provider_name": str(acc.get("name") or pid),
            "thinking_effort": "auto",
        }

    return None


# Attach installed optional addons automatically at import time.
_recover_interrupted_addons(get_addons_dir())
mount_addon_paths()
