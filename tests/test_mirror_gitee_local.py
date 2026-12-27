"""The local Gitee mirror (tools\\mirror_gitee_local.py) using synthetic files and temporary local Git repositories only."""
import base64
import hashlib
import io
import json
import os
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import check_release, mirror_gitee_local as mirror, update_signing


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
        with self.assertRaisesRegex(ValueError, "Missing signature"):
            check_release.verify_artifacts(self.folder, "1.2.3", require_signature=True)

    def signed_release(self):
        # An ephemeral test key and a synthetic installer. Never use the maintainer's key.
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        except ImportError:
            self.skipTest("Signed release tests require cryptography")
        key = Ed25519PrivateKey.generate()
        public = self.folder / "test-key.txt"
        public.write_bytes(base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)))
        use_test_key = patch.object(update_signing, "PUBLIC_KEY", public)
        use_test_key.start()
        self.addCleanup(use_test_key.stop)
        self.publish()
        latest = json.loads((self.folder / "latest.json").read_text())
        full = latest["platforms"]["windows-x86_64"]
        update_signing.sign_entry(key, full, "1.2.3")
        full["patches"] = []
        names = []
        for base in ("1.2.2", "1.2.1"):
            contents = b"MZ" + base.encode()
            name = check_release.patch_name(base, "1.2.3")
            names.append(name)
            (self.folder / name).write_bytes(contents)
            sha = hashlib.sha256(contents).hexdigest()
            entry = dict(from_version=base, url=full["url"].replace(self.name, name), sha256=sha, size=len(contents))
            update_signing.sign_entry(key, entry, "1.2.3")
            full["patches"].append(entry)
            with (self.folder / "SHA256SUMS.txt").open("a") as out:
                out.write(f"{sha}  {name}\n")
        (self.folder / "latest.json").write_text(json.dumps(latest))
        return latest, names

    def test_signed_patches_roundtrip_the_mirror_and_each_download_is_checked(self):
        latest, names = self.signed_release()
        (self.folder / "stale-patch.exe").write_bytes(b"not a release file")
        with patch.object(mirror, "download") as download:
            self.assertEqual(mirror.prepare_assets(self.folder, "1.2.3", False), names)
            download.assert_not_called()
        self.assertEqual(check_release.verify_artifacts(self.folder, "1.2.3", require_signature=True), self.folder / self.name)
        manifest = json.loads((self.folder / "latest-gitee.json").read_text())
        for name, src, dst in zip(names, latest["platforms"][mirror.PLATFORM]["patches"],
                                  manifest["platforms"][mirror.PLATFORM]["patches"]):
            self.assertEqual(dst, {**src, "url": f"{check_release.GITEE_RELEASES}/download/v1.2.3/{name}"})
        arguments = mirror.sync_arguments(self.folder / self.name, self.folder, self.tag, self.folder / "notes", names)
        self.assertEqual(arguments[arguments.index("--files") + 1:],
                         [str(self.folder / n) for n in (self.name, *names, "SHA256SUMS.txt", "latest-gitee.json")])
        broken = None

        def serve(request, timeout):
            name = request.full_url.rsplit("/", 1)[-1]
            return io.BytesIO(b"stale" if name == broken else (self.folder / name).read_bytes())

        with patch.object(mirror.urllib.request, "urlopen", serve):
            self.assertTrue(mirror.mirror_matches(self.folder, self.folder / self.name))
            broken = names[1]
            with patch("builtins.print"):
                self.assertFalse(mirror.mirror_matches(self.folder, self.folder / self.name))

    def test_legacy_archive_works_but_a_new_release_cannot_drop_every_signature(self):
        self.publish()
        with self.assertRaisesRegex(ValueError, "Missing signature"):
            mirror.prepare_assets(self.folder, "1.2.3", False)
        for name in (self.name, "SHA256SUMS.txt", "latest.json"):
            old = self.folder / name
            legacy = self.folder / name.replace("1.2.3", "0.7.3")
            legacy.write_bytes(old.read_bytes().replace(b"1.2.3", b"0.7.3"))
        self.assertEqual(mirror.prepare_assets(self.folder, "0.7.3", False), [])

    def test_changed_patch_signature_duplicate_baseline_and_unsafe_path_are_rejected(self):
        latest, names = self.signed_release()
        patch_list = latest["platforms"][mirror.PLATFORM]["patches"]
        patch_list.append(patch_list[0])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            check_release.release_assets(latest, "1.2.3")
        patch_list.pop()
        with patch.dict(patch_list[0], from_version="../0.7.2"):
            with self.assertRaisesRegex(ValueError, "Invalid patch version"):
                check_release.release_assets(latest, "1.2.3")
        # Replay a valid signature from a different patch. Mirroring must stop before upload.
        patch_list[0]["signature"] = patch_list[1]["signature"]
        (self.folder / "latest.json").write_text(json.dumps(latest))
        with self.assertRaisesRegex(ValueError, "signature"):
            mirror.prepare_assets(self.folder, "1.2.3", False)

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


class SiteHistoryTests(unittest.TestCase):
    def test_publish_preserves_history_other_files_and_index_and_rejects_races(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            remote, work = root / "remote.git", root / "local"
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_AUTHOR_NAME="Test", GIT_COMMITTER_NAME="Test",
                       GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid",
                       GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
            with patch.dict(os.environ, env, clear=True), patch.object(mirror, "ROOT", work):
                def git(cwd, *args):
                    return subprocess.check_output(["git", *args], cwd=cwd).decode().strip()

                git(root, "init", "--quiet", "--bare", str(remote))
                git(root, "init", "--quiet", "-b", "site", str(work))
                git(work, "remote", "add", "origin", str(remote))
                (work / "CNAME").write_bytes(b"example.invalid")
                git(work, "add", "CNAME")
                git(work, "commit", "--quiet", "-m", "previous page")
                git(work, "push", "--quiet", "origin", "site")
                old = git(remote, "rev-parse", "site")
                index = (work / ".git/index").read_bytes()
                page = root / "index.html"
                page.write_bytes(b"first")
                first = mirror.publish_page(page, "v1.0.0", mirrored=False)
                page.write_bytes(b"both")
                second = mirror.publish_page(page, "v1.0.0")
                self.assertEqual(mirror.publish_page(page, "v1.0.0"), second)
                self.assertEqual(git(remote, "rev-parse", "site"), second)
                self.assertEqual(git(remote, "rev-parse", "site^"), first)
                self.assertEqual(git(remote, "rev-parse", "site^^"), old)
                self.assertEqual(git(remote, "show", "site:CNAME"), "example.invalid")
                self.assertEqual(git(remote, "show", "site:index.html"), "both")
                page.write_bytes(b"stale page")
                real_run = subprocess.run

                def stale_tip(cmd, **kwargs):
                    if cmd[1] == "ls-remote":
                        return subprocess.CompletedProcess(cmd, 0, stdout=first + "\trefs/heads/site\n")
                    return real_run(cmd, **kwargs)

                with patch.object(mirror.subprocess, "run", stale_tip):
                    with self.assertRaises(subprocess.CalledProcessError) as rejected:
                        mirror.publish_page(page, "v1.0.0")
                self.assertEqual(rejected.exception.cmd[1], "push")
                self.assertEqual(git(remote, "rev-parse", "site"), second)
                self.assertEqual((work / ".git/index").read_bytes(), index)
