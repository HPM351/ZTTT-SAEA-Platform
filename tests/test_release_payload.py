"""Release boundaries exercised with synthetic files only. No real installer is launched."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from tools import check_release, release_payload as payload


class PayloadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.source = self.root / "checkout"
        self.app = self.work / payload.APP
        self.segment = "6a4d665c-2b0b-443f-8c3b-8a28dfd57c16"

    def test_embedded_interpreter_excludes_user_packages_and_checkout(self):
        runtime = self.app.parent / "runtime"
        stdlib = runtime / "python310.zip"
        payload.put(stdlib, b"fixture")
        paths = [stdlib, runtime, self.app, runtime / "Lib/site-packages"]
        payload.check_runtime_paths(runtime, paths)
        for unexpected in [self.root / "user/site-packages", self.source, "", runtime / "bo-mcp"]:
            with self.subTest(path=unexpected), self.assertRaisesRegex(RuntimeError, "search path"):
                payload.check_runtime_paths(runtime, [*paths, unexpected])
        with self.assertRaisesRegex(RuntimeError, "search path"):
            payload.check_runtime_paths(runtime, paths[1:])

    def test_magic_workbench_runtime_is_included(self):
        expected = {
            "api_magic", "magic_bridge", "magic_confirmation", "magic_contract", "magic_deck", "magic_evidence",
            "magic_frames", "magic_geometry", "magic_installation", "magic_storage", "magic_output", "magic_paths", "magic_post", "magic_queue",
            "magic_readback", "magic_rebuild", "magic_report", "magic_results", "magic_sections",
            "magic_source", "magic_store", "magic_table",
        }
        self.assertFalse({f"engine/{name}.py" for name in expected}.difference(payload.ENGINE))

    def test_planning_and_whitelisted_agent_runtime_are_included(self):
        self.assertIn("engine/bo_planning.py", payload.ENGINE)
        self.assertIn("engine/agent_access.py", payload.ENGINE)
        self.assertIn("engine/bo_first_run.py", payload.ENGINE)
        self.assertIn("engine/project_evidence.py", payload.ENGINE)
        for file in ("desktop_server.py", "server.py", "worker.py", "make_client.py", "draft.py", "dataset_bridge.py",
                     "analysis.py", "history_trial.py", "guidance.py", "advice.py", "proposal.py", "draft_store.py", "saved_sessions.py",
                     "skills/hpm-bo-optimization/references/cases.md"):
            self.assertIn("tools/bo_mcp/" + file, payload.BO_MCP)
        self.assertFalse(any(".venv" in name or name.endswith(".json") for name in payload.BO_MCP))

    def snapshot(self, extra_sql=""):
        def db(name, sql):
            path = self.root / name
            con = sqlite3.connect(path)
            try:
                con.executescript(sql)
            finally:
                con.close()
            return path.read_bytes()

        blobs = {
            "knowledge/lawlib.seed.db": db("seed", """
                CREATE TABLE laws (id INTEGER); INSERT INTO laws VALUES (1);
                CREATE TABLE law_bindings (value TEXT);
                """ + extra_sql),
            "knowledge/kb_data/chroma.sqlite3": db("kb", f"""
                CREATE TABLE collections (name TEXT); INSERT INTO collections VALUES ('magnetron_handbook');
                CREATE TABLE segments (id TEXT,scope TEXT); INSERT INTO segments VALUES ('{self.segment}','VECTOR');
                CREATE TABLE embeddings (id TEXT); INSERT INTO embeddings VALUES ('public');
                """),
        }
        for model in payload.MODELS:
            blobs[f"models/{model}"] = b"reviewed"
        for name in payload.INDEX_FILES:
            blobs[f"knowledge/kb_data/{self.segment}/{name}"] = b"index"
        return blobs

    @staticmethod
    def frontend(path):
        for name in payload.PUBLIC:
            payload.put(path / name, b"icon")
        payload.put(path / "index.html", b'<script src="/assets/index-0123abcd.js"></script>')
        payload.put(path / "assets/index-0123abcd.js", b'import("./lazy-22222222.js");')
        payload.put(path / "assets/lazy-22222222.js", b"export default 42")

    def test_packaging_reads_reviewed_data_and_only_allowed_source_files(self):
        blobs = self.snapshot()
        names = {*payload.CORE, *payload.ENGINE, *payload.BO_MCP, *payload.BUILD_REQUIREMENTS, "engine/local.py",
                 "tools/bo_mcp/exports/BO-private.json", "tools/bo_mcp/skills/hpm-bo-optimization/private.md",
                 "configs/conf_private.json", "engine/.env", "saea_data.db", "desktop/src-tauri/build.rs"}
        for name in names:
            payload.put(self.source / name, b"synthetic")
        for name in blobs:
            payload.put(self.source / name, b"local-only")
        with patch.object(payload, "tracked_files", return_value=names), patch.object(
                payload, "read_blob", side_effect=lambda _, name: blobs[name]):
            payload.prepare(self.source, self.work, skip_frontend=True)
        self.frontend(self.app / "dist")
        payload.check_app(self.app)
        self.assertEqual((self.app / "models" / payload.MODELS[0]).read_bytes(), b"reviewed")
        self.assertFalse((self.app / "engine/local.py").exists())
        self.assertTrue((self.app / "tools/bo_mcp/desktop_server.py").is_file())
        self.assertTrue((self.work / "tools/bo_mcp/requirements.txt").is_file())
        self.assertFalse((self.app / "tools/bo_mcp/requirements.txt").exists())
        self.assertTrue((self.work / "desktop/src-tauri/build.rs").is_file())
        payload.put(self.app / "knowledge/kb_data/orphan/header.bin", b"stale")
        with self.assertRaisesRegex(ValueError, "unapproved"):
            payload.check_app(self.app)

    def test_seed_with_personal_records_is_rejected(self):
        blobs = self.snapshot("INSERT INTO law_bindings VALUES ('private');")
        with self.assertRaisesRegex(ValueError, "Private records"):
            payload.stage_data(self.app, self.work, blobs.__getitem__)

    def test_seed_with_extra_tables_is_rejected(self):
        blobs = self.snapshot("CREATE TABLE tasks(id INTEGER);")
        with self.assertRaisesRegex(ValueError, "Unexpected table"):
            payload.stage_data(self.app, self.work, blobs.__getitem__)

    def test_dist_only_copies_referenced_assets_and_fails_if_a_chunk_is_missing(self):
        self.frontend(self.source)
        for name in ("download/index.html", "notes.md", "assets/index-0123abcd.js.map", "assets/old-12345678.js"):
            payload.put(self.source / name, b"do not distribute")
        self.assertEqual(payload.stage_dist(self.source, self.app), {
            *payload.PUBLIC, "index.html", "assets/index-0123abcd.js", "assets/lazy-22222222.js"})
        (self.source / "assets/lazy-22222222.js").unlink()
        with self.assertRaisesRegex(ValueError, "Missing"):
            payload.stage_dist(self.source)

    def test_local_files_and_absolute_paths_fail_the_build(self):
        for name in (".env", ".env.production", "settings.json", "a.pyc", "saea_data.db", "a.db-wal", "log.log"):
            item = self.work / name
            payload.put(item, b"test")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Unexpected file"):
                payload.check_files([item], self.source, self.work)
        binary = self.work / "shell.exe"
        for path in (str(self.work), str(self.source).replace("\\", "\\\\"), self.source.as_posix()):
            for encoding in ("utf-8", "utf-16le"):
                binary.write_bytes(path.encode(encoding))
                with self.assertRaisesRegex(ValueError, "Absolute build path"):
                    payload.check_files([binary], self.source, self.work)

    def test_trim_keeps_pip_and_runtime_helpers(self):
        runtime = self.work / "runtime"
        site = runtime / "Lib/site-packages"
        for rel in ("pip/__main__.py", "numpy/core/tests/test_fake.py", "numpy/testing/__init__.py",
                    "scipy/stats/tests/data.txt", "fastapi/__pycache__/core.pyc"):
            payload.put(site / rel, b"test")
        payload.put(runtime / "Scripts/pip.exe", b"path-bound")
        sdk = runtime / "bo-mcp"
        for name in ("bin/mcp.exe", "win32/test/extra.py", "PyWin32.chm", "win32/pythonservice.exe",
                     "mcp/__init__.py", "win32/lib/pywin32_bootstrap.py", "pywin32.pth"):
            payload.put(sdk / name, b"embedded")
        payload.trim_runtime(runtime)
        files = {p.relative_to(site).as_posix() for p in site.rglob("*") if p.is_file()}
        self.assertEqual(files, {"pip/__main__.py", "numpy/testing/__init__.py"})
        self.assertFalse((runtime / "Scripts").exists())
        self.assertEqual({p.relative_to(sdk).as_posix() for p in sdk.rglob("*") if p.is_file()},
                         {"mcp/__init__.py", "win32/lib/pywin32_bootstrap.py", "pywin32.pth"})

    def test_release_manifests_match_exact_installer_and_decline_stale_files(self):
        version = "1.2.3"
        name = "HPM-OPT-Lab_1.2.3_x64-setup.exe"
        contents = b"MZsynthetic"
        sha = hashlib.sha256(contents).hexdigest()
        payload.put(self.work / name, contents)
        payload.put(self.work / "HPM-OPT-Lab_0.0.1_x64-setup.exe", b"unrelated")
        payload.put(self.work / "SHA256SUMS.txt", f"{sha}  {name}\n".encode())
        for file, host in (("latest.json", "github.com/HPM351"), ("latest-gitee.json", "gitee.com/HPM-ZTTT")):
            url = f"https://{host}/ZTTT-SAEA-Platform/releases"
            manifest = {"version": version, "release_page_url": f"{url}/tag/v{version}",
                        "platforms": {"windows-x86_64": {"url": f"{url}/download/v{version}/{name}",
                                                         "sha256": sha, "size": len(contents)}}}
            payload.put(self.work / file, json.dumps(manifest).encode())
        self.assertEqual(check_release.verify_artifacts(self.work, version), self.work / name)
        manifest["version"] = "0.0.1"
        (self.work / "latest-gitee.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "latest-gitee.json"):
            check_release.verify_artifacts(self.work, version)
        (self.work / name).write_bytes(contents + b"changed")
        with self.assertRaisesRegex(ValueError, "SHA256SUMS"):
            check_release.verify_artifacts(self.work, version)

    def test_automatic_install_test_refuses_a_personal_machine(self):
        with patch.dict(os.environ, RUNNER_ENVIRONMENT="self-hosted", GITHUB_ACTIONS="true"):
            with self.assertRaisesRegex(RuntimeError, "disposable"):
                check_release.check_installation(self.work / "never.exe", "1.0.0")

    def test_main_window_update_exit_matches_rust_command_and_task_guard(self):
        tauri = payload.ROOT / "desktop/src-tauri"
        bridge = (payload.ROOT / "hpm-frontend/src/utils/desktopBridge.js").read_text(encoding="utf-8")
        acl = json.loads((tauri / "capabilities/main-loopback.json").read_text(encoding="utf-8"))
        lib = (tauri / "src/lib.rs").read_text(encoding="utf-8")
        self.assertIn('invokeTauri("quit_desktop_app")', bridge)
        self.assertIn("allow-quit-desktop-app", acl["permissions"])
        self.assertNotIn("allow-force-quit-app", acl["permissions"])
        self.assertIn('"quit_desktop_app"', (tauri / "build.rs").read_text(encoding="utf-8"))
        self.assertIn("perform_guarded_quit", lib.split("fn quit_desktop_app(")[1].split("\n}")[0])
        self.assertIn("quit_desktop_app,", lib.split("generate_handler!")[1])
