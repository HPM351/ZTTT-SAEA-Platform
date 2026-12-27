"""Run with the MCP environment's python -I -B -X utf8 tools/bo_mcp/test_stdio.py."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ModuleNotFoundError as error:
    if error.name != "mcp" or __name__ == "__main__":
        raise
    raise unittest.SkipTest("请在 tools/bo_mcp 独立 Python 环境运行 MCP 测试") from error

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from draft import Brief, compile_draft, reference  # noqa: E402
from worker import snapshot_stamp  # noqa: E402
import server  # noqa: E402


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def example(**changes):
    return dict(load(HERE / "brief.example.json"), **changes)


def steps(brief):
    """Re-express the smoke example with the five decisions, omitting all generated fields."""
    obj = dict(brief["objective"])
    fluc = obj.pop("fluctuation", None) or {"enabled": False}
    constraints = dict(frequency=brief["frequency"], stable_time=brief["stable_time"],
                       time_unit=brief["time_unit"], fluctuation=fluc)
    if fluc.get("mode") == "relative":
        constraints.update(paired=False, basis="复现旧版验收单的单指标筛选。")
    return dict(objective=dict(task_name=brief["task_name"], objective=obj),
                variables=dict(variables=brief["variables"]), constraints=constraints,
                strategy=dict(llm=False, history=brief["history"], joint_perturbation=False, round_to_2=False,
                              working_ratio=False, band=False, lock=False, challengers=False, basis="复现验收单"),
                budget={k: brief[k] for k in ("max_calls", "spread", "confirm", "verify", "basis")})


@asynccontextmanager
async def connected(project=None, reference=None, db=None, export_dir=None, *, live=None, allow_import=False):
    args = ["-I", "-B", "-X", "utf8", str(HERE / "server.py")]
    args.extend(["--project", str(project)] if project else ["--workspace"])
    if live:
        args.extend(["--history-db", str(live)])
    if allow_import:
        args.append("--allow-dataset-import")
    for flag, value in (("--reference", reference), ("--db", db), ("--export-dir", export_dir),
                        ("--engine-python", os.getenv("BO_ENGINE_PYTHON"))):
        if value:
            args += [flag, str(value)]
    async with stdio_client(StdioServerParameters(command=sys.executable, args=args)) as (read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()
            yield client


async def call(client, name, **args):
    response = await client.call_tool(name, args)
    if response.isError:
        raise AssertionError(str(response.content)[:350])
    return response.structuredContent


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.facts = {"cstPath": "sample.cst", "parameters": {"fixed": 2.525, "radius": 10},
                      "paths": [], "projectUnits": {"time": "ns"}}

    def compile(self, **changes):
        spec = Brief.model_validate(example(**changes))
        self.assertFalse(spec.missing())
        return compile_draft(spec, self.facts)[0]

    def test_explicit_zero_and_units(self):
        cfg = self.compile(stable_time=0, frequency=None, max_calls=8, spread=2, confirm=0)
        self.assertEqual(cfg["env"]["stableTime"], 0)
        self.assertEqual(cfg["algo"]["nGen"], 5)
        self.assertEqual(cfg["algo"]["bo"]["maxCalls"], 8)
        self.assertEqual(cfg["algo"]["bo"]["confirmationCount"], 0)
        self.assertEqual(cfg["algo"]["bo"]["confirmationMode"], "off")
        with self.assertRaises(ValueError):
            self.compile(confirm=1)
        self.assertFalse(cfg["algo"]["bo"]["llmAssist"]["enabled"])
        self.assertEqual(cfg["paramsList"][-1]["val"], 2.525)
        self.assertEqual(cfg["targetsList"][0]["multiplier"], 100)
        obj = dict(example()["objective"], quantity="power", source_unit="W", output_unit="MW")
        self.assertEqual(self.compile(objective=obj)["targetsList"][0]["multiplier"], 1e-6)
        missing = example()
        del missing["frequency"]
        self.assertTrue(Brief.model_validate(missing).missing())

    def test_fluctuation_units_and_legacy(self):
        obj = example()["objective"]
        legacy = self.compile()
        self.assertFalse(legacy["targetsList"][0]["constraints"]["enable"])
        self.assertEqual(self.compile(objective=dict(obj, fluctuation={"enabled": False})), legacy)
        for mode, limit in (("relative", 5), ("absolute", 0), ("absolute", 1.25)):
            with self.subTest(mode=mode, limit=limit):
                objective = dict(obj, fluctuation=dict(enabled=True, mode=mode, limit=limit))
                goal, freq = self.compile(objective=objective)["targetsList"]
                self.assertEqual(goal["constraints"], dict(legacy["targetsList"][0]["constraints"],
                                 enable=True, fluc_type=mode, max_fluc=limit))
                self.assertEqual(freq, legacy["targetsList"][1])
                power = dict(objective, name="功率 (MW)", quantity="power", source_unit="W", output_unit="MW")
                item = self.compile(objective=power)["targetsList"][0]
                self.assertEqual(item["multiplier"], 1e-6)
                self.assertEqual(item["constraints"]["max_fluc"], limit)

    def test_fluctuation_requires_explicit_choices(self):
        obj = example()["objective"]
        fluc = dict(enabled=True, mode="relative", limit=5)
        for f in ({"enabled": True}, {"mode": "relative", "limit": 5}, {"enabled": True, "limit": 0}):
            with self.subTest(partial=f):
                spec = Brief.model_validate(example(objective=dict(obj, fluctuation=f)))
                self.assertTrue(spec.missing())
                with self.assertRaisesRegex(ValueError, "波动"):
                    compile_draft(spec, self.facts)
        for change in (dict(limit=-1), dict(limit=True), dict(limit=float("inf")), dict(enabled=False),
                       dict(enabled=1), dict(mode="other")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.compile(objective=dict(obj, fluctuation=dict(fluc, **change)))
        with self.assertRaisesRegex(ValueError, "0D"):
            self.compile(objective=dict(obj, method="0d_scalar", fluctuation=fluc))

    def test_rejudging_waveform_keeps_legacy_extraction(self):
        obj = example()["objective"]
        old = self.compile()["targetsList"][0]
        for k in ("quantity", "sourceUnit", "outputUnit"):
            del old[k]
        old["constraints"].update(enable=True, fluc_type="relative", max_fluc=10)
        self.facts["reference"] = {"targets": [old]}
        for f in (dict(enabled=True, mode="relative", limit=5), dict(enabled=False)):
            new = self.compile(objective=dict(obj, fluctuation=f))["targetsList"][0]
            self.assertNotIn("quantity", new)
            self.assertEqual(new["constraints"]["max_fluc"], f.get("limit"))
            self.assertEqual(old["constraints"]["max_fluc"], 10)

    def test_invalid_input_is_not_silently_fixed(self):
        var = example()["variables"][0]
        for changes in (dict(max_calls=3, spread=2), dict(history=False, verify=1, max_calls=9),
                        dict(stable_time=True), dict(time_unit="s"), dict(variables=[var, var]),
                        dict(variables=[dict(var, name="derived")]), dict(variables=[dict(var, high=9)]),
                        dict(extra={"save": True}), dict(stable_time=float("inf"))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.compile(**changes)

    def test_reference_scope_and_wal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "ref.json"
            data = dict(self.facts, projectRevision="a")
            cfg = self.compile()
            cfg.update(projectRevision="a", task_id="PRIVATE")
            cfg["env"]["token"] = "PRIVATE"
            cfg["algo"]["bo"].update(precheckId="PRIVATE", llmAssist={"enabled": True})
            file.write_text(json.dumps(cfg), encoding="utf-8")
            self.assertNotIn("PRIVATE", json.dumps(reference(file, data)))
            for change in ({"cstPath": "other.cst"}, {"projectRevision": "b"}):
                with self.assertRaises(ValueError):
                    reference(file, dict(data, **change))
            (root / "snapshot.db-wal").write_bytes(b"uncommitted")
            with self.assertRaisesRegex(ValueError, "活动日志"):
                snapshot_stamp(root / "snapshot.db")


class StdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_ticket_is_session_scoped_single_use_and_expires(self):
        # No native dialog or database. Exercise the actual registered MCP tools,
        # with a recording engine boundary to check what reaches the importer.
        imports = []
        scope = SimpleNamespace(workspace=True, db=None, history_db=HERE / "fixture.db", allow_dataset_import=True)
        endpoint = server.create_server(scope)
        async def tool(name, **args):
            response = await endpoint.call_tool(name, args)
            return response[1]

        def fixture(selection, action, payload=None):
            if action == "inspect":
                return dict(status="success", projectRevision="revision", projectEvidenceStamp="evidence",
                            cstPath=str(selection.project), parameters={"radius": 10}, paths=[], projectUnits={})
            if action == "dataset-preview":
                return dict(status="ok", db_identity=[1, 2], evidence_fingerprint="evidence",
                            fingerprint="previewed", name="a", total=3, accepted=2, feasible=1,
                            skipped=1, duplicate=False)
            self.assertEqual(action, "dataset-import")
            imports.append(payload)
            return dict(status="cancelled")

        with tempfile.TemporaryDirectory() as folder, patch.object(server, "worker", fixture):
            project = Path(folder).resolve() / "A.cst"
            project.touch()
            state = await tool("inspect_project", project=str(project))
            parts = steps(example(history=True))
            for name, value in parts.items():
                state = await tool("set_" + name, draft_id=state["draft_id"], decision=value)
            key = state["draft_id"]
            async def preview():
                result = await tool("preview_cst_dataset", draft_id=key)
                self.assertNotIn("db_identity", result)
                return result["preview_id"]
            async def attempt(token):
                return await tool("import_cst_dataset", draft_id=key, preview_id=token)
            first, second = await preview(), await preview()
            self.assertEqual((await attempt(first))["status"], "blocked")
            with patch.object(server, "time", SimpleNamespace(monotonic=lambda: float("inf"))):
                self.assertEqual((await attempt(second))["status"], "blocked")
            third = await preview()
            key = (await tool("set_budget", draft_id=key, decision=parts["budget"]))["draft_id"]
            self.assertEqual((await attempt(third))["status"], "blocked")
            last = await preview()
            outcome = await attempt(last)
            self.assertEqual(outcome["status"], "cancelled")
            self.assertNotEqual(key, outcome["draft_id"])
            key = outcome["draft_id"]
            self.assertEqual((await attempt(last))["status"], "blocked")
            self.assertEqual(len(imports), 1)
            self.assertEqual(imports[0]["ticket"]["fingerprint"], "previewed")
            self.assertEqual(imports[0]["config"]["cstPath"], str(project))

    async def fill(self, c, state, parts):
        for name, decision in parts.items():
            self.assertEqual(state["next"], "set_" + name)
            old = state["draft_id"]
            state = await call(c, state["next"], draft_id=old, decision=decision)
            self.assertEqual(state["status"], "draft", state)
            self.assertNotEqual(old, state["draft_id"])
            self.assertNotIn("config", state)
        self.assertEqual(state["next"], "validate_config")
        return state["draft_id"]

    async def test_live_cold_start_reclaims_verify_and_export_rechecks_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            project, db = root / "新工程.cst", root / "历史.db"
            project.write_bytes(b"version two")
            table = project.with_suffix("") / "Model" / "Parameters.json"
            table.parent.mkdir(parents=True)
            table.write_text('{"parameters":[{"name":"radius","expr":"10"}]}', encoding="utf8")
            conn = sqlite3.connect(db)
            try:
                conn.executescript("""
                    create table tasks (id text primary key, name text, cst_path text, status text,
                        config_json text, created_at datetime);
                    create table individuals (id integer primary key, task_id text, gen_index integer, ind_index integer,
                        params_json text, score real, metrics_json text, is_valid boolean);
                    create table waveforms (id integer primary key, individual_id integer, task_id text,
                        gen_index integer, ind_index integer, waves_json text);
                """)
                async with connected(live=db, allow_import=True) as c:
                    self.assertTrue((await call(c, "check_connection"))["dataset_import_enabled"])
                    writable = [t.name for t in (await c.list_tools()).tools if not t.annotations.readOnlyHint]
                    self.assertEqual(writable, ["import_cst_dataset"])
                    facts = await call(c, "inspect_project", project=str(project))
                    self.assertEqual((await call(c, "inspect_history"))["recent"], [])
                    parts = steps(example(history=True, verify=2, max_calls=6))
                    key = await self.fill(c, facts, parts)
                    report = await call(c, "validate_config", draft_id=key)
                    self.assertEqual(report["next"], "export_config", report)
                    self.assertEqual(report["cold_start"]["requested_verify"], 2)
                    self.assertEqual(report["history"]["status"], "disabled")
                    self.assertEqual(report["budget"]["search"], 4)
                    exported = await call(c, "export_config", draft_id=key)
                    self.assertEqual(exported["status"], "pending_baseline", exported)
                    self.assertEqual(exported["config"]["algo"]["bo"]["reuse"], dict(enabled=False, verify=0))
                    self.assertEqual(exported["config"]["algo"]["nGen"], 4)
                    attempt = await call(c, "import_cst_dataset", draft_id=key, preview_id="unknown")
                    self.assertEqual(attempt["status"], "blocked")
                    # A new commit between validation and export must be seen even after auto-disable.
                    old = dict(exported["config"], projectRevision="old")
                    conn.execute("insert into tasks values ('old','v1',?,'completed',?,NULL)",
                                 (str(project), json.dumps(old)))
                    conn.execute("insert into individuals (task_id) values ('old')")
                    conn.commit()
                    self.assertEqual((await call(c, "export_config", draft_id=key))["status"], "review")
                    summary = await call(c, "inspect_history")
                    self.assertEqual(summary["revision_points"]["different"], 1)
                    again = await call(c, "validate_config", draft_id=key)
                    self.assertIn("工程文件摘要不同", again["cold_start"]["screening"]["sources"][0]["reason"])
                    table.write_text('{"parameters":[{"name":"radius","expr":"11"}]}', encoding="utf8")
                    stale = await call(c, "export_config", draft_id=key)
                    self.assertEqual(stale["status"], "blocked")
                    self.assertIn("重新读取", stale["errors"][0])
                async with connected(live=db) as c:
                    names = [t.name for t in (await c.list_tools()).tools]
                    self.assertIn("preview_cst_dataset", names)
                    self.assertNotIn("import_cst_dataset", names)
            finally:
                conn.close()

    async def test_workspace_switch_same_digest_rejects_stale_draft_and_reference(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            a, b = root / "A" / "同名.cst", root / "B" / "同名.cst"
            for path in (a, b):
                model = path.with_suffix("") / "Model"
                model.mkdir(parents=True)
                path.write_bytes(b"same contents")
                (model / "Parameters.json").write_text('{"parameters":[{"name":"radius","expr":"10"}]}')
            out = root / "exports"
            out.mkdir()
            async with connected(export_dir=out) as c:
                result = await call(c, "check_connection")
                self.assertEqual((result["workspace"], result["history"], result["status"]), (True,False,"success"))
                spec = await call(c, "get_config_schema", section="variables")
                self.assertTrue(spec["workspace"])
                for path in (None, "relative.cst", str(out), str(root / "absent.cst"),
                             r"\\server\share\model.cst", str(a) + ":stream.cst"):
                    self.assertEqual((await call(c, "inspect_project", project=path))["status"], "blocked")
                first = await call(c, "inspect_project", project=str(a))
                key = await self.fill(c, first, steps(example(history=False)))
                self.assertEqual((await call(c,"validate_config",draft_id=key))["next"], "export_config")
                result = await call(c,"export_config",draft_id=key)
                ref = root / "config.json"
                ref.write_text(json.dumps(result["config"]), encoding="utf8")
                second = await call(c, "inspect_project", project=str(b))
                self.assertEqual(first["projectRevision"], second["projectRevision"])
                self.assertNotEqual(first["cstPath"], second["cstPath"])
                self.assertEqual((await call(c,"export_config",draft_id=key,write_file=True))["status"], "blocked")
                self.assertFalse(list(out.iterdir()))
                self.assertEqual((await call(c,"get_draft"))["completed"], [])
                mismatch = await call(c, "inspect_project", project=str(b), reference=str(ref))
                self.assertEqual(mismatch["status"], "blocked")
                self.assertEqual((await call(c,"get_draft"))["status"], "blocked")
                third = await call(c, "inspect_project", project=str(a), reference=str(ref))
                self.assertIn("reference", third)
                self.assertNotIn("reference", await call(c, "inspect_project", project=str(b)))
            async with connected(a) as c:
                self.assertEqual((await call(c, "inspect_project", project=str(b)))["status"], "blocked")
                self.assertEqual((await call(c, "inspect_project"))["cstPath"], str(a))

    async def test_guided_validation_and_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "未求解.cst"
            project.write_bytes(b"v1")
            model = project.with_suffix("") / "Model"
            model.mkdir(parents=True)
            rows = [{"name": "radius", "expr": "10"}]
            (model / "Parameters.json").write_text(json.dumps({"parameters": rows}), encoding="utf-8")
            async with connected(project) as c:
                spec = await call(c, "get_config_schema", section="strategy")
                self.assertFalse(spec["can_write_file"])
                self.assertIn("llm", spec["decisions"]["strategy"]["required"])
                self.assertEqual((await call(c, "inspect_history"))["next"], "inspect_project")
                facts = await call(c, "inspect_project")
                self.assertEqual((await call(c, "inspect_history"))["status"], "not_configured")
                parts, key = steps(example()), facts["draft_id"]
                self.assertEqual(spec["steps"], ["set_" + k for k in parts])
                out = await call(c, "set_budget", draft_id=key, decision=parts["budget"])
                self.assertEqual((out["status"], out["next"]), ("review", "set_objective"))
                for name, wrong in (("objective", dict(parts["objective"], config={})),
                                    ("constraints", dict(parts["constraints"], stable_time=None)),
                                    ("strategy", dict(parts["strategy"], llm="false")),
                                    ("budget", dict(parts["budget"], max_calls=2))):
                    response = await c.call_tool("set_" + name, {"draft_id": key, "decision": wrong})
                    self.assertTrue(response.isError, name)
                self.assertEqual((await call(c, "validate_config", draft_id=key))["missing"], list(parts))
                latest = await self.fill(c, facts, parts)
                self.assertEqual((await call(c, "validate_config", draft_id=key))["status"], "blocked")
                report = await call(c, "validate_config", draft_id=latest)
                self.assertEqual(report["status"], "review")
                self.assertTrue(report["needs_baseline_check"])
                self.assertEqual(report["next"], "export_config")
                self.assertEqual((await call(c, "export_config", draft_id=latest, write_file=True))["status"],
                                 "blocked")
                self.assertEqual((await call(c, "export_config", draft_id=latest))["status"], "pending_baseline")
                invalid = dict(parts["variables"]["variables"][0], name="derived")
                result = await call(c, "set_variables", draft_id=latest, decision={"variables": [invalid]})
                self.assertEqual(result["status"], "blocked")
                self.assertEqual((await call(c, "get_draft"))["draft_id"], latest)
                state = await call(c, "set_variables", draft_id=latest, decision=parts["variables"])
                self.assertEqual(state["cleared"], ["constraints", "strategy", "budget"])
                stored = await call(c, "get_draft")
                self.assertEqual(list(stored["decisions"]), ["objective", "variables"])
                latest = await self.fill(c, stored, {k: parts[k] for k in stored["missing"]})
                project.write_bytes(b"v2")
                self.assertEqual((await call(c, "validate_config", draft_id=latest))["status"], "blocked")

    async def test_first_baseline_preserves_pending_file_and_requires_confirmed_history(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "新工程.cst"
            project.write_bytes(b"no results yet")
            model = project.with_suffix("") / "Model"
            model.mkdir(parents=True)
            rows = [{"name": "radius", "expr": "10"}]
            (model / "Parameters.json").write_text(json.dumps({"parameters": rows}), encoding="utf-8")
            output = Path(folder) / "exports"
            output.mkdir()
            async with connected(project, export_dir=output) as c:
                parts = steps(example(history=True))
                info = await call(c, "inspect_project")
                key = await self.fill(c, info, parts)
                result = await call(c, "validate_config", draft_id=key)
                self.assertNotEqual(result["next"], "export_config")
                self.assertEqual((await call(c, "export_config", draft_id=key, write_file=True))["status"], "blocked")
                self.assertFalse(list(output.iterdir()))
                parts["strategy"]["history"] = False
                other = dict(parts["objective"]["objective"], name="总功率", quantity="power",
                             path=r"Tables\1D Results\Power", source_unit="W", output_unit="GW")
                constraints = parts["constraints"]
                constraints.update(objective_bounds={"min": 20, "max": 100}, companion=other,
                                   companion_bounds={"min": 0.2},
                                   fluctuation={"enabled": True, "mode": "relative", "limit": 10},
                                   companion_fluctuation={"enabled": True, "mode": "relative", "limit": 12})
                constraints["frequency"].update(max_diff_ghz=0.2, max_side_ratio_pct=15)
                state = await call(c, "set_constraints", draft_id=key, decision=constraints)
                key = await self.fill(c, state, {k: parts[k] for k in state["missing"]})
                report = await call(c, "validate_config", draft_id=key)
                self.assertEqual((report["status"], report["next"]), ("review", "export_config"), report)
                self.assertEqual((await call(c, "get_draft"))["status"], "pending_baseline")
                eff, power, freq = report["resolved"]["targets"]
                self.assertEqual((eff["constraints"]["max_fluc"],power["constraints"]["max_fluc"]), (10, 12))
                self.assertEqual(freq["effective_half_width_ghz"], constraints["frequency"]["tolerance_ghz"])
                self.assertEqual(freq["sideband_half_width_ghz"], .2)
                exported = await call(c, "export_config", draft_id=key, write_file=True)
                saved = load(exported["file"])
                self.assertEqual(saved["status"], "pending_baseline")
                self.assertTrue(saved["report"]["needs_baseline_check"])
                self.assertEqual(saved["report"]["results"]["status"], "missing")
                self.assertEqual(saved["config"]["algo"]["nGen"], 1)
                self.assertEqual(saved["basis"], parts)
                project.write_bytes(b"another project")
                self.assertEqual((await call(c, "export_config", draft_id=key, write_file=True))["status"], "blocked")
                self.assertEqual(list(output.iterdir()), [Path(exported["file"])])

    @unittest.skipUnless(os.getenv("BO_TEST_BRIEF"), "Optional integration test with authorized local files")
    async def test_guided_saved_project(self):
        project, brief = os.environ["BO_TEST_PROJECT"], load(os.environ["BO_TEST_BRIEF"])
        ref, db = os.environ["BO_TEST_REFERENCE"], Path(os.environ["BO_TEST_DB"])
        before = snapshot_stamp(db)
        with tempfile.TemporaryDirectory() as folder:
            async with connected(project, ref, db, folder) as c:
                writable = [t.name for t in (await c.list_tools()).tools if not t.annotations.readOnlyHint]
                self.assertCountEqual(writable, ["save_draft", "export_config"])
                facts = await call(c, "inspect_project")
                hist = await call(c, "inspect_history")
                self.assertEqual(hist["status"], "ok", hist)
                self.assertEqual(hist["projectRevision"], facts["projectRevision"])
                self.assertEqual(set(hist["revision_counts"]), {"same", "different", "unknown"})
                parts = steps(brief)
                key = await self.fill(c, facts, parts)
                pending = await call(c, "export_config", draft_id=key, write_file=True)
                self.assertEqual(pending["status"], "blocked")
                report = await call(c, "validate_config", draft_id=key)
                self.assertEqual(report["status"], "ok", report)
                self.assertGreater(report["history"]["usable"], 0)
                self.assertNotIn("config", report)
                self.assertEqual(report["resolved"]["targets"][0]["path"], brief["objective"]["path"])
                self.assertFalse(report["resolved"]["strategy"]["trust"]["challengers"])
                error = await c.call_tool("export_config", {"draft_id": key, "write_file": "yes"})
                self.assertTrue(error.isError)
                self.assertEqual(list(Path(folder).iterdir()), [])
                out = await call(c, "export_config", draft_id=key, write_file=True)
                self.assertEqual(out["status"], "ready_for_review", out.get("errors"))
                file = Path(out["file"])
                self.assertEqual(file.parent, Path(folder).resolve())
                self.assertRegex(file.name, r"^BO-[0-9a-f]{32}\.json$")
                self.assertEqual(load(file), out["config"])
                self.assertEqual(out["basis"], parts)
                self.assertEqual(out["config"]["algo"]["nGen"], report["budget"]["search"])
                self.assertFalse(out["config"]["algo"]["bo"]["trust"]["challengers"])
                revised = dict(parts["budget"], max_calls=brief["max_calls"] + 1)
                state = await call(c, "set_budget", draft_id=key, decision=revised)
                for draft_id in (key, state["draft_id"]):
                    blocked = await call(c, "export_config", draft_id=draft_id, write_file=True)
                    self.assertEqual(blocked["status"], "blocked")
                self.assertEqual(list(Path(folder).iterdir()), [file])
        self.assertEqual(snapshot_stamp(db), before)

    async def test_missing_results_and_stale_project(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "示例.cst"
            project.write_bytes(b"metadata only")
            model = project.with_suffix("") / "Model"
            model.mkdir(parents=True)
            rows = [{"name": "radius", "expr": "10"}, {"name": "derived", "expr": "2*radius", "value": "20"}]
            (model / "Parameters.json").write_text(json.dumps({"parameters": rows}), encoding="utf-8")
            async with connected(project) as c:
                tools = (await c.list_tools()).tools
                self.assertEqual({t.name for t in tools}, {
                    "inspect_project", "prepare_bo", "check_bo", "export_bo", "get_draft", "get_config_schema",
                    "inspect_history", "set_objective", "set_variables", "set_constraints", "set_strategy",
                    "set_budget", "validate_config", "export_config", "preview_cst_dataset",
                    "get_guide", "search_result_paths", "analyze_variables", "analyze_performance",
                    "simulate_history", "recommend_strategy",
                })
                self.assertTrue(all(t.annotations.readOnlyHint for t in tools))
                self.assertIn("inspect_project", (await c.get_prompt("bo_guide")).messages[0].content.text)
                facts = await call(c, "inspect_project")
                self.assertEqual(facts["parameters"], {"radius": 10})
                self.assertEqual(facts["paths"], [])
                brief = example(revision=facts["projectRevision"], stable_time=0)
                partial = await call(c, "prepare_bo", brief={"revision": brief["revision"]})
                self.assertEqual(partial["status"], "review")
                self.assertNotIn("config", partial)
                partial_obj = dict(brief["objective"], fluctuation={"enabled": True})
                partial = await call(c, "prepare_bo", brief=dict(brief, objective=partial_obj))
                self.assertEqual(partial["status"], "review")
                self.assertIn("波动", "".join(partial["questions"]))
                self.assertNotIn("config", partial)
                draft = await call(c, "prepare_bo", brief=brief)
                self.assertEqual(draft["config"]["env"]["stableTime"], 0)
                key = draft["draft_id"]
                result = await call(c, "check_bo", draft_id=key)
                self.assertEqual(result["status"], "review", result)
                self.assertEqual(result["results"]["status"], "missing")
                self.assertEqual((await call(c, "export_bo", draft_id=key))["status"], "blocked")
                project.write_bytes(b"new revision")
                self.assertEqual((await call(c, "check_bo", draft_id=key))["status"], "blocked")
                await call(c, "inspect_project")
                self.assertEqual((await call(c, "prepare_bo", brief=brief))["status"], "blocked")

    @unittest.skipUnless(os.getenv("BO_TEST_BRIEF"), "Optional integration test with authorized local files")
    async def test_saved_project(self):
        project, brief = os.environ["BO_TEST_PROJECT"], load(os.environ["BO_TEST_BRIEF"])
        ref, db = os.environ["BO_TEST_REFERENCE"], Path(os.environ["BO_TEST_DB"])
        before = snapshot_stamp(db)
        async with connected(project, ref, db) as c:
            facts = await call(c, "inspect_project")
            self.assertEqual(facts["projectRevision"], brief["revision"])
            self.assertIn("reference", facts)
            key = (await call(c, "prepare_bo", brief=brief))["draft_id"]
            self.assertEqual((await call(c, "export_bo", draft_id=key))["status"], "blocked")
            report = await call(c, "check_bo", draft_id=key)
            self.assertEqual(report["status"], "ok", report)
            self.assertGreater(report["history"]["usable"], 0)
            self.assertEqual(report["results"]["runs_checked"], 1)
            self.assertLessEqual(report["budget"]["upper_bound"], brief["max_calls"])
            out = await call(c, "export_bo", draft_id=key)
            self.assertEqual(out["status"], "ready_for_review")
            cfg = out["config"]
            self.assertEqual(cfg["algo"]["nGen"], report["budget"]["search"])
            self.assertNotIn("precheckId", cfg["algo"]["bo"])
            if brief["objective"]["method"] == "time_mean":
                obj = dict(brief["objective"], fluctuation=dict(enabled=True, mode="relative", limit=5))
                key = (await call(c, "prepare_bo", brief=dict(brief, objective=obj)))["draft_id"]
                filtered = await call(c, "check_bo", draft_id=key)
                self.assertEqual(filtered["status"], "ok", filtered)
                self.assertEqual(filtered["history"]["usable"], report["history"]["usable"])
                keys = {m["key"] for m in filtered["history"]["models"]}
                self.assertIn("constraint:" + obj["name"] + "_fluc_rel", keys)
                out = await call(c, "export_bo", draft_id=key)
                self.assertEqual(out["status"], "ready_for_review")
                self.assertEqual(out["config"]["targetsList"][0]["constraints"]["max_fluc"], 5)
            await call(c, "prepare_bo", brief=dict(brief, unresolved=["确认预算"]))
            self.assertEqual((await call(c, "export_bo", draft_id=key))["status"], "blocked")
        self.assertEqual(snapshot_stamp(db), before)
        async with connected(project) as c:
            facts = await call(c, "inspect_project")
            self.assertNotIn("reference", facts)
            key = (await call(c, "prepare_bo", brief=brief))["draft_id"]
            self.assertEqual((await call(c, "check_bo", draft_id=key))["status"], "review")
            fresh = dict(brief, history=False, verify=0, max_calls=8, spread=2, confirm=0)
            key = (await call(c, "prepare_bo", brief=fresh))["draft_id"]
            report = await call(c, "check_bo", draft_id=key)
            self.assertEqual(report["status"], "ok", report)
            self.assertEqual(report["history"]["status"], "disabled")
            cfg = (await call(c, "export_bo", draft_id=key))["config"]
            self.assertEqual(cfg["algo"]["nGen"], 5)
            self.assertEqual(cfg["targetsList"][0]["quantity"], brief["objective"]["quantity"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
