"""MCP evidence reports, with an isolated source and simulated read-only result tree."""

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from engine.job_files import project_revision
from tools.bo_mcp.analysis import analyze_performance, analyze_variables


class VariableEvidenceTests(unittest.TestCase):
    def test_no_ranges_from_single_samples_or_silent_operating_changes(self):
        facts = {
            "parameters": {"ra": 14, "rc": 6, "Bz": .25, "Va": 1e5, "t": 40, "x": .4, "q": 1},
            "projectUnits": {"geometry": "mm", "time": "ns"},
            "parameterInfo": {"ra": {"description": "阳极内半径(1)"}, "rc": {"description": "阴极的外径"},
                              "t": {"description": "仿真时间"}, "Va": {"unit": "V"}},
            "roleHints": [{"role": "magnetic_field", "candidates": [{"name": "Bz", "source": "参数名"}]}],
            "observedRanges": {"ra": {"min": 14, "max": 14, "count": 1},
                               "rc": {"min": 5, "max": 7, "count": 8},
                               "Va": {"min": 9e4, "max": 2e5, "count": 8},
                               "x": {"min": .1, "max": .2, "count": 8}},
        }
        before = deepcopy(facts)
        data = {r["name"]: r for r in analyze_variables(facts)["variables"]}
        self.assertEqual(facts, before)
        self.assertEqual(data["ra"]["unit"], "mm")
        self.assertEqual(data["ra"]["recommendation"], "candidate")
        self.assertNotIn("suggested_range", data["ra"])
        self.assertEqual(data["rc"]["suggested_range"],
                         dict(low=5, high=7, source="observed", requires_confirmation=True))
        self.assertEqual(data["q"]["recommendation"], "confirm")
        self.assertEqual(data["x"]["recommendation"], "confirm")
        for name in ("Bz", "Va", "t"):
            self.assertEqual(data[name]["recommendation"], "keep_fixed")
            self.assertNotIn("suggested_range", data[name])

    def test_untrusted_references_and_role_conflicts(self):
        facts = dict(parameters={"x": 1, "y": 1, "z": 1}, observedRanges={"x": dict(min=.9, max=2)},
                     roleHints=[dict(role="cathode_radius", candidates=[dict(name="y", compatible=False)])],
                     reference={"variables": [dict(name=name, opt=True, min=.8, max=1.2) for name in ("x", "y")]
                                + [dict(name="z", opt=True, min=True, max=9)]})
        rows = analyze_variables(facts)["variables"]
        self.assertEqual(rows[0]["suggested_range"]["source"], "reference")
        self.assertEqual(rows[1]["category"], "conflict")
        for row in rows[1:]:
            self.assertNotIn("suggested_range", row)
            self.assertEqual(row["recommendation"], "confirm")

    def test_existing_range_evidence_has_precedence_but_does_not_grant_permission(self):
        facts = dict(parameters={"r": 6}, observedRanges={"r": dict(min=4, max=8, count=3)},
                     historicalRanges={"r": dict(min=5, max=7, task="t1")})
        row = analyze_variables(facts)["variables"][0]
        self.assertEqual(row["historical"]["task"], "t1")
        self.assertEqual(row["suggested_range"],
                         dict(low=5, high=7, source="historical", requires_confirmation=True))
        facts["reference"] = dict(variables=[dict(name="r", opt=True, min=5.5, max=6.5)])
        self.assertEqual(analyze_variables(facts)["variables"][0]["suggested_range"]["source"], "reference")
        facts["reference"]["variables"][0]["max"] = 10**400
        self.assertNotIn("suggested_range", analyze_variables(facts)["variables"][0])

    def test_only_recent_completed_same_revision_bo_with_records_supplies_ranges(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from database import Individual, Task
        from tools.bo_mcp.worker import inspect_history

        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        Task.__table__.create(engine)
        Individual.__table__.create(engine)
        with TemporaryDirectory() as folder, Session(engine) as db:
            source = Path(folder) / "test.cst"
            source.write_bytes(b"fixture")
            revision = project_revision(source)

            def add(key, day, *, algo="BO-COLD", record=True, version=revision, status="completed", **extra):
                cfg = dict(cstPath=str(source), projectRevision=version, algo=dict(type=algo),
                           paramsList=[dict(name="r", opt=True, min=1, max=10 + day),
                                       dict(name="fixed", opt=False, min=0, max=1)], **extra)
                db.add(Task(id=key, cst_path=str(source), created_at=datetime(2025, 1, day),
                            config_json=cfg, status=status))
                if record:
                    db.add(Individual(task_id=key, params_json={"r": 6}, metrics_json={"E": 0.5}))

            add("z", 1)
            add("a", 2, algo="BO")
            add("other", 3, algo="PSO")
            add("dataset", 4, cstDataset={"fingerprint": "sample"})
            add("running", 5, status="running")
            add("old", 6, version="1" * 64)
            add("unknown", 7, version=None)
            for day in range(8, 30):
                add(str(day), day, record=False)
            report = inspect_history(source, db)
            self.assertEqual(report["historicalRanges"], {"r": {"min": 1, "max": 12, "task": "a"}})
            self.assertEqual(len(report["recent"]), 20)
            self.assertEqual(report["revision_points"], {"same": 5, "different": 1, "unknown": 1})


class PerformanceEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "工程.cst"
        self.path.write_bytes(b"synthetic")
        self.result = self.path.with_suffix("") / "Result"
        self.result.mkdir(parents=True)
        (self.result / "example").touch()
        file = self.result.parent / "Model" / "Parameters.json"
        file.parent.mkdir()
        file.write_text('{"parameters":[{"name":"r","expr":"6"},{"name":"Bz","expr":".2"}]}', encoding="utf8")
        self.params = {1: {"r": 5.5, "Bz": .2}, 2: {"r": 6, "Bz": .2}, 0: {"r": 6, "Bz": .2}}
        self.read = []
        self.values = {"EFF": [0] * 11 + [.4] * 40, "P": [0] * 11 + [1e9] * 40,
                       "FFT": [0, .1, 1, .1, .1, .1, 0]}
        self.tree = SimpleNamespace(get_all_run_ids=lambda: list(self.params),
                                    get_tree_items=lambda: list(self.values),
                                    get_parameter_combination=lambda i: self.params[i],
                                    get_run_ids=lambda path: list(self.params), get_result_item=self.item)
        cst = patch("engine.cst_external._open_project", return_value=SimpleNamespace(get_3d=lambda: self.tree))
        self.open = cst.start()
        self.addCleanup(cst.stop)
        self.config = dict(
            cstPath=str(self.path), projectRevision=project_revision(self.path), env=dict(stableTime=10),
            paramsList=[dict(name="r", min=5, max=7, val=6, opt=True), dict(name="Bz", val=.2, opt=False)],
            targetsList=[
                dict(name="效率", path="EFF", mode="maximize", quantity="efficiency", multiplier=100,
                     sourceUnit="1", outputUnit="%", constraints=dict(enable=True, max_fluc=10)),
                dict(name="功率", path="P", mode="constraint_only", quantity="power", multiplier=1e-9,
                     sourceUnit="W", outputUnit="GW", constraints=dict(enable=True, max_fluc=10)),
                dict(name="频率", path="FFT", mode="target", extractMethod="freq_peak", quantity="frequency",
                     multiplier=.001, sourceUnit="MHz", sourceFrequencyUnit="MHz", outputUnit="GHz",
                     target_val=5.8, tolerance=.2, constraints=dict(enable=True, max_diff=.1))],
            algo=dict(type="BO-COLD", nGen=10, bo={"objective": "效率", "roleMode": "project"}))

    def item(self, path, run_id):
        x = [5500, 5600, 5800, 5900, 6000, 6100, 6200] if path == "FFT" else list(range(51))
        self.read.append((path, run_id))
        return SimpleNamespace(run_id=run_id, treepath=path, get_xdata=lambda: x, get_ydata=lambda: self.values[path],
                               get_parameter_combination=lambda: self.params[run_id])

    def analyze(self):
        before = deepcopy(self.config)
        result = analyze_performance(self.config, time_unit="ns")
        self.assertEqual(self.config, before)
        self.assertNotIn("_curve", json.dumps(result, allow_nan=False))
        return result

    def test_baseline_preferred_same_window_and_limits_as_engine(self):
        out = self.analyze()
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["sample_run_id"], 2)
        self.assertEqual(self.read, [("EFF", 2), ("P", 2), ("FFT", 2)])
        self.assertTrue(out["matches_baseline"] and out["baseline_feasible"])
        self.assertTrue(out["frequency_in_band"] and out["frequency_reliable"])
        self.assertAlmostEqual(out["metrics"]["效率"]["value"], 40)
        self.assertAlmostEqual(out["metrics"]["功率"]["value"], 1)
        self.assertEqual(out["metrics"]["功率"]["unit"], "GW")
        self.assertAlmostEqual(out["metrics"]["频率"]["source_value"], 5800)
        freq = next(c for c in out["constraints"] if c["metric"] == "频率")
        self.assertEqual((freq["low"], freq["high"]), (5.7, 5.9))

    def test_mismatched_scan_cannot_be_reported_as_current_baseline(self):
        self.params = {1: dict(r=6, Bz=.18)}
        out = self.analyze()
        self.assertTrue(out["feasible"])
        self.assertFalse(out["matches_baseline"])
        self.assertIsNone(out["baseline_feasible"])
        self.assertEqual(out["parameter_differences"], {"Bz": {"base": .2, "observed": .18}})

    def test_paired_ripple_and_band_and_signal_are_independent(self):
        self.values["P"] = [0] * 11 + [8e8, 1.2e9] * 20
        self.values["FFT"] = [0, .1, 1, .1, .98, .1, 0]
        out = self.analyze()
        self.assertTrue(out["frequency_in_band"])
        self.assertTrue(out["frequency_ambiguous"])
        self.assertFalse(out["frequency_reliable"])
        self.assertFalse(out["baseline_feasible"])
        c = next(c for c in out["constraints"] if c["metric"] == "功率_fluc_rel")
        self.assertFalse(c["passed"])
        self.assertEqual((c["high"], c["value"], c["unit"]), (10, 20, "%"))

    def test_missing_is_not_a_broken_tree_or_a_short_window(self):
        self.config["env"]["stableTime"] = 49
        self.assertEqual(self.analyze()["status"], "unverified")
        del self.values["FFT"]
        self.assertEqual(self.analyze()["status"], "unverified")
        self.values.clear()
        self.assertEqual(self.analyze()["status"], "missing")
        self.open.side_effect = RuntimeError("cannot read")
        self.assertEqual(self.analyze()["status"], "unverified")

    def test_changed_base_and_changed_revision_require_reread(self):
        self.config["paramsList"][0]["val"] = 6.4
        with self.assertRaisesRegex(ValueError, "草稿基准"):
            self.analyze()
        self.path.write_bytes(b"another")
        with self.assertRaisesRegex(ValueError, "重新读取"):
            self.analyze()
        self.open.assert_not_called()

    def test_unknown_band_and_undefined_ripple_are_not_guessed(self):
        self.config["targetsList"].pop()
        self.values["P"] = [0] * 51
        out = self.analyze()
        self.assertIsNone(out["frequency_in_band"])
        self.assertIsNone(out["frequency_reliable"])
        self.assertIsNone(out["metrics"]["功率"]["relative_fluctuation_pct"])
        self.assertIsNone(out["baseline_feasible"])
        self.assertEqual(out["assessment"], "unavailable")

    def test_sampled_run_zero_and_legacy_reference_units(self):
        self.params = {0: self.params[0]}
        eff = self.config["targetsList"][0]
        eff.pop("quantity")
        units = {"效率": {k: eff.pop(k) for k in ("sourceUnit", "outputUnit")}}
        out = analyze_performance(self.config, units=units)
        self.assertEqual(out["sample_run_id"], 0)
        self.assertEqual(out["metrics"]["效率"]["source_unit"], "1")
        self.assertEqual(out["metrics"]["效率"]["unit"], "%")


if __name__ == "__main__":
    unittest.main()
