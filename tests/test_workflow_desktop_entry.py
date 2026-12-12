"""Desktop script entry point and workspace linking, including review issue 04."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


def _probe():
    """Only called by the isolated interpreter in a staged source tree."""
    import runpy
    import socket
    from contextlib import ExitStack
    from unittest.mock import patch

    import uvicorn
    from fastapi.testclient import TestClient

    root = Path.cwd()
    other = root / "linked"
    other_db = other / "saea_data.db"
    (other / "bo_runs").mkdir(parents=True)
    (other / "configs").mkdir()
    (other / "configs" / "existing.json").write_text("{}", encoding="utf-8")
    result = {}

    def run_in_process(server, sockets):
        # Restore socket methods before the TestClient event loop creates its internal socket pair.
        binding.close()
        import database
        from engine import api_settings, task_bo, task_runtime

        existing = database._create_sqlite_engine(f"sqlite:///{other_db}")
        try:
            database.Base.metadata.create_all(existing)
        finally:
            existing.dispose()

        def relative(path):
            return Path(path).resolve().relative_to(root).as_posix()

        def post(path, body=None):
            response = client.post("/api/" + path, json=body)
            response.raise_for_status()
            data = response.json()
            if data["status"] != "success":
                raise RuntimeError((path, data))
            return data

        def exercise_workspace(name):
            task_id = "sim_" + name
            payload = {"cstPath": str(root / f"{name}.cst"), "configType": "optimization", "taskName": name}
            post("save_config", payload)
            restored = post("load_config", payload)["config"]
            written = [relative(p.parent) for p in root.rglob(f"conf_{name}_*.json")
                       if json.loads(p.read_text(encoding="utf-8")) == payload]
            with database.SessionLocal.begin() as db:
                db.add(database.Task(id=task_id, name=name, status="running", config_json={"algo": {"type": "BO-COLD"}}))
            task_runtime.task_status_flags[task_id] = "running"
            try:
                pause = post(f"pause_optimization/{task_id}")
                marker = task_bo.ARCHIVE_ROOT / task_id / "pause_requested"
                locations = [relative(p) for p in root.rglob("pause_requested")]
                resume = post(f"resume_pause/{task_id}")
                return {
                    "db": relative(database.DB_PATH), "saved_in": written, "loaded": restored == payload,
                    "worker_marker": relative(marker), "markers": locations, "pause": pause["pause_state"],
                    "resume": resume["pause_state"], "remaining": [relative(p) for p in root.rglob("pause_requested")],
                }
            finally:
                task_runtime.task_status_flags.pop(task_id)
                with database.SessionLocal.begin() as db:
                    db.get(database.Task, task_id).status = "completed"

        with patch.object(api_settings, "_run_cst_probe_sync", return_value={"alive": False, "detail": "fixture"}), \
                TestClient(server.config.app) as client:
            client.headers["X-HPM-Token"] = client.get("/api/auth/session").json()["token"]
            before = client.get("/api/setup/status").json()
            result["desktop"] = before["is_desktop_mode"]
            result["needs_setup"] = before["needs_cst_setup"]
            result["initial"] = exercise_workspace("initial")
            setup = post("setup/complete_cst", {"skip": True, "db_mode": "existing", "db_path": str(other_db),
                                               "link_sibling_workspace": True})
            result["linked_count"] = len(setup["linked_items"])
            result["restart"] = setup["restart_required"]
            result["linked"] = exercise_workspace("linked")
        database.engine.dispose()

    sys.argv = ["main.py", "--desktop", "--port", "0"]
    # No native software discovery, OS service listener, external API or updater.
    with ExitStack() as binding, patch.object(uvicorn.Server, "run", run_in_process), \
            patch("project_config.ensure_cst_on_sys_path", return_value=None), \
            patch("project_config.detect_cst_installations", return_value=[]), \
            patch("urllib.request.urlopen", side_effect=AssertionError("unexpected HTTP")):
        binding.enter_context(patch.object(socket.socket, "bind", return_value=None))
        binding.enter_context(patch.object(socket.socket, "getsockname", return_value=("127.0.0.1", 12345)))
        runpy.run_path("main.py", run_name="__main__")
    (root / "result.json").write_text(json.dumps(result), encoding="utf-8")


class DesktopEntryWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve()
        repo = source.parents[1]
        with tempfile.TemporaryDirectory(prefix="hpm_entry_") as tmp:
            root = Path(tmp)
            for name in ("main.py", "database.py", "project_config.py", "schemas.py", "VERSION"):
                shutil.copyfile(repo / name, root / name)
            (root / "engine").mkdir()
            for module in (repo / "engine").glob("*.py"):
                shutil.copyfile(module, root / "engine" / module.name)
            shutil.copyfile(source, root / "desktop_probe.py")
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
                ("HPM_", "DB_PATH", "PYTHONPATH", "CST_", "MAGIC_", "LLM_", "OPENAI_", "LANGCHAIN_", "LANGSMITH_"))}
            data = root / "data"
            env.update(HPM_DATA_DIR=str(data), HPM_SETTINGS_FILE=str(data / "settings.json"),
                       HPM_BOOTSTRAP_FILE=str(data / "bootstrap.json"), HPM_LLM_CONFIG=str(data / "absent.json"),
                       PYTHONUTF8="1", HF_HUB_OFFLINE="1")
            child = subprocess.run([sys.executable, "-B", "-c", "import desktop_probe; desktop_probe._probe()"],
                                   cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90)
            if child.returncode:
                raise RuntimeError(child.stdout + child.stderr)
            cls.result = json.loads((root / "result.json").read_text(encoding="utf-8"))

    def test_script_starts_in_desktop_mode_and_uses_initial_workspace(self):
        self.assertTrue(self.result["desktop"])
        self.assertTrue(self.result["needs_setup"])
        initial = self.result["initial"]
        self.assertEqual(initial["db"], "data/saea_data.db")
        self.assertEqual(initial["saved_in"], ["data/configs"])
        self.assertTrue(initial["loaded"])
        self.assertEqual(initial["markers"], ["data/bo_runs/sim_initial/pause_requested"])
        self.assertEqual(initial["markers"], [initial["worker_marker"]])
        self.assertEqual((initial["pause"], initial["resume"], initial["remaining"]), ("pending", "none", []))

    def test_wizard_links_both_folders_and_rebinds_database_and_worker(self):
        self.assertEqual(self.result["linked_count"], 2)
        self.assertFalse(self.result["restart"])
        linked = self.result["linked"]
        self.assertEqual(linked["db"], "linked/saea_data.db")
        self.assertEqual(linked["worker_marker"], "linked/bo_runs/sim_linked/pause_requested")
        self.assertEqual((linked["pause"], linked["resume"], linked["remaining"]), ("pending", "none", []))

    def test_script_saves_configuration_in_linked_workspace(self):
        linked = self.result["linked"]
        self.assertEqual(linked["saved_in"], ["linked/configs"])
        self.assertTrue(linked["loaded"])

    def test_script_writes_pause_marker_where_worker_checks_it_after_link(self):
        linked = self.result["linked"]
        self.assertEqual(linked["markers"], [linked["worker_marker"]])
