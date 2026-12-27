"""Subprocess entry point for tools/check_project.py. Never serve a developer database."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from types import ModuleType, SimpleNamespace
import unittest


def observe(app):
    """Record actual ASGI dispatch, including WebSocket handshakes. No request bodies."""
    routes = {f"{m.upper()} {p}" for p, methods in app.openapi()["paths"].items() for m in methods}
    routes.update(f"WS {r.path}" for r in app.routes if "WebSocket" in type(r).__name__)
    hits, accepted = set(), set()

    class Observer:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            async def forward(message):
                if message["type"] in ("http.response.start", "websocket.accept", "websocket.close"):
                    route = scope.get("route")
                    key = f"{scope.get('method', 'WS')} {getattr(route, 'path', '')}"
                    if key in routes:
                        hits.add(key)
                        if message["type"] == "websocket.accept" or 200 <= message.get("status", 0) < 300:
                            accepted.add(key)
                await send(message)
            await self.app(scope, receive, forward)

    app.add_middleware(Observer)

    return routes, hits, accepted


def run_suite(report):
    class Result(unittest.TextTestResult):
        def addExpectedFailure(self, test, err):
            # Setup mistakes, missing fixtures or unrelated exceptions must still fail the run.
            legacy = (test.id().endswith("test_legacy_import_must_migrate_columns_or_decline_before_replacement")
                      and "no such column: tasks.cst_path" in str(err[1]))
            if not isinstance(err[1], AssertionError) and not legacy:
                self.addError(test, err)
                return
            super().addExpectedFailure(test, err)

    suite = unittest.defaultTestLoader.discover("tests")
    result = unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
    report["known_failures"] = [test.id() for test, _ in result.expectedFailures]
    for test, traceback in result.expectedFailures:
        print("KNOWN:", test.id(), traceback)
    report["skipped"] = [test.id() for test, _ in result.skipped]
    report["failed"] = [t.id() for t, _ in result.failures + result.errors] + [
        t.id() for t in result.unexpectedSuccesses]
    report["passed"] = result.testsRun - sum(len(report[k]) for k in ("known_failures", "skipped", "failed"))
    return int(not result.wasSuccessful() or result.testsRun == 0)


def browser_fixtures(main, root):
    """Use the real routes, ASGI tasks, SQLite store, file writes and model inference."""
    import torch
    from sklearn.preprocessing import StandardScaler
    from engine import api_settings, cst_wrapper, nn_service, task_chat, task_saea, task_sweep
    from database import Generation, Individual, SessionLocal, Task, Waveform, init_db
    from PIL import Image

    project = root / "sample.cst"
    project.write_bytes(b"synthetic")
    preview = root / "sample" / "Model" / "3D" / "Model.dib"
    preview.parent.mkdir(parents=True)
    Image.new("RGB", (2, 2), "white").save(preview, format="BMP")

    class FakeEnvironment:
        def open_project(self, path):
            assert Path(path).is_relative_to(root) and Path(path) != project
            return self

        def close(self):
            pass

    def simulate(project_handle, params, targets, env, path):
        value = params["x"] + params["y"]
        return {"value": value, "value_curve": {"x": [0, 1], "y": [0, value]}}

    cst = ModuleType("cst")
    cst.interface = ModuleType("cst.interface")
    cst.interface.DesignEnvironment = FakeEnvironment
    sys.modules.update({"cst": cst, "cst.interface": cst.interface})
    task_saea.run_single_simulation = task_sweep.run_single_simulation = simulate
    cst_wrapper.parse_cst_parameters = lambda path, **kwargs: {"x": 1, "y": 2}
    main._open_tk_dialog = lambda *a, **k: {"status": "success", "path": str(project)}
    api_settings.detect_cst_installations = lambda *a, **k: []
    # The browser exercises the real translation, queue, output readers and export APIs.
    # Use synthetic geometry and recorded-format observations. Never scan or run installed software.
    from unittest.mock import Mock
    import test_magic_rebuild as geometry
    from test_magic_confirmation import MagicWorkflowTests, binary
    from engine import magic_installation as install, magic_queue, magic_source
    profile = geometry.fixture()
    magic_source._PROFILES[magic_source.history_id(profile[1][1]["history"], "ctx12")] = "ctx12"
    (root / "standalone.cst").write_bytes(geometry.pack(profile))
    solver_dir = root / "solver"
    solver_dir.mkdir()
    double = binary(solver_dir/"magic3d_Dbl.exe")
    binary(solver_dir/"magic3d_Sng.exe")
    install._locations = lambda: [solver_dir]
    install._drives = lambda: []
    magic_queue._constraints = lambda pids: ""
    def fake_magic(row, here, exe):
        assert exe == double and here.is_relative_to(root)
        MagicWorkflowTests.write_outputs(SimpleNamespace(scenario="ok"), here)
        return Mock(returncode=0, poll=Mock(return_value=0)), {"pid": 0}
    magic_queue._launch = fake_magic
    main._run_cst_probe_sync = api_settings._run_cst_probe_sync = lambda: {
        "alive": False, "version": "fixture", "detail": "offline", "python_path": "", "install_dir": ""}
    api_settings._fetch_remote_models = lambda *a, **k: []

    class Chat:
        def stream(self, prompt):
            assert "browser-marker-314" in prompt[0][1], "document missing from actual prompt"
            yield SimpleNamespace(content="文档核对")
            yield SimpleNamespace(content="成功314")

    task_chat._resolve_chat_client = lambda **kw: (Chat(), {"model": "offline"})
    params = [{"id": name, "name": name, "val": value, "min": 1, "max": 3, "points": 3,
               "isSweep": name == "x", "opt": True} for name, value in (("x", 1), ("y", 2))]
    targets = [{"id": "v", "name": "value", "path": "result", "display": "value", "mode": "maximize",
                "weight": 1.0, "reference_scale": 1, "extractMethod": "time_mean", "multiplier": 1}]
    config = {"cstPath": str(project), "paramsList": params, "targetsList": targets}
    for kind in ("sweep", "optimization"):
        saved = {**config, "taskName": "fixture-" + kind, "configType": kind}
        if kind == "optimization":
            saved["algo"] = {"type": "SAEA-GA", "nPop": 4, "nGen": 2}
        Path(main.get_config_filename(str(project), kind)).write_text(json.dumps(saved), encoding="utf-8")

    init_db()
    with SessionLocal.begin() as session:
        tid = "sim_browser"
        archive_config = {**saved, "targetsList": [
            *targets, {"name": "频率 (GHz)", "extractMethod": "freq_peak"},
            {"name": "mainmode", "extractMethod": "time_fft"},
        ]}
        session.add(Task(id=tid, name="浏览器样例", status="completed", cst_path=str(project), config_json=archive_config))
        session.flush()
        session.add(Generation(task_id=tid, gen_index=1, best_score=42, best_metrics_json={"value": 42}))
        row = Individual(task_id=tid, gen_index=1, ind_index=1, score=42, is_valid=True,
                         params_json={"x": 1, "y": 2}, metrics_json={"value": 42})
        session.add(row)
        session.flush()
        session.add(Waveform(task_id=tid, individual_id=row.id, gen_index=1, ind_index=1,
                             waves_json={"value_curve": {"x": [0, 1], "y": [0, 42]},
                                         "频率 (GHz)_curve": {"x": [0, 1, 2], "y": [0, 1, 0]},
                                         "mainmode": {"x": [0, 1, 2], "y": [1, 2, 1]}}))

    model = torch.nn.Linear(2, 1, bias=False)
    with torch.no_grad():
        model.weight.copy_(torch.tensor([[0.1, 0.2]]))
    scaler = lambda n: StandardScaler(with_mean=False, with_std=False).fit([[0] * n, [1] * n])
    nn_service._save_finetuned_model(
        torch.jit.trace(model, torch.ones(1, 2)),
        {"model_id": "fixture", "display_name": "Browser Model",
         "input_features": [{"name": x, "cst_name": x, "default": 1, "min": 0, "max": 2} for x in "xy"],
         "outputs": [{"name": "Efficiency", "display": "Output", "model_index": 0, "type": "primary",
                      "scale_factor": 100}],  # This fixture explicitly requests percentage display.
         "meta": {"topology": "single_head"}},
        {"scaler_X": scaler(2), "scaler_y": scaler(1)})

    # The first-launch page for the optional components behaves as in an installed copy: nothing is
    # usable in the environment, and resolving, downloading and installing are replaced. The real
    # download is exercised on the installed program itself.
    from engine import addon_installer
    sandbox = Path(os.environ["HPM_DATA_DIR"])
    sandbox.mkdir(parents=True, exist_ok=True)
    os.environ.update(HPM_ADDONS_DIR=str(sandbox / "addons"), HPM_ADDON_SELECTION_FILE=str(sandbox / "addon_selection.json"))
    addon_installer.usable_in_environment = lambda name: False
    # The developer venv may already contain all three packages. Expose just the
    # packages that the isolated installer has actually mounted to the settings page.
    addons_status = api_settings.get_addons_status
    def isolated_addons_status():
        value = addons_status()
        base = Path(os.environ["HPM_ADDONS_DIR"])
        for name in ("pytorch", "embedding"):
            site = addon_installer.addon_dir(base, name) / addon_installer.SITE_PACKAGES
            if not addon_installer._runtime_files(site, name):
                value[name].update(installed=False, ready=False)
                if name == "embedding":
                    value[name]["packages_ready"] = False
        return value
    api_settings.get_addons_status = isolated_addons_status
    # The isolated downloader below writes empty bytes, never the published model.
    # Verify the test payload against its own pinned digests via the production verifier.
    import hashlib
    addon_installer.EMBEDDING_MODEL_FILES = {
        filename: (size, hashlib.sha256(bytes(size)).hexdigest())
        for size, filename in enumerate(addon_installer.EMBEDDING_MODEL_FILES, start=128)
    }
    addon_plans = {"requirements-addons-nn.txt": ["torch"], "requirements-addons-rag.txt": ["chromadb", "sentence-transformers"]}

    def fake_resolve(requirements, work, cancel, log, index_url="", extra_path=()):
        return [{"metadata": {"name": name, "version": "1.0", "requires_dist": []},
                 "download_info": {"url": f"https://fixture.invalid/{name}-1.0.whl",
                                   "archive_info": {"hashes": {"sha256": "0" * 64}}}}
                for name in addon_plans[Path(requirements).name]]

    def fake_download(url, dest, **kwargs):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as handle:
            handle.truncate(kwargs.get("expected_size") or 1024)
        return 0

    def fake_install(wheel_dir, site, items, cancel, log):
        for item in items:
            package = Path(site) / item["metadata"]["name"].replace("-", "_")
            package.mkdir(parents=True, exist_ok=True)
            (package / "__init__.py").write_text("", encoding="utf-8")

    addon_installer.resolve_plan, addon_installer.download_file, addon_installer.install_wheels = (
        fake_resolve, fake_download, fake_install)
    # The test backend runs in the development environment, where torch is installed; an installed copy starts empty.
    addon_installer._visible_distributions = lambda extra_paths=(): {}


def run_browser(main, root):
    import uvicorn
    main.mount_production_frontend()
    browser_fixtures(main, root)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(main.app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Test server failed to start")
                time.sleep(0.05)
            env = dict(os.environ, HPM_TEST_ORIGIN=origin)
            return subprocess.run(["node", "--test", "e2e/workflows.test.mjs"], env=env,
                                  cwd=os.environ["HPM_TEST_UI"], timeout=220).returncode
        finally:
            server.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    root = Path(os.environ["HPM_TEST_ROOT"]).resolve()
    if (root != Path.cwd().resolve() or root != Path(__file__).resolve().parents[1]
            or not root.name.startswith("hpm_checks_") or (root / ".git").exists()):
        raise SystemExit("Use tools/check_project.py with an isolated copy.")
    sys.path.insert(0, str(root))
    mode = sys.argv[1]
    if mode == "browser":
        os.environ.update(HPM_PRODUCTION="1", HPM_DATA_DIR=str(root / "sandbox"))
    import database
    import main

    routes, hits, accepted = observe(main.app)
    report = {}
    try:
        code = run_browser(main, root) if mode == "browser" else run_suite(report)
    finally:
        database.engine.dispose()
        report.update(routes=sorted(routes), observed=sorted(hits), accepted=sorted(accepted))
        (Path(os.environ["HPM_TEST_REPORT"]) / (mode + ".json")).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    sys.exit(code)
