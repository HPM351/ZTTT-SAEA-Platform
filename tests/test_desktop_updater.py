"""Unit tests for dual-source (GitHub default + Gitee fallback) desktop updater."""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
import project_config as pc
from engine import api_settings, desktop_updater


class DesktopUpdaterUnitTests(unittest.TestCase):
    def test_semver_comparison(self):
        self.assertTrue(desktop_updater.is_newer_version("0.6.0", "0.5.1"))
        self.assertTrue(desktop_updater.is_newer_version("v1.0.0", "0.9.9"))
        self.assertFalse(desktop_updater.is_newer_version("0.5.1", "0.5.1"))
        self.assertFalse(desktop_updater.is_newer_version("0.5.0", "0.5.1"))
        self.assertFalse(desktop_updater.is_newer_version("invalid", "0.5.1"))

    def test_default_settings_uses_github_feed_and_reads_version(self):
        self.assertEqual(
            pc.DEFAULT_SETTINGS["desktop"]["update_url"],
            desktop_updater.GITHUB_UPDATE_URL,
        )
        root = Path(__file__).resolve().parents[1]
        version = (root / "VERSION").read_text(encoding="utf-8-sig").strip()
        self.assertRegex(version, r"^\d+\.\d+\.\d+")
        self.assertEqual(pc.get_app_version(), version)
        desktop = root / "desktop" / "src-tauri"
        cfg = json.loads((desktop / "tauri.conf.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(cfg["version"], version)
        for name in ("Cargo.toml", "Cargo.lock"):
            text = (desktop / name).read_text(encoding="utf-8")
            package = re.search(r'name = "hpm-opt-desktop"\s+version = "([^"]+)"', text)
            self.assertIsNotNone(package)
            self.assertEqual(package.group(1), version)

    def test_check_update_github_manifest_success(self):
        fake_sha = "a" * 64
        payload = {
            "version": "0.6.0",
            "notes": "- 全新开关动效\n- 整包更新上线",
            "pub_date": "2026-12-09T02:00:00Z",
            "platforms": {
                "windows-x86_64": {
                    "url": "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/download/v0.6.0/HPM-OPT-Lab_0.6.0_x64-setup.exe",
                    "sha256": fake_sha,
                    "size": 88000000,
                }
            },
        }

        def fake_fetch(url, timeout):
            self.assertEqual(url, desktop_updater.GITHUB_UPDATE_URL)
            return json.dumps(payload).encode("utf-8")

        res = desktop_updater.check_for_update("0.5.1", fetcher=fake_fetch)
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["has_update"])
        self.assertEqual(res["latest_version"], "0.6.0")
        self.assertEqual(res["sha256"], fake_sha)
        self.assertEqual(res["source_id"], "github")
        self.assertFalse(res["fallback_used"])

    def test_check_update_falls_back_to_gitee_when_github_unreachable(self):
        fake_sha = "b" * 64
        gitee_release = {
            "tag_name": "v0.6.1",
            "body": f"修复若干问题\nSHA256: {fake_sha}",
            "created_at": "2026-12-09T03:00:00Z",
            "assets": [
                {
                    "name": "HPM-OPT-Lab_0.6.1_x64-setup.exe",
                    "browser_download_url": "https://gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases/download/v0.6.1/HPM-OPT-Lab_0.6.1_x64-setup.exe",
                }
            ],
        }

        calls = []

        def fake_fetch(url, timeout):
            calls.append(url)
            if url == desktop_updater.GITHUB_UPDATE_URL:
                raise TimeoutError("timed out without proxy")
            return json.dumps(gitee_release).encode("utf-8")

        res = desktop_updater.check_for_update(
            "0.5.1",
            preferred_url=desktop_updater.GITHUB_UPDATE_URL,
            allow_fallback=True,
            fetcher=fake_fetch,
        )
        self.assertEqual(calls, [desktop_updater.GITHUB_UPDATE_URL, desktop_updater.GITEE_UPDATE_URL])
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["has_update"])
        self.assertTrue(res["fallback_used"])
        self.assertEqual(res["source_id"], "gitee")
        self.assertEqual(res["sha256"], fake_sha)
        self.assertTrue(res["download_url"].startswith("https://gitee.com/"))

    def test_validate_download_url_blocks_untrusted_host_and_http(self):
        with self.assertRaises(ValueError):
            desktop_updater.validate_download_url("http://github.com/HPM351/ZTTT-SAEA-Platform/releases/download/v0.6.0/a.exe")
        with self.assertRaises(ValueError):
            desktop_updater.validate_download_url("https://evil.example.com/setup.exe")
        ok = desktop_updater.validate_download_url(
            "https://gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases/download/v0.6.0/HPM-OPT-Lab_0.6.0_x64-setup.exe"
        )
        self.assertTrue(ok.startswith("https://gitee.com/"))

    def test_download_rejects_sha256_mismatch(self):
        class FakeResp:
            def __init__(self, data: bytes):
                self._buf = [data, b""]

            def read(self, _n=-1):
                return self._buf.pop(0) if self._buf else b""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        good_bytes = b"MZ-fake-installer-binary"
        wrong_sha = hashlib.sha256(b"different").hexdigest()
        with patch("urllib.request.urlopen", return_value=FakeResp(good_bytes)):
            with self.assertRaises(ValueError):
                desktop_updater.download_and_launch_installer(
                    "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/download/v0.6.0/setup.exe",
                    version="0.6.0",
                    expected_sha256=wrong_sha,
                    launch=False,
                )

    def test_settings_and_check_update_api_endpoints(self):
        client = TestClient(main.app)
        r_get = client.get("/api/settings")
        self.assertEqual(r_get.status_code, 200)
        body = r_get.json()
        self.assertEqual(len(body["update_sources"]), 2)
        self.assertEqual(body["update_sources"][0]["id"], "github")
        self.assertEqual(body["update_sources"][1]["id"], "gitee")
        self.assertEqual(body["runtime"]["app_version"], pc.get_app_version())

        token = api_settings.get_session_token()
        fake_res = {
            "status": "success",
            "current_version": "0.5.1",
            "latest_version": "0.6.0",
            "has_update": True,
            "source_id": "gitee",
            "source_label": "Gitee 国内源",
            "fallback_used": False,
            "message": "发现新版本 v0.6.0",
        }
        with patch("engine.desktop_updater.check_for_update", return_value=fake_res) as mocked:
            r_chk = client.post(
                "/api/desktop/check_update",
                headers={"X-HPM-Token": token},
                json={"update_url": desktop_updater.GITEE_UPDATE_URL},
            )
            self.assertEqual(r_chk.status_code, 200)
            self.assertEqual(r_chk.json()["latest_version"], "0.6.0")
            mocked.assert_called_once()


if __name__ == "__main__":
    unittest.main()
