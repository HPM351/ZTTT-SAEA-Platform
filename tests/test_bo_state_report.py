"""状态回放工具（tools/bo_replay/state_report.py）的针对性用例。

只测这一片的判据与对照逻辑：10 腔的独立复算、重判的排除口径、追加对照的首个不一致位置、
状态指纹与去标识。整条运行台链路（启动、追加、重启）由 tests/test_task_extend.py 与
tests/test_task_reuse.py 覆盖，这里不重跑整批搜索。

    python -B -X utf8 tests/test_bo_state_report.py -v
"""
import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.bo_replay import state_report as sr                              # noqa: E402


def point(**overrides):
    base = {"round": "B", "point": "B1", "phase": "search", "status": "feasible", "power_mw": 800.0,
            "freq_ghz": 5.72, "offset_mhz": 80.0, "fluct_pct": 8.5, "side_pct": 9.2, "rc": 11.5,
            "recorded_a": "", "recorded_b": "", "recorded_items": [], "admitted": ""}
    base.update(overrides)
    return base


class CbandJudgeTests(unittest.TestCase):
    def test_each_criterion_decides_one_column(self):
        """五项各卡一边：改一项就翻判定的那一格。"""
        for name, changed in (("频偏", {"offset_mhz": 120.0}), ("功率", {"power_mw": 400.0}),
                              ("波动", {"fluct_pct": 12.0}), ("杂模比", {"side_pct": 12.0}),
                              ("rcC", {"rc": 7.0})):
            with self.subTest(name=name):
                verdict, items = sr.cband_judge(point(**changed), sr.CBAND_CRITERIA["B"])
                self.assertFalse(verdict)
                self.assertEqual(items, [name])
        verdict, items = sr.cband_judge(point(), sr.CBAND_CRITERIA["B"])
        self.assertTrue(verdict)
        self.assertEqual(items, [])

    def test_round_a_and_b_differ_only_where_the_criteria_do(self):
        """固定两轮都通过的频偏，只让功率处在两轮下限之间。"""
        sample = point(power_mw=300.0, freq_ghz=5.79, offset_mhz=10.0)
        self.assertEqual(sr.cband_judge(sample, sr.CBAND_CRITERIA["A"]), (True, []))
        self.assertEqual(sr.cband_judge(sample, sr.CBAND_CRITERIA["B"]), (False, ["功率"]))

    def test_unreadable_points_judge_nothing(self):
        """求解没跑完的点没有读数，两列都留空，不进分母。"""
        for status in ("solve_error", "interrupted"):
            with self.subTest(status=status):
                self.assertEqual(sr.cband_judge(point(status=status), sr.CBAND_CRITERIA["B"]), (None, None))

    def test_missing_reading_is_not_a_pass(self):
        """缺测的点不能当成达标：判定为假并点名缺哪一项。"""
        verdict, items = sr.cband_judge(point(power_mw=None), sr.CBAND_CRITERIA["B"])
        self.assertFalse(verdict)
        self.assertIn("功率", items)


class CbandLoadTests(unittest.TestCase):
    def test_recorded_items_and_feasible_columns_are_read(self):
        rows = [{"点号": "B1", "阶段": "search", "状态": "feasible", "功率MW": "800",
                 "主频GHz": "5.72", "绝对频偏MHz": "80", "波动%": "8.5", "杂模比%": "9.2",
                 "rcC": "11.5", "未过项或状态": "可行", "按A判可行": "0", "按B判可行": "1",
                 "可用于功率目标训练": "1"}]
        with tempfile.TemporaryDirectory() as holder:
            path = Path(holder) / "points.csv"
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            loaded = sr.cband_load(path)
        self.assertEqual(len(loaded), 1)
        # 「可行」「达标」是达标写法，不是未过项
        self.assertEqual(loaded[0]["recorded_items"], [])
        self.assertEqual(loaded[0]["recorded_b"], "1")
        self.assertTrue(sr.cband_judge(loaded[0], sr.CBAND_CRITERIA["B"])[0])


class IndependentScreenTests(unittest.TestCase):
    def setUp(self):
        self.config = sr.point_config("synthetic.cst", n_gen=4)
        self.config["projectRevision"] = "offline-fixture-v1"
        self.good = sr.observed(self.config, 1, sr.designs()[0])
        self.spec = sr.history_specs(self.config, [self.good], task_id="hist_same", name="夹具")

    def test_declared_limits_follow_the_current_criteria(self):
        limits = {item["metric"]: item for item in sr.declared_limits(self.config)}
        for metric in ("功率_fluc_rel", "频率_side_ratio"):
            self.assertEqual(limits[metric]["low"], -float("inf"))
            self.assertEqual(limits[metric]["high"], 0.10)  # 配置 10% 转成读数的相对比值
        self.assertTrue(limits["功率_fluc_rel"]["required"])
        self.assertFalse(limits["频率_side_ratio"]["required"])

    def test_compatible_observation_is_reusable(self):
        own = sr.independent_screen(self.config, [self.spec])
        self.assertEqual(own, {("hist_same", 1): {"cause": None, "verdict": "feasible"}})

    def test_changed_target_units_and_objective_are_excluded(self):
        units = json.loads(json.dumps(self.config))
        units["targetsList"][0]["sourceUnit"] = "W"
        units["targetsList"][0]["multiplier"] = 1e-9
        own = sr.independent_screen(units, [self.spec])
        self.assertEqual(own, {("hist_same", 1): {"cause": "units", "verdict": None}})
        objective = json.loads(json.dumps(self.config))
        objective["targetsList"].append(sr.efficiency_target())
        objective["algo"]["bo"]["objective"] = "效率"
        own = sr.independent_screen(objective, [self.spec])
        self.assertEqual(own, {("hist_same", 1): {"cause": "objective", "verdict": None}})

    def test_failed_observation_excluded_without_losing_completed_reading(self):
        attempt = sr.observed(self.config, 2, sr.designs()[1], error="求解超时")
        failed = sr.history_specs(self.config, [attempt], task_id="hist_failed", name="夹具", status="failed")
        own = sr.independent_screen(self.config, [self.spec, failed])
        self.assertEqual(own[("hist_same", 1)], {"cause": None, "verdict": "feasible"})
        self.assertEqual(own[("hist_failed", 2)], {"cause": "failed", "verdict": None})

    def test_same_design_keeps_the_newer_reading(self):
        older = sr.history_specs(self.config, [self.good], task_id="hist_older", name="夹具",
                                 created="2026-01-01 00:00:00")
        own = sr.independent_screen(self.config, [older, self.spec])
        self.assertEqual(own[("hist_same", 1)], {"cause": None, "verdict": "feasible"})
        self.assertEqual(own[("hist_older", 1)], {"cause": "duplicate", "verdict": None})

    def test_reuse_cases_use_the_project_and_point_ids_seen_by_the_engine(self):
        cases = {case["label"]: case for case in sr.fixture_cases("synthetic.cst")}
        other = cases["夹具·同名不同工程"]
        spec = other["specs"][0]
        self.assertEqual(spec["config"]["cstPath"], spec["cst_path"])
        self.assertNotEqual(spec["cst_path"], other["config"]["cstPath"])
        own = sr.independent_screen(other["config"], other["specs"])
        self.assertEqual([v["cause"] for v in own.values()], ["project", "project"])
        repeated = cases["夹具·重复设计"]
        own = sr.independent_screen(repeated["config"], repeated["specs"])
        self.assertEqual(len(own), 3)
        self.assertEqual(own[("hist_dup_a", 1)]["cause"], "duplicate")
        self.assertIsNone(own[("hist_dup_a", 2)]["cause"])
        blind = cases["夹具·主目标不可重算"]
        own = sr.independent_screen(blind["config"], blind["specs"])
        self.assertEqual(own[("hist_blind", 1)]["cause"], "objective")


class RelativeOrderTests(unittest.TestCase):
    def test_relative_margins_are_independent_of_display_units(self):
        # 频率超出半个允许区间，功率只差最低要求的 1%。
        for unit in (1.0, 1e6):
            with self.subTest(unit=unit):
                config = {"targetsList": [
                    {"name": "P", "mode": "maximize", "path": "P",
                     "constraints": {"enable": True, "min": 100.0 * unit}},
                    {"name": "f", "mode": "target", "path": "f",
                     "target_val": 6.0, "tolerance": 0.125}]}
                misses_frequency = {"metrics": {"P": 105.0 * unit, "f": 6.25}}
                misses_power = {"metrics": {"P": 99.0 * unit, "f": 6.0}}
                order = sr.independent_order(config, [misses_frequency, misses_power])
                self.assertIs(order[0], misses_power)


class CompareTests(unittest.TestCase):
    def test_first_difference_locates_the_position(self):
        left = sr.design_rows([{"index": 1, "x": [0.5, 0.5, 0.5], "feasible": True, "objective": 1.0,
                                "phase": "search", "label": None, "origin": None, "source": None,
                                "source_index": None, "status": "feasible"},
                               {"index": 2, "x": [0.6, 0.5, 0.5], "feasible": True, "objective": 1.2,
                                "phase": "search", "label": None, "origin": None, "source": None,
                                "source_index": None, "status": "feasible"}], "point")
        right = [dict(left[0]), {"index": 2, "x": [0.7, 0.5, 0.5], "feasible": True, "objective": 1.2,
                                 "phase": "confirmation", "label": "最佳候选复算", "origin": None,
                                 "source": None, "source_index": None, "status": "feasible"}]
        comparison = sr.compare_records("夹具", "point", left, right)
        self.assertEqual((comparison["left"], comparison["right"], comparison["equal"]), (2, 2, 1))
        self.assertEqual(comparison["first_difference"]["point"], 2)
        self.assertEqual(comparison["first_difference"]["right"]["x"], [0.7, 0.5, 0.5])

    def test_batch_records_compare_on_generation_and_individual(self):
        left = sr.design_rows([{"gen_index": 3, "ind_index": 2, "params": {"Va": 5e5, "cathode_r": 11.0,
                                                                          "slot_angle": 9.0},
                                "score": 1.1, "is_valid": True}], "batch")
        right = sr.design_rows([{"gen_index": 3, "ind_index": 2, "params": {"Va": 5e5, "cathode_r": 11.0,
                                                                            "slot_angle": 9.0},
                                 "score": 1.1, "is_valid": True}], "batch")
        comparison = sr.compare_records("夹具", "batch", left, right)
        self.assertTrue(comparison["equal"])
        self.assertIsNone(comparison["first_difference"])
        self.assertEqual(left[0]["index"], 3)


class SignatureTests(unittest.TestCase):
    def test_point_signature_counts_records_and_reuse(self):
        state = {"records": [1, 2, 3], "radius": 0.35, "failures": 2, "opening_plan": {"points": []},
                 "reuse": {"candidates": [1, 2], "verify": [3], "reason": None}, "band_tried": [],
                 "quota_log": []}
        signature = sr.state_signature(state)
        self.assertEqual((signature["records"], signature["radius"], signature["failures"]), (3, 0.35, 2))
        self.assertEqual((signature["reuse_candidates"], signature["reuse_verify"]), (2, 1))

    def test_batch_signature_reads_population_and_cache(self):
        import numpy as np

        checkpoint = {"gen": 9, "finished": True, "state": {
            "opt_names": ["a", "b"], "algo_type": "SAEA-GA", "Chrom": np.array([[1.0, 2.0], [3.0, 4.0]]),
            "FitnV": np.array([[1.0], [0.0]]), "cache": {"k": 1}, "pending_gen": None,
            "cache_key_version": 2}}
        signature = sr.batch_signature(checkpoint)
        self.assertEqual(signature["gen"], 9)
        self.assertEqual(signature["chrom_shape"], [2, 2])
        self.assertEqual(signature["chrom"], [1.0, 2.0, 3.0, 4.0])
        self.assertEqual(signature["cache_entries"], 1)


class DeidentifyTests(unittest.TestCase):
    def test_repository_paths_stay_relative_and_foreign_kept_only_by_name(self):
        self.assertEqual(sr.deidentify(sr.ROOT / "docs" / "bo_replay" / "README.md"),
                         "docs/bo_replay/README.md")
        outside = sr.deidentify(Path("F:/somewhere/saea_data.db"))
        self.assertTrue(outside.endswith("saea_data.db"))
        self.assertNotIn("somewhere", outside)

    def test_readonly_history_uses_consistent_aliases_without_accessing_a_database(self):
        config = sr.point_config("original/project.cst", n_gen=4)
        specs = [sr.history_specs(config, [], task_id="private", name="name")]
        with patch.object(sr, "real_history", return_value=(specs, "read only")):
            result = sr.real_history_case(type("Bench", (), {"source": Path("synthetic.cst")})(),
                                          Path("unused"), projects=1, limit=1, verify=1)
        self.assertEqual(result["labels"], {"H0001": "P1"})
        self.assertEqual(result["config"]["cstPath"], "synthetic.cst")
        self.assertEqual(result["specs"][0]["config"]["cstPath"], "synthetic.cst")
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("original", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
