"""The local Gitee mirror (tools\\mirror_gitee_local.py) on synthetic files only: nothing is uploaded or pushed."""
import hashlib
import json
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import check_release, mirror_gitee_local as mirror


class MirrorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.tag = "v1.2.3"
        self.name = "HPM-OPT-Lab_1.2.3_x64-setup.exe"
        self.contents = b"MZsynthetic"
        self.sha = hashlib.sha256(self.contents).hexdigest()

    def publish(self):
        """What step 1 of the mirror has in its folder: the installer and the two files published with it."""
        (self.folder / self.name).write_bytes(self.contents)
        (self.folder / "SHA256SUMS.txt").write_text(f"{self.sha}  {self.name}\n")
        (self.folder / "latest.json").write_text(json.dumps({
            "version": "1.2.3", "notes": "n", "pub_date": "2026-12-16T00:00:00Z",
            "release_page_url": "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/tag/v1.2.3",
            "platforms": {"windows-x86_64": {
                "url": f"https://github.com/HPM351/ZTTT-SAEA-Platform/releases/download/v1.2.3/{self.name}",
                "sha256": self.sha, "size": len(self.contents)}}}))

    def test_the_gitee_manifest_is_the_github_one_with_both_addresses_swapped(self):
        self.publish()
        latest = json.loads((self.folder / "latest.json").read_text())
        manifest = mirror.gitee_manifest(latest, self.tag)
        self.assertEqual(manifest["release_page_url"],
                         "https://gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases/tag/v1.2.3")
        self.assertEqual(manifest["platforms"]["windows-x86_64"], {
            "url": f"https://gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases/download/v1.2.3/{self.name}",
            "sha256": self.sha, "size": len(self.contents)})
        self.assertEqual({key: value for key, value in manifest.items() if key not in ("platforms", "release_page_url")},
                         {key: value for key, value in latest.items() if key not in ("platforms", "release_page_url")})
        self.assertIn("github.com", latest["platforms"]["windows-x86_64"]["url"])

    def test_a_generated_manifest_passes_the_release_check_and_a_changed_digest_is_caught(self):
        self.publish()
        latest = json.loads((self.folder / "latest.json").read_text())
        (self.folder / "latest-gitee.json").write_text(json.dumps(mirror.gitee_manifest(latest, self.tag)))
        self.assertEqual(check_release.verify_artifacts(self.folder, "1.2.3"), self.folder / self.name)
        broken = mirror.gitee_manifest(latest, self.tag)
        broken["platforms"]["windows-x86_64"]["sha256"] = "00" * 32
        (self.folder / "latest-gitee.json").write_text(json.dumps(broken))
        with self.assertRaisesRegex(ValueError, "latest-gitee.json"):
            check_release.verify_artifacts(self.folder, "1.2.3")

    def test_the_token_comes_from_the_credential_helper_without_a_prompt_and_stays_out_of_the_command_line(self):
        seen = {}

        def credential(command, **options):
            seen.update(command=command, **options)
            return subprocess.CompletedProcess(command, 0, stdout="protocol=https\nhost=gitee.com\nusername=HPM-ZTTT\npassword=secret-token\n")

        with patch.object(mirror.subprocess, "run", credential):
            self.assertEqual(mirror.stored_token(Path(r"C:\nowhere")), "secret-token")
        self.assertEqual(seen["command"], ["git", "credential", "fill"])
        self.assertEqual(seen["input"], "protocol=https\nhost=gitee.com\n\n")
        self.assertEqual((seen["env"]["GCM_INTERACTIVE"], seen["env"]["GIT_TERMINAL_PROMPT"]), ("never", "0"))
        refused = lambda command, **options: subprocess.CompletedProcess(command, 128, stdout="")
        with patch.object(mirror.subprocess, "run", refused):
            self.assertEqual(mirror.stored_token(Path(r"C:\nowhere")), "")
        self.assertIsNone(mirror.parse_credential("protocol=https\nhost=gitee.com\nusername=HPM-ZTTT\n"))
        arguments = mirror.sync_arguments(self.folder / self.name, self.folder, self.tag, self.folder / "release_body.md")
        self.assertFalse(any("token" in part.lower() for part in arguments))
        self.assertIn(str(self.folder / "latest-gitee.json"), arguments)
        self.assertIn(str(self.folder / "SHA256SUMS.txt"), arguments)
