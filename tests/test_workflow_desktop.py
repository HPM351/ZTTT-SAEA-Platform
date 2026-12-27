"""Offline HTTP workflows for the desktop shell, setup wizard and status panels."""

import io
import json
import os
import tempfile
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

import database
import main
import project_config
from engine import api_settings, desktop_updater, task_runtime


class DesktopWorkflowTests(unittest.TestCase):
    installer_url = "https://offline.invalid/new-setup.exe"

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {
            "HPM_DESKTOP_MODE": "1",
            "HPM_DATA_DIR": str(self.root),
            "HPM_SETTINGS_FILE": str(self.root / "settings.json"),
            "HPM_BOOTSTRAP_FILE": str(self.root / "bootstrap.json"),
            "HPM_LLM_CONFIG": str(self.root / "no-advisor.json"),
            "DB_PATH": str(self.root / "unused.db"),
        }))
        self.flags = stack.enter_context(patch.object(task_runtime, "task_status_flags", {}))
        stack.enter_context(patch.object(task_runtime, "_installer_reservation", ""))
        stack.enter_context(patch.object(api_settings, "_REMOTE_MODELS_CACHE", {}))
        stack.enter_context(patch.object(api_settings, "_recent_updates", {}))
        self.http = stack.enter_context(patch("urllib.request.urlopen", side_effect=AssertionError("unexpected HTTP")))
        self.feed = stack.enter_context(patch.object(desktop_updater, "_http_get_bytes"))
        self.install = stack.enter_context(patch.object(desktop_updater, "download_update"))
        self.detect = stack.enter_context(patch.object(api_settings, "detect_cst_installations"))
        self.verify = stack.enter_context(patch.object(api_settings, "verify_cst_path"))
        self.dialog = Mock()
        self.probe = Mock(return_value={"alive": True, "version": "CST fixture", "detail": "ready"})
        cache = {"checked_at": -1e9, "alive": None, "version": "", "detail": "pending"}
        # Both modules import the same native entry points and share the same status cache.
        for module in (api_settings, main):
            stack.enter_context(patch.object(module, "_open_tk_dialog", self.dialog))
            stack.enter_context(patch.object(module, "_run_cst_probe_sync", self.probe))
            stack.enter_context(patch.object(module, "_cst_probe", cache))
        # No lifespan here. These routes do not need the application startup database migration.
        self.client = TestClient(main.app)
        stack.callback(self.client.close)
        self.headers = {"X-HPM-Token": self.client.get("/api/auth/session").json()["token"]}

    def post(self, path, body=None, status=200):
        response = self.client.post("/api/" + path, json=body, headers=self.headers)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_model_preview_serves_png_for_the_selected_project(self):
        from PIL import Image

        project = self.root / "样本 1.cst"
        project.touch()
        params = {"cst_path": str(project)}
        path = "/api/get_model_image"
        self.assertEqual(self.client.get(path, params=params, headers=self.headers).status_code, 404)
        preview = project.with_suffix("") / "Model" / "3D" / "Model.dib"
        preview.parent.mkdir(parents=True)
        Image.new("RGB", (3, 2), "white").save(preview, format="DIB")

        result = self.client.get(path, params=params, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["content-type"], "image/png")
        with Image.open(io.BytesIO(result.content)) as converted:
            self.assertEqual((converted.format, converted.size), ("PNG", (3, 2)))
            self.assertEqual(converted.getpixel((0, 0)), (255, 255, 255))
        preview.unlink()

    def test_write_routes_require_the_desktop_session_before_invoking_external_services(self):
        for path in ("desktop/check_update", "desktop/install_update", "desktop/reserve_update",
                     "desktop/cancel_update", "browse_file", "browse_dir",
                     "setup/detect_cst", "setup/verify_cst", "settings/test_llm", "settings/list_models"):
            with self.subTest(path=path):
                response = self.client.post("/api/" + path, json={"path": str(self.root)})
                self.assertEqual(response.status_code, 403)
        for dependency in (self.feed, self.install, self.dialog, self.detect, self.verify, self.http):
            dependency.assert_not_called()

    def test_custom_source_can_report_an_update_but_cannot_launch_an_arbitrary_url(self):
        source = "https://offline.invalid/latest.json"
        self.post("settings", {"desktop": {"update_url": source}})
        win = {"url": self.installer_url, "sha256": "A" * 64, "size": 512}
        self.feed.return_value = json.dumps({"version": "v999.0.1", "platforms": {"windows-x86_64": win}}).encode()
        info = self.post("desktop/check_update")
        self.assertEqual(self.feed.call_args.args[0], source)
        self.assertEqual((info["status"], info["has_update"], info["size"]), ("success", True, 512))
        self.assertFalse(info["fallback_used"])
        self.install.assert_not_called()
        self.assertFalse(info["can_install"])
        self.post("desktop/install_update", {"version": info["latest_version"],
                  "download_url": info["download_url"], "sha256": info["sha256"]}, 400)
        self.install.assert_not_called()
        self.http.assert_not_called()

    def test_startup_respects_saved_opt_out_and_manual_check_remains_available(self):
        self.post("settings", {"desktop": {"auto_check_update": False}})
        self.assertEqual(self.post("desktop/check_update", {"startup": True})["status"], "skipped")
        self.feed.assert_not_called()
        self.feed.return_value = b'{"version":"999.1.0"}'
        manual = self.post("desktop/check_update", {"reuse_recent": True})
        self.assertTrue(manual["has_update"])
        self.feed.assert_called_once()
        self.install.assert_not_called()

    def test_startup_uses_saved_source_without_cst_or_installer_and_manual_reuses_success(self):
        self.post("settings", {"desktop": {"auto_check_update": True,
                                           "update_url": desktop_updater.GITEE_UPDATE_URL}})
        self.probe.reset_mock()
        self.feed.side_effect = [TimeoutError("offline"), b'{"version":"999.1.0"}', b'{"version":"999.2.0"}']
        startup = {"startup": True, "update_url": "https://unused.invalid/"}
        self.assertEqual(self.post("desktop/check_update", startup)["status"], "error")
        found = self.post("desktop/check_update", startup)
        self.assertTrue(found["has_update"])
        self.assertEqual(found["source_id"], "gitee")
        self.assertTrue(self.post("desktop/check_update", {"reuse_recent": True})["cached"])
        self.assertEqual(self.feed.call_count, 2)
        changed = self.post("desktop/check_update", {
            "reuse_recent": True, "update_url": desktop_updater.GITHUB_UPDATE_URL})
        self.assertEqual(changed["latest_version"], "999.2.0")
        self.assertEqual(self.feed.call_count, 3)
        self.probe.assert_not_called()
        self.install.assert_not_called()

    def test_update_feed_fallback_can_be_disabled_or_used_after_timeout(self):
        body = {"update_url": desktop_updater.GITHUB_UPDATE_URL, "allow_fallback": False}
        self.feed.side_effect = TimeoutError("offline")
        failed = self.post("desktop/check_update", body)
        self.assertEqual((failed["status"], failed["has_update"], self.feed.call_count), ("error", False, 1))
        self.feed.reset_mock()
        self.feed.side_effect = [TimeoutError("offline"), b'{"version":"0.0.0"}']
        result = self.post("desktop/check_update", {**body, "allow_fallback": True})
        self.assertEqual([c.args[0] for c in self.feed.call_args_list],
                         [desktop_updater.GITHUB_UPDATE_URL, desktop_updater.GITEE_UPDATE_URL])
        self.assertEqual((result["source_id"], result["fallback_used"], result["has_update"]), ("gitee", True, False))
        self.install.assert_not_called()

    def test_installer_is_blocked_in_browser_during_active_task_or_with_explicit_url(self):
        payload = {"download_url": self.installer_url}
        with patch.dict(os.environ, {"HPM_DESKTOP_MODE": "0"}):
            self.assertEqual(self.post("desktop/install_update", payload, 409)["status"], "error")
            self.post("desktop/reserve_update", {}, 409)
        self.post("desktop/install_update", payload, 400)
        for status in ("running", "stopping"):
            self.flags["sim_test"] = status
            self.assertIn("任务", self.post("desktop/install_update", payload, 409)["message"])
            self.assertIn("任务", self.post("desktop/reserve_update", {}, 409)["message"])
        self.install.assert_not_called()

    def test_tray_guard_includes_independent_magic_and_concurrent_cst(self):
        def state():
            return self.client.get("/api/desktop/exit_state", headers=self.headers).json()
        with patch.object(api_settings, "magic_busy", return_value=True):
            self.assertEqual(state(), {"state": "running", "task_id": "MAGIC 复核"})
            with task_runtime.runner_slot("sim_main"):
                status = state()
                self.assertEqual(status["state"], "running")
                self.assertIn("sim_main", status["task_id"])
                self.assertIn("MAGIC", status["task_id"])
            self.post("desktop/reserve_update", {}, 409)
            self.post("desktop/install_update", {}, 409)
            self.install.assert_not_called()

    def test_tray_guard_skips_task_history_and_blocks_addon_swap(self):
        def state():
            return self.client.get("/api/desktop/exit_state", headers=self.headers).json()["state"]
        with patch.object(main, "SessionLocal", side_effect=RuntimeError("locked")):
            self.assertEqual(state(), "idle")
            with task_runtime.runner_slot("sim_finishing"):
                self.assertEqual(state(), "running")
            with task_runtime._admission:
                self.assertEqual(state(), "busy")
        with patch.object(api_settings.addon_installer, "get_installer") as addon:
            addon.return_value.snapshot.return_value = {"running": True}
            self.assertEqual(state(), "busy")
            self.post("desktop/reserve_update", {}, 409)
            self.post("desktop/install_update", {}, 409)
            addon.return_value.snapshot.return_value = {"running": False}
            self.post("desktop/reserve_update")
            self.post("setup/addons/install", {"names":["embedding"]}, 409)
            addon.return_value.start.assert_not_called()

    def test_stale_feed_error_requires_a_fresh_lookup(self):
        with patch.object(desktop_updater,"check_for_update",side_effect=[
                {"status":"success","version":"0.9.4"}, {"status":"success","version":"0.9.5"}]) as check:
            body = {"reuse_recent":True}
            self.assertEqual(self.post("desktop/check_update",body)["version"], "0.9.4")
            self.assertTrue(self.post("desktop/check_update",body)["cached"])
            self.install.side_effect = ValueError("官方清单已变化")
            self.post("desktop/install_update", {"kind":"patch"}, 400)
            self.assertEqual(self.post("desktop/check_update",body)["version"], "0.9.5")
            self.assertEqual(check.call_count,2)

    def test_installer_reports_invalid_metadata_separately_from_download_failure(self):
        for error, code in ((ValueError("invalid checksum"), 400), (OSError("unavailable"), 502)):
            with self.subTest(code=code):
                self.install.side_effect = error
                result = self.post("desktop/install_update", {"kind": "patch"}, code)
                self.assertEqual(result["status"], "error")
                self.assertIn(str(error), result["message"])
                # A failed download releases admission; ordinary task validation runs again.
                self.post("start_sweep", {}, 422)

    def test_update_and_task_start_cannot_both_succeed_while_download_is_pending(self):
        # Review 22. Hold the simulated download between admission and the launch decision.
        downloading, release = Event(), Event()

        def delayed_installer(current, source, version, kind, digest):
            downloading.set()
            if not release.wait(10):
                raise TimeoutError("fixture was not released")
            return {"status": "success", "update": {"kind": kind}}

        self.install.side_effect = delayed_installer
        engine = database._create_sqlite_engine(f"sqlite:///{self.root / 'tasks.db'}")
        self.addCleanup(engine.dispose)
        database.Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        payload = {"cstPath": str(self.root / "offline.cst"), "paramsList": [{"name": "x", "isSweep": True}],
                   "targetsList": [{"name": "value", "path": "synthetic"}]}
        with patch.object(main, "SessionLocal", sessions), patch.object(main, "task_status_flags", self.flags), \
                patch.object(main, "run_sweep_task", return_value=None) as worker, \
                ThreadPoolExecutor(max_workers=1) as pool:
            choice = {"source_url": desktop_updater.GITHUB_UPDATE_URL, "kind": "patch",
                      "version": "999.0.1", "sha256": "a" * 64}
            update = pool.submit(self.client.post, "/api/desktop/install_update", json=choice, headers=self.headers)
            try:
                self.assertTrue(downloading.wait(5))
                start = self.client.post("/api/start_sweep", json=payload)
                self.post("desktop/install_update", {"download_url": self.installer_url}, 409)
                self.post("desktop/reserve_update", {}, 409)
            finally:
                release.set()
            result = update.result(timeout=5)
            self.assertEqual(start.status_code, 409)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["update"]["kind"], "patch")
            self.install.assert_called_once_with(project_config.get_app_version(), choice["source_url"],
                                                 "999.0.1", "patch", choice["sha256"])
            # The shell rechecks admission after validation. A task could have started in between.
            self.flags["sim_new"] = "running"
            self.post("desktop/reserve_update", {}, 409)
            self.flags.clear()
            reservation = self.post("desktop/reserve_update")["reservation"]
            self.post("desktop/reserve_update", {}, 409)
            self.post("desktop/cancel_update", {"reservation": "wrong"}, 409)
            self.post("start_sweep", payload, 409)
            worker.assert_not_called()
            with sessions() as db:
                self.assertEqual(db.query(database.Task).count(), 0)
            self.assertIsNone(task_runtime.get_running_task_id())
            # A failed native launch can release admission with its one-time receipt.
            self.post("desktop/cancel_update", {"reservation": reservation})
            self.post("desktop/cancel_update", {"reservation": reservation}, 409)
            self.post("start_sweep", {}, 422)

    def test_directory_file_and_legacy_cst_dialog_preserve_filters_and_cancel(self):
        options = {"title": "选择目录", "initial_dir": str(self.root)}
        self.dialog.return_value = {"status": "success", "path": str(self.root)}
        self.assertEqual(self.post("browse_dir", options)["path"], str(self.root))
        self.dialog.assert_called_once_with("dir", options["title"], options["initial_dir"])
        self.dialog.return_value = {"status": "cancelled"}
        self.assertEqual(self.post("browse_file", {**options, "extensions": [".db", "sqlite"]})["status"], "cancelled")
        self.assertEqual(self.dialog.call_args.kwargs["filetypes"][0][1], "*.db *.sqlite")
        self.dialog.return_value = {"status": "success", "path": str(self.root / "sample.cst")}
        self.assertEqual(self.client.get("/api/browse_cst").json(), self.dialog.return_value)
        self.assertEqual(self.dialog.call_args.kwargs["filetypes"][0][1], "*.cst")
        self.assertEqual(self.dialog.call_count, 3)

    def test_setup_detect_and_verify_preserve_installation_and_confirmation_details(self):
        installation = {"install_dir": str(self.root / "suite"), "version": "CST fixture"}
        self.detect.return_value = [installation]
        result = self.post("setup/detect_cst")
        self.detect.assert_called_once_with(True)
        self.assertEqual((result["count"], result["detected_cst"]), (1, [installation]))
        path = result["detected_cst"][0]["install_dir"]
        for valid in (False, True):
            self.verify.return_value = {**installation, "valid": valid, "requires_confirm": not valid}
            result = self.post("setup/verify_cst", {"path": path})
            self.verify.assert_called_with(path, False)
            self.assertEqual(result, {"status": "success", **self.verify.return_value})
        self.assertFalse((self.root / "settings.json").exists())

    def test_model_list_and_connection_use_the_selected_saved_account(self):
        url = "https://offline.invalid/v1"
        self.post("settings", {"llm_accounts": [
            {"id": "other", "base_url": "https://other.invalid", "api_key": "other-key"},
            {"id": "selected", "base_url": url, "api_key": "fixture-key", "models": ["chat-z"]}]})
        body = {"scope": "account", "account_id": "selected", "base_url": url + "/"}
        self.http.side_effect = [io.BytesIO(b'{"data":[{"id":"chat-z"},{"id":"embed-v1"},{"id":"Chat-a"}]}'),
                                 io.BytesIO(b'{"choices":[]}')]
        options = self.post("settings/list_models", body)
        self.assertTrue(options["remote"])
        self.assertEqual((options["remote_count"], options["models"]), (2, ["Chat-a", "chat-z"]))
        probe = self.post("settings/test_llm", body)
        self.assertEqual(probe["status"], "success")
        self.assertGreaterEqual(probe["latency_ms"], 0)
        fetch, send = [c.args[0] for c in self.http.call_args_list]
        self.assertEqual((fetch.get_method(), fetch.full_url), ("GET", url + "/models"))
        self.assertEqual((send.get_method(), send.full_url), ("POST", url + "/chat/completions"))
        for request in (fetch, send):
            self.assertEqual(request.get_header("Authorization"), "Bearer fixture-key")
        self.assertEqual(json.loads(send.data)["model"], "chat-z")

    def test_model_listing_falls_back_to_presets_and_probe_reports_http_error(self):
        provider = api_settings.LLM_PROVIDERS[0]
        body = {"base_url": provider["base_url"]}
        preset = self.post("settings/list_models", body)
        self.assertFalse(preset["remote"])
        self.assertCountEqual(preset["models"], provider["models"])
        self.http.assert_not_called()
        body["api_key"] = "fixture-key"
        self.http.side_effect = [TimeoutError("offline"),
                                 urllib.error.HTTPError(body["base_url"], 429, "busy", {}, io.BytesIO(b"busy"))]
        fallback = self.post("settings/list_models", body)
        self.assertEqual((fallback["remote"], fallback["models"]), (False, preset["models"]))
        self.assertTrue(fallback["reason"])
        error = self.post("settings/test_llm", body, 400)
        self.assertEqual(error["status"], "error")
        self.assertIn("429", error["message"])

    def test_switching_to_shared_chat_uses_the_advisors_models(self):
        # Review 21. The settings form keeps the hidden custom model fields when switching mode.
        advisor = {"base_url": "https://advisor.invalid/v1", "api_key": "key-a",
                   "model": "advisor-main", "fallback_models": ["advisor-backup"]}
        separate = {"mode": "custom", "base_url": "https://chat.invalid/v1", "api_key": "key-b",
                    "model": "chat-main", "fallback_models": ["chat-backup"]}
        menus = {cfg["base_url"] + "/models": [cfg["model"], *cfg["fallback_models"]] for cfg in (advisor, separate)}

        def offline_models(request, timeout):
            return io.BytesIO(json.dumps({"data": [{"id": m} for m in menus[request.full_url]]}).encode())

        self.http.side_effect = offline_models
        with patch.dict(os.environ, {"HPM_LLM_CONFIG": "", "LLM_API_KEY": ""}):
            self.post("settings", {"llm": advisor, "chat_llm": separate})
            options = self.client.get("/api/llm/chat_options").json()
            self.assertEqual(options["default_model"], "chat-main")
            self.assertEqual({c.args[0].full_url for c in self.http.call_args_list}, set(menus))
            self.post("settings", {"chat_llm": {**separate, "mode": "shared", "api_key": ""}})
            shared = self.client.get("/api/llm/chat_options").json()
            effective = project_config.resolve_chat_llm_config()
            self.assertEqual(effective["base_url"], advisor["base_url"])
            self.assertEqual((shared["default_model"], effective["model"], effective["fallback_models"]),
                             ("advisor-main", "advisor-main", ["advisor-backup"]))
            self.post("settings", {"chat_llm": {"mode": "custom"}})
            restored = project_config.resolve_chat_llm_config()
            self.assertEqual((restored["model"], restored["fallback_models"]), ("chat-main", ["chat-backup"]))

    def test_health_manual_refresh_and_environment_share_probe_result(self):
        health = self.client.get("/api/health").json()
        self.assertEqual((health["status"], health["cst_alive"]), ("ok", True))
        addons = {"pytorch": {"installed": True, "enabled": True, "cuda": False, "version": "2.0+cpu"},
                  "embedding": {"ready": False, "installed": True, "enabled": True}}
        with patch.object(main, "get_addons_status", return_value=addons):
            info = self.client.get("/api/env_info").json()["data"]
        self.assertEqual((info["mode"], info["data_dir"], info["cst"]), ("desktop", str(self.root), health["cst_version"]))
        self.assertEqual((info["pytorch"], info["embedding"]), ("2.0+cpu (CPU Only)", "KB Missing"))
        self.probe.assert_called_once()
        self.probe.return_value = {"alive": False, "detail": "unavailable"}
        refreshed = self.client.get("/api/health?force=1").json()
        self.assertEqual((refreshed["cst_alive"], refreshed["cst_detail"]), (False, "unavailable"))
        self.probe.side_effect = TimeoutError("offline")
        self.assertEqual(self.client.get("/api/health?force=1").json(), refreshed)
        self.assertEqual(self.probe.call_count, 3)

    def test_system_status_reports_resource_usage_and_probe_failure(self):
        with patch.object(main, "psutil") as hardware:
            hardware.cpu_percent.return_value = 12.5
            hardware.virtual_memory.return_value = SimpleNamespace(percent=38.0)
            self.assertEqual(self.client.get("/api/system_status").json(),
                             {"status": "success", "cpu": 12.5, "ram": 38.0})
            hardware.cpu_percent.side_effect = OSError("offline")
            self.assertEqual(self.client.get("/api/system_status").json(), {"status": "error", "message": "offline"})


if __name__ == "__main__":
    unittest.main()
