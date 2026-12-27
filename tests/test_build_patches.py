"""Exercise the patch engine against mock files only, never the registered installation."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid
import zipfile
from unittest.mock import patch

from tools import build_patches as bp, update_signing as signing


class PatchGeneration(unittest.TestCase):
    def test_rejects_unmanaged_files_links_and_invalid_transitions(self):
        for path in ("data/a", ".env", "runtime/../data/b", "app//x", "app/a./x", "app/COM1.txt",
                     "app/a:b", "app/a|b", "/app/ver", "uninstall.exe", "app/foo\\bar"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                bp.validate_path(path)
        for base in ("0.7.0", "0.7.4", "0.8.0", "../0.7.2", "00.7.2", "0.7.2-rc1"):
            with self.assertRaises(ValueError):
                bp.validate_versions("0.7.4", [base])
        with self.assertRaises(ValueError):
            bp.validate_versions("0.7.4", ["0.7.3", "0.7.3"])

    def test_all_five_bases_and_pinned_legacy_installer(self):
        from tools import check_release
        versions = [f"0.7.{i}" for i in range(1, 6)]
        bp.validate_versions("0.8.0", versions)
        for base in versions:
            self.assertEqual(check_release.patch_name(base, "0.8.0"),
                             f"HPM-OPT-Lab_{base}_to_0.8.0_x64-patch.exe")
        self.assertIn("0.7.1", bp.LEGACY)
        with self.assertRaisesRegex(ValueError, "uninstaller"):
            bp.make_payload({}, {}, None, "0.7.1", "0.8.0", None)

    def test_message_binds_package_type_versions_and_digest(self):
        patch_entry = {"from_version": "0.7.3", "sha256": "a" * 64}
        self.assertEqual(signing.message(patch_entry, "0.7.4"),
                         b"HPM-OPT-Lab-update-v1\npatch\n0.7.3\n0.7.4\n" + b"a" * 64 + b"\n")
        self.assertNotEqual(signing.message(patch_entry, "0.7.4"),
                            signing.message({"sha256": "a" * 64}, "0.7.4"))
        # Signature validation is exercised by check_release on the actual signed release.

    def test_workspace_transition_requires_exact_uninstallers(self):
        for base in ("0.9.1", "0.9.2", "0.9.3", "1.0.0", "1.0.1"):
            self.assertTrue(bp.needs_uninstaller(base, "1.0.2"))
            self.assertTrue(bp.needs_uninstaller(base, "1.0.3"))
            with self.assertRaisesRegex(ValueError, "uninstaller"):
                bp.make_payload({}, {}, None, base, "1.0.2", None)
        self.assertFalse(bp.needs_uninstaller("1.0.2", "1.0.3"))
        self.assertFalse(bp.needs_uninstaller("0.9.2", "1.0.1"))
        for base, digest in bp.PRE_WORKSPACE_UNINSTALLERS:
            self.assertLess(bp.version_tuple(base), (1, 0, 2))
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_baseline_is_not_trusted_from_its_manifest_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            folder = cache / "v0.7.3"
            folder.mkdir()
            name = bp.installer_name("0.7.3")
            (folder / name).write_bytes(b"MZ")
            entry = {"url": f"{bp.GITHUB}/v0.7.3/{name}", "sha256": bp.digest(folder / name), "size": 2}
            (folder / "latest.json").write_text(json.dumps(
                {"version": "0.7.3", "platforms": {bp.PLATFORM: entry}}))
            with self.assertRaisesRegex(ValueError, "legacy"):
                bp.get_baseline(cache, "0.7.3")


@unittest.skipUnless(os.name == "nt", "Native Windows patch runner")
class PatchEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.root = Path(scratch.name)
        cls.old = {"app/VERSION": b"0.7.3\n", "app/main.py": b"old", "app/dist/index.html": b"old",
                   "app/dist/obsolete.js": b"old", bp.SHELL: b"old", "runtime/python.exe": b"keep"}
        cls.new = {**cls.old, "app/VERSION": b"0.7.4\n", "app/main.py": b"new", "app/dist/index.html": b"new",
                   "app/tools/bo_mcp/desktop_server.py": b"entry", "runtime/bo-mcp/mcp/__init__.py": b"sdk",
                   "app/tools/bo_mcp/skills/hpm-bo-optimization/SKILL.md": b"skill",
                   "app/dist/new.js": b"new", bp.SHELL: b"new"}
        del cls.new["app/dist/obsolete.js"]
        for name, data in (("before", cls.old), ("after", cls.new)):
            cls.write_files(cls.root / name, data)
        archive = cls.root / "payload.zip"
        bp.make_payload(bp.inventory(cls.root / "before", "0.7.3"),
                        bp.inventory(cls.root / "after", "0.7.4"), cls.root / "after", "0.7.3", "0.7.4", archive)
        with zipfile.ZipFile(archive) as z:
            assert b"runtime/python.exe" in z.read("stable") and b"runtime/python.exe" not in z.read("manifest")
        cls.exe = cls.root / "test-engine.exe"
        bp.compile_patch(archive, cls.exe, test=True)
        # Also compile the actual WinExe without PATCH_TEST. Only load it inside
        # the HKCU-isolated test host, never launch it directly on this machine.
        release = cls.root / "release-patch.exe"
        bp.compile_patch(archive, release)
        cls.release_digest = bp.digest(release)
        cls.host = cls.root / "registry-host.exe"
        csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        subprocess.run([csc, "/nologo", "/platform:x64", f"/out:{cls.host}",
                        Path(__file__).with_name("IsolatedRegistryPatchHost.cs")], check=True, timeout=120)

    @staticmethod
    def write_files(root, data):
        for name, raw in data.items():
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)

    def setUp(self):
        self.install = self.root / self._testMethodName / "安装位置 with space"
        self.personal = {"data/saea_data.db": b"personal", "data/addons/m": b"keep",
                         "data/bo-mcp-clients/demo/client/mcp.json": b"client",
                         "data/bo-mcp-clients/demo/history.db": b"snapshot",
                         "addon_selection.json": b"{}", "uninstall.exe": b"old uninstaller"}
        self.write_files(self.install, {**self.old, **self.personal, "mock-registry": b"0.7.3"})

    def test_legacy_uninstaller_is_swapped_and_rolled_back_with_program(self):
        legacy = {**self.old, "app/VERSION": b"0.7.1\n"}
        self.write_files(self.install, {**legacy, "mock-registry": b"0.7.1"})
        old = self.install / "uninstall.exe"
        replacement = self.install.parent / "replacement.exe"
        replacement.write_bytes(b"safer uninstaller")
        archive = self.install.parent / "legacy.zip"
        before = {name: bp.digest(self.install / name) for name in legacy}
        bp.make_payload(before, bp.inventory(self.root / "after", "0.7.4"), self.root / "after",
                        "0.7.1", "0.7.4", archive, uninstallers=(old, replacement))
        with zipfile.ZipFile(archive) as z:
            paths = [line.split("\t")[0] for line in z.read("manifest").decode().splitlines()[3:]]
        self.exe = self.install.parent / "legacy.exe"
        bp.compile_patch(archive, self.exe, test=True)
        self.run_patch(1, PATCH_FAIL=str(paths.index("uninstall.exe")))
        self.assertEqual(old.read_bytes(), self.personal["uninstall.exe"])
        self.assertEqual((self.install / "app/VERSION").read_bytes(), b"0.7.1\n")
        self.run_patch()
        self.assertEqual(old.read_bytes(), replacement.read_bytes())
        for name, data in self.personal.items():
            if name != "uninstall.exe":
                self.assertEqual((self.install / name).read_bytes(), data)

    def test_chained_workspace_upgrade_recovers_exact_uninstaller_and_keeps_data(self):
        parent = self.install.parent
        old = {**self.old, "app/VERSION": b"1.0.1\n"}
        new = {**self.new, "app/VERSION": b"1.0.2\n"}
        self.write_files(self.install, {**old, "mock-registry": b"1.0.1"})
        self.write_files(parent / "target", new)
        self.write_files(parent, {"base.exe": b"direct 1.0.1", "next.exe": b"workspace aware"})
        uninstaller = self.install / "uninstall.exe"
        predecessor = uninstaller.read_bytes()
        archive = parent / "workspace.zip"
        snapshots = (("0.7.0", bp.digest(uninstaller)), ("1.0.2", "c" * 64))
        with patch.object(bp, "PRE_WORKSPACE_UNINSTALLERS", snapshots):
            bp.make_payload({p: bp.digest(self.install / p) for p in old},
                            bp.inventory(parent / "target", "1.0.2"), parent / "target",
                            "1.0.1", "1.0.2", archive, uninstallers=(parent / "base.exe", parent / "next.exe"))
        with zipfile.ZipFile(archive) as z:
            changes = [line.split("\t") for line in z.read("manifest").decode().splitlines()[3:]]
        index = [row[0] for row in changes].index("uninstall.exe")
        self.assertEqual(changes[index][1].split(","), [bp.digest(parent / "base.exe"), bp.digest(uninstaller)])
        self.assertEqual(changes[index][2], bp.digest(parent / "next.exe"))
        self.assertTrue(all("," not in row[1] for row in changes if row[0] != "uninstall.exe"))
        self.exe = parent / "workspace.exe"
        bp.compile_patch(archive, self.exe, test=True)
        self.write_files(self.install, {"HPM_Data/magic_runs/record": b"data", "HPM_Data/saea_data.db": b"keep"})
        uninstaller.write_bytes(b"not on the list")
        self.run_patch(1)
        self.assertEqual(uninstaller.read_bytes(), b"not on the list")
        self.assertEqual((self.install / "app/VERSION").read_bytes(), old["app/VERSION"])
        uninstaller.write_bytes(predecessor)
        self.run_patch(1, PATCH_FAIL=str(index))
        self.assertEqual(uninstaller.read_bytes(), predecessor)
        self.run_patch(73, PATCH_INTERRUPT=str(index))
        self.assertEqual(uninstaller.read_bytes(), b"workspace aware")
        # Simulate an interruption after the backup, before the new file landed.
        uninstaller.unlink()
        self.run_patch()
        self.assertEqual(uninstaller.read_bytes(), b"workspace aware")
        self.assertEqual((self.install / "app/VERSION").read_bytes(), new["app/VERSION"])
        self.assertFalse(list(self.install.glob(".hpm-update-*")))
        self.assertFalse(list(self.install.glob(".hpm-recovered-*")))
        self.assertEqual((self.install / "HPM_Data/magic_runs/record").read_bytes(), b"data")
        self.assertEqual((self.install / "HPM_Data/saea_data.db").read_bytes(), b"keep")
        for name, data in self.personal.items():
            if name != "uninstall.exe":
                self.assertEqual((self.install / name).read_bytes(), data)

    def run_patch(self, expected=0, **options):
        result = subprocess.run([self.exe, self.install], timeout=30, capture_output=True,
                                env={**os.environ, "PATCH_FAIL": "", "PATCH_INTERRUPT": "", **options})
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def run_native_patch(self, access, expected, before="0.7.3", after="0.7.3"):
        import winreg

        def remove_fixture(parent, name):
            # A recursive writable open would fail on the intentionally restricted key.
            # Delete only children of the test's own, verified volatile key.
            with winreg.OpenKey(parent, name) as key:
                if parent == winreg.HKEY_CURRENT_USER:
                    self.assertEqual(winreg.QueryValueEx(key, "isolation")[0], token)
                while winreg.QueryInfoKey(key)[0]:
                    remove_fixture(key, winreg.EnumKey(key, 0))
            winreg.DeleteKey(parent, name)

        (self.install / "mock-registry").unlink(missing_ok=True)
        token = uuid.uuid4().hex
        name = "HPMOptPatchTest-" + token
        with self.assertRaises(FileNotFoundError):
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, name)
        try:
            result = subprocess.run([self.host, self.install, token, self.release_digest, access, before, after],
                                    timeout=30, capture_output=True)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        finally:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name):
                    pass
            except FileNotFoundError:
                pass
            else:
                remove_fixture(winreg.HKEY_CURRENT_USER, name)

    def check_files(self, data, version=None):
        mock = {"mock-registry": version} if version is not None else {}
        self.assertEqual({p.relative_to(self.install).as_posix(): p.read_bytes()
                          for p in self.install.rglob("*") if p.is_file()},
                         {**data, **self.personal, **mock})

    def test_upgrade_with_only_value_write_access(self):
        self.run_native_patch("limited", 0, after="0.7.4")
        self.check_files(self.new)

    def test_stale_display_version_does_not_override_verified_program_files(self):
        # An earlier patch could not update the Windows label. Never select the
        # base from that label alone or overwrite a later registration.
        for value in ("0.7.5", "", "bad"):
            with self.subTest(display=value):
                self.run_native_patch("allow", 1, before=value, after=value)
                self.check_files(self.old)
        (self.install / "app/VERSION").write_bytes(b"0.7.2\n")
        self.run_native_patch("allow", 1, before="0.7.2", after="0.7.2")
        self.check_files({**self.old, "app/VERSION": b"0.7.2\n"})
        (self.install / "app/VERSION").write_bytes(self.old["app/VERSION"])
        self.run_native_patch("limited", 0, before="0.7.2", after="0.7.4")
        self.check_files(self.new)

    def test_read_only_registration_rollback_upgrade_and_retry(self):
        # Hold VERSION readable but immovable, forcing a rollback late in replacement.
        with (self.install / "app/VERSION").open("rb"):
            self.run_native_patch("deny", 1)
        self.check_files(self.old)
        self.run_native_patch("deny", 3)
        self.check_files(self.new)
        # A retry must verify target hashes before writing the display version.
        changed = self.install / "app/main.py"
        changed.write_bytes(b"edited")
        self.run_native_patch("allow", 1)
        self.check_files({**self.new, "app/main.py": b"edited"})
        changed.write_bytes(self.new["app/main.py"])
        stamps = {p: (self.install / p).stat().st_mtime_ns for p in self.new}
        with (self.install / bp.SHELL).open("rb"):
            self.run_native_patch("deny", 3)
            self.run_native_patch("allow", 0, after="0.7.4")
        self.check_files(self.new)
        self.assertEqual(stamps, {p: (self.install / p).stat().st_mtime_ns for p in self.new})

    def test_update_and_decline_a_second_application(self):
        self.run_patch()
        self.check_files(self.new, b"0.7.4")
        self.run_patch(1)
        self.check_files(self.new, b"0.7.4")

    def test_preserves_edited_and_unmanaged_files(self):
        for name in ("app/main.py", "runtime/python.exe", "app/dist/new.js"):
            with self.subTest(path=name):
                file = self.install / name
                file.write_bytes(b"private")
                self.run_patch(1)
                self.check_files({**self.old, name: b"private"}, b"0.7.3")
                if name in self.old:
                    file.write_bytes(self.old[name])
                else:
                    file.unlink()

    def test_rolls_back_after_file_replacement(self):
        for index in ("0", "2", "5"):
            self.run_patch(1, PATCH_FAIL=index)
            self.check_files(self.old, b"0.7.3")

    def retry_with_quarantine(self, active):
        remaining = {p.name:p.read_bytes() for p in active.iterdir() if p.is_file()}
        self.run_patch()
        self.assertFalse(active.exists())
        retired = {}
        for folder in self.install.glob(".hpm-recovered-*"):
            self.assertTrue(folder.is_dir())
            for item in folder.iterdir():
                self.assertTrue(item.is_file())
                self.assertEqual(item.read_bytes(), remaining[item.name])
                retired[item.relative_to(self.install).as_posix()] = remaining[item.name]
        self.check_files({**self.new, **retired}, b"0.7.4")

    def test_unpublished_marker_is_recoverable(self):
        for name in ("owner", "pending", "done"):
            with self.subTest(marker=name):
                self.install = self.root / self._testMethodName / name
                self.write_files(self.install, {**self.old, **self.personal, "mock-registry": b"0.7.3"})
                self.run_patch(73, PATCH_INTERRUPT_MARKER=name)
                active = self.install / ".hpm-update-0.7.3-0.7.4"
                self.assertFalse((active / name).exists())
                self.retry_with_quarantine(active)

    def test_legacy_truncated_owner_or_done_and_foreign_files_are_preserved(self):
        for fail in ("owner", "done", "unknown"):
            with self.subTest(case=fail):
                self.install = self.root / self._testMethodName / fail
                self.write_files(self.install, {**self.old, **self.personal, "mock-registry": b"0.7.3"})
                active = self.install / ".hpm-update-0.7.3-0.7.4"
                if fail == "owner":
                    active.mkdir()
                    (active / "owner").write_bytes(b"")
                elif fail == "done":
                    with zipfile.ZipFile(self.root / "payload.zip") as archive:
                        last = len(archive.read("manifest").splitlines()) - 4
                    self.run_patch(73, PATCH_INTERRUPT=str(last))
                    (active / "done").write_bytes(b"")
                else:
                    self.run_patch(73, PATCH_INTERRUPT="2")
                (active / "untracked.txt").write_bytes(b"keep")
                self.retry_with_quarantine(active)
                self.assertEqual([p.read_bytes() for p in self.install.glob(".hpm-recovered-*/untracked.txt")], [b"keep"])

    def test_unidentified_backup_and_incomplete_files_cannot_be_cleaned(self):
        self.run_patch(73, PATCH_INTERRUPT="2")
        active = self.install / ".hpm-update-0.7.3-0.7.4"
        (active/"owner").write_bytes(b"")
        before = {p.name:p.read_bytes() for p in active.iterdir()}
        self.run_patch(1)
        self.assertEqual(before, {p.name:p.read_bytes() for p in active.iterdir()})

    def test_recovers_after_abrupt_interruption(self):
        self.run_patch(73, PATCH_INTERRUPT="3")
        self.run_patch()
        self.check_files(self.new, b"0.7.4")
