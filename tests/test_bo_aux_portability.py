"""混合 BO 迁移检查。仅用自造配置、临时库与伪回复，不访问 CST 或模型。"""
import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine import archived_slopes, lawlib, llm_advisor, llm_hooks, optimization_agent, precheck
from engine import task_bo, tube_archive, tube_describe
from engine.bo_cold import ColdBO


def param(name, val, low=None, high=None):
    return {"name": name, "val": val, "opt": low is not None,
            "min": val if low is None else low, "max": val if high is None else high}


def config():
    return {
        "cstPath": "new/tube.cst", "env": {"stableTime": 11},
        "paramsList": [param("U", 500000, 300000, 720000), param("R1", 11), param("R2", 21), param("H", 0.54)],
        "targetsList": [
            {"name": "shape", "mode": "target", "target_val": 0.1, "tolerance": 0.01, "path": "shape"},
            {"name": "效率 (%)", "mode": "maximize", "path": "eff"},
            {"name": "频率 (MHz)", "mode": "target", "extractMethod": "time_fft", "path": "spec",
             "multiplier": 1000, "target_val": 5800, "tolerance": 20},
            {"name": "功率 (MW)", "mode": "display_only", "path": "pw", "multiplier": 1e-6},
        ],
        "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 5, "bo": {
            "cavities": 12, "roles": {"voltage": "U", "cathode_radius": "R1", "anode_inner_radius": "R2",
                                      "magnetic_field": "H"},
            "llmAssist": {"warmStart": {"archive": False, "laws": [], "windowTubes": []}},
        }},
    }


INFO = {"r_tip": 21., "cathode_r": 11., "n": 12}
METRICS = {"效率 (%)": 1.2, "频率 (MHz)": 5801, "功率 (MW)": 2.}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "test.sqlite"
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE tasks(id TEXT PRIMARY KEY, config_json TEXT);
            CREATE TABLE individuals(task_id TEXT, params_json TEXT, metrics_json TEXT);
        """)
        for module in (archived_slopes, tube_archive):
            item = patch.object(module, "get_db_path", return_value=self.db)
            item.start()
            self.addCleanup(item.stop)
        self.policy = ColdBO(config())
        self.conn = db

    def insert(self, task_id, cfg, metrics=METRICS, params=None):
        self.conn.execute("INSERT INTO tasks VALUES(?,?)", (task_id, json.dumps(cfg)))
        self.conn.execute("INSERT INTO individuals VALUES(?,?,?)", (
            task_id, json.dumps(params or {"U": 500000}), json.dumps(metrics)))
        self.conn.commit()

    def test_scope_excludes_same_basename_different_fixed_values_and_windows(self):
        self.insert("good", config())
        other = config()
        other["cstPath"] = "old/tube.cst"
        self.insert("other", other)
        fixed = config()
        fixed["paramsList"][-1]["val"] = 0.49
        self.insert("fixed", fixed)
        window = config()
        window["env"]["stableTime"] = 14
        self.insert("window", window)
        eligible = archived_slopes.matching_tasks(self.policy, "temporary/copy.cst")
        self.assertEqual([tid for tid, _ in eligible], ["good"])
        self.assertFalse(tube_archive.load_points(self.policy, ["other", "fixed", "window"], INFO))

    def test_only_matching_measurements_and_declared_units_reach_history(self):
        changed = config()
        changed["targetsList"][1]["path"] = "other"
        self.insert("changed", changed)
        scaled = config()
        scaled["targetsList"][2]["multiplier"] = 1
        self.insert("scaled", scaled)
        unit = config()
        unit["targetsList"][2]["sourceFrequencyUnit"] = "MHz"
        self.insert("unit", unit)
        self.insert("broken", config(), {"效率 (%)": -2.0})
        self.insert("failed", config(), {**METRICS, "_bo": {"error": "solver failed"}})
        self.insert("wrong", config(), params={"U": 500000, "H": 0.45})
        self.insert("good", config())
        points = tube_archive.load_points(self.policy, ["wrong", "broken", "failed", "unit", "scaled", "changed", "good"], INFO)
        self.assertEqual(len(points), 1)
        self.assertEqual((points[0]["task"], points[0]["f"], points[0]["pw"], points[0]["eff"]),
                         ("good", 5.801, 0.002, 1.2))
        self.assertFalse(points[0]["alive"])
        self.assertAlmostEqual(points[0]["wr"], 500 / tube_describe.v_bh(5.8, 21, 11, .54, 6))

    def test_slot_identity_includes_linkage_and_its_center(self):
        cfg = config()
        cfg["paramsList"].extend([param("A", 15), param("B", 35, 30, 40), param("L", 45)])
        cfg["algo"]["bo"].update(centeredSlot=True, slotParameters={"start": "A", "end": "B", "height": "L"})
        policy = ColdBO(copy.deepcopy(cfg))
        self.assertTrue(archived_slopes._same_setup(cfg, policy))
        changed = copy.deepcopy(cfg)
        changed["paramsList"][-2]["val"] = 34
        self.assertFalse(archived_slopes._same_setup(changed, policy))
        cfg["algo"]["bo"]["slotParameters"]["height"] = "other"
        self.assertFalse(archived_slopes._same_setup(cfg, policy))

    def test_empty_reference_list_and_empty_archive_do_not_import_prior_examples(self):
        for selection in (None, [], ["unknown"]):
            self.assertEqual(tube_archive.cross_tube_window_text(selection), "")
            self.assertEqual(tube_archive.working_ratio_window_text(self.policy, "x", INFO, selection), "")
        self.assertIn("ACO FR", tube_archive.cross_tube_window_text(["aco_fr"]))
        self.assertNotIn("12 腔", tube_archive.cross_tube_window_text(["aco_fr"]))

    def test_axial_archive_requires_matching_source_and_measurement(self):
        self.insert("old", config())
        summary = {"source": "new/tube.cst", "variable_names": ["U"], "records": [
            {"x": list(self.policy.anchor), "metrics": METRICS, "objective": 1.2},
            {"x": [0.8], "axis": 0, "metrics": dict(METRICS, **{"效率 (%)": 3.6})},
        ]}
        folder = self.root / "old"
        folder.mkdir()
        with patch.object(archived_slopes, "get_bo_runs_dir", return_value=self.root):
            (folder / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
            slope = archived_slopes.load_archived_slopes("old", self.policy)
            self.assertGreater(slope["slopes"]["效率 (%)"]["U"], 0)
            alternate = config()
            alternate["targetsList"][1]["path"] = "other"
            result = archived_slopes.load_archived_slopes("old", ColdBO(alternate))
            self.assertNotIn("效率 (%)", result["slopes"])
            self.assertNotIn("效率 (%)", result["baseline"])
            invalid = copy.deepcopy(summary)
            invalid["records"][1]["axis"] = 13
            (folder / "summary.json").write_text(json.dumps(invalid), encoding="utf-8")
            with self.assertRaises(ValueError):
                archived_slopes.load_archived_slopes("old", self.policy)
            summary["source"] = "old/tube.cst"
            (folder / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
            with self.assertRaises(ValueError):
                archived_slopes.load_archived_slopes("old", self.policy)


class PromptTests(unittest.TestCase):
    def test_landing_only_corrects_voltage_role_and_filters_invalid_data(self):
        cfg = config()
        cfg["paramsList"].append(param("size", 0.0008, 0.0007, 0.0009))
        policy = ColdBO(cfg)
        for value in (8e-7, True, float("inf"), float("nan"), "nan", 10**500):
            self.assertIsNone(llm_hooks._landing(policy, {"U": 420, "size": value}))
        x = llm_hooks._landing(policy, {"U": 420, "size": .0008})
        self.assertAlmostEqual(policy.physical(x)["U"], 420000)
        for payload in ([], {"designs": 1, "candidates": 1}, {"designs": "bad"}):
            self.assertEqual(llm_hooks.parse_warm_designs(policy, payload), [])
            self.assertEqual(llm_hooks.parse_inrun_candidates(policy, payload), [])

    def test_precheck_empty_laws_skips_binding_and_role_conflicts(self):
        policy = ColdBO(config())
        reply = {"roles": {r: {"name": "R1", "confidence": "high"}
                           for r in ("cavity_radius", "slot_angle")}}
        taken, rejected = precheck._recognized(policy, list(reply["roles"]), reply)
        self.assertFalse(taken)
        self.assertEqual(len(rejected), 2)
        taken, _ = precheck._recognized(policy, ["slot_angle"], reply, assigned={"cathode_radius": "R1"})
        self.assertFalse(taken)
        with tempfile.TemporaryDirectory() as root, patch.object(lawlib, "binding_block") as binding, \
                patch.object(tube_describe, "describe", return_value=("test", None, INFO)):
            precheck.run(config(), run_root=Path(root))
            binding.assert_not_called()

    def test_minimization_small_units_and_low_counts(self):
        cfg = config()
        cfg["paramsList"].append(param("tiny", 2e-6, 1e-6, 3e-6))
        cfg["targetsList"][1]["mode"] = "minimize"
        policy = ColdBO(cfg)
        opts = {"count": 1, "laws": []}
        with patch.object(lawlib, "load_laws") as load:
            text = llm_hooks.warm_start_prompt(policy, opts)
            load.assert_not_called()
        self.assertIn("最小化", text)
        self.assertIn("[1e-06, 3e-06]", text)
        self.assertNotIn("提高主目标", text)
        self.assertNotIn("至少两个明显不同的区域", text)
        self.assertEqual(optimization_agent._reading(1e-9, 4), "1e-09")

    def test_scorecard_aligns_units_counts_only_adopted_suggestions_once(self):
        policy = ColdBO(config())
        policy.set_tube_parameters()
        params = {"U": 520000}
        x = llm_hooks._landing(policy, params)
        item = {"params": params, "expected_freq": 5.8, "expected_eff": 1.2, "expected_power": 0.002}
        record = {"index": 1, "metrics": METRICS, "objective": 1.2, "x": x, "label": "基准"}
        state = {"records": [record], "warm_start": {"designs": [item, item]}}
        self.assertEqual(llm_hooks.quota_transcript_text(policy, state), "")
        record["label"] = "开局建议"
        text = llm_hooks.quota_transcript_text(policy, state)
        self.assertEqual(text.count("仿真读数 5.801 / 1.2 / 0.002"), 1)
        self.assertIn("频率差 +0.001 GHz", text)
        wr, measured = llm_hooks.working_ratio(policy, record, policy.bh_inputs(), [record])
        self.assertTrue(measured)
        self.assertAlmostEqual(wr, 520 / tube_describe.v_bh(5.801, 21, 11, .54, 6))

    def test_json_parser_handles_braces_in_prose_and_rejects_nonfinite_values(self):
        self.assertEqual(llm_advisor.extract_json('{"note": "a}b"} suffix'), {"note": "a}b"})
        for token in ("NaN", "-Infinity", "1e999"):
            with self.assertRaises(ValueError):
                llm_advisor.extract_json('{"value": ' + token + '}')


class IncompatibleTubeUnitsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "device.cst"
        self.source.write_bytes(b"mock project")
        self.cfg = config()
        self.cfg["cstPath"] = str(self.source)
        self.cfg["paramsList"][1] = param("R1", 11., 9., 13.)
        self.cfg["algo"]["bo"].update(
            physics={"workingRatio": {"n": 12, "b": .54, "rA": 21, "rC": 11}, "quota": {"count": 1}},
            band={"rescue": True, "pullIn": True}, hybridRandom=5)

    def history(self, code):
        # 只有建模树，没有参数表。手填角色和所有公式参数也不能掩盖已知单位冲突。
        tree = self.source.with_suffix("") / "Model" / "3D" / "ModelHistory.json"
        tree.parent.mkdir(parents=True, exist_ok=True)
        tree.write_text(json.dumps({"history": [{"code": code}]}), encoding="utf-8-sig")

    def test_explicit_conflict_prevents_physics_even_when_all_formula_inputs_are_configured(self):
        for code, unit in ((['With Units', '.Geometry "cm"', 'End With'], 'cm'),
                           ('Units.Voltage "kV"', 'kV'),
                           ('With Units\n.MagneticFluxDensity "mT"\nEnd With', 'mT'),
                           ('Units.BField "Gauss"', 'Gauss'),
                           ('Units.MagneticField "mT"', 'mT')):
            with self.subTest(code=code):
                self.history(code)
                policy = ColdBO(copy.deepcopy(self.cfg))
                self.assertFalse(policy.needs_tube_parameters())
                self.assertTrue(policy._rescue_ready())
                self.assertIsNotNone(policy.working_ratio_at(policy.anchor))
                opts = {"structure": "geometry", "tube": "old", "directions": "old", "windowTubes": ["c12"]}
                task_bo.prepare_warm_start(policy, self.source, opts, "mock")
                policy.set_tube_parameters(cavities=12, anode_inner_radius=21, magnetic_field=.54)
                self.assertIn(unit, policy.unit_conflict)
                self.assertIsNone(policy.working_ratio_at(policy.anchor))
                self.assertFalse(policy._rescue_ready())
                self.assertEqual(policy._rescue({"x": policy.anchor}), (None, {}))
                self.assertEqual(policy._physics_adjustment([policy.anchor], False).tolist(), [0.])
                self.assertIsNone(policy.quota)
                self.assertTrue(policy.band["pullIn"])
                self.assertIsNotNone(policy.lock_margin)
                self.assertEqual(policy.propose(policy.new_state())["phase"], "baseline")
                self.assertNotIn("tube", opts)
                self.assertNotIn("directions", opts)
                self.assertEqual(tube_describe.tube_facts(policy), "")
                self.assertIn(unit, task_bo.startup_reminder(policy, None))
                self.assertEqual(policy.config, self.cfg)

    def test_only_an_explicit_conflict_disables_physics(self):
        for code in ([], ['Units.Geometry "cm"', 'Units.Geometry "mm"', 'Units.Voltage "V"',
                          'Units.MagneticFluxDensity "T"', 'Units.Frequency "MHz"'],
                     ['With DiscretePort', '.Voltage "kV"', 'End With', 'Units.MagneticFieldStrength "A/m"']):
            self.history(code)
            policy = ColdBO(copy.deepcopy(self.cfg))
            task_bo.prepare_warm_start(policy, self.source, {}, "mock")
            self.assertIsNone(policy.unit_conflict)
            self.assertTrue(policy._rescue_ready())
            self.assertIsNotNone(policy.working_ratio_at(policy.anchor))

    def test_precheck_warns_instead_of_binding_again_or_evaluating_physical_window(self):
        self.history(['Units.Geometry "cm"', 'Units.Voltage "kV"'])
        self.cfg["algo"]["bo"]["llmAssist"] = {"enabled": True}
        with patch.object(lawlib, "binding_block") as bind, patch.object(precheck, "recognize") as recognize:
            report = precheck.run(self.cfg, run_root=self.root / "reports")
            bind.assert_not_called()
            recognize.assert_not_called()
        self.assertEqual(report["state"], "findings")
        self.assertTrue(any("cm" in row["text"] and "kV" in row["text"] and row["severity"] == "warn"
                            for row in report["findings"]))
        self.assertFalse(any(row["kind"] in ("order", "working_ratio") for row in report["findings"]))
        self.assertIsNone(report["tube"]["anode_inner_radius"])

    def test_package_history_wins_over_an_unrelated_old_directory(self):
        self.history(['Units.Voltage "kV"'])
        packed = {tube_describe.PROJECT_FILES[1]: json.dumps({"history": [{"code": ['Units.Voltage "V"']}]})}
        with patch("engine.job_files.prefer_packed_model", return_value=True), \
                patch.object(tube_describe, "_packed_entries", return_value=packed):
            self.assertIsNone(tube_describe.read_unit_conflict(self.source))
            packed[tube_describe.PROJECT_FILES[1]] = json.dumps({"history": [{"code": ['Units.Geometry "cm"']}]})
            self.assertIn("cm", tube_describe.read_unit_conflict(self.source))

    def test_resume_replaces_only_unsubmitted_llm_points_and_keeps_interruption(self):
        policy = ColdBO(self.cfg)
        policy.warm_points = [[0.1, 0.2], [0.6, 0.9]]
        original = copy.deepcopy(policy.initial)
        self.assertEqual([p["label"] for p in original[1:3]], ["开局建议", "开局建议"])
        state = policy.new_state()
        state.update(warm_points=policy.warm_points, records=original[:1], pending=original[1])
        policy.disable_tube_physics("cm")
        task_bo._skip_incompatible_warm_points(policy, state)
        self.assertEqual(state["pending"], original[1])
        self.assertEqual(policy.initial[:2], original[:2])
        self.assertEqual(policy.initial[2]["label"], "铺开")
        self.assertEqual(policy.initial[3:], original[3:])
        self.assertEqual(len({policy._point_key(p["x"]) for p in policy.initial}), len(original))


class StructureTests(unittest.TestCase):
    def test_explicit_project_units_and_unknown_fields(self):
        history = [{"code": ["With Units", '.Geometry "cm"', '.Frequency "MHz"', 'End With']},
                   {"caption": "define frequency range", "code": ['Solver.FrequencyRange "20", "30"']},
                   {"code": ["With PredefinedField", '.BFieldVector "1", "0", "0"', 'End With']},
                   {"code": ["With DiscretePort", '.Voltage "U"', "End With"]}]
        self.assertEqual(tube_describe.project_units(history), {"geometry": "cm", "frequency": "MHz"})
        settings = " ".join(tube_describe.settings(history))
        self.assertIn("20–30 MHz", settings)
        self.assertNotIn("沿 z", settings)
        with patch.object(tube_describe, "read_project", return_value=([], history)):
            with self.assertRaisesRegex(ValueError, "cm"):
                tube_describe.describe("fake.cst")
        self.assertEqual(tube_describe.fmt(float("nan")), "未知")
        self.assertEqual(tube_describe.ev("-U/2 + 3^2", {"U": 4}), 7.)
        self.assertIsNone(tube_describe.ev("F(1)", {}))

    def test_invalid_geometry_domain_and_smallest_neighbor(self):
        for args in ((5.8, 11, 11, .5, 6), (20., 21, 11, .5, 1), (5.8, 21, 11, .5, 0),
                     (float("nan"), 21, 11, .5, 6), (.1, 21, 11, -.5, 1)):
            self.assertIsNone(tube_describe.valid_v_bh(*args))
        text = tube_describe.bh_derivation_text(dict(INFO, n=2), 0.2, 0.54)
        self.assertIn("n 为正整数", text)
        self.assertNotIn("n = 0", text)

    def test_fixed_cathode_coverage_has_no_zero_division(self):
        policy = ColdBO(config())
        policy.set_tube_parameters()
        roles = precheck.resolve_roles(policy, {}, {})[0]
        coverage = precheck.working_ratio_coverage(policy, roles, {})
        self.assertEqual(coverage["full_share"], 1)
        self.assertAlmostEqual(coverage["f0"], 5.8)
        policy.physics["workingRatio"]["f0"] = 10000
        self.assertIsNone(precheck.working_ratio_coverage(policy, roles, {}))

    def test_derivation_uses_frequency_target_and_suppresses_conflicting_cavity_count(self):
        policy = ColdBO(config())
        text = tube_describe.tube_section("fake", policy, described=("", None, INFO))
        self.assertIn("频率按 5.8 GHz", text)
        cfg = config()
        cfg["targetsList"][2].update(extractMethod="freq_peak", multiplier=1, sourceFrequencyUnit="MHz")
        physical_mhz = ColdBO(cfg)
        self.assertEqual(text, tube_describe.tube_section("fake", physical_mhz, described=("", None, INFO)))
        self.assertIn("乘以 0.001 后为 GHz", llm_hooks.warm_start_prompt(physical_mhz, {"laws": []}))
        self.assertNotIn("ACO FR", text)
        other = tube_describe.tube_section("fake", policy, described=("", None, dict(INFO, n=10)))
        self.assertNotIn("π 模", other)
        self.assertIn("不一致", other)


if __name__ == "__main__":
    unittest.main()
