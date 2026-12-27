"""Tests only local temporary fixtures. No MCP server or client is started."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desktop_server  # noqa: E402
import make_client as client  # noqa: E402


def read_toml(file):
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError:
            # The isolated MCP SDK on Python 3.10 has no separate TOML parser.
            section, *pairs = file.read_text(encoding="utf-8").splitlines()
            assert section == "[mcp_servers.hpm-bo-draft]"
            return {key: json.loads(value) for key, value in (line.split(" = ", 1) for line in pairs)}
    return tomllib.loads(file.read_text(encoding="utf-8"))["mcp_servers"]["hpm-bo-draft"]


class ClientTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="本地 项目 ")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        here = root / "tools/bo_mcp"
        self.project = root / "CST 工程 O'R.cst"
        self.ref = root / "参考.json"
        self.db = root / "历史.db"
        self.out = root / "本次 配置"
        self.skill = here / "skills/hpm-bo-optimization"
        for file in (self.project, self.ref, here / "server.py", here / "CLIENT.md",
                     here / ".venv/Scripts/python.exe", root / ".venv/Scripts/python.exe",
                     self.skill / "SKILL.md", self.skill / "references/流程.md"):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(file.name, encoding="utf-8")
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("create table metadata (id int)")
        location = patch.object(client, "HERE", here)
        location.start()
        self.addCleanup(location.stop)

    def test_default_cli_needs_no_project_or_database(self):
        self.project.unlink()
        self.db.unlink()
        with patch.object(sys, "argv", ["make_client.py"]), patch("builtins.print"):
            client.main()
        parent = self.out.parent / "backups/bo-mcp-clients"
        [kit] = parent.iterdir()
        cfg = json.loads((kit / "mcp.json").read_text(encoding="utf-8"))["mcpServers"][client.SERVICE]
        self.assertEqual(cfg, read_toml(kit / "codex.toml"))
        self.assertEqual(cfg["args"][5:], ["--workspace", "--export-dir", (kit / "exports").as_posix()])
        self.assertTrue((kit / client.SKILL / "SKILL.md").is_file())
        self.assertEqual(list((kit / "exports").iterdir()), [])

    def test_workspace_uses_live_database_path_without_copying_its_contents(self):
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            db.execute("INSERT INTO metadata VALUES (1)")
            db.commit()
            db.execute("INSERT INTO metadata VALUES (2)")
            self.assertGreater(Path(str(self.db) + "-wal").stat().st_size, 0)
            argv = ["make_client.py", "--workspace", "--history-db", str(self.db), "--out", str(self.out)]
            with patch.object(sys, "argv", argv), patch("builtins.print"):
                client.main()
            self.assertTrue(db.in_transaction)
            db.rollback()
            self.assertEqual(db.execute("SELECT * FROM metadata").fetchall(), [(1,)])
        cfg = json.loads((self.out / "mcp.json").read_text(encoding="utf-8"))["mcpServers"][client.SERVICE]
        self.assertEqual(cfg, read_toml(self.out / "codex.toml"))
        self.assertEqual(cfg["args"][5:], ["--workspace", "--history-db", self.db.as_posix(),
                                          "--export-dir", (self.out / "exports").as_posix()])
        self.assertEqual({p.name for p in self.out.rglob("*") if p.is_file()},
                         {"mcp.json", "codex.toml", "SKILL.md", "流程.md", "CLIENT.md"})

    def test_workspace_rejects_wrong_history_and_pinned_arguments(self):
        for options in (dict(project=self.project, history_db=self.db), dict(reference=self.ref),
                        dict(db=self.db), dict(db=self.db, history_db=self.db),
                        dict(history_db=self.ref), dict(history_db=r"\\host\share\history.db"),
                        dict(history_db=self.out.parent / "missing.db")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                client.generate(out=self.out, **options)
            self.assertFalse(self.out.exists())

    def test_import_flag_only_for_explicit_workspace_live_database(self):
        for options in (dict(allow_dataset_import=True), dict(project=self.project, db=self.db, allow_dataset_import=True),
                        dict(history_db=self.db, allow_dataset_import="false")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                client.generate(out=self.out, **options)
            self.assertFalse(self.out.exists())
        argv = ["make_client.py", "--workspace", "--history-db", str(self.db),
                "--allow-dataset-import", "--out", str(self.out)]
        with patch.object(sys, "argv", argv), patch("builtins.print"):
            client.main()
        cfg = json.loads((self.out / "mcp.json").read_text(encoding="utf-8"))["mcpServers"][client.SERVICE]
        self.assertEqual(cfg, read_toml(self.out / "codex.toml"))
        self.assertEqual(cfg["args"][5:], ["--workspace", "--history-db", self.db.as_posix(),
                                          "--allow-dataset-import", "--export-dir", (self.out / "exports").as_posix()])

    def test_same_local_paths_in_both_formats_and_skill_is_copied(self):
        out = client.generate(self.project, self.ref, self.db, self.out)
        cfg = json.loads((out / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["hpm-bo-draft"]
        self.assertEqual(cfg, read_toml(out / "codex.toml"))
        self.assertEqual(Path(cfg["command"]), client.HERE / ".venv/Scripts/python.exe")
        self.assertEqual(cfg["args"], ["-I", "-B", "-X", "utf8", (client.HERE / "server.py").as_posix(),
                                      "--project", self.project.as_posix(), "--reference", self.ref.as_posix(),
                                      "--db", self.db.as_posix(), "--export-dir", (out / "exports").as_posix()])
        self.assertEqual(list((out / "exports").iterdir()), [])
        self.assertEqual({p.name for p in out.rglob("*") if p.is_file()},
                         {"mcp.json", "codex.toml", "SKILL.md", "流程.md", "CLIENT.md"})
        self.assertEqual((out / client.SKILL / "references/流程.md").read_text(encoding="utf-8"), "流程.md")

    def test_desktop_uses_only_bundled_interpreter_sdk_and_skill(self):
        self.assertEqual(client.runtime_info()["mode"], "source")
        package = self.out / "HPM-OPT Lab"
        app = package / "app/tools/bo_mcp"
        python = package / "runtime/python.exe"
        for name in ("server.py", "worker.py", "draft.py", "desktop_server.py", "CLIENT.md",
                     "skills/hpm-bo-optimization/SKILL.md", "skills/hpm-bo-optimization/references/cases.md"):
            (app / name).parent.mkdir(exist_ok=True, parents=True)
            (app / name).write_text(name, encoding="utf-8")
        sdk = package / "runtime/bo-mcp/mcp/__init__.py"
        sdk.parent.mkdir(parents=True)
        python.touch()
        with patch.object(client, "HERE", app):
            with self.assertRaises(ValueError):
                client.runtime_info()
            sdk.touch()
            self.assertEqual(client.runtime_info()["mode"], "desktop")
            kit = client.generate(self.project, out=self.out / "接入")
            workspace = client.generate(out=self.out / "通用接入", history_db=self.db)
            generic = read_toml(workspace / "codex.toml")
            self.assertEqual(generic["command"], python.as_posix())
            self.assertEqual(generic["args"][4:], [
                "-m", "tools.bo_mcp.desktop_server", "--workspace",
                "--history-db", self.db.as_uri(), "--export-dir", (workspace / "exports").as_uri()])
            self.assertEqual(" ".join(generic["args"]).split(), generic["args"])
            self.assertEqual(Path(desktop_server.decode_argument(generic["args"][-3])), self.db)
            self.assertEqual(Path(desktop_server.decode_argument(generic["args"][-1])), workspace / "exports")
            self.assertTrue((workspace / client.SKILL / "references/cases.md").is_file())
            writable = client.generate(out=self.out / "导入接入", history_db=self.db, allow_dataset_import=True)
            flags = read_toml(writable / "codex.toml")["args"]
            self.assertEqual(" ".join(flags).split(), flags)
            self.assertEqual([desktop_server.decode_argument(arg) for arg in flags[6:]], [
                "--workspace", "--history-db", str(self.db), "--allow-dataset-import",
                "--export-dir", str(writable / "exports")])
        cfg = json.loads((kit / "mcp.json").read_text(encoding="utf-8"))["mcpServers"][client.SERVICE]
        self.assertEqual(cfg, read_toml(kit / "codex.toml"))
        self.assertEqual(cfg["command"], python.as_posix())
        self.assertEqual(cfg["args"][4:7], ["-m", "tools.bo_mcp.desktop_server", "--project"])
        self.assertNotIn("--engine-python", cfg["args"])
        self.assertEqual(" ".join(cfg["args"]).split(), cfg["args"])
        self.assertEqual(Path(desktop_server.decode_argument(cfg["args"][7])), self.project)
        self.assertTrue((kit / client.SKILL / "references/cases.md").is_file())
        self.assertFalse(any(".venv" in arg for arg in cfg["args"]))
        self.assertEqual(set(cfg), {"command", "args"})

    def test_desktop_paths_preserve_literal_percent_and_reject_network_uris(self):
        path = self.out / "历史 100%20 #1.db"
        self.assertEqual(Path(desktop_server.decode_argument(path.as_uri())), path)
        self.assertEqual(desktop_server.decode_argument(str(path)), str(path))
        for url in ("file://host/share/data", "file:////host/share/data", "file:///a%00b"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                desktop_server.decode_argument(url)

    def test_desktop_selected_cst_survives_external_launch_and_workspace_change(self):
        install = self.out / "安装版"
        legacy = self.out / "旧数据"
        workspace = self.out / "新数据"
        bootstrap = legacy / "bootstrap.json"
        old, new = str(self.out / "CST 2024"), str(self.out / "CST 2026")
        def read(file):
            return json.loads(file.read_text(encoding="utf-8-sig")) if file.is_file() else {}

        cfg = SimpleNamespace(
            _default_user_app_dir=lambda: legacy,
            existing_desktop_data_dir=lambda install, legacy: next(
                (d for d in (legacy, install / "data", install / "HPM_Data") if (d / "settings.json").is_file()), None),
            read_bootstrap=lambda: read(bootstrap), _read_json_dict=read,
        )
        for folder in (legacy, install / "data", workspace):
            folder.mkdir(parents=True)
        first = install / "data/settings.json"
        second = workspace / "settings.json"
        first.write_text(json.dumps({"cst_install_dir": old}), encoding="utf-8")
        second.write_text(json.dumps({
            "cst_python_path": new, "cst_allow_unverified": True, "cst_unverified_trust_path": new,
            "db_path": "private", "llm": {"api_key": "private"},
        }), encoding="utf-8-sig")
        expected = {"cst_python_path": new, "cst_allow_unverified": True, "cst_unverified_trust_path": new}

        def launch(**env):
            clean = desktop_server.worker_environment(dict(
                env, DB_PATH="private", HPM_SESSION_TOKEN="private", OPENAI_API_KEY="private",
                HPM_MCP_SETTINGS_FILE="private", PATH="keep"))
            # A valid directory name can contain the word "private". Verify the
            # complete mapping, including the origin of the forwarded settings file.
            allowed = {"PATH": "keep"}
            if "HPM_SETTINGS_FILE" in env:
                allowed["HPM_MCP_SETTINGS_FILE"] = env["HPM_SETTINGS_FILE"]
            elif "HPM_DATA_DIR" in env:
                allowed["HPM_MCP_SETTINGS_FILE"] = str(Path(env["HPM_DATA_DIR"]) / "settings.json")
            self.assertEqual(clean, allowed)
            with patch.dict(os.environ, clean, clear=True):
                return desktop_server.cst_preferences(cfg, install)

        self.assertEqual(launch(), {"cst_install_dir": old})
        self.assertEqual(launch(HPM_DATA_DIR=str(workspace)), expected)
        self.assertEqual(launch(HPM_SETTINGS_FILE=str(second), HPM_DATA_DIR=str(install / "data")), expected)
        bootstrap.write_text(json.dumps({"data_dir": str(workspace)}), encoding="utf-8-sig")
        before = {p: p.read_bytes() for p in self.out.rglob("*") if p.is_file()}
        self.assertEqual(launch(), expected)
        self.assertEqual(before, {p: p.read_bytes() for p in self.out.rglob("*") if p.is_file()})
        second.write_text(json.dumps({"cst_install_dir": old, "cst_allow_unverified": True,
                                      "cst_unverified_trust_path": "relative"}), encoding="utf-8")
        self.assertEqual(launch(), {"cst_install_dir": old})
        bootstrap.unlink()
        (legacy / "settings.json").write_bytes(second.read_bytes())
        first.unlink()
        self.assertEqual(launch(), {"cst_install_dir": old})
        updated = install / "HPM_Data" / "settings.json"
        updated.parent.mkdir()
        updated.write_text(json.dumps(expected), encoding="utf-8-sig")
        self.assertEqual(launch(), {"cst_install_dir": old})
        (legacy / "settings.json").unlink()
        self.assertEqual(launch(), expected)
        first.write_bytes(second.read_bytes())
        self.assertEqual(launch(), {"cst_install_dir": old})

    def test_desktop_rejects_nonlocal_and_untrusted_environment_paths(self):
        clean = desktop_server.worker_environment({"HPM_SETTINGS_FILE": r"\\host\share\settings.json",
                                                   "HPM_DATA_DIR": ".", "HPM_BOOTSTRAP_FILE": "relative",
                                                   "CST_PYTHON_PATH": "relative", "CST_ALLOW_UNVERIFIED": "1"})
        self.assertEqual(clean, {})

    def test_keeps_previous_output_and_does_not_require_optional_paths(self):
        out = client.generate(self.project)
        self.assertNotIn("--db", read_toml(out / "codex.toml")["args"])
        self.assertNotIn("--reference", read_toml(out / "codex.toml")["args"])
        self.assertEqual(read_toml(out / "codex.toml")["args"][-2:],
                         ["--export-dir", (out / "exports").as_posix()])
        (out / "codex.toml").write_bytes(b"do not overwrite")
        (out / "exports/example.json").write_bytes(b"previous")
        with self.assertRaisesRegex(ValueError, "同名"):
            client.generate(self.project, out=out)
        self.assertEqual((out / "codex.toml").read_bytes(), b"do not overwrite")
        self.assertEqual((out / "exports/example.json").read_bytes(), b"previous")

    def test_invalid_paths_and_live_database_leave_no_output(self):
        Path(str(self.db) + "-wal").write_bytes(b"active")
        for args in ((self.ref,), (self.project, self.project), (self.project, None, self.db),
                     (self.project, None, self.ref)):
            with self.assertRaises(ValueError):
                client.generate(*args, out=self.out)
            self.assertFalse(self.out.exists())
        with self.assertRaises(ValueError):
            client.generate(self.project, out=self.skill / "forbidden")


if __name__ == "__main__":
    unittest.main()
