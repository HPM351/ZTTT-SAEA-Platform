"""Prepare a disposable Windows build tree and check what can become an installer resource."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
APP = Path("desktop/src-tauri/staging/app")
CORE = ("main.py", "database.py", "project_config.py", "schemas.py", "VERSION",
        "requirements-addons-nn.txt", "requirements-addons-rag.txt")
# An unrelated experiment (including a newly tracked script) must not become a release input.
ENGINE = tuple(f"engine/{name}.py" for name in """
    __init__ addon_installer agent_access api_chat_docs api_data_center api_settings archived_slopes bo_cold
    bo_first_run bo_planning
    chat_context chat_docs checkpoint_manager cst_dataset cst_external cst_wrapper db_upgrade desktop_updater error_packager evaluator
    home_summary job_files kb_evidence kb_sources law_catalog lawlib llm_advisor llm_garble llm_hooks llm_store magic_bridge
    api_magic magic_contract magic_evidence magic_frames magic_installation magic_storage magic_paths magic_queue magic_results magic_store magic_table
    magic_source magic_post magic_geometry magic_deck magic_readback magic_sections magic_rebuild magic_confirmation magic_output magic_report nn_service
    optimization_agent precheck project_evidence rag_local result_readings review_facts signal_diagnosis task_bo task_chat task_extend task_reuse task_runtime task_saea task_sweep workspace_transfer
    tube_archive tube_describe api_wechat wechat_ilink wechat_bot wechat_session
    wechat_reports wechat_results wechat_agent wechat_workspace
""".split())
# Only the stdio server, generator, and reviewed guide. Never package a generated client kit,
# developer venv, tests, absolute machine-specific paths or example configuration.
BO_MCP = tuple(f"tools/bo_mcp/{name}" for name in (
    "make_client.py", "desktop_server.py", "server.py", "worker.py", "draft.py", "dataset_bridge.py", "CLIENT.md",
    "analysis.py", "history_trial.py", "guidance.py", "advice.py", "proposal.py", "draft_store.py", "saved_sessions.py",
    "skills/hpm-bo-optimization/SKILL.md", "skills/hpm-bo-optimization/agents/openai.yaml",
    "skills/hpm-bo-optimization/references/strategy.md", "skills/hpm-bo-optimization/references/review.md",
    "skills/hpm-bo-optimization/references/cases.md",
))
BUILD_REQUIREMENTS = ("requirements-desktop.txt", "tools/bo_mcp/requirements.txt")
MODELS = tuple(name + suffix for name in ("S_Band Six_Cavities", "trihead_magnetron_model")
               for suffix in (".json", "_meta.pth", "_traced.pt"))
INDEX_FILES = ("data_level0.bin", "header.bin", "length.bin", "link_lists.bin", "index_metadata.pickle")
PUBLIC = ("favicon.svg", "cst-logo.png", "datagrip-logo.png", "pycharm-logo.png")
FRONTEND = ("index.html", "package.json", "package-lock.json", "vite.config.js")
SHELL = re.compile(r"desktop/(?:splash/index\.html|src-tauri/(?:Cargo\.(?:toml|lock)|build\.rs|"
                   r"tauri(?:\.release)?\.conf\.json|installer\.nsi|hpm-addons\.nsh|update-public-key\.txt|"
                   r"capabilities/[\w-]+\.json|icons/[\w@.-]+\.(?:ico|png)|src/[\w/]+\.rs))")
ASSET = re.compile(r"assets/[\w.-]+-[a-zA-Z0-9_-]{8}\.(?:js|css|woff2?|ttf|svg|png)")
PRIVATE_TABLES = {"law_usage", "law_bindings", "pair_proposals"}


def tracked_files(root):
    raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    return set(raw.decode("utf-8").strip("\0").split("\0"))


def read_blob(root, name):
    """Use reviewed data from the commit, never live sqlite, cached indexes or local model overrides."""
    return subprocess.check_output(["git", "cat-file", "blob", "HEAD:" + name], cwd=root)


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def regular_file(root, name):
    path = root / name
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Missing or external release file: {name}")
    for part in (path, *path.parents):
        if part == root:
            break
        if part.is_symlink() or getattr(part.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Linked file in release input: {name}")
    return path


def checked_db(path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        if conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError(f"Invalid database snapshot: {path.name}")
        return conn
    except BaseException:
        conn.close()
        raise


def stage_data(app, scratch, read):
    """Only the active vector segment belongs to the published collection."""
    for name in MODELS:
        put(app / "models" / name, read("models/" + name))
    knowledge = app / "knowledge"
    knowledge.mkdir()
    seed = scratch / "lawlib.seed.db"
    put(seed, read("knowledge/lawlib.seed.db"))
    with closing(checked_db(seed)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables - PRIVATE_TABLES - {"laws", "sqlite_sequence"} or "laws" not in tables:
            raise ValueError("Unexpected table in law library snapshot")
        if not db.execute("SELECT 1 FROM laws LIMIT 1").fetchone():
            raise ValueError("Empty law library snapshot")
        for table in tables & PRIVATE_TABLES:
            if db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
                raise ValueError(f"Private records in {table}")
        db.execute("VACUUM INTO ?", (str(knowledge / "lawlib.db"),))

    kb = knowledge / "kb_data"
    kb.mkdir()
    source = scratch / "chroma.sqlite3"
    put(source, read("knowledge/kb_data/chroma.sqlite3"))
    with closing(checked_db(source)) as db:
        if db.execute("SELECT name FROM collections").fetchall() != [("magnetron_handbook",)]:
            raise ValueError("Expected a single published knowledge collection")
        segments = db.execute("SELECT id FROM segments WHERE scope='VECTOR'").fetchall()
        if len(segments) != 1 or not db.execute("SELECT 1 FROM embeddings LIMIT 1").fetchone():
            raise ValueError("Missing or ambiguous knowledge index")
        segment = str(UUID(segments[0][0]))
        # Compact the private scratch copy so unused pages from older imports are not shipped.
        db.execute("VACUUM INTO ?", (str(kb / source.name),))
    for name in INDEX_FILES:
        put(kb / segment / name, read(f"knowledge/kb_data/{segment}/{name}"))


def prepare(root, work, skip_frontend=False):
    tracked = tracked_files(root)
    app = work / APP
    for name in sorted(tracked):
        if SHELL.fullmatch(name) or (not skip_frontend and re.fullmatch(
                r"hpm-frontend/src/[\w/-]+\.(?:js|css|vue)", name)):
            put(work / name, regular_file(root, name).read_bytes())
    for name in (*CORE, *ENGINE, *BO_MCP, *BUILD_REQUIREMENTS):
        if name not in tracked:
            raise ValueError(f"Untracked release input: {name}")
        put((work if name in BUILD_REQUIREMENTS else app) / name, regular_file(root, name).read_bytes())
    if not skip_frontend:
        for name in (*FRONTEND, *("public/" + f for f in PUBLIC)):
            name = "hpm-frontend/" + name
            if name not in tracked:
                raise ValueError(f"Untracked frontend input: {name}")
            put(work / name, regular_file(root, name).read_bytes())
    stage_data(app, work, lambda name: read_blob(root, name))


def stage_dist(source, target=None):
    """Copy the files reachable from Vite's entry, never local previews, reports or source maps."""
    pending = {"index.html", *PUBLIC}
    seen = set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        data = regular_file(source, name).read_bytes()
        if target is not None:
            put(target / name, data)
        if name.endswith((".html", ".js", ".css")):
            text = data.decode("utf-8")
            for ref in re.findall(r"""(?:['"(/]|^)(?:\./|/)?((?:assets/)?[\w.-]+\.(?:js|css|woff2?|ttf|svg|png))(?=['")?#])""", text):
                relative = ref if ref.startswith("assets/") else "assets/" + ref
                if ASSET.fullmatch(relative):
                    pending.add(relative)
    if not any(name.endswith(".js") for name in seen):
        raise ValueError("Missing Vite entry script")
    return seen


def check_app(app):
    """Reconstruct the allowlist from the staged release, after its first-run smoke test."""
    kb = app / "knowledge/kb_data"
    with closing(checked_db(kb / "chroma.sqlite3")) as db:
        [(segment,)] = db.execute("SELECT id FROM segments WHERE scope='VECTOR'").fetchall()
    expected = set(CORE + ENGINE + BO_MCP)
    expected.update("dist/" + name for name in stage_dist(app / "dist"))
    expected.update("models/" + name for name in MODELS)
    expected.update({"knowledge/lawlib.db", "knowledge/kb_data/chroma.sqlite3"})
    expected.update(f"knowledge/kb_data/{UUID(segment)}/{name}" for name in INDEX_FILES)
    actual = {f.relative_to(app).as_posix() for f in app.rglob("*") if f.is_file()}
    if actual != expected:
        raise ValueError(f"Missing or unapproved application resources: {sorted(actual ^ expected)}")


def trim_runtime(runtime):
    """Remove disposable wheel tests, bytecode and launchers that embed local absolute paths."""
    site = runtime / "Lib/site-packages"
    sdk = runtime / "bo-mcp"
    # pip --target produces bin/ on Windows. Its launchers contain build machine paths.
    # Keep the Win32 DLL loader and Job Object APIs needed by mcp.client.stdio.
    remove = {runtime / "Scripts", *(sdk / p for p in (
        "bin", "Scripts", "pythonwin", "win32com", "win32comext", "win32/Demos", "win32/scripts",
        "win32/include", "win32/libs", "win32/test", "jsonschema/tests", "referencing/tests",
    ))}
    libraries = {"numpy", "pandas", "scipy", "sklearn", "matplotlib", "mpl_toolkits",
                 "setuptools", "pkg_resources", "joblib", "greenlet", "regex", "pyaml", "colorama"}
    for parent, dirs, _ in os.walk(runtime):
        parent = Path(parent)
        package = parent.relative_to(site).parts if parent.is_relative_to(site) else ()
        for name in dirs[:]:
            path = parent / name
            if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"Linked directory in embedded runtime: {name}")
            if (path in remove or name == "__pycache__"
                    or (name in {"tests", "test"} and package and package[0] in libraries)):
                shutil.rmtree(path)
                dirs.remove(name)
    for name in ("PyWin32.chm", "win32/pythonservice.exe"):
        (sdk / name).unlink(missing_ok=True)


def path_markers(*paths):
    markers = set()
    for path in paths:
        if len(str(path)) < 6:
            continue
        for text in {str(path), path.as_posix(), str(path).replace("\\", "\\\\")}:
            for encoding in ("utf-8", "utf-16le"):
                markers.add(text.lower().encode(encoding))
    return markers


def check_files(files, root, work):
    build_paths = path_markers(root, work)
    home = Path.home()
    markers = build_paths | path_markers(home, Path(os.environ.get("USERPROFILE") or home))
    # Many upstream Windows wheels already contain their CI user's paths ("runneradmin").
    # Only those vendor files on a hosted runner can share this generic profile name.
    hosted = os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and home.name.lower() == "runneradmin"
    site = work / APP.parent / "runtime/Lib/site-packages"
    for file in files:
        if file.is_symlink() or getattr(file.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Linked release path: {file.name}")
        if file.is_dir():
            continue
        name = file.name.lower()
        if name in {".env", "settings.json", "app_settings.json", "bootstrap.json", "saea_data.db",
                    "window_state.json", "addon_selection.json", "direct_url.json"} or name.startswith(".env.") or name.endswith(
                (".pyc", ".pyo", ".log", ".cst", ".map", ".bak", "-wal", "-shm", "-journal")):
            raise ValueError(f"Unexpected file in release: {file.name}")
        data = file.read_bytes().lower()
        wheel = file.is_relative_to(site) or file.is_relative_to(work / APP.parent / "runtime/bo-mcp")
        forbidden = build_paths if hosted and wheel else markers
        if any(marker in data for marker in forbidden):
            raise ValueError(f"Absolute build path in release: {file.name}")


def smoke_bo_agent(data):
    """Validate the real installed entry point and worker without a solver or a checkout."""
    from engine.agent_access import _probe
    from tools.bo_mcp.make_client import generate, runtime_info
    from tools.bo_mcp.guidance import version_info

    runtime = runtime_info()
    if runtime["mode"] != "desktop" or Path(runtime["python"]) != Path(sys.executable).resolve():
        raise RuntimeError("Packaged BO assistant did not select the embedded interpreter")
    project = data / "MCP smoke.cst"
    project.write_bytes(b"read-only model fixture")
    model = project.with_suffix("") / "Model"
    model.mkdir(parents=True)
    put(model / "Parameters.json", b'{"parameters":[{"name":"radius","expr":"10"}]}')
    kit = generate(out=data / "agent-kit", history_db=data / "saea_data.db")
    entry = json.loads((kit / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["hpm-bo-draft"]
    if (entry["command"] != runtime["python"]
            or entry["args"][:6] != ["-I", "-B", "-X", "utf8", "-m", "tools.bo_mcp.desktop_server"]
            or " ".join(entry["args"]).split() != entry["args"]
            or "--workspace" not in entry["args"] or "--project" in entry["args"]
            or "--history-db" not in entry["args"]
            or not (kit / "hpm-bo-optimization/references/cases.md").is_file()):
        raise RuntimeError("Packaged BO assistant generated an incomplete client kit")
    connection = _probe(runtime, history_db=data / "saea_data.db")
    expected = version_info()
    guide = (kit / "hpm-bo-optimization/SKILL.md").read_text(encoding="utf-8-sig")
    marker = f"Skill 版本 `{expected['skill_version']}` · 资料摘要前缀 `{expected['skill_sha256'][:12]}`"
    if marker not in guide:
        raise RuntimeError("Packaged MCP client guidance does not match the installed documents")
    if (not connection["workspace"] or not connection["history"] or connection.get("tools", 0) < 23
            or connection.get("service_mode") != "desktop" or any(
                connection.get(field) != expected[field]
                for field in ("skill_version", "skill_sha256", "api_version", "app_version"))):
        raise RuntimeError("Packaged MCP could not connect without a project")
    result = _probe(runtime, project)
    if result["parameters"] != 1 or result["tools"] < 10:
        raise RuntimeError("Packaged BO assistant could not inspect the fixture project")
    if "mcp" in sys.modules:
        raise RuntimeError("The MCP SDK leaked into the desktop application")
    print("Embedded BO assistant and read-only worker OK")


def check_runtime_paths(runtime, paths):
    """An embedded worker must not depend on user-installed packages or a checkout."""
    runtime = runtime.resolve()
    app = (runtime.parent / "app").resolve()
    allowed = {runtime, app, (runtime / "Lib/site-packages").resolve()}
    allowed.update(item.resolve() for item in runtime.glob("python*.zip") if item.is_file())
    actual = {Path(p).resolve() for p in paths}
    if actual != allowed or any(not Path(p).is_absolute() for p in paths):
        raise RuntimeError("Unexpected embedded Python search path")


def smoke(data, version):
    """Runs with the staged interpreter. Nothing here should read a developer's settings or database."""
    for name in list(os.environ):
        if name.upper().startswith(("HPM_", "LLM_", "OPENAI_", "CST_", "MAGIC_", "DB_PATH", "ERRPACK_")):
            del os.environ[name]
    data.mkdir()
    os.environ.update(HPM_DESKTOP_MODE="1", HPM_PRODUCTION="1", HPM_DATA_DIR=str(data),
                      HPM_SETTINGS_FILE=str(data / "settings.json"), HPM_BOOTSTRAP_FILE=str(data / "bootstrap.json"),
                      USERPROFILE=str(data), HOME=str(data), LOCALAPPDATA=str(data), APPDATA=str(data),
                      MPLCONFIGDIR=str(data / "mpl"), HF_HUB_OFFLINE="1")
    from fastapi.testclient import TestClient
    import database
    import main as service
    import project_config as config

    if Path(database.DB_PATH).resolve() != data / "saea_data.db" or config.get_app_version() != version:
        raise RuntimeError("Wrong database or version in the staged application")
    with TestClient(service.app, base_url="http://127.0.0.1", client=("127.0.0.1", 34010)) as client:
        home = client.get("/home")
        tasks = client.get("/api/tasks")
        docs = client.get("/api/llm/docs/__docs__")
        if home.status_code != 200 or 'id="app"' not in home.text or tasks.status_code != 200 or tasks.json() != []:
            raise RuntimeError("Staged desktop application did not start with an empty workspace")
        if docs.status_code != 200 or ".pdf" not in docs.json()["supported"]:
            raise RuntimeError("Staged desktop document API unavailable")
        headers = {"X-HPM-Token": client.get("/api/auth/session").json()["token"]}
        runtime = client.get("/api/settings", headers=headers).raise_for_status().json()["runtime"]
        if runtime["app_version"] != version or not runtime["is_desktop_mode"]:
            raise RuntimeError("Desktop settings report an unexpected version or mode")
        assistant = client.get("/api/wechat/status", headers=headers).raise_for_status().json()
        if not assistant["commands"] or assistant["state"] != "idle" or assistant["bound"]:
            raise RuntimeError("Expected an unbound, idle WeChat assistant on first run")
        # Load the optional dialogue and read-only workspace modules from the actual installed payload.
        # A shortcut must never need a provider, a live WeChat session or an external request.
        trial = client.post("/api/wechat/ask", headers=headers,
                            json={"text": "最近任务", "conversation": "release-check-001"}).raise_for_status()
        if "本页没有任务" not in trial.json().get("text", "") or trial.headers.get("cache-control") != "no-store":
            raise RuntimeError("Packaged WeChat dialogue did not read the empty workspace correctly")
        if not (data / "knowledge/lawlib.db").is_file():
            raise RuntimeError("First-run law library was not initialized")
    smoke_bo_agent(data)
    database.engine.dispose()
    print("Embedded desktop startup OK")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("prepare", "dist", "trim", "verify", "shell", "smoke"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--skip-frontend", action="store_true")
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--version")
    args = parser.parse_args()
    work = args.work.resolve()
    if args.phase == "prepare":
        prepare(ROOT, work, args.skip_frontend)
    elif args.phase == "dist":
        dist = (ROOT if args.skip_frontend else work) / "dist"
        stage_dist(dist, work / APP / "dist")
    elif args.phase == "trim":
        runtime = work / APP.parent / "runtime"
        if runtime.resolve() != runtime or not (runtime / "python.exe").is_file():
            raise RuntimeError("Invalid temporary runtime directory")
        trim_runtime(runtime)
    elif args.phase == "smoke":
        if Path(sys.executable).resolve() != work / APP.parent / "runtime/python.exe":
            raise RuntimeError("Use the staged Python executable")
        if not sys.flags.isolated or not sys.flags.no_site:
            raise RuntimeError("Embedded Python must use its own package paths")
        check_runtime_paths(work / APP.parent / "runtime", sys.path)
        smoke(work / "smoke-data", args.version)
    elif args.phase == "verify":
        check_files((work / APP.parent).rglob("*"), ROOT, work)
        check_app(work / APP)
    else:
        check_files([args.binary], ROOT, work)


if __name__ == "__main__":
    main()
