"""Restart the real stdio process between operations. Only synthetic projects and isolated files."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stdio import call, connected, example, steps  # noqa: E402


class SavedSessions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.exports = self.root / "导出目录"
        self.exports.mkdir()
        self.project = self.fixture("测试管")
        self.parts = steps(example())

    def fixture(self, name):
        file = self.root / (name + ".cst")
        file.write_bytes(b"model")
        model = file.with_suffix("") / "Model"
        model.mkdir(parents=True)
        (model / "Parameters.json").write_text('{"parameters":[{"name":"radius","expr":"10"}]}', encoding="utf8")
        return file

    async def fill(self, c, key, names):
        for name in names:
            result = await call(c, "set_" + name, draft_id=key, decision=self.parts[name])
            self.assertEqual(result["status"], "draft", result)
            key = result["draft_id"]
        return key

    async def test_restart_resume_edit_compare_and_revalidate(self):
        async with connected(export_dir=self.exports) as c:
            self.assertTrue((await call(c, "check_connection"))["saved_drafts_enabled"])
            self.assertEqual((await call(c, "list_saved_drafts"))["status"], "blocked")
            key = (await call(c, "inspect_project", project=str(self.project)))["draft_id"]
            key = await self.fill(c, key, ("objective", "variables"))
            first = await call(c, "save_draft", draft_id=key, label="选好变量")
            self.assertEqual(first["next"], "set_constraints")
            self.assertEqual(first["draft_id"], key)
            self.assertEqual(list(self.exports.glob("*.json")), [])
        async with connected(export_dir=self.exports) as c:
            key = (await call(c, "inspect_project", project=str(self.project)))["draft_id"]
            rows = (await call(c, "list_saved_drafts"))["drafts"]
            self.assertEqual(rows[0]["saved_id"], first["saved_id"])
            restored = await call(c, "restore_draft", draft_id=key, saved_id=first["saved_id"])
            self.assertEqual(restored["next"], "set_constraints")
            self.assertNotEqual(restored["draft_id"], key)
            self.assertEqual((await call(c, "save_draft", draft_id=key))["status"], "blocked")
            key = await self.fill(c, restored["draft_id"], restored["missing"])
            self.assertEqual((await call(c, "validate_config", draft_id=key))["next"], "export_config")
            second = await call(c, "save_draft", draft_id=key, label="原方案")
            self.assertEqual(second["next"], "export_config")
            key = (await call(c, "set_budget", draft_id=key, decision=dict(self.parts["budget"], max_calls=20)))["draft_id"]
            diff = await call(c, "compare_drafts", draft_id=key, saved_id=second["saved_id"])
            self.assertEqual([x["field"] for x in diff["changes"]], ["budget.max_calls"])
            third = await call(c, "save_draft", draft_id=key, label="增加预算")
            diff2 = await call(c, "compare_drafts", draft_id=key, saved_id=second["saved_id"], other_saved_id=third["saved_id"])
            self.assertEqual(diff["changes"], diff2["changes"])
            self.assertEqual((await call(c, "get_draft"))["draft_id"], key)
        async with connected(export_dir=self.exports) as c:
            key = (await call(c, "inspect_project", project=str(self.project)))["draft_id"]
            restored = await call(c, "restore_draft", draft_id=key, saved_id=second["saved_id"])
            self.assertEqual(restored["next"], "validate_config")
            key = restored["draft_id"]
            self.assertEqual((await call(c, "export_config", draft_id=key))["status"], "blocked")
            self.assertEqual((await call(c, "get_draft"))["decisions"], self.parts)
            self.assertEqual((await call(c, "validate_config", draft_id=key))["next"], "export_config")
            result = await call(c, "export_config", draft_id=key, write_file=True, write_report=True)
            self.assertEqual(result["status"], "pending_baseline")
            self.assertTrue(Path(result["report_file"]).exists())
            self.assertEqual(len(list((self.exports / "bo-drafts").glob("*.bodraft"))), 3)

    async def test_same_digest_different_path_or_changed_evidence(self):
        async with connected(export_dir=self.exports) as c:
            key = (await call(c, "inspect_project", project=str(self.project)))["draft_id"]
            saved = (await call(c, "save_draft", draft_id=key))["saved_id"]
            other = self.fixture("另一工程")
            key = (await call(c, "inspect_project", project=str(other)))["draft_id"]
            self.assertFalse((await call(c, "list_saved_drafts"))["drafts"])
            for tool in ("restore_draft", "compare_drafts"):
                self.assertEqual((await call(c, tool, draft_id=key, saved_id=saved))["status"], "blocked")
            key = (await call(c, "inspect_project", project=str(self.project)))["draft_id"]
            table = self.project.with_suffix("") / "Model/Parameters.json"
            table.write_text('{"parameters":[{"name":"radius","expr":"11"}]}', encoding="utf8")
            self.assertEqual((await call(c, "save_draft", draft_id=key))["status"], "blocked")
            res = await call(c, "restore_draft", draft_id=key, saved_id=saved)
            self.assertEqual(res["status"], "blocked")
            self.assertEqual((await call(c, "get_draft"))["draft_id"], key)
            key = (await call(c, "inspect_project", project=str(self.project)))["draft_id"]
            self.assertFalse((await call(c, "compare_drafts", draft_id=key, saved_id=saved))["same_evidence"])
            self.assertEqual((await call(c, "restore_draft", draft_id=key, saved_id=saved))["status"], "blocked")
            self.project.write_bytes(b"geometry changed")
            key = (await call(c, "inspect_project", project=str(self.project)))["draft_id"]
            self.assertFalse((await call(c, "list_saved_drafts"))["drafts"][0]["same_revision"])
            self.assertFalse((await call(c, "compare_drafts", draft_id=key, saved_id=saved))["same_revision"])

    async def test_reference_is_explicit_and_never_selected_by_saved_file(self):
        async with connected(export_dir=self.exports) as c:
            state = await call(c, "inspect_project", project=str(self.project))
            reference = self.root / "参考.json"
            cfg = dict(cstPath=str(self.project), projectRevision=state["projectRevision"],
                       env=dict(stableTime=0), targetsList=[], paramsList=[])
            reference.write_text(json.dumps(cfg))
            state = await call(c, "inspect_project", project=str(self.project), reference=str(reference))
            saved = (await call(c, "save_draft", draft_id=state["draft_id"]))["saved_id"]
            state = await call(c, "inspect_project", project=str(self.project))
            self.assertEqual((await call(c, "restore_draft", draft_id=state["draft_id"], saved_id=saved))["status"], "blocked")
            state = await call(c, "inspect_project", project=str(self.project), reference=str(reference))
            cfg["env"]["stableTime"] = 5
            reference.write_text(json.dumps(cfg))
            self.assertEqual((await call(c, "restore_draft", draft_id=state["draft_id"], saved_id=saved))["status"], "blocked")
        async with connected() as c:
            tools = {t.name for t in (await c.list_tools()).tools}
            self.assertFalse(tools.intersection({"save_draft", "compare_drafts", "restore_draft", "list_saved_drafts"}))
