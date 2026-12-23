"""物理量提示与绑定隔离，用临时参数表和合成历史，不调用求解器或外部模型。"""
import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import main
from engine import precheck, tube_describe
from engine.bo_cold import ColdBO


class RoleHintTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "test.cst"
        self.project.write_bytes(b"fixture")
        self.model = self.project.with_suffix("") / "Model"
        (self.model / "3D").mkdir(parents=True)

    def table(self, *rows):
        (self.model / "Parameters.json").write_text(json.dumps({"parameters": rows}), encoding="utf-8")

    def history(self, *lines):
        (self.model / "3D" / "ModelHistory.json").write_text(
            json.dumps({"history": [{"code": list(lines)}]}), encoding="utf-8")

    def imported(self):
        return asyncio.run(main.api_parse_cst_params(main.CstPathRequest(cstPath=str(self.project))))

    def config(self, **roles):
        return dict(cstPath=str(self.project), env={}, taskName="local hints",
                    paramsList=[dict(id=n, name=n, opt=True, min=1, val=2, max=3) for n in ("a", "b")],
                    targetsList=[dict(name="output", path="output", mode="maximize")],
                    algo=dict(type="BO-COLD", nPop=1, nGen=10, bo=dict(roles=roles,
                              llmAssist=dict(warmStart=dict(laws=[])))))

    def test_import_reads_the_project_without_assuming_a_tube_or_an_advisor(self):
        self.table({"name": "axis_A", "expr": 0.3, "description": "轴向磁场 (T)"},
                   {"name": "cathodeRadius", "expr": "3"}, {"name": "extra", "expr": "2", "unit": "V"},
                   {"name": "formula", "expr": "extra*2", "comment": "阴极电压"},
                   {"name": "cathode_radius_error", "expr": "0.1"})
        self.history("With Units", '.Geometry "mm"', 'End With')
        response = self.imported()
        self.assertEqual(response["status"], "success")
        self.assertEqual(set(response["params"]), {"axis_A", "cathodeRadius", "extra", "cathode_radius_error"})
        hints = {hint["role"]: hint for hint in response["roleHints"]}
        self.assertEqual(set(hints), {"cathode_radius", "magnetic_field"})
        self.assertEqual(hints["magnetic_field"], {
            "role": "magnetic_field", "unit": "T", "label": "轴向磁场", "ambiguous": False,
            "candidates": [{"name": "axis_A", "unit": "T", "compatible": True, "source": "参数说明"}]})
        self.assertEqual(hints["cathode_radius"]["candidates"], [
            {"name": "cathodeRadius", "unit": "mm", "compatible": True, "source": "参数名"}])

    def test_competing_candidates_and_contradictory_descriptions_remain_ambiguous(self):
        self.table({"name": "u", "expr": 2, "comment": "阴极电压 [kV]"},
                   {"name": "slot_angle", "expr": 4, "description": "diode voltage"})
        hints = {h["role"]: h for h in self.imported()["roleHints"]}
        self.assertTrue(hints["slot_angle"]["ambiguous"])
        self.assertTrue(hints["voltage"]["ambiguous"])
        one, two = hints["voltage"]["candidates"]
        self.assertEqual((one["name"], one["unit"], one["compatible"]), ("u", "kV", False))
        self.assertEqual((two["name"], two["unit"], two["compatible"]), ("slot_angle", None, None))

    def test_packed_metadata_stays_together_and_skips_a_stale_side_folder(self):
        self.table({"name": "u", "expr": 1, "description": "阴极半径 (mm)"})
        self.history('Units.Voltage "kV"')
        packed = {"Model/Parameters.json": json.dumps({"parameters": [
            {"name": "u", "expr": 3, "description": "cathode voltage"}]})}
        with patch("engine.job_files.prefer_packed_model", return_value=True), \
                patch.object(tube_describe, "_packed_entries", return_value=packed):
            hint, = self.imported()["roleHints"]
            self.assertEqual(hint["role"], "voltage")
            self.assertIsNone(hint["candidates"][0]["compatible"])

    def test_conflicting_unit_only_disables_physics_for_the_actual_binding(self):
        self.table({"name": "a", "expr": 2, "unit": "kV", "desc": "阴极电压"},
                   {"name": "b", "expr": 2, "unit": "V"})
        self.assertIsNone(ColdBO(self.config(voltage="b")).check_project_units(self.project))
        policy = ColdBO(self.config(voltage="a"))
        self.assertIn("kV", policy.check_project_units(self.project))
        self.assertFalse(policy.band["rescue"])
        self.assertEqual(policy.named("voltage"), "a")
        self.assertEqual(policy.names, ["a", "b"])

    def test_advice_does_not_become_a_saved_role_without_confirmation(self):
        self.table({"name": "a", "expr": 2, "description": "阴极半径（mm）"})
        cfg = self.config()
        report = precheck.run(cfg, advisor=None, run_root=self.root)
        self.assertTrue(any(f["kind"] == "role_hint" and "未自动绑定" in f["text"] for f in report["findings"]))
        self.assertIsNone(report["roles"][0]["name"])
        self.assertEqual(cfg["algo"]["bo"]["roles"], {})
        self.assertEqual(precheck.saved_roles(cfg, self.root), {})
        explicit = precheck.run(self.config(cathode_radius="b"), advisor=None, run_root=self.root)
        self.assertEqual(explicit["roles"][0]["name"], "b")
        self.assertFalse(any(f["kind"] == "role_hint" for f in explicit["findings"]))

    def test_unit_checks_include_newly_resolved_roles(self):
        self.table({"name": "a", "expr": 2, "unit": "cm"})
        cfg = self.config()
        with patch.object(precheck, "recognize", return_value=({"roles": {
                "cathode_radius": {"name": "a", "confidence": "high"}}}, {})), \
                patch.object(precheck.llm_store, "explain"):
            report = precheck.run(cfg, advisor=type("Advisor", (), {"available": True})(), run_root=self.root)
        self.assertIsNone(report["roles"][0]["name"])
        self.assertTrue(any("cm" in f["text"] for f in report["findings"]))
        precheck._save_roles(str(self.project), self.root, {"cathode_radius": "a"}, cfg)
        report = precheck.run(cfg, advisor=None, run_root=self.root)
        self.assertEqual(report["roles"][0]["source"], "上次确认的")
        self.assertTrue(any(f["kind"] == "idle" and "cm" in f["text"] for f in report["findings"]))

    def test_ambiguous_suggestions_cannot_be_reassigned_by_the_model(self):
        self.table({"name": "a", "expr": 2, "desc": "阴极半径"}, {"name": "b", "expr": 2, "desc": "阴极半径"})
        with patch.object(precheck, "recognize", return_value=({"roles": {
                "cathode_radius": {"name": "a", "confidence": "high"},
                "anode_inner_radius": {"name": "b", "confidence": "high"}}}, {})), \
                patch.object(precheck.llm_store, "explain"):
            report = precheck.run(self.config(), advisor=type("Advisor", (), {"available": True})(), run_root=self.root)
        self.assertFalse(any(r["name"] for r in report["roles"]))
        self.assertTrue(any(f["kind"] == "role_hint" and f["severity"] == "warn" for f in report["findings"]))

    def test_malformed_optional_fields_do_not_block_numeric_import(self):
        self.table({"name": "anode_inner_radius", "expr": 10, "comment": {}, "unit": []})
        self.history()
        (self.model / "3D" / "ModelHistory.json").write_text('{"history": [{"code": 7}]}', encoding="utf-8")
        response = self.imported()
        self.assertEqual(response["params"], {"anode_inner_radius": 10})
        self.assertIsNone(response["roleHints"][0]["candidates"][0]["compatible"])

    def test_project_mode_treats_legacy_names_as_suggestions_until_confirmed(self):
        cfg = self.config()
        cfg["algo"]["bo"]["roleMode"] = "project"
        cfg["paramsList"][0].update(id="Va", name="Va")
        cfg["paramsList"][1].update(id="cathode_r", name="cathode_r")
        policy = ColdBO(cfg)
        self.assertEqual(precheck.resolve_roles(policy, {}, {}), ({}, {}))
        roles, sources = precheck.resolve_roles(policy, {"cathode_r_expr": "cathode_r"}, {"voltage": "Va"})
        self.assertEqual(roles, {"voltage": "Va", "cathode_radius": "cathode_r"})
        self.assertEqual(sources, {"voltage": "上次确认的", "cathode_radius": "管型描述"})
        report = precheck.run(cfg, advisor=None, run_root=self.root)
        self.assertFalse(any(row["name"] for row in report["roles"]))
        self.assertEqual(sum(f["kind"] == "role_hint" for f in report["findings"]), 2)
        cfg["algo"]["bo"]["roles"] = {"voltage": "Va"}
        confirmed = precheck.run(cfg, advisor=None, run_root=self.root)
        self.assertEqual(confirmed["roles"][1]["source"], "手动指定")
        with patch.object(precheck.llm_store, "record"):
            precheck.record_in_task("sim_a", cfg, "skipped", self.root)
        self.assertEqual(precheck.saved_roles(cfg, self.root), {"voltage": "Va"})
        cfg["algo"]["bo"]["roles"] = {"magnetic_field": "Va"}
        precheck.with_saved_roles(cfg, self.root)
        self.assertEqual(cfg["algo"]["bo"]["roles"], {"magnetic_field": "Va"})

    def test_work_copy_without_units_never_uses_a_replaced_sources_declaration(self):
        self.history('Units.Voltage "kV"')
        work = self.root / "work.cst"
        work.write_bytes(b"temporary copy")
        model = work.with_suffix("") / "Model" / "3D"
        model.mkdir(parents=True)
        (model / "ModelHistory.json").write_text('{"history":[]}', encoding="utf-8")
        self.assertIsNone(tube_describe.read_unit_conflict(work, self.project))
