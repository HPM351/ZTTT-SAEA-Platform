"""Windows stdio entry point. Keep the SDK out of the app and engine worker."""
import os
import site
import sys
from pathlib import Path


def _local(value):
    if isinstance(value, str) and value.strip() and "\0" not in value:
        path = Path(value.strip())
        if path.is_absolute() and not path.as_posix().startswith("//"):
            return path
    return None


def decode_argument(arg):
    """Only generated local file URIs need decoding. Leave old kits untouched."""
    if not arg.startswith("file://"):
        return arg
    from urllib.request import url2pathname
    if not arg.startswith("file:///") or arg.startswith("file:////"):
        raise ValueError("需要本机文件路径。")
    path = url2pathname(arg[len("file://"):])
    if not _local(path):
        raise ValueError("需要本机绝对路径。")
    return path


def worker_environment(env):
    """The probe and an outside agent can both have unrelated credentials in their environment."""
    keys = {
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "OS", "PATH", "PATHEXT",
        "TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
        "USERNAME", "COMPUTERNAME", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "PROGRAMW6432", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    }
    clean = {k: v for k, v in env.items() if k.upper() in keys}
    # Do not point the engine's ordinary settings reader at the user's whole workspace.
    settings = _local(env.get("HPM_SETTINGS_FILE"))
    data = _local(env.get("HPM_DATA_DIR"))
    if settings or data:
        clean["HPM_MCP_SETTINGS_FILE"] = str(settings or data / "settings.json")
    for key in ("HPM_BOOTSTRAP_FILE", "CST_PYTHON_PATH"):
        if path := _local(env.get(key)):
            clean[key] = str(path)
    return clean


def cst_preferences(config, install):
    """Match the desktop workspace selection without probing it for write access."""
    settings = _local(os.getenv("HPM_MCP_SETTINGS_FILE"))
    if not settings:
        folder = _local(config.read_bootstrap().get("data_dir"))
        if not folder:
            legacy = config._default_user_app_dir()
            folder = config.existing_desktop_data_dir(install, legacy) or install / "HPM_Data"
        settings = folder / "settings.json"
    saved = config._read_json_dict(settings)
    prefs = {}
    if saved.get("project_copy_mode") in ("none", "keep", "clean"):
        prefs["project_copy_mode"] = saved["project_copy_mode"]
    for key in ("cst_python_path", "cst_install_dir", "cst_unverified_trust_path"):
        if path := _local(saved.get(key)):
            prefs[key] = str(path)
    # The engine still verifies signatures and binds any prior consent to the exact library.
    if "cst_unverified_trust_path" in prefs and saved.get("cst_allow_unverified") is True:
        prefs["cst_allow_unverified"] = True
    return prefs


def main():
    here = Path(__file__).resolve().parent
    runtime = here.parents[2] / "runtime"
    sdk = runtime / "bo-mcp"
    if (Path(sys.executable).resolve() != runtime / "python.exe"
            or not (sdk / "mcp/__init__.py").is_file()):
        raise SystemExit("请用安装版的内置 Python 启动 MCP 服务。")
    clean = worker_environment(os.environ)
    os.environ.clear()
    os.environ.update(clean)
    # pywin32 supplies a .pth file that registers its DLL and Python paths.
    # Resolve shared package names against the SDK first, only in this process.
    sys.path[:0] = [str(here), str(sdk)]
    site.addsitedir(str(sdk))
    from server import create_server, options
    sys.argv[1:] = [decode_argument(arg) for arg in sys.argv[1:]]
    # Older kits explicitly supplied the interpreter. New kits use this runtime.
    if "--engine-python" not in sys.argv[1:]:
        sys.argv.extend(["--engine-python", sys.executable])
    create_server(options()).run(transport="stdio")


if __name__ == "__main__":
    main()
