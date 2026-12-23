"""Unit tests for dual-source (GitHub default + Gitee fallback) desktop updater."""

from __future__ import annotations

import base64
import asyncio
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
import urllib.request
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
import project_config as pc
from engine import api_settings, desktop_updater


class DesktopUpdaterUnitTests(unittest.TestCase):
    def test_host_proxy_exceptions_do_not_require_dns(self):
        handler = desktop_updater._FeedProxy({"https": "http://127.0.0.1:7890"},
                                             "<local>;*.github.com;GITEE.COM;other.gitee.com:8443")
        with patch("socket.gethostbyname", side_effect=AssertionError("unexpected DNS")), \
                patch("socket.getfqdn", side_effect=AssertionError("unexpected reverse DNS")):
            for host in ("api.github.com", "gitee.com", "other.gitee.com:8443"):
                request = urllib.request.Request("https://" + host + "/latest.json")
                handler.https_open(request)
                self.assertEqual(request.host, host)
            request = urllib.request.Request(desktop_updater.GITHUB_UPDATE_URL)
            handler.https_open(request)
            self.assertEqual(request.host, "127.0.0.1:7890")
            self.assertEqual(request.type, "https")
            self.assertEqual(request._tunnel_host, "github.com")
            with patch.object(urllib.request.ProxyHandler, "proxy_open") as original:
                handler.https_open(urllib.request.Request("https://redirect.example.org/file"))
                original.assert_called_once()
        with patch("urllib.request.getproxies_environment", return_value={"https": "http://proxy"}):
            self.assertIs(desktop_updater._feed_opener(desktop_updater.GITHUB_UPDATE_URL), urllib.request.urlopen)
        self.assertIs(desktop_updater._feed_opener("https://example.org/latest.json"), urllib.request.urlopen)

    def test_slow_primary_does_not_delay_a_newer_mirror_release(self):
        release = threading.Event()
        started = threading.Event()
        calls = []

        def fetch(url, _timeout):
            calls.append(url)
            if url == desktop_updater.GITHUB_UPDATE_URL:
                started.set()
                release.wait(2)
            return b'{"version":"0.8.1"}'

        try:
            with patch.object(desktop_updater, "_FALLBACK_AFTER", 0.03):
                result = desktop_updater.check_for_update("0.7.5", fetcher=fetch, timeout=1)
            self.assertTrue(started.is_set())
            self.assertTrue(result["has_update"])
            self.assertTrue(result["fallback_used"])
            self.assertEqual(calls, [desktop_updater.GITHUB_UPDATE_URL, desktop_updater.GITEE_UPDATE_URL])
        finally:
            release.set()

    def test_recent_primary_can_beat_an_older_mirror(self):
        mirror = threading.Event()

        def fetch(url, _timeout):
            if url == desktop_updater.GITHUB_UPDATE_URL:
                mirror.wait(1)
                return b'{"version":"0.8.1"}'
            mirror.set()
            return b'{"version":"0.7.5"}'

        with patch.object(desktop_updater, "_FALLBACK_AFTER", 0.01):
            result = desktop_updater.check_for_update("0.7.5", fetcher=fetch)
        self.assertTrue(mirror.is_set())
        self.assertTrue(result["has_update"])
        self.assertFalse(result["fallback_used"])

    def test_check_has_an_overall_deadline_even_if_a_fetcher_blocks(self):
        release = threading.Event()
        try:
            start = time.monotonic()
            result = desktop_updater.check_for_update("0.7.5", allow_fallback=False, timeout=0.08,
                                                      fetcher=lambda *_: release.wait(2))
            self.assertLess(time.monotonic() - start, 1.5)
            self.assertEqual(result["status"], "error")
            self.assertIn("超时", result["message"])
        finally:
            release.set()

    def test_current_gitee_tag_skips_assets_only_during_check(self):
        source = desktop_updater.GITEE_UPDATE_URL
        attachment = desktop_updater.GITEE_RELEASES_PAGE + "/download/v0.7.5/latest-gitee.json"
        release = {"tag_name": "v0.7.5", "assets": [
            {"name": "latest-gitee.json", "browser_download_url": attachment}]}
        calls = []

        def fetch(url, _timeout):
            calls.append(url)
            return json.dumps(release if url == source else {"version": "0.7.5"}).encode()

        result = desktop_updater.check_for_update("0.7.5", source, fetcher=fetch)
        self.assertEqual((result["status"], result["has_update"]), ("success", False))
        self.assertEqual(calls, [source])
        desktop_updater.fetch_release_manifest(source, "0.7.5", fetcher=fetch)
        self.assertEqual(calls, [source, source, attachment])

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

    @staticmethod
    def signed_manifest(base=desktop_updater.GITHUB_RELEASES_PAGE):
        # The signature is deliberately a placeholder. Verification belongs to the Rust shell.
        def asset(name, data):
            return {"url": f"{base}/download/v0.7.5/HPM-OPT-Lab_{name}.exe",
                    "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                    "signature": base64.b64encode(bytes(64)).decode()}

        full = asset("0.7.5_x64-setup", b"MZ full installer")
        full["patches"] = [{"from_version": "0.7.4", **asset("0.7.4_to_0.7.5_x64-patch", b"MZ patch")}]
        return {"version": "0.7.5", "platforms": {"windows-x86_64": full}}

    def test_selects_only_a_smaller_patch_for_the_exact_source_version(self):
        manifest = self.signed_manifest()
        win = manifest["platforms"]["windows-x86_64"]
        delta = win["patches"][0]

        def check(current="0.7.4"):
            return desktop_updater.check_for_update(current, fetcher=lambda *_: json.dumps(manifest).encode())

        info = check()
        self.assertTrue(info["can_install"])
        self.assertEqual((info["kind"], info["size"], info["full_size"]), ("patch", delta["size"], win["size"]))
        self.assertEqual((info["sha256"], info["full_sha256"]), (delta["sha256"], win["sha256"]))
        self.assertEqual(check("0.7.3")["kind"], "full")
        self.assertFalse(check("0.7.5")["can_install"])
        for patches in ([delta, delta], [{"from_version": "0.7.4"}], [{**delta, "signature": ""}],
                        [{**delta, "size": win["size"]}], [{**delta, "url": win["url"]}],
                        [{**delta, "sha256": "bad"}], [{**delta, "size": True}], "invalid"):
            with self.subTest(patches=patches):
                win["patches"] = patches
                self.assertEqual((check()["kind"], check()["can_install"]), ("full", True))
        del win["signature"]
        self.assertTrue(check()["has_update"])
        self.assertFalse(check()["can_install"])

    def test_gitee_release_uses_mirrored_patch_for_the_same_baseline(self):
        manifest = self.signed_manifest(desktop_updater.GITEE_RELEASES_PAGE)
        attachment = desktop_updater.GITEE_RELEASES_PAGE + "/download/v0.7.5/latest-gitee.json"
        release = {"tag_name": "v0.7.5", "assets": [
            {"name": "latest-gitee.json", "browser_download_url": attachment},
        ]}
        feeds = {desktop_updater.GITEE_UPDATE_URL: release, attachment: manifest}
        info = desktop_updater.check_for_update("0.7.4", desktop_updater.GITEE_UPDATE_URL,
                                                fetcher=lambda url, _: json.dumps(feeds[url]).encode())
        self.assertEqual(info["kind"], "patch")
        self.assertTrue(info["download_url"].startswith(desktop_updater.GITEE_RELEASES_PAGE))

    def test_install_refuses_untrusted_sources_changed_feeds_and_wrong_repositories(self):
        manifest = self.signed_manifest()
        win = manifest["platforms"]["windows-x86_64"]
        source = desktop_updater.GITHUB_UPDATE_URL
        with patch.object(desktop_updater, "_http_get_bytes") as fetch, patch("urllib.request.urlopen") as download:
            for url in ("http://github.com/anything", "https://evil.example.com/latest.json", source + "?x=1"):
                with self.assertRaises(ValueError):
                    desktop_updater.download_update("0.7.4", url, "0.7.5", "full", win["sha256"])
            fetch.assert_not_called()
            fetch.return_value = json.dumps(manifest).encode()
            for current, target, kind, digest in (
                ("0.7.3", "0.7.5", "patch", win["patches"][0]["sha256"]),
                ("0.7.4", "0.7.6", "full", win["sha256"]),
                ("0.7.4", "0.7.5", "full", "f" * 64),
                ("0.7.5", "0.7.5", "full", win["sha256"]),
            ):
                with self.assertRaises(ValueError):
                    desktop_updater.download_update(current, source, target, kind, digest)
            for bad_url in (win["url"].replace("HPM351", "someone"), win["url"].replace("https", "http"),
                            win["url"] + "?x", win["url"].replace("github.com", "evil.example.com")):
                win["url"] = bad_url
                fetch.return_value = json.dumps(manifest).encode()
                with self.assertRaises(ValueError):
                    desktop_updater.download_update("0.7.4", source, "0.7.5", "full", win["sha256"])
            download.assert_not_called()

    def test_stages_selected_file_only_after_hash_and_size_checks(self):
        manifest = self.signed_manifest()
        win = manifest["platforms"]["windows-x86_64"]
        source = desktop_updater.GITHUB_UPDATE_URL
        client = TestClient(main.app)
        self.addCleanup(client.close)
        headers = {"X-HPM-Token": api_settings.get_session_token()}

        class Response(io.BytesIO):
            def geturl(self):
                return "https://release-assets.githubusercontent.com/file"

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HPM_UPDATE_DIR": tmp}), \
                patch.object(desktop_updater, "_http_get_bytes", return_value=json.dumps(manifest).encode()), \
                patch.object(api_settings, "get_app_version", return_value="0.7.4"), \
                patch.object(api_settings, "is_desktop_mode", return_value=True), \
                patch("urllib.request.urlopen") as download:
            info = client.post("/api/desktop/check_update", headers=headers, json={"update_url": source}).json()
            self.assertTrue(info["can_install"])
            self.assertEqual(info["kind"], "patch")
            for kind, asset, content in (("patch", win["patches"][0], b"MZ patch"), ("full", win, b"MZ full installer")):
                with self.subTest(kind=kind):
                    target = Path(tmp) / asset["url"].rsplit("/", 1)[-1]
                    for damaged in (content[:-1], content + b"!", content[:-1] + b"!"):
                        download.return_value = Response(damaged)
                        with self.assertRaises(ValueError):
                            desktop_updater.download_update("0.7.4", source, "0.7.5", kind, asset["sha256"])
                        self.assertFalse(target.exists())
                        self.assertFalse(list(Path(tmp).glob("*.part")))
                    download.return_value = Response(content)
                    result = client.post("/api/desktop/install_update", headers=headers, json={
                        "source_url": info["source_url"], "version": info["latest_version"], "kind": kind,
                        "sha256": info["sha256"] if kind == "patch" else info["full_sha256"],
                    }).json()
                    self.assertEqual(download.call_args.args[0].full_url, asset["url"])
                    self.assertEqual(target.read_bytes(), content)
                    self.assertEqual(result, {"status": "success", "update": {
                        "kind": kind, "version": "0.7.5", "fromVersion": asset.get("from_version", ""),
                        "sha256": asset["sha256"], "signature": asset["signature"]}})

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


class SharedCheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_inflight_check_survives_one_waiter_cancelling_and_expires(self):
        started, finish = threading.Event(), threading.Event()
        async def call():
            return await api_settings._check_desktop_feed("0.7.5", desktop_updater.GITHUB_UPDATE_URL, True)

        def check(*args):
            started.set()
            finish.wait(2)
            return {"status": "success", "latest_version": "0.8.0"}

        with patch.object(api_settings, "_recent_updates", {}), patch.object(api_settings, "_checking_updates", {}), \
                patch.object(desktop_updater, "check_for_update", side_effect=check) as checker:
            first = asyncio.create_task(call())
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            second = asyncio.create_task(call())
            await asyncio.sleep(0)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            finish.set()
            self.assertEqual((await second)["latest_version"], "0.8.0")
            self.assertTrue((await call())["cached"])
            checker.assert_called_once()
            with patch.object(api_settings, "_UPDATE_CACHE_SECONDS", 0):
                await call()
            self.assertEqual(checker.call_count, 2)
            self.assertEqual(api_settings._checking_updates, {})


if __name__ == "__main__":
    unittest.main()
