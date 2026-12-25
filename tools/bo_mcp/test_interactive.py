"""Exercise the extra read-only steps through the MCP interface, without a solver or user data."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_stdio import call, connected, example, server, steps  # noqa: E402


class GuidedSession(unittest.IsolatedAsyncioTestCase):
    async def test_no_results_and_no_history_keep_unknown_and_pending_json(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project = root / "未仿真.cst"
            project.write_bytes(b"no signals")
            model = project.with_suffix("") / "Model"
            model.mkdir(parents=True)
            (model / "Parameters.json").write_text('{"parameters":[{"name":"radius","expr":"10"}]}')
            async with connected(export_dir=root) as c:
                info = await call(c, "check_connection")
                self.assertEqual(info["api_version"], 3)
                self.assertTrue(info["can_write_file"])
                guide = await call(c, "get_guide", section="cases", case_id="C")
                self.assertEqual(guide["skill_sha256"], info["skill_sha256"])
                self.assertIn("## C", guide["content"])
                spec = await call(c, "get_config_schema", section="constraints", compact=True)
                self.assertIn("stable_time*", spec["fields"]["constraints"]["decision"])
                initial = await call(c, "inspect_project", project=str(project), compact=True)
                key = initial["draft_id"]
                self.assertEqual(initial["path_count"], 0)
                self.assertNotIn("suggested_range", (await call(c, "analyze_variables", draft_id=key))["variables"][0])
                for tool in ("simulate_history", "analyze_performance", "recommend_strategy"):
                    self.assertEqual((await call(c, tool, draft_id=key))["next"], "set_objective")
                parts = steps(example())
                parts["strategy"]["deviation_reasons"] = {"challengers": "测试时关闭挑战者。"}
                for name, decision in parts.items():
                    state = await call(c, "set_" + name, draft_id=key, decision=decision)
                    if name == "constraints":
                        self.assertEqual((await call(c, "analyze_performance", draft_id=key))["status"], "blocked")
                        key = state["draft_id"]
                        self.assertEqual((await call(c, "analyze_performance", draft_id=key))["status"], "missing")
                        trial = await call(c, "simulate_history", draft_id=key)
                        self.assertEqual(trial["dataset"]["status"], "missing")
                        self.assertIsNone(trial["current"])
                        self.assertIsNone(trial["added_usable"])
                        rec = await call(c, "recommend_strategy", draft_id=key)
                        self.assertIsNone(rec["suggested"]["llm"])
                        self.assertEqual((await call(c, "get_draft"))["next"], "set_strategy")
                    key = state["draft_id"]
                checked = await call(c, "validate_config", draft_id=key)
                self.assertEqual(checked["next"], "export_config", checked)
                denied = await call(c, "export_config", draft_id=key, write_report=True)
                self.assertEqual(denied["status"], "blocked")
                self.assertFalse(list(root.glob("BO-*")))
                full = await call(c, "export_config", draft_id=key, compact=True)
                self.assertIn("config", full)
                saved = await call(c, "export_config", draft_id=key, write_file=True, write_report=True, compact=True)
                self.assertNotIn("config", saved)
                self.assertEqual(saved["status"], "pending_baseline")
                file = Path(saved["file"])
                self.assertEqual(json.loads(file.read_text(encoding="utf-8")), full)
                self.assertEqual(Path(saved["report_file"]), file.with_suffix(".md"))
                text = file.with_suffix(".md").read_text(encoding="utf-8")
                for token in ("待首次仿真验证", "测试时关闭挑战者", "基准表现未知", "Skill"):
                    self.assertIn(token, text)

    async def test_paths_ranges_observations_and_resets(self):
        scope = SimpleNamespace(workspace=True, db=None, history_db="stub", allow_dataset_import=False)
        server_instance = server.create_server(scope)

        async def invoke(name, **args):
            return (await server_instance.call_tool(name, args))[1]

        paths = ["S/curve" + str(i) for i in range(88)] + [r"Tables\1D Results\EFF"]
        db_available = True

        def worker(selection, action, payload=None):
            if action == "inspect":
                return dict(status="success", cstPath=str(selection.project), projectRevision="rev",
                            projectEvidenceStamp="stamp", parameters={"radius": 10}, paths=paths, projectUnits={})
            if action == "history":
                return dict(status="ok", projectRevision="rev",
                            historicalRanges={"radius": dict(min=8, max=12, task="saved")}) if db_available else dict(status="blocked")
            if action == "performance":
                return dict(status="ok", matches_baseline=True, frequency_in_band=False, frequency_reliable=True)
            if action == "simulate":
                return dict(status="ok", current=dict(usable=0), added_usable=4)
            raise AssertionError(action)

        with tempfile.TemporaryDirectory() as folder, patch.object(server, "worker", worker):
            file = Path(folder) / "new.cst"
            file.touch()
            view = await invoke("inspect_project", project=str(file), compact=True)
            self.assertEqual(view["paths"], [paths[-1]])
            self.assertTrue(view["paths_truncated"])
            key = view["draft_id"]
            hits = await invoke("search_result_paths", query="s\\CURVE", limit=2, offset=2)
            self.assertEqual(hits["paths"], paths[2:4])
            self.assertEqual(hits["next_offset"], 4)
            self.assertEqual((await invoke("search_result_paths", query=".*"))["total"], 0)
            self.assertEqual((await invoke("search_result_paths", query="", limit=51))["status"], "blocked")
            await invoke("inspect_history")
            row = (await invoke("analyze_variables", draft_id=key))["variables"][0]
            self.assertTrue(row["suggested_range"]["requires_confirmation"])
            db_available = False
            await invoke("inspect_history")
            self.assertNotIn("historical", (await invoke("analyze_variables", draft_id=key))["variables"][0])
            parts = steps(example())
            parts["objective"]["objective"]["path"] = paths[30]
            parts["constraints"]["frequency"]["path"] = paths[81]
            for name in ("objective", "variables", "constraints"):
                key = (await invoke("set_" + name, draft_id=key, decision=parts[name]))["draft_id"]
            await invoke("analyze_performance", draft_id=key)
            await invoke("simulate_history", draft_id=key)
            rec = await invoke("recommend_strategy", draft_id=key, llm=False)
            self.assertEqual(set(rec["cases"]), {"A", "C", "E"})
            self.assertEqual(rec["projected_additional"], 4)
            key = (await invoke("set_constraints", draft_id=key, decision=dict(parts["constraints"], frequency=None)))["draft_id"]
            rec = await invoke("recommend_strategy", draft_id=key)
            self.assertFalse(rec["suggested"]["band"])
            self.assertIsNone(rec["projected_additional"])
            self.assertNotIn("A", rec["cases"])


if __name__ == "__main__":
    unittest.main()
