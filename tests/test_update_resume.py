"""Offline, disposable integration tests for the desktop release download path."""

import base64
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from engine import desktop_updater as updater


class Response(io.BytesIO):
    def __init__(self, content, status=200, *, interrupt=False, **headers):
        super().__init__(content)
        self.status = status
        self.headers = headers
        self.interrupt = interrupt

    def geturl(self):
        return "https://release-assets.githubusercontent.com/example"

    def read(self, size=-1):
        data = super().read(size)
        if not data and self.interrupt:
            raise ConnectionResetError("interrupted")
        return data


class UpdateResumeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = updater.GITHUB_UPDATE_URL
        for name, mocker in (
            ("env", patch.dict(os.environ, HPM_UPDATE_DIR=temp.name)),
            ("open", patch("urllib.request.urlopen")),
            ("manifest", patch.object(updater, "fetch_release_manifest")),
        ):
            setattr(self, name, mocker.start())
            self.addCleanup(mocker.stop)
        self.prepare("patch")

    def prepare(self, kind, body=None):
        self.kind = kind
        self.body = body or (b"MZ patch" if kind == "patch" else b"MZ full installer")
        self.digest = hashlib.sha256(self.body).hexdigest()
        name = "0.7.5_to_0.8.0_x64-patch" if kind == "patch" else "0.8.0_x64-setup"
        self.target = self.folder / f"HPM-OPT-Lab_{name}.exe"
        url = f"{updater._OFFICIAL_RELEASES[self.source]}/download/v0.8.0/{self.target.name}"
        entry = dict(sha256=self.digest, size=len(self.body), signature=base64.b64encode(bytes(64)).decode())
        release = {"version": "0.8.0"}
        if kind == "patch":
            release.update(size=1000, patches=[dict(entry, url=url, from_version="0.7.5")])
        else:
            release.update(entry, download_url=url)
        self.manifest.return_value = release
        self.partial = updater._partial_path(self.folder, dict(entry, download_url=url))

    def run_download(self, *responses):
        self.open.reset_mock()
        self.open.side_effect = responses
        return updater.download_update("0.7.5", self.source, "0.8.0", self.kind, self.digest)

    def suffix(self, offset, *, body=None):
        size = len(self.body)
        return Response(body or self.body[offset:], 206,
                        **{"Content-Range": f"bytes {offset}-{size - 1}/{size}"})

    def ranges(self):
        return [call.args[0].get_header("Range") for call in self.open.call_args_list]

    def test_transient_failure_recovers_with_one_retry_for_patch_or_full(self):
        for kind in ("patch", "full"):
            with self.subTest(kind=kind):
                self.prepare(kind)
                result = self.run_download(Response(self.body[:4], interrupt=True), self.suffix(4))
                self.assertEqual(self.ranges(), [None, "bytes=4-"])
                self.assertEqual(self.target.read_bytes(), self.body)
                self.assertFalse(self.partial.exists())
                self.assertEqual(result["update"]["kind"], kind)
                self.assertEqual(result["update"]["sha256"], self.digest)

    def test_short_content_length_read_then_outage_and_new_attempt(self):
        with self.assertRaisesRegex(OSError, "中断"):
            self.run_download(Response(self.body[:3], **{"Content-Length": str(len(self.body))}), TimeoutError())
        self.assertFalse(self.target.exists())
        self.assertEqual(self.partial.read_bytes(), self.body[:3])
        self.run_download(self.suffix(3))
        self.assertEqual(self.manifest.call_count, 2)
        self.assertEqual(self.ranges(), ["bytes=3-"])
        self.assertEqual(self.target.read_bytes(), self.body)

    def test_mirror_ignoring_range_returns_entire_body(self):
        self.partial.write_bytes(b"bad")
        self.run_download(Response(self.body))
        self.assertEqual(self.ranges(), ["bytes=3-"])
        self.assertEqual(self.target.read_bytes(), self.body)

    def test_first_loss_then_416_has_a_bounded_clean_restart(self):
        self.run_download(Response(self.body[:4], interrupt=True), Response(b"", 416), Response(self.body))
        self.assertEqual(self.ranges(), [None, "bytes=4-", None])
        self.assertEqual(self.target.read_bytes(), self.body)
        self.target.unlink()
        with self.assertRaisesRegex(OSError, "中断"):
            self.run_download(Response(self.body[:4], interrupt=True), Response(b"", 416),
                              Response(self.body[:2], interrupt=True))
        self.assertEqual(self.ranges(), [None, "bytes=4-", None])
        self.assertFalse(self.target.exists())
        self.assertEqual(self.partial.read_bytes(), self.body[:2])

    def test_retry_temporary_http_error_preserves_prefix(self):
        self.partial.write_bytes(self.body[:4])
        self.run_download(urllib.error.HTTPError("https://github.com/", 502, "Gateway", {}, None), self.suffix(4))
        self.assertEqual(self.ranges(), ["bytes=4-", "bytes=4-"])
        self.assertEqual(self.target.read_bytes(), self.body)

    def test_bad_range_or_416_retry_without_range(self):
        for response in (Response(b"x", 206), Response(b"x", 206, **{"Content-Range": "bytes 2-7/8"}),
                         Response(b"x", 206, **{"Content-Range": "bytes 3-7/9"}),
                         urllib.error.HTTPError("https://github.com/", 416, "Range", {}, None)):
            with self.subTest(response=response):
                self.partial.write_bytes(self.body[:3])
                self.run_download(response, Response(self.body))
                self.assertEqual(self.ranges(), ["bytes=3-", None])
                self.assertEqual(self.target.read_bytes(), self.body)

    def test_corrupt_resumed_payload_discarded_without_replacing_existing_staged_package(self):
        self.target.write_bytes(b"previous package")
        self.partial.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "SHA256"):
            self.run_download(self.suffix(3))
        self.assertFalse(self.partial.exists())
        self.assertEqual(self.target.read_bytes(), b"previous package")

    def test_changed_feed_rejected_and_other_artifacts_do_not_use_old_prefix(self):
        self.partial.write_bytes(self.body[:4])
        old_digest = self.digest
        self.prepare("patch", b"MZ other")
        with self.assertRaisesRegex(ValueError, "清单"):
            updater.download_update("0.7.5", self.source, "0.8.0", "patch", old_digest)
        self.open.assert_not_called()
        self.run_download(Response(self.body))
        self.assertEqual(self.ranges(), [None])
        self.source = updater.GITEE_UPDATE_URL
        self.prepare("patch")
        self.run_download(Response(self.body))
        self.assertEqual(self.ranges(), [None])

    def test_bad_lengths_encoding_and_https_downgrade_discard_invalid_file(self):
        downgrade = Response(self.body)
        downgrade.geturl = lambda: "http://example.org/setup.exe"
        for response in (Response(self.body, **{"Content-Length": "1"}),
                         Response(self.body, **{"Content-Encoding": "gzip"}), downgrade):
            with self.subTest(response=response), self.assertRaises(ValueError):
                self.run_download(response)
            self.assertFalse(self.target.exists())
            self.assertFalse(self.partial.exists())

    def test_preexisting_valid_complete_or_oversized_part(self):
        self.partial.write_bytes(self.body)
        self.run_download()
        self.open.assert_not_called()
        self.assertEqual(self.target.read_bytes(), self.body)
        self.partial.write_bytes(self.body + b"too long")
        self.run_download(Response(self.body))
        self.assertEqual(self.ranges(), [None])
        self.assertEqual(self.target.read_bytes(), self.body)

    def test_hardlinks_rejected_before_any_write(self):
        victim = self.folder / "keep.txt"
        victim.write_bytes(b"private")
        for path in (self.partial, self.target):
            os.link(victim, path)
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "链接"):
                self.run_download(Response(self.body))
            self.open.assert_not_called()
            self.assertEqual(victim.read_bytes(), b"private")
            path.unlink()


if __name__ == "__main__":
    unittest.main()
