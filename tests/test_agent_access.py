"""Exercise the real BO agent HTTP routes using local fixtures and an in-memory stdio peer."""

from contextlib import ExitStack, closing
from io import BytesIO, StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

import database
import main
from engine import agent_access as access, api_settings
from tools.bo_mcp import make_client


class AgentAccessTests(unittest.TestCase):
    prefix = "/api/settings/bo-agent/"
    tools = ("inspect_project", "get_config_schema", "validate_config", "export_config")

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.data = self.root / "用户 工作区"
        self.project = self.root / "工程 A" / "同名.cst"
        self.ref = self.root / "参考.json"
        self.db = self.root / "历史.db"
        self.here = self.root / "安装版/app/tools/bo_mcp"
        self.skill = self.here / "skills" / make_client.SKILL
        self.runtime = self.root / "安装版/runtime"
        for file in (self.project, self.ref, self.runtime / "python.exe",
                     self.runtime / "bo-mcp/mcp/__init__.py", self.here / "CLIENT.md",
                     self.here / "server.py", self.here / "desktop_server.py",
                     self.here / "draft.py", self.here / "worker.py",
                     self.skill / "SKILL.md", self.skill / "agents/openai.yaml",
                     self.skill / "references/cases.md"):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(file.name, encoding="utf8")
        stack.enter_context(patch.object(make_client, "HERE", self.here))
        stack.enter_context(patch.object(access, "get_data_dir", return_value=self.data))
        stack.enter_context(patch.object(access, "is_desktop_mode", return_value=True))
        stack.enter_context(patch.object(database, "DB_PATH", str(self.db)))
        self.open = stack.enter_context(patch.object(access.os, "startfile", create=True))
        self.launch = stack.enter_context(patch.object(access.subprocess, "Popen"))
        self.timer = stack.enter_context(patch.object(access, "Timer"))
        self.client = TestClient(main.app)
        stack.callback(self.client.close)
        self.auth = {"X-HPM-Token": api_settings.get_session_token()}
        self.payload = dict(project=str(self.project), reference=str(self.ref))
        self.replies()

    def replies(self, tools=None, result=None):
        proc = self.launch.return_value.__enter__.return_value
        proc.poll.return_value = None
        proc.stdin = StringIO()
        proc.stdout = StringIO("".join(json.dumps(dict(jsonrpc="2.0", id=i, result=r)) + "\n"
                                      for i, r in enumerate([
            {"protocolVersion": "2025-06-18"},
            {"tools": [{"name": k} for k in (tools if tools is not None else self.tools)]},
            {"structuredContent": result or dict(status="success", parameters={"x": 1}, paths=["a", "b"],
                                                 warnings=["fixture"])},
        ], 1)))
        self.proc = proc

    def post(self, path, status=200, **changes):
        response = self.client.post(self.prefix + path, json={**self.payload, **changes}, headers=self.auth)
        self.assertEqual(response.status_code, status, response.text if response.status_code != 200 else "")
        return response

    def test_all_agent_actions_require_settings_auth(self):
        for action in ("probe", "generate", "skill", "open/20261224-110022-012345abcd"):
            for headers in ({}, {**self.auth, "Origin": "https://example.org"}):
                with self.subTest(action=action, headers=bool(headers)):
                    response = self.client.post(self.prefix + action, json=self.payload, headers=headers)
                    self.assertEqual(response.status_code, 403)
        self.launch.assert_not_called()
        self.open.assert_not_called()
        self.assertFalse(self.data.exists())

    def test_probe_uses_only_runtime_paths_and_inspects_without_exporting(self):
        self.post("probe", 422, command="untrusted", args=[])
        self.post("generate", 422, out=str(self.root))
        self.post("probe", 400, project="relative.cst")
        self.post("generate", 400, reference=str(self.project))
        self.launch.assert_not_called()
        result = self.post("probe").json()
        self.assertEqual((result["mode"], result["parameters"], result["paths"], result["warnings"]),
                         ("desktop", 1, 2, ["fixture"]))
        args, options = self.launch.call_args
        python = (self.runtime / "python.exe").as_posix()
        self.assertEqual(args[0], [python, "-I", "-B", "-X", "utf8", "-m", "tools.bo_mcp.desktop_server",
                                   "--project", self.project.as_uri(),
                                   "--reference", str(self.ref)])
        self.assertEqual(Path(options["cwd"]), self.here)
        self.assertFalse(options.get("shell"))
        sent = [json.loads(line) for line in self.proc.stdin.getvalue().splitlines()]
        self.assertEqual([m["method"] for m in sent],
                         ["initialize", "notifications/initialized", "tools/list", "tools/call"])
        self.assertEqual(sent[-1]["params"], {"name": "inspect_project", "arguments": {}})
        self.proc.terminate.assert_called_once()
        self.timer.return_value.cancel.assert_called_once()
        self.assertFalse(self.data.exists())
        self.assertFalse(self.db.exists())

    def test_probe_failure_never_generates_a_kit_and_allows_retry(self):
        self.replies(tools=["inspect_project"])
        self.post("generate", 400)
        self.replies(result=dict(status="blocked", errors=["fixture rejected"]))
        self.assertIn("fixture rejected", self.post("generate", 400).json()["detail"])
        self.assertFalse(self.data.exists())
        self.replies()
        with access._busy:
            self.post("probe", 409)
        self.post("probe")
        (self.runtime / "bo-mcp/mcp/__init__.py").unlink()
        self.post("generate", 400)
        self.assertEqual(self.launch.call_count, 3)

    def test_workspace_setup_never_needs_a_project_or_copies_history(self):
        self.payload = {}
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY)")
        names = self.tools + ("check_connection",)
        for enabled in [True, False]:
            self.replies(tools=names, result=dict(status="success", workspace=True, history=enabled))
            with patch.object(access, "_snapshot", side_effect=AssertionError("no snapshots")):
                result = self.post("generate", **({} if enabled else {"history":False})).json()
            self.assertTrue(result["workspace"])
            self.assertEqual(result["history"], enabled)
            self.assertFalse(result["dataset_import_enabled"])
            self.assertNotIn("project", result)
            prompt = result["install_prompt"]
            self.assertIn(Path(result["directory"]).as_posix(), prompt)
            self.assertIn("同工程历史只读权限" if enabled else "保持历史查询关闭", prompt)
            self.assertNotIn(self.db.name, prompt)
            self.assertNotIn(self.project.name, prompt)
            self.assertIn("check_connection", prompt)
            self.assertIn("备份", prompt)
            self.assertIn("[mcp_servers.hpm-bo-draft]", prompt)
            self.assertIn('mcp.servers["hpm-bo-draft"]', prompt)
            self.assertIn("~/.zcode/skills/", prompt)
            self.assertIn("hpm-bo-optimization", prompt)
            self.assertIn("不能按空格拆分", prompt)
            args = json.loads(result["mcp"])["mcpServers"][make_client.SERVICE]["args"]
            for flags in (self.launch.call_args.args[0], args):
                self.assertIn("--workspace", flags)
                self.assertIn("--export-dir", flags)
                self.assertNotIn("--project", flags)
                self.assertNotIn("--db", flags)
                self.assertNotIn("--reference", flags)
                self.assertNotIn("--allow-dataset-import", flags)
                self.assertEqual("--history-db" in flags, enabled)
                if enabled:
                    self.assertEqual(Path(flags[flags.index("--history-db")+1]), self.db)
            self.assertFalse((Path(result["directory"]).parent / "history.db").exists())
            sent = json.loads(self.proc.stdin.getvalue().splitlines()[-1])
            self.assertEqual(sent["params"], {"name": "check_connection", "arguments": {}})

    def test_import_permission_requires_workspace_live_history_and_matching_tools(self):
        self.post("generate", 400, allow_dataset_import=True)
        self.payload = {}
        self.post("generate", 400, history=False, allow_dataset_import=True)
        self.post("probe", 422, allow_dataset_import="false")
        self.launch.assert_not_called()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY)")
        tools = self.tools + ("check_connection", "preview_cst_dataset", "import_cst_dataset")
        result = dict(status="success", workspace=True, history=True, dataset_import_enabled=True)
        self.replies(tools=tools, result=result)
        self.post("generate", 400)
        self.replies(tools=tools[:-1], result=result)
        self.post("generate", 400, allow_dataset_import=True)
        self.replies(tools=tools, result={**result, "dataset_import_enabled": False})
        self.post("generate", 400, allow_dataset_import=True)
        self.assertFalse(self.data.exists())
        self.replies(tools=tools, result=result)
        kit = self.post("generate", allow_dataset_import=True).json()
        self.assertTrue(kit["dataset_import_enabled"])
        self.assertIn("本机弹窗中确认", kit["install_prompt"])
        self.assertIn("dataset_import_enabled 为 true", kit["install_prompt"])
        self.assertNotIn(self.db.name, kit["install_prompt"])
        args = json.loads(kit["mcp"])["mcpServers"][make_client.SERVICE]["args"]
        for flags in (self.launch.call_args.args[0], args):
            self.assertEqual(flags.count("--allow-dataset-import"), 1)
            self.assertIn("--workspace", flags)
            self.assertEqual(Path(flags[flags.index("--history-db") + 1]), self.db)
        self.assertIn("--allow-dataset-import", kit["codex"])
        sent = json.loads(self.proc.stdin.getvalue().splitlines()[-1])
        self.assertEqual(sent["params"], {"name": "check_connection", "arguments": {}})

    def test_workspace_probe_rejects_overrides_and_incompatible_runtime(self):
        self.payload = {"history": False}
        self.post("probe", 422, history_db=str(self.db))
        self.post("generate", 400, reference=str(self.ref))
        self.launch.assert_not_called()
        self.post("probe", 400)
        self.replies(tools=self.tools + ("check_connection",), result=dict(status="success", workspace=True, history=True))
        self.post("generate", 400)
        self.assertFalse(self.data.exists())

    def test_kit_failure_does_not_leave_private_history(self):
        def snapshot(source, dest, project):
            dest.write_bytes(b"private")
            return 1
        with patch.object(access, "_snapshot", side_effect=snapshot) as saved, \
                patch.object(make_client, "generate", side_effect=OSError("failed to write client")):
            self.post("generate", 400, history=True)
        self.assertFalse(saved.call_args.args[1].exists())

    def test_skill_zip_contains_only_portable_instructions(self):
        (self.skill / "mcp.json").write_text("client-specific")
        (self.skill / "references/local.db").write_bytes(b"private")
        response = self.post("skill")
        self.assertEqual(response.headers["content-type"], "application/zip")
        with ZipFile(BytesIO(response.content)) as archive:
            self.assertEqual(set(archive.namelist()), {f"{make_client.SKILL}/{name}" for name in
                             ("SKILL.md", "agents/openai.yaml", "references/cases.md")})
            self.assertEqual(archive.read(make_client.SKILL + "/references/cases.md"), b"cases.md")
        self.launch.assert_not_called()

    def test_kit_paths_are_generated_and_open_is_limited_to_existing_kits(self):
        result = self.post("generate", history=False, reference=None).json()
        folder = self.data / "bo-mcp-clients" / result["id"] / "client"
        self.assertEqual(Path(result["directory"]), folder)
        self.assertEqual(Path(result["exports"]), folder / "exports")
        self.assertIn("仅限接入包绑定的工程", result["install_prompt"])
        self.assertIn("保持历史查询关闭", result["install_prompt"])
        self.assertNotIn(self.project.name, result["install_prompt"])
        self.assertEqual(list((folder / "exports").iterdir()), [])
        self.assertEqual((folder / "codex.toml").read_text(encoding="utf8"), result["codex"])
        self.assertEqual((folder / "mcp.json").read_text(encoding="utf8"), result["mcp"])
        args = json.loads(result["mcp"])["mcpServers"][make_client.SERVICE]["args"]
        self.assertEqual(args[-2:], ["--export-dir", (folder / "exports").as_uri()])
        self.assertEqual(" ".join(args).split(), args)
        self.assertNotIn("--db", args)
        self.assertNotIn("--reference", args)
        self.assertFalse(self.db.exists())
        self.post("open/bad-id", 400)
        self.post("open/20000101-000000-012345abcd", 404)
        self.open.assert_not_called()
        self.post("open/" + result["id"])
        self.open.assert_called_once_with(str(folder))

    def test_snapshot_reads_only_committed_wal_for_matching_project_and_filters_private_fields(self):
        from sqlalchemy.dialects.sqlite import dialect
        from sqlalchemy.schema import CreateTable

        other = str(self.root / "工程 B" / self.project.name)
        good = str(self.project)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            db.execute("PRAGMA wal_autocheckpoint=0")
            for model in (database.Task, database.Individual, database.Waveform):
                db.execute(str(CreateTable(model.__table__).compile(dialect=dialect())))
            db.execute("CREATE TABLE llm_calls(prompt TEXT)")
            db.execute("INSERT INTO llm_calls VALUES ('PRIVATE')")
            for n, orig, configured in ((1, good, good), (2, other, other),
                                        (3, other, good), (4, good, other)):
                cfg = dict(cstPath=configured, projectRevision="r", projectEvidence={"version": 1},
                           paramsList=[{"name": "x"}],
                           targetsList=[{"name": "P"}], cstDataset=True, taskChat="PRIVATE",
                           env=dict(stableTime=25, useStableTime=True, token="PRIVATE"),
                           algo=dict(type="BO-COLD", llm="PRIVATE", bo=dict(
                               objective="P", centeredSlot=True, llmAssist={"prompt": "PRIVATE"})))
                db.execute("INSERT INTO tasks(id,cst_path,config_json) VALUES (?,?,?)",
                           (str(n), orig, json.dumps(cfg)))
                db.execute("INSERT INTO individuals(id,task_id,metrics_json) VALUES (?,?,?)",
                           (n, str(n), json.dumps({"P": n})))
                db.execute("INSERT INTO waveforms(individual_id,task_id,waves_json) VALUES (?,?,?)",
                           (n, str(n), json.dumps({"P": [n]})))
            db.commit()
            self.assertGreater(Path(str(self.db)+"-wal").stat().st_size, 0)
            db.execute("UPDATE tasks SET config_json='null' WHERE id='1'")
            result = self.post("generate").json()
            self.assertEqual(result["tasks"], 1)
            self.assertTrue(db.in_transaction)
            db.rollback()
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 4)
        dest = Path(result["directory"]).parent / "history.db"
        args = json.loads(result["mcp"])["mcpServers"][make_client.SERVICE]["args"]
        self.assertEqual(args[args.index("--db")+1], dest.as_uri())
        self.assertNotIn(b"PRIVATE", dest.read_bytes())
        with closing(sqlite3.connect(dest.as_uri()+"?mode=ro&immutable=1", uri=True)) as snap:
            self.assertEqual({r[0] for r in snap.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                             {"tasks", "individuals", "waveforms"})
            [(tid, raw)] = snap.execute("SELECT id, config_json FROM tasks")
            self.assertEqual(tid, "1")
            cfg = json.loads(raw)
            self.assertEqual(cfg["env"], {"stableTime": 25, "useStableTime": True})
            self.assertEqual(cfg["algo"], {"type": "BO-COLD", "bo": {"objective": "P", "centeredSlot": True}})
            self.assertEqual(cfg["projectRevision"], "r")
            self.assertEqual(cfg["projectEvidence"], {"version": 1})
            self.assertTrue(cfg["cstDataset"])
            self.assertEqual(snap.execute("SELECT task_id,id FROM individuals").fetchall(), [("1", 1)])
            self.assertEqual(snap.execute("SELECT task_id,individual_id FROM waveforms").fetchall(), [("1", 1)])
