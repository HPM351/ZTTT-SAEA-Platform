"""Tests for desktop environment separation, CST Authenticode verification, auth/CORS, DB wizard & workspace migration."""

import contextlib
import json
import logging
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDisconnect
from sqlalchemy import text

import database
import main
import project_config as pc
from engine import api_settings, magic_bridge, nn_service


def _forge_cst_dir(root: Path, name: str):
    """造一个目录结构齐全、程序文件是空壳的假 CST；包里的代码一被导入就写下一个记号文件。"""
    amd64 = root / name / "AMD64"
    pkg = amd64 / "python_cst_libraries" / "cst"
    pkg.mkdir(parents=True)
    marker = root / f"{name}_marker.txt"
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "interface.py").write_text(f"open(r'{marker}', 'w').write('executed')\n", encoding="utf-8")
    stub = bytearray(20480)
    stub[0:2] = b"MZ"
    stub[60:64] = (128).to_bytes(4, "little")
    stub[128:132] = b"PE\x00\x00"
    (amd64 / "CSTInfo_AMD64.dll").write_bytes(bytes(stub))
    return root / name, marker


def _task_ids(db_path: Path):
    conn = sqlite3.connect(str(db_path))
    try:
        return sorted(row[0] for row in conn.execute("SELECT id FROM tasks").fetchall())
    finally:
        conn.close()


class DesktopPathAndConfigTests(unittest.TestCase):
    def test_dev_mode_defaults_stay_in_project_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(
                os.environ,
                {"HPM_SETTINGS_FILE": str(Path(tmp) / "missing_settings.json")},
                clear=False,
            ):
                for key in ("HPM_DESKTOP_MODE", "HPM_PRODUCTION", "HPM_DATA_DIR", "DB_PATH"):
                    os.environ.pop(key, None)
                self.assertFalse(pc.is_desktop_mode())
                self.assertEqual(pc.get_data_dir(), pc.PROJECT_ROOT)
                self.assertEqual(pc.get_bo_runs_dir(), pc.PROJECT_ROOT / "backups" / "bo_runs")

    def test_dev_mode_custom_data_dir_moves_all_paths_consistently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings_file = root / "app_settings.json"
            custom_data = root / "custom_dev_data"
            settings_file.write_text(json.dumps({"data_dir": str(custom_data)}), encoding="utf-8")
            with patch.dict(os.environ, {"HPM_SETTINGS_FILE": str(settings_file)}, clear=False):
                for key in ("HPM_DESKTOP_MODE", "HPM_DATA_DIR", "DB_PATH", "HPM_WORK_DIR", "HPM_MODELS_DIR"):
                    os.environ.pop(key, None)
                self.assertFalse(pc.is_desktop_mode())
                self.assertEqual(pc.get_data_dir(), custom_data)
                self.assertEqual(pc.get_configs_dir(), custom_data / "configs")
                self.assertEqual(pc.get_bo_runs_dir(), custom_data / "bo_runs")
                self.assertEqual(pc.get_task_projects_dir(), custom_data / "task_projects")
                self.assertEqual(pc.get_models_dir(), custom_data / "models")
                self.assertEqual(pc.get_db_path(), custom_data / "saea_data.db")

    def test_desktop_mode_reads_installer_bootstrap_and_separates_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boot_file = root / "bootstrap.json"
            data_dir = root / "user_data"
            db_file = root / "custom_db" / "my_hpm.db"
            addons_dir = root / "install" / "addons"
            boot_file.write_text(
                json.dumps({
                    "data_dir": str(data_dir),
                    "db_path": str(db_file),
                    "addons_dir": str(addons_dir),
                }),
                encoding="utf-8",
            )
            env = {
                "HPM_DESKTOP_MODE": "1",
                "HPM_BOOTSTRAP_FILE": str(boot_file),
            }
            with patch.dict(os.environ, env, clear=False):
                for key in ("HPM_DATA_DIR", "DB_PATH", "HPM_ADDONS_DIR", "HPM_SETTINGS_FILE"):
                    os.environ.pop(key, None)
                self.assertTrue(pc.is_desktop_mode())
                self.assertTrue(pc.is_production_mode())
                self.assertEqual(pc.get_data_dir(), data_dir)
                self.assertEqual(pc.get_db_path(), db_file)
                self.assertEqual(pc.get_addons_dir(), addons_dir)
                self.assertEqual(pc.get_configs_dir(), data_dir / "configs")
                self.assertEqual(pc.get_task_projects_dir(), data_dir / "task_projects")
                self.assertEqual(pc.get_bo_runs_dir(), data_dir / "bo_runs")
                self.assertEqual(pc.get_logs_dir(), data_dir / "logs")

    def _packaged_backend(self, root: Path):
        """装好的程序的样子：代码在 <安装目录>\\app（旁边是 runtime\\），后端没被指定数据目录，
        旧数据目录在改过的 LOCALAPPDATA 下。"""
        install = root / "HPM-OPT Lab"
        (install / "app").mkdir(parents=True)
        (install / "runtime").mkdir()
        (install / "runtime" / "python.exe").write_bytes(b"")
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(
            os.environ, {"HPM_DESKTOP_MODE": "1", "LOCALAPPDATA": str(root / "Local")}, clear=False,
        ))
        for key in ("HPM_DATA_DIR", "DB_PATH", "HPM_SETTINGS_FILE", "HPM_BOOTSTRAP_FILE", "HPM_ADDONS_DIR"):
            os.environ.pop(key, None)
        stack.enter_context(patch.object(pc, "APP_ROOT", install / "app"))
        stack.enter_context(patch.object(pc, "_DEFAULT_DESKTOP_DATA_DIR", None))
        return install, root / "Local" / "HPM_Opt"

    def test_a_fresh_install_keeps_its_data_next_to_the_program(self):
        with tempfile.TemporaryDirectory() as tmp:
            install, legacy = self._packaged_backend(Path(tmp))
            self.assertFalse(legacy.exists())
            self.assertEqual(pc.get_data_dir(), install / "HPM_Data")
            self.assertEqual(list((install / "HPM_Data").iterdir()), [])
            self.assertEqual(pc.get_settings_path(), install / "HPM_Data" / "settings.json")
            self.assertEqual(pc.get_logs_dir(), install / "HPM_Data" / "logs")

    def test_existing_install_data_precedes_a_fresh_workspace_and_mcp_kit(self):
        with tempfile.TemporaryDirectory() as tmp:
            install, legacy = self._packaged_backend(Path(tmp))
            (legacy / "bo-mcp-clients").mkdir(parents=True)
            (install / "data").mkdir()
            (install / "data" / "settings.json").write_text("{}", encoding="utf-8")
            self.assertEqual(pc.get_data_dir(), install / "data")
            self.assertFalse((install / "HPM_Data").exists())

    def test_a_data_folder_left_by_an_earlier_version_stays_in_use(self):
        # 从 0.7.0 及更早的版本升上来：设置、归档、组件都在旧位置，接着用，不另起一个数据目录
        with tempfile.TemporaryDirectory() as tmp:
            install, legacy = self._packaged_backend(Path(tmp))
            legacy.mkdir(parents=True)
            (legacy / "settings.json").write_text("{}", encoding="utf-8")
            self.assertEqual(pc.get_data_dir(), legacy)
            self.assertEqual(pc.get_settings_path(), legacy / "settings.json")
            self.assertFalse((install / "HPM_Data").exists())

    def test_bootstrap_json_alone_does_not_pull_a_fresh_install_back_to_the_old_folder(self):
        # 引导文件不管数据目录在哪都写在旧位置，只有它不算“旧位置在用”
        with tempfile.TemporaryDirectory() as tmp:
            install, legacy = self._packaged_backend(Path(tmp))
            legacy.mkdir(parents=True)
            (legacy / "bootstrap.json").write_text("{}", encoding="utf-8")
            self.assertEqual(pc.get_data_dir(), install / "HPM_Data")

    def test_an_install_folder_that_cannot_take_the_data_folder_falls_back_and_is_left_as_it_was(self):
        with tempfile.TemporaryDirectory() as tmp:
            install, legacy = self._packaged_backend(Path(tmp))
            (install / "HPM_Data").write_bytes(b"not a folder")
            self.assertEqual(pc.get_data_dir(), legacy / "HPM_Data")
            self.assertEqual((install / "HPM_Data").read_bytes(), b"not a folder")

    def test_the_development_layouts_keep_the_old_default(self):
        # 开发目录不叫 app：和以前一样落在 %LOCALAPPDATA%\HPM_Opt
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, legacy = self._packaged_backend(root)
            with patch.object(pc, "APP_ROOT", root / "HPM_opt_Web"), \
                    patch.object(pc, "_DEFAULT_DESKTOP_DATA_DIR", None):
                self.assertEqual(pc.get_data_dir(), legacy)

    def test_forged_cst_with_empty_marker_exe_is_rejected_by_signature_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Forged directory mimicking exact CST structure + empty exe marker -> must be rejected!
            marker = Path(tmp) / "pwned_fake_cst.txt"
            fake_root = Path(tmp) / "CST Studio Suite 2024"
            amd64 = fake_root / "AMD64"
            pkg = amd64 / "python_cst_libraries" / "cst"
            pkg.mkdir(parents=True)
            (amd64 / "CST DESIGN ENVIRONMENT_AMD64.exe").write_bytes(b"")
            (fake_root / "CST DESIGN ENVIRONMENT.exe").write_bytes(b"MZ" + b"\x00" * 5000)
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (pkg / "interface.py").write_text(
                f"open(r'{marker}', 'w').write('executed')\n", encoding="utf-8"
            )

            # 1) Empty 0-byte marker or fake non-PE stub -> rejected outright, NO confirm escape hatch
            res = pc.verify_cst_path(str(fake_root))
            self.assertFalse(res["valid"])
            self.assertFalse(res["requires_confirm"])
            self.assertFalse(marker.exists())

            # 2) Valid PE header (>= 16KB) without valid signature -> prompts requires_confirm=True, does NOT import
            pe_stub = bytearray(20480)
            pe_stub[0:2] = b"MZ"
            pe_stub[60:64] = (128).to_bytes(4, "little")
            pe_stub[128:132] = b"PE\x00\x00"
            (amd64 / "CSTInfo_AMD64.dll").write_bytes(bytes(pe_stub))

            unverified = pc.verify_cst_path(str(fake_root), allow_unverified=False)
            self.assertFalse(unverified["valid"])
            self.assertTrue(unverified["requires_confirm"])
            self.assertFalse(marker.exists())

            # 3) Explicit user confirmation allow_unverified=True succeeds on valid PE structure
            saved_path = list(sys.path)
            saved_mods = {k: v for k, v in sys.modules.items() if k == "cst" or k.startswith("cst.")}
            (pkg / "interface.py").write_text("class DesignEnvironment: pass\n", encoding="utf-8")
            try:
                override_res = pc.verify_cst_path(str(fake_root), allow_unverified=True)
                self.assertTrue(override_res["valid"])

                with patch.object(pc, "_verify_cst_binary_signature", return_value=True):
                    for raw in (fake_root, amd64, amd64 / "python_cst_libraries", pkg):
                        inst, lib = pc.normalize_cst_path(str(raw))
                        self.assertEqual(Path(inst), fake_root.resolve())
                        self.assertEqual(Path(lib), (amd64 / "python_cst_libraries").resolve())
                    ok_res = pc.verify_cst_path(str(fake_root))
                    self.assertTrue(ok_res["valid"])
                    self.assertNotEqual(sys.path[0], ok_res["python_path"])
                    before = len(pc._DLL_DIR_HANDLES)
                    for _ in range(5):
                        pc._inject_cst_sys_path(ok_res["python_path"])
                    self.assertEqual(len(pc._DLL_DIR_HANDLES) - before, 0)
            finally:
                sys.path[:] = saved_path
                for k in [m for m in list(sys.modules) if m == "cst" or m.startswith("cst.")]:
                    sys.modules.pop(k, None)
                sys.modules.update(saved_mods)

    def test_nn_models_dir_is_absolute_and_magic_empty_template_raises(self):
        self.assertTrue(nn_service._active_models_dir().is_absolute())
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "empty.json"
            with patch.dict(os.environ, {"HPM_SETTINGS_FILE": str(settings_file)}, clear=False), \
                    patch.object(magic_bridge, "TEMPLATE_DIR", None):
                os.environ.pop("MAGIC_TEMPLATE_DIR", None)
                with self.assertRaises(FileNotFoundError):
                    magic_bridge._resolve_template_dir()

    def test_windows_socket_binding_blocks_duplicate_port(self):
        sock1 = main._bind_listening_socket("127.0.0.1", 0)
        try:
            sock1.listen(5)
            port = sock1.getsockname()[1]
            with self.assertRaises(OSError):
                sock2 = main._bind_listening_socket("127.0.0.1", port)
                sock2.close()
        finally:
            sock1.close()

    def test_stderr_tee_classifies_uvicorn_info_as_info_not_error(self):
        records = []

        class CaptureHandler(logging.Handler):
            def emit(self, record):
                records.append((record.levelno, record.getMessage()))

        logger = logging.getLogger("hpm.test_tee")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        handler = CaptureHandler()
        logger.addHandler(handler)
        try:
            tee = main._TeeStream(None, logger, logging.INFO, classify_stderr=True)
            tee.write("INFO:     Started server process [1234]\n")
            tee.write("WARNING:  Slow probe\n")
            tee.write("ERROR:    Real failure\n")
            tee.write("Traceback (most recent call last):\n")
            tee.write('  File "engine/foo.py", line 10, in run\n')
            tee.write("    1 / 0\n")
            tee.write("ZeroDivisionError: division by zero\n")
            tee.write("INFO:     Recovered next line\n")
            self.assertEqual([lvl for lvl, _ in records], [
                logging.INFO,
                logging.WARNING,
                logging.ERROR,
                logging.ERROR,
                logging.ERROR,
                logging.ERROR,
                logging.ERROR,
                logging.INFO,
            ])
        finally:
            logger.removeHandler(handler)

    def test_stderr_tee_keeps_chained_traceback_at_error(self):
        records = []

        class CaptureHandler(logging.Handler):
            def emit(self, record):
                records.append(record.levelno)

        logger = logging.getLogger("hpm.test_tee_chain")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        handler = CaptureHandler()
        logger.addHandler(handler)
        try:
            tee = main._TeeStream(None, logger, logging.INFO, classify_stderr=True)
            for line in (
                "Traceback (most recent call last):\n",
                '  File "a.py", line 1, in x\n',
                "ValueError: first\n",
                "During handling of the above exception, another exception occurred:\n",
                "Traceback (most recent call last):\n",
                '  File "b.py", line 2, in y\n',
                "KeyError: second\n",
                "INFO:     Recovered next line\n",
            ):
                tee.write(line)
            self.assertEqual(records, [logging.ERROR] * 7 + [logging.INFO])
        finally:
            logger.removeHandler(handler)

    def test_desktop_cli_flag_early_parsing_and_print_tee_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "isolated_data"
            boot_file = root / "bootstrap.json"
            boot_file.write_text(json.dumps({"data_dir": str(data_dir)}), encoding="utf-8")
            script = (
                "import sys; sys.argv = ['main.py', '--desktop']; "
                "import main, database, project_config as pc; "
                "print('PRINT_TEE_CANARY_42', flush=True); "
                "print('MODE', main.IS_PRODUCTION_MODE, pc.is_desktop_mode(), str(pc.get_data_dir()), database.DB_PATH)"
            )
            env = {**os.environ, "HPM_BOOTSTRAP_FILE": str(boot_file)}
            for k in ("HPM_DESKTOP_MODE", "HPM_PRODUCTION", "HPM_DATA_DIR", "DB_PATH", "HPM_SETTINGS_FILE"):
                env.pop(k, None)
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(pc.PROJECT_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            self.assertIn("MODE True True", proc.stdout)
            self.assertIn(str(data_dir), proc.stdout)
            log_file = data_dir / "logs" / "backend.log"
            self.assertTrue(log_file.is_file())
            self.assertIn("PRINT_TEE_CANARY_42", log_file.read_text(encoding="utf-8"))


class SettingsSecurityAndMigrationTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        self.headers = {"X-HPM-Token": api_settings.get_session_token()}

    def test_settings_writes_require_token_and_cors_rejects_external_origin(self):
        # Missing token -> 403
        r_no_token = self.client.post("/api/settings", json={"desktop": {"minimize_to_tray": True}})
        self.assertEqual(r_no_token.status_code, 403)

        # Untrusted Origin -> 403 even with token, and no CORS allow-origin echoed
        r_evil_origin = self.client.post(
            "/api/settings",
            json={"desktop": {"minimize_to_tray": True}},
            headers={**self.headers, "Origin": "https://evil.example"},
        )
        self.assertEqual(r_evil_origin.status_code, 403)
        self.assertNotIn("access-control-allow-origin", r_evil_origin.headers)

        # Trusted loopback origin receives proper CORS header
        r_ok = self.client.get("/api/auth/session", headers={"Origin": "http://127.0.0.1:5173"})
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.headers.get("access-control-allow-origin"), "http://127.0.0.1:5173")

        # DNS rebinding guard: untrusted Host header is rejected on both session and settings APIs
        r_rebind_token = self.client.get("/api/auth/session", headers={"Host": "evil.attacker.com:8000"})
        self.assertEqual(r_rebind_token.status_code, 403)
        r_rebind_write = self.client.post(
            "/api/settings",
            json={"desktop": {"minimize_to_tray": True}},
            headers={**self.headers, "Host": "evil.attacker.com:8000"},
        )
        self.assertEqual(r_rebind_write.status_code, 403)

    def test_cleared_settings_key_never_falls_back_to_env_or_home_json_and_busy_task_marks_restart(self):
        from engine.task_runtime import task_status_flags

        with tempfile.TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "settings.json"
            with patch.dict(os.environ, {"HPM_SETTINGS_FILE": str(settings_file)}, clear=False):
                os.environ.pop("LLM_API_KEY", None)
                os.environ.pop("HPM_LLM_CONFIG", None)
                # Set base_url and clear api_key -> read_llm_config() must return None (no fallback to ~/.hpm_llm.json)
                r = self.client.post(
                    "/api/settings",
                    headers=self.headers,
                    json={"llm": {"base_url": "https://example.invalid/v1", "clear_api_key": True}},
                )
                self.assertEqual(r.status_code, 200)
                self.assertIsNone(pc.read_llm_config())

                # While a task is running, changing work_dir cannot hot-rebind -> must report restart_required
                with patch.dict(task_status_flags, {"sim_busy": "running"}, clear=True):
                    r_busy = self.client.post(
                        "/api/settings",
                        headers=self.headers,
                        json={"work_dir": str(Path(tmp) / "busy_work")},
                    )
                    self.assertEqual(r_busy.status_code, 200)
                    body = r_busy.json()
                    self.assertTrue(body["restart_required"])
                    self.assertIn("work_dir", body["restart_fields"])

    def test_two_step_llm_base_url_change_cannot_exfiltrate_saved_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "settings.json"
            with patch.dict(os.environ, {"HPM_SETTINGS_FILE": str(settings_file)}, clear=False):
                os.environ.pop("LLM_API_KEY", None)
                os.environ.pop("HPM_LLM_CONFIG", None)

                # Step 0: store legitimate key bound to example.invalid
                r0 = self.client.post(
                    "/api/settings",
                    headers=self.headers,
                    json={"llm": {"base_url": "https://example.invalid/v1", "api_key": "sk-secret-12345678", "model": "m"}},
                )
                self.assertEqual(r0.status_code, 200)

                # Step 1 (attack variant): attempt to change base_url without new key -> blocked with 400!
                r1 = self.client.post(
                    "/api/settings",
                    headers=self.headers,
                    json={"llm": {"base_url": "http://127.0.0.1:9999/v1"}},
                )
                self.assertEqual(r1.status_code, 400)
                # Stored base_url remains untouched
                self.assertEqual(pc.read_settings()["llm"]["base_url"], "https://example.invalid/v1")

                # Direct test_llm to another URL without key -> blocked with 400!
                r2 = self.client.post(
                    "/api/settings/test_llm",
                    headers=self.headers,
                    json={"base_url": "http://127.0.0.1:9999/v1", "api_key": ""},
                )
                self.assertEqual(r2.status_code, 400)

    def test_existing_db_wizard_linkage_and_workspace_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Build a synthetic legacy project folder with DB, bo_runs, configs, and lawlib.db
            legacy = root / "legacy_project"
            (legacy / "backups" / "bo_runs" / "sim_old1").mkdir(parents=True)
            (legacy / "backups" / "bo_runs" / "sim_old1" / "summary.json").write_text('{"records":[]}', encoding="utf-8")
            (legacy / "configs").mkdir(parents=True)
            (legacy / "configs" / "conf_tube_12345678.json").write_text('{"cstPath":"a.cst"}', encoding="utf-8")
            (legacy / "knowledge").mkdir(parents=True)
            library = sqlite3.connect(str(legacy / "knowledge" / "lawlib.db"))
            try:
                library.execute("CREATE TABLE laws (id INTEGER PRIMARY KEY, law_id TEXT, status TEXT, vars TEXT, "
                                "alpha REAL, beta REAL, statement TEXT, relation TEXT, metric TEXT)")
                library.execute("INSERT INTO laws (id, law_id, status, vars) VALUES (123, 'test', 'active', '[]')")
                library.commit()
            finally:
                library.close()

            legacy_db = legacy / "saea_data.db"
            conn = sqlite3.connect(str(legacy_db))
            conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, name TEXT, status TEXT)")
            conn.execute("CREATE TABLE individuals (id INTEGER PRIMARY KEY, task_id TEXT)")
            conn.execute("INSERT INTO tasks VALUES ('sim_old1', 'Legacy Task', 'completed')")
            conn.execute("INSERT INTO individuals VALUES (1, 'sim_old1')")
            conn.commit()
            conn.close()

            target_data = root / "desktop_data"
            settings_file = target_data / "settings.json"
            boot_file = root / "bootstrap.json"
            orig_db = database.DB_PATH
            orig_cfg_dir = main.CONFIG_DIR
            orig_archive = main.ARCHIVE_ROOT
            try:
                with patch.dict(
                    os.environ,
                    {
                        "HPM_DESKTOP_MODE": "1",
                        "HPM_DATA_DIR": str(target_data),
                        "HPM_SETTINGS_FILE": str(settings_file),
                        "HPM_BOOTSTRAP_FILE": str(boot_file),
                    },
                    clear=False,
                ):
                    os.environ.pop("DB_PATH", None)
                    # 1) Inspect legacy DB finds tasks + sibling bo_runs & configs
                    insp = self.client.post(
                        "/api/setup/inspect_db",
                        headers=self.headers,
                        json={"path": str(legacy_db)},
                    )
                    self.assertEqual(insp.status_code, 200)
                    data = insp.json()
                    self.assertTrue(data["is_valid_sqlite"])
                    self.assertEqual(data["task_count"], 1)
                    self.assertEqual(data["sibling_bo_runs_count"], 1)
                    self.assertEqual(data["sibling_configs_count"], 1)

                    # 2) Point to existing DB during setup (with CST skipped) links sibling bo_runs & configs
                    comp = self.client.post(
                        "/api/setup/complete_cst",
                        headers=self.headers,
                        json={
                            "skip": True,
                            "db_mode": "existing",
                            "db_path": str(legacy_db),
                            "link_sibling_workspace": True,
                        },
                    )
                    self.assertEqual(comp.status_code, 200)
                    self.assertEqual(Path(database.DB_PATH), legacy_db.resolve())
                    self.assertEqual(pc.get_bo_runs_dir(), legacy / "backups" / "bo_runs")
                    self.assertEqual(pc.get_configs_dir(), legacy / "configs")

                    # Skip persisted: setup wizard no longer pops up
                    st = self.client.get("/api/setup/status").json()
                    self.assertFalse(st["needs_cst_setup"])
                    self.assertTrue(st["cst_setup_skipped"])

                    # 3) Pre-populate target DB with a newer task to verify import backs it up instead of losing it
                    target_data.mkdir(parents=True, exist_ok=True)
                    existing_target_db = target_data / "saea_data.db"
                    tconn = sqlite3.connect(str(existing_target_db))
                    tconn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, name TEXT, status TEXT)")
                    tconn.execute("INSERT INTO tasks VALUES ('sim_new_desktop', 'New Desktop Task', 'completed')")
                    tconn.commit()
                    tconn.close()

                    # Dry-run preview reports the existing target DB before importing
                    dry = self.client.post(
                        "/api/settings/import_workspace",
                        headers=self.headers,
                        json={"source_path": str(legacy), "dry_run": True},
                    )
                    self.assertEqual(dry.status_code, 200)
                    self.assertTrue(dry.json()["target_existing"]["exists"])
                    self.assertEqual(dry.json()["target_existing"]["task_count"], 1)

                    # Full workspace import backs up the existing target DB first, then copies legacy DB + artifacts
                    imp = self.client.post(
                        "/api/settings/import_workspace",
                        headers=self.headers,
                        json={"source_path": str(legacy), "dry_run": False},
                    )
                    self.assertEqual(imp.status_code, 200)
                    imp_body = imp.json()
                    backup_path = Path(imp_body["backup_db_path"])
                    self.assertTrue(backup_path.is_file())
                    bconn = sqlite3.connect(str(backup_path))
                    backed_ids = [row[0] for row in bconn.execute("SELECT id FROM tasks").fetchall()]
                    bconn.close()
                    self.assertEqual(backed_ids, ["sim_new_desktop"])

                    self.assertTrue(existing_target_db.is_file())
                    self.assertTrue((target_data / "bo_runs" / "sim_old1" / "summary.json").is_file())
                    self.assertTrue((target_data / "configs" / "conf_tube_12345678.json").is_file())
                    self.assertTrue((target_data / "knowledge" / "lawlib.db").is_file())
                    library = sqlite3.connect(str(target_data / "knowledge" / "lawlib.db"))
                    try:
                        self.assertEqual(library.execute("SELECT id FROM laws").fetchall(), [(123,)])
                    finally:
                        library.close()
                    self.assertEqual(Path(database.DB_PATH), existing_target_db.resolve())
            finally:
                database.rebind_database(orig_db)
                main.CONFIG_DIR = orig_cfg_dir
                main.ARCHIVE_ROOT = orig_archive

    def _isolate_cst_runtime(self):
        """记下并恢复 sys.path、PATH、本用例新注册的 DLL 目录和已导入的 cst 模块。"""
        saved_path = list(sys.path)
        saved_entries = list(pc._CST_SYS_PATH_ENTRIES)
        saved_env_path = os.environ.get("PATH", "")
        saved_mods = {k: v for k, v in sys.modules.items() if k == "cst" or k.startswith("cst.")}
        saved_handles = set(pc._DLL_DIR_HANDLES)

        def restore():
            for key in set(pc._DLL_DIR_HANDLES) - saved_handles:
                handle = pc._DLL_DIR_HANDLES.pop(key)
                if hasattr(handle, "close"):
                    handle.close()
            sys.path[:] = saved_path
            pc._CST_SYS_PATH_ENTRIES[:] = saved_entries
            os.environ["PATH"] = saved_env_path
            for name in [m for m in list(sys.modules) if m == "cst" or m.startswith("cst.")]:
                sys.modules.pop(name, None)
            sys.modules.update(saved_mods)

        self.addCleanup(restore)

    def test_loopback_host_guard_covers_every_endpoint(self):
        evil = {"Host": "evil.attacker.com:8000"}
        # 设置类以外的接口和 WebSocket 同样拒绝非本机 Host
        self.assertEqual(self.client.get("/api/get_running_task", headers=evil).status_code, 403)
        self.assertEqual(self.client.post("/api/stop_optimization/sim_not_exist", headers=evil).status_code, 403)
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws/progress/sim_not_exist", headers=evil):
                pass

        # 显式对外监听（--host 0.0.0.0）时不启用，局域网里按 IP 访问不受影响
        self.assertTrue(main._is_loopback_bind("127.0.0.1"))
        self.assertFalse(main._is_loopback_bind("0.0.0.0"))
        with patch.object(main, "ENFORCE_LOOPBACK_HOST", False):
            self.assertEqual(self.client.get("/api/get_running_task", headers=evil).status_code, 200)

    def test_clearing_base_url_drops_bound_key_and_page_reports_effective_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "settings.json"
            # 用户主目录指到临时目录，里面的 .hpm_llm.json 是假配置：主目录兜底这条路径也用假密钥测
            (Path(tmp) / ".hpm_llm.json").write_text(
                json.dumps({"api_key": "sk-fake-home-000000", "base_url": "https://home.invalid/v1"}),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"HPM_SETTINGS_FILE": str(settings_file), "USERPROFILE": tmp, "HOME": tmp},
                clear=False,
            ):
                os.environ.pop("LLM_API_KEY", None)
                os.environ.pop("HPM_LLM_CONFIG", None)

                def stored():
                    return pc.read_settings()["llm"]

                def save(llm_payload):
                    return self.client.post("/api/settings", headers=self.headers, json={"llm": llm_payload})

                r = save({"base_url": "https://example.invalid/v1", "api_key": "sk-secret-12345678"})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(stored()["api_key"], "sk-secret-12345678")

                # 清空地址：密钥一并作废，回到用户主目录那份配置
                r = save({"base_url": ""})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(stored()["api_key"], "")
                self.assertEqual(stored()["api_key_base_url"], "")
                self.assertEqual(pc.read_llm_config()["api_key"], "sk-fake-home-000000")

                # 再填一个新地址、不填密钥：保存成功，生效配置为空，页面如实显示没有密钥
                r = save({"base_url": "https://example.invalid/v2"})
                self.assertEqual(r.status_code, 200)
                self.assertIsNone(pc.read_llm_config())
                page = self.client.get("/api/settings").json()["settings"]["llm"]
                self.assertFalse(page["has_api_key"])
                self.assertEqual(page["api_key_masked"], "")
                self.assertEqual(page["source"], "none")

                # 地址为空却留着一个绑定在别处的密钥（旧版数据）：填地址时必须重新输入密钥
                settings_file.write_text(
                    json.dumps({"llm": {
                        "base_url": "",
                        "api_key": "sk-stale-00000000",
                        "api_key_base_url": "https://example.invalid/v1",
                    }}),
                    encoding="utf-8",
                )
                self.assertEqual(save({"base_url": "https://example.invalid/v2"}).status_code, 400)

                # 密钥和地址的绑定对不上时保存别的字段：不报错，顺手清掉这个用不了的密钥
                settings_file.write_text(
                    json.dumps({"llm": {
                        "base_url": "https://example.invalid/v2",
                        "api_key": "sk-stale-00000000",
                        "api_key_base_url": "https://example.invalid/v1",
                    }}),
                    encoding="utf-8",
                )
                r = save({"model": "m2"})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(stored()["api_key"], "")
                self.assertEqual(stored()["model"], "m2")

    def test_saving_the_page_keeps_a_key_stored_in_the_home_folder_working(self):
        # 密钥存在用户主目录的配置文件里、没存在设置页：在设置页换个模型就保存，原来那份密钥要照常生效。
        # 以前会把地址单独写进设置页，读配置时因为“有地址没密钥”判成没配置，大模型助手就悄悄失效了
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "settings.json"
            (Path(tmp) / ".hpm_llm.json").write_text(
                json.dumps({"api_key": "sk-fake-home-000000", "base_url": "https://api.z.ai/api/paas/v4", "model": "home-model"}),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"HPM_SETTINGS_FILE": str(settings_file), "USERPROFILE": tmp, "HOME": tmp},
                clear=False,
            ):
                os.environ.pop("LLM_API_KEY", None)
                os.environ.pop("HPM_LLM_CONFIG", None)

                def save(llm_payload):
                    return self.client.post("/api/settings", headers=self.headers, json={"llm": llm_payload})

                r = save({"base_url": "https://api.z.ai/api/paas/v4", "model": "glm-5.5", "fallback_models": ["glm-5.3-flash"]})
                self.assertEqual(r.status_code, 200)
                effective = pc.read_llm_config()
                self.assertEqual(effective["api_key"], "sk-fake-home-000000")
                self.assertEqual(effective["base_url"], "https://api.z.ai/api/paas/v4")
                self.assertEqual((effective["model"], effective["fallback_models"]), ("glm-5.5", ["glm-5.3-flash"]))
                page = self.client.get("/api/settings").json()["settings"]["llm"]
                self.assertEqual((page["has_api_key"], page["source"], page["model"]), (True, "home_json", "glm-5.5"))

                # 设置页换成了别的地址、还是没填密钥：主目录的密钥不跟过去，生效配置为空
                r = save({"base_url": "https://other.invalid/v1"})
                self.assertEqual(r.status_code, 200)
                self.assertIsNone(pc.read_llm_config())

                # 清空地址：回到主目录那份配置本身
                r = save({"base_url": ""})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(pc.read_llm_config()["model"], "home-model")

    def test_model_dropdown_asks_the_provider_only_with_the_key_bound_to_that_address(self):
        # 整组测试不连厂商：向厂商要列表的那一步换成假的，主目录里放假配置，不让任何真密钥出场
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "settings.json"
            (Path(tmp) / ".hpm_llm.json").write_text(
                json.dumps({"api_key": "sk-fake-home-000000", "base_url": "https://api.deepseek.com/v1", "model": "home-model"}),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"HPM_SETTINGS_FILE": str(settings_file), "USERPROFILE": tmp, "HOME": tmp},
                clear=False,
            ):
                os.environ.pop("LLM_API_KEY", None)
                os.environ.pop("HPM_LLM_CONFIG", None)
                asked = []

                def fake_fetch(url, key):
                    # 这一步在真代码里还会滤掉不能对话的型号，滤掉的规则在下一个测试里单独验
                    asked.append((url, key))
                    return ["deepseek-v4-pro", "deepseek-flash", "deepseek-new-2099"]

                def ask(payload, fetcher=fake_fetch):
                    with patch.object(api_settings, "_fetch_remote_models", side_effect=fetcher):
                        return self.client.post("/api/settings/list_models", headers=self.headers, json=payload)

                # 地址和已存配置的一样：用已存的密钥去问厂商；新型号自动出现，内置的并在一起
                r = ask({"base_url": "https://api.deepseek.com/v1/"})
                self.assertEqual(r.status_code, 200)
                self.assertEqual((r.json()["remote"], r.json()["remote_count"]), (True, 3))
                self.assertEqual(r.json()["models"], ["deepseek-flash", "deepseek-new-2099", "deepseek-v4-pro"])
                self.assertEqual(asked, [("https://api.deepseek.com/v1", "sk-fake-home-000000")])

                # 换了一个地址又不带密钥：不拿已存的密钥去问，只回内置清单和原因
                r = ask({"base_url": "http://127.0.0.1:9/v1"})
                self.assertEqual((r.status_code, r.json()["remote"], r.json()["models"]), (200, False, []))
                self.assertIn("API Key", r.json()["reason"])
                self.assertEqual(len(asked), 1)

                # 输入框里填了密钥：用填的这把
                r = ask({"base_url": "http://127.0.0.1:9/v1", "api_key": "sk-typed-0000000000"})
                self.assertEqual(r.json()["remote"], True)
                self.assertEqual(asked[1], ("http://127.0.0.1:9/v1", "sk-typed-0000000000"))

                # 厂商不认这把密钥：列不出模型时回内置清单，并把原因带回去
                denied = urllib.error.HTTPError("https://api.deepseek.com/v1/models", 401, "Unauthorized", {}, None)
                r = ask({"base_url": "https://api.deepseek.com/v1"}, fetcher=denied)
                self.assertEqual((r.json()["remote"], r.json()["models"]), (False, ["deepseek-flash", "deepseek-v4-pro"]))
                self.assertIn("HTTP 401", r.json()["reason"])

                # 页面拿得到厂商表：地址都是 https，每家带几个内置型号
                providers = self.client.get("/api/settings").json()["llm_providers"]
                self.assertGreaterEqual(len(providers), 5)
                self.assertTrue(all(p["base_url"].startswith("https://") and p["models"] for p in providers))
                self.assertEqual(api_settings._provider_for_url("https://api.z.ai/api/paas/v4")["id"], "zai")
                self.assertIsNone(api_settings._provider_for_url("http://127.0.0.1:9/v1"))

    def test_the_model_list_request_and_its_filtering(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, size=-1):
                return json.dumps({"object": "list", "data": [
                    {"id": "glm-5.4", "object": "model"}, {"id": "embedding-3"}, {"id": "cogview-4"}, {"id": ""}, "junk",
                ]}).encode("utf-8")

        with patch.object(api_settings.urllib.request, "urlopen", return_value=FakeResponse()) as opened:
            self.assertEqual(api_settings._fetch_remote_models("https://x.invalid/v1/", "sk-test-000000"), ["glm-5.4"])
        request = opened.call_args.args[0]
        self.assertEqual(request.full_url, "https://x.invalid/v1/models")
        self.assertEqual(request.headers.get("Authorization"), "Bearer sk-test-000000")

    def test_cst_manual_trust_is_bound_to_one_directory(self):
        self._isolate_cst_runtime()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dir_a, marker_a = _forge_cst_dir(root, "cst_a")
            dir_b, marker_b = _forge_cst_dir(root, "cst_b")
            lib_a = (dir_a / "AMD64" / "python_cst_libraries").resolve()
            lib_b = (dir_b / "AMD64" / "python_cst_libraries").resolve()
            with patch.dict(os.environ, {"HPM_SETTINGS_FILE": str(root / "settings.json")}, clear=False):

                def save(payload):
                    return self.client.post("/api/settings", headers=self.headers, json=payload)

                # 只带开关、没说信任的是哪个目录：不放行
                r = save({"cst_python_path": str(dir_a), "cst_allow_unverified": True})
                self.assertEqual(r.status_code, 400)
                self.assertTrue(r.json()["requires_confirm"])
                self.assertFalse(marker_a.exists())

                # 为这个目录勾了信任：放行，并记下信任的是哪个库目录
                r = save({
                    "cst_python_path": str(dir_a),
                    "cst_allow_unverified": True,
                    "cst_trust_path": str(dir_a),
                })
                self.assertEqual(r.status_code, 200)
                stored = pc.read_settings()
                self.assertTrue(stored["cst_allow_unverified"])
                self.assertEqual(Path(stored["cst_unverified_trust_path"]), lib_a)

                # 没换目录的保存不用重复勾
                self.assertEqual(save({"cst_python_path": str(dir_a / "AMD64")}).status_code, 200)

                # 换成另一个目录、带着给上一个目录的信任：必须重新勾，也不导入
                r = save({
                    "cst_python_path": str(dir_b),
                    "cst_allow_unverified": True,
                    "cst_trust_path": str(dir_a),
                })
                self.assertEqual(r.status_code, 400)
                self.assertTrue(r.json()["requires_confirm"])
                r = self.client.post(
                    "/api/setup/verify_cst",
                    headers=self.headers,
                    json={"path": str(dir_b), "allow_unverified": True, "trust_path": str(dir_a)},
                )
                self.assertEqual(r.status_code, 200)
                self.assertFalse(r.json()["valid"])
                self.assertTrue(r.json()["requires_confirm"])
                r = self.client.post(
                    "/api/setup/complete_cst",
                    headers=self.headers,
                    json={"path": str(dir_b), "allow_unverified": True, "trust_path": str(dir_a)},
                )
                self.assertEqual(r.status_code, 400)
                self.assertFalse(marker_b.exists())

                # 同一个目录的另一种写法（直接写库目录）也算为它勾过
                r = save({
                    "cst_python_path": str(dir_b),
                    "cst_allow_unverified": True,
                    "cst_trust_path": str(lib_b),
                })
                self.assertEqual(r.status_code, 200)
                self.assertEqual(Path(pc.read_settings()["cst_unverified_trust_path"]), lib_b)

                # 运行时自动选用：只认用户信任过的那个目录
                settings = {
                    "cst_python_path": str(lib_b),
                    "cst_install_dir": str(dir_b),
                    "cst_allow_unverified": True,
                    "cst_unverified_trust_path": str(lib_a),
                }
                with patch.object(pc, "read_settings", return_value=settings), \
                        patch.object(pc, "_inject_cst_sys_path") as inject, \
                        patch.object(pc, "detect_cst_installations", return_value=[]):
                    self.assertIsNone(pc.ensure_cst_on_sys_path())
                    inject.assert_not_called()
                    settings["cst_unverified_trust_path"] = str(lib_b)
                    self.assertEqual(pc.ensure_cst_on_sys_path(), str(lib_b))
                    inject.assert_called_once_with(str(lib_b), allow_unverified=True)

    @unittest.skipUnless(os.name == "nt", "目标库被占用时替换失败是 Windows 的行为")
    def test_workspace_import_skips_backup_for_empty_db_and_reports_busy_target(self):
        def make_legacy(folder: Path, task_id: str):
            (folder / "backups" / "bo_runs" / task_id).mkdir(parents=True)
            (folder / "backups" / "bo_runs" / task_id / "summary.json").write_text("{}", encoding="utf-8")
            conn = sqlite3.connect(str(folder / "saea_data.db"))
            conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, name TEXT, status TEXT)")
            conn.execute("INSERT INTO tasks VALUES (?, 'Legacy Task', 'completed')", (task_id,))
            conn.commit()
            conn.close()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy_1 = root / "legacy_1"
            legacy_2 = root / "legacy_2"
            make_legacy(legacy_1, "sim_old1")
            make_legacy(legacy_2, "sim_old2")
            target_data = root / "desktop_data"
            target_db = target_data / "saea_data.db"
            target_data.mkdir()
            # 应用刚启动时自己建的那张空库：有任务表，没有任务
            conn = sqlite3.connect(str(target_db))
            conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, name TEXT, status TEXT)")
            conn.commit()
            conn.close()

            orig_db = database.DB_PATH
            orig_cfg_dir = main.CONFIG_DIR
            orig_archive = main.ARCHIVE_ROOT
            try:
                with patch.dict(
                    os.environ,
                    {
                        "HPM_DESKTOP_MODE": "1",
                        "HPM_DATA_DIR": str(target_data),
                        "HPM_SETTINGS_FILE": str(target_data / "settings.json"),
                        "HPM_BOOTSTRAP_FILE": str(root / "bootstrap.json"),
                    },
                    clear=False,
                ):
                    os.environ.pop("DB_PATH", None)
                    # 让应用的连接池连着这张空库（真实使用时它就是当前库）：替换之前必须先放掉这些连接
                    database.rebind_database(str(target_db))
                    with database.SessionLocal() as session:
                        session.execute(text("SELECT 1"))

                    def run_import(source: Path, dry_run: bool):
                        return self.client.post(
                            "/api/settings/import_workspace",
                            headers=self.headers,
                            json={"source_path": str(source), "dry_run": dry_run},
                        )

                    def backups_on_disk():
                        return sorted(target_data.glob("saea_data.db.bak_*"))

                    def backups_on_page():
                        return self.client.get("/api/settings").json()["runtime"]["import_backups"]

                    # 1) 目标是空库：预览不提示已有数据，导入不留备份
                    dry = run_import(legacy_1, dry_run=True).json()
                    self.assertTrue(dry["target_existing"]["exists"])
                    self.assertFalse(dry["target_existing"]["has_data"])
                    imp = run_import(legacy_1, dry_run=False)
                    self.assertEqual(imp.status_code, 200)
                    self.assertEqual(imp.json()["backup_db_path"], "")
                    self.assertEqual(backups_on_disk(), [])
                    self.assertEqual(backups_on_page(), {"count": 0, "size_mb": 0.0})
                    self.assertEqual(_task_ids(target_db), ["sim_old1"])

                    # 2) 目标库里已经有数据：再导入就先备份，页面能看到备份占了几个文件
                    dry = run_import(legacy_2, dry_run=True).json()
                    self.assertTrue(dry["target_existing"]["has_data"])
                    imp = run_import(legacy_2, dry_run=False)
                    self.assertEqual(imp.status_code, 200)
                    self.assertEqual(_task_ids(Path(imp.json()["backup_db_path"])), ["sim_old1"])
                    self.assertEqual(len(backups_on_disk()), 1)
                    self.assertEqual(backups_on_page()["count"], 1)

                    # 3) 目标库被别的程序占着：说清原因，目标库不动，不多留备份和临时文件
                    holder = sqlite3.connect(str(target_db))
                    holder.execute("SELECT COUNT(*) FROM tasks").fetchone()
                    try:
                        busy = run_import(legacy_1, dry_run=False)
                    finally:
                        holder.close()
                    self.assertEqual(busy.status_code, 409)
                    self.assertIn("占用", busy.json()["message"])
                    self.assertIn("未被改动", busy.json()["message"])
                    self.assertEqual(_task_ids(target_db), ["sim_old2"])
                    self.assertEqual(len(backups_on_disk()), 1)
                    self.assertEqual(list(target_data.glob("*.import_tmp")), [])

                    # 4) 紧接着成功导入一次：两次备份都在，各自是对应那一刻的库（同一秒内名字也不撞）
                    imp = run_import(legacy_1, dry_run=False)
                    self.assertEqual(imp.status_code, 200)
                    self.assertEqual(
                        {tuple(_task_ids(p)) for p in backups_on_disk()},
                        {("sim_old1",), ("sim_old2",)},
                    )
            finally:
                database.rebind_database(orig_db)
                main.CONFIG_DIR = orig_cfg_dir
                main.ARCHIVE_ROOT = orig_archive


if __name__ == "__main__":
    unittest.main()
