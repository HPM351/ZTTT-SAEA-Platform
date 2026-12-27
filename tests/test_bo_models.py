"""逐模型准入与逐点预测：engine/bo_cold.py 的 model_plan / admission / predict_point。

一份配置里的主目标、约束和辅助模型各用哪个指标、什么方向、什么单位，全部由配置说话：
功率可以是目标、频率可以是约束，也可以是反过来。准入按每个模型自己的可信度判据走，
一个点进了主目标模型不代表它进了频率模型。预测一律来自该点被评估之前的记录。
"""

import copy
import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, Individual, Task
from engine import task_bo
from engine.bo_cold import (ColdBO, MODEL_CAUSE_LABELS, MODEL_DIRECTION_LABELS,
                            MODEL_KIND_LABELS, MIN_SLOPE_SAMPLES)
from engine.signal_diagnosis import KIND_LABELS, unknown_report


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(source="mW", display="GW", multiplier=1e-12, **switches):
    """功率是主目标、频率是定频约束：功率读数的可信度看时域均值，频率看谱峰。
    source/display/multiplier 决定功率的声明单位（mW→GW 的倍率是 1e-12）。"""
    bo = {"confirmationCount": 0, "band": {"enabled": False}, "lock": {"enabled": False},
          "trust": {"challengers": False}, "hybridRandom": 3}
    return {
        "cstPath": "dummy.cst", "taskName": "逐模型准入", "env": {"stableTime": 20},
        "paramsList": [params("Va", 400000, 500000, 600000)],
        "targetsList": [
            {"name": "功率", "path": "power", "mode": "maximize", "quantity": "power",
             "sourceUnit": source, "outputUnit": display,
             "multiplier": multiplier, "constraints": {"enable": True, "max_fluc": 10}},
            {"name": "频率", "path": "sig", "mode": "target", "extractMethod": "freq_peak",
             "quantity": "frequency", "sourceUnit": "GHz", "outputUnit": "GHz",
             "sourceFrequencyUnit": "GHz", "target_val": 5.8, "tolerance": 0.1,
             "constraints": {"enable": True, "max_side_ratio": 80}},
        ],
        "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 2, "bo": {**bo, **switches}},
    }


def signal(kind="oscillating", unit="GW", **fields):
    """一条信号诊断：以 unknown_report 的完整形状为底，只改这个用例关心的字段。"""
    report = unknown_report(unit)
    report.update(kind=kind, label=KIND_LABELS.get(kind, kind))
    for key, value in fields.items():
        if isinstance(value, dict) and isinstance(report.get(key), dict):
            report[key].update(value)
        else:
            report[key] = value
    return report


def power_signal(**fields):
    return signal("oscillating", "GW", **fields)


def frequency_signal(**fields):
    return signal("oscillating", "GHz", **fields)


READING = {"功率": 1.4, "频率": 5.8, "功率_fluc_rel": 0.02, "频率_side_ratio": 0.03}


class ModelPlanTests(unittest.TestCase):
    def test_the_plan_names_the_metric_direction_and_unit_of_every_model(self):
        plan = {entry["key"]: entry for entry in ColdBO(config()).model_plan()}
        objective = plan["objective:功率"]
        self.assertEqual((objective["kind"], objective["metric"], objective["direction"], objective["sign"]),
                         ("objective", "功率", "maximize", 1))
        self.assertEqual((objective["unit"], objective["unit_declared"]), ("GW", True))
        self.assertEqual(objective["reliability"], "mean")
        frequency = plan["constraint:频率"]
        self.assertEqual((frequency["kind"], frequency["metric"], frequency["direction"]),
                         ("constraint", "频率", "interval"))
        self.assertEqual(frequency["band"], (5.7, 5.9))
        self.assertEqual(frequency["reliability"], "peak")
        self.assertEqual(plan["constraint:功率_fluc_rel"]["direction"], "upper")
        self.assertIsNone(plan["constraint:功率_fluc_rel"]["unit"])       # 相对波动无量纲
        self.assertIn("无量纲", plan["constraint:功率_fluc_rel"]["unit_note"])
        self.assertEqual(plan["constraint:频率_side_ratio"]["reliability"], "peak")
        self.assertEqual(plan["auxiliary:频率"]["metric"], "频率")
        self.assertEqual(plan["auxiliary:频率"]["direction"], "gradient")

    def test_a_minimize_objective_and_a_display_only_target(self):
        payload = config()
        payload["targetsList"][0]["mode"] = "minimize"
        payload["targetsList"].append({"name": "备注", "path": "note", "mode": "display_only"})
        policy = ColdBO(payload)
        plan = {entry["key"]: entry for entry in policy.model_plan()}
        self.assertEqual(policy.sign, -1)
        self.assertEqual(plan["objective:功率"]["direction"], "minimize")
        self.assertEqual(plan["objective:功率"]["sign"], -1)
        self.assertNotIn("备注", plan)

    def test_an_auxiliary_model_only_shows_up_with_a_frequency_target_and_says_who_uses_it(self):
        payload = config()
        payload["algo"]["bo"]["lock"] = {"enabled": True, "margin": 0.01}
        payload["algo"]["bo"]["band"] = {"enabled": True, "pullIn": True}
        policy = ColdBO(payload)
        plan = {entry["key"]: entry for entry in policy.model_plan()}
        used_by = " ".join(plan["auxiliary:频率"]["used_by"])
        self.assertIn("锁频投影", used_by)
        self.assertIn("拉进带", used_by)
        self.assertIn("约束打分", " ".join(plan["constraint:频率"]["used_by"]))
        payload["targetsList"] = [t for t in payload["targetsList"] if t["name"] != "频率"]
        payload["algo"]["bo"]["objective"] = "功率"
        without = {entry["key"]: entry for entry in ColdBO(payload).model_plan()}
        self.assertNotIn("auxiliary:频率", without)


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.policy = ColdBO(config())
        self.state = self.policy.new_state()

    def record(self, x, raw):
        return self.policy.observe(self.state, self.policy._point([x], "sensitivity", "测试点"), raw, 1)

    def reports(self):
        return {entry["key"]: entry for entry in self.policy.admission(self.state["records"])}

    @staticmethod
    def extracted(target, x, y, start=None):
        from engine.cst_wrapper import _extract_target
        data = Mock()
        item = data.get_3d.return_value.get_result_item.return_value
        item.get_xdata.return_value = x
        item.get_ydata.return_value = y
        return _extract_target(data, target, start)

    def test_almost_flat_power_enters_training_and_produces_a_prediction(self):
        cfg = config("GW", "GW", 1, hybridRandom=1)
        power = dict(cfg["targetsList"][0], extractMethod="time_mean")
        cfg["targetsList"] = [power]
        policy = ColdBO(cfg)
        state = policy.new_state()
        for seed, position in enumerate((.5, .7), 234):
            y = 100 + position + np.random.default_rng(seed).normal(size=1024) * 1e-6
            raw = self.extracted(power, np.arange(len(y)), y, 2)
            self.assertTrue(raw["功率_signal"]["kind"].startswith("weak"))
            self.assertLess(raw["功率_fluc_rel"], 1e-6)
            point = policy._point([position], "baseline", "均值")
            self.assertTrue(policy.observe(state, point, raw, 1)["feasible"])
        gp = {m["key"]: m for m in policy.admission(state["records"])}
        self.assertEqual(gp["objective:功率"]["count"], 2)
        self.assertIsNotNone(policy._search(state)["prediction"])

    def test_zero_front_and_back_spans_do_not_make_the_middle_transient_a_drift(self):
        y = np.full(1024, 10.)
        y[550:700] += np.sin(np.linspace(0, 8 * np.pi, 150)) * .002
        raw = self.extracted(config("GW", "GW", 1)["targetsList"][0], np.arange(len(y)), y, 0)
        self.assertNotEqual(raw["功率_signal"]["drift"]["verdict"], "unstable")

    def test_large_dc_does_not_promote_a_weak_positive_frequency_peak(self):
        frequency = config()["targetsList"][1]
        for dc in (0., 100.):
            raw = self.extracted(frequency, [0., 3., 5.8, 7., 8., 9., 10.], [dc, 1., 2., 1., 1., 1., 1.])
            self.assertTrue(raw["频率_signal"]["kind"].startswith("weak"))
            self.record(.5, {**raw, "功率": 2., "功率_fluc_rel": .01})
        self.assertEqual(self.reports()["constraint:频率"]["count"], 0)

    def test_competing_fft_peaks_remain_ambiguous_when_side_ratio_is_disabled(self):
        x = np.arange(2000) / 100.
        y = np.sin(2 * np.pi * 5 * x) + .95 * np.sin(2 * np.pi * 7 * x)
        for limits in ({"enable": False}, {"enable": True, "max_side_ratio": 100}):
            target = dict(config()["targetsList"][1], extractMethod="time_fft", target_val=5.,
                          tolerance=.25, constraints=limits)
            raw = self.extracted(target, x, y)
            self.assertTrue(raw["频率_signal"]["peaks"]["ambiguous"])
            self.record(.5, {**raw, "功率": 2., "功率_fluc_rel": .01})
        self.assertEqual(self.reports()["constraint:频率"]["count"], 0)

    def test_the_same_point_is_admitted_to_the_power_model_and_excluded_from_the_frequency_model(self):
        self.record(0.5, {**READING,
                          "功率_signal": power_signal(),
                          "频率_signal": frequency_signal(peaks={
                              "main": 6.4, "in_band": False, "masked": True, "ambiguous": False,
                              "out_of_band_valid": True})})
        reports = self.reports()
        self.assertEqual(reports["objective:功率"]["count"], 1)              # 功率读数可信，照旧入模
        self.assertEqual(reports["constraint:功率_fluc_rel"]["count"], 1)
        blocked = reports["constraint:频率"]
        self.assertEqual(blocked["count"], 0)
        self.assertEqual([item["cause"] for item in blocked["excluded"]], ["unreliable"])
        self.assertIn("带内另有峰", blocked["excluded"][0]["reason"])
        self.assertEqual(reports["constraint:频率_side_ratio"]["count"], 0)  # 同一个谱峰，同样不收

    def test_a_usable_out_of_band_peak_still_enters_the_frequency_model(self):
        self.record(0.5, {**READING, "功率_signal": power_signal(),
                          "频率_signal": frequency_signal(peaks={
                              "main": 6.4, "in_band": False, "masked": False,
                              "ambiguous": False, "out_of_band_valid": True})})
        report = self.reports()["constraint:频率"]
        self.assertEqual(report["count"], 1)
        self.assertEqual(report["values"], [[1, 5.8]])
        self.assertEqual([item["index"] for item in report["notes"]], [1])   # 带外竞争模写进提醒，不剔除

    def test_a_reliable_power_reading_excluded_by_its_fluctuation_says_which_rule(self):
        self.record(0.5, {**READING, "功率_fluc_rel": 0.2, "功率_signal": power_signal(),
                          "频率_signal": frequency_signal()})
        reports = self.reports()
        objective = reports["objective:功率"]
        self.assertEqual(objective["count"], 0)
        self.assertEqual(objective["excluded"][0]["cause"], "not_usable")
        self.assertIn("波动", objective["excluded"][0]["reason"])
        self.assertEqual(reports["constraint:功率_fluc_rel"]["count"], 1)     # 超限的点照样进波动约束模型

    def test_zero_readings_are_readings_and_missing_ones_are_not(self):
        self.record(0.5, {"功率": 0.0, "频率": 5.8, "功率_fluc_rel": 0.0, "频率_side_ratio": 0.03,
                          "功率_signal": power_signal(), "频率_signal": frequency_signal()})
        self.assertEqual(self.reports()["objective:功率"]["values"], [[1, 0.0]])
        self.record(0.6, {"功率": 1.4, "频率": 0.0, "功率_fluc_rel": 0.02, "频率_side_ratio": 0.03})
        reports = self.reports()
        frequency = reports["constraint:频率"]
        self.assertEqual([item["index"] for item in frequency["excluded"]], [2])
        self.assertEqual(frequency["excluded"][0]["cause"], "missing")
        self.assertIn("频率", frequency["excluded"][0]["reason"])

    def test_failed_and_interrupted_attempts_are_excluded_with_their_reason(self):
        self.record(0.5, {"error": "No valid mesh available"})
        self.record(0.6, {**READING, "功率_signal": power_signal()})
        self.record(0.7, {**READING, "功率_signal": power_signal()})
        self.state["records"][2]["status"] = "interrupted"
        reports = self.reports()
        for key, report in reports.items():
            self.assertEqual(report["count"], 1, key)
            self.assertEqual([item["index"] for item in report["excluded"]], [1, 3], key)
            self.assertEqual([item["cause"] for item in report["excluded"]], ["status", "status"], key)
            self.assertIn("求解失败", report["excluded"][0]["reason"])
            self.assertIn("中断", report["excluded"][1]["reason"])

    def test_weak_and_undecidable_signals_are_treated_apart(self):
        self.record(0.5, {**READING, "功率_signal": signal("weak", "GW", snr=3.1),
                          "频率_signal": frequency_signal()})
        reports = self.reports()
        self.assertEqual(reports["objective:功率"]["count"], 1)
        self.assertEqual(reports["objective:功率"]["excluded"], [])
        self.assertIn("3.1", reports["objective:功率"]["notes"][0]["reason"])
        self.record(0.6, {**READING, "功率_signal": signal("unknown", "GW", reasons=["只有 12 个样本"]),
                          "频率_signal": signal("unknown", "GHz")})
        kept = self.reports()["objective:功率"]
        self.assertEqual(kept["count"], 2)
        self.assertEqual(kept["training"], [1, 2])
        self.assertEqual([item["index"] for item in kept["notes"]], [1, 2])
        self.assertIn("保守", " ".join(item["reason"] for item in kept["notes"]))

    def test_unstable_reading_is_excluded_but_estimated_onset_only_warns(self):
        self.record(0.5, {**READING, "功率_signal": power_signal(
            drift={"verdict": "unstable", "ratio": 0.4, "fluct": 0.3}),
            "频率_signal": frequency_signal()})
        self.record(0.6, {**READING, "功率_signal": power_signal(
            window={"enabled": True, "start": 8, "samples": 90, "covers": False,
                    "reason": "统计窗起点 8 不在稳态区间 20–70 内，窗内混着别段"}),
            "频率_signal": frequency_signal()})
        reports = self.reports()
        excluded = reports["objective:功率"]["excluded"]
        self.assertEqual([item["index"] for item in excluded], [1])
        self.assertIn("后段", excluded[0]["reason"])
        self.assertEqual(reports["objective:功率"]["training"], [2])
        self.assertIn("统计窗", reports["objective:功率"]["notes"][0]["reason"])
        self.assertEqual(reports["constraint:频率"]["count"], 2)               # 谱峰本身没这两条毛病

    def test_monotone_power_does_not_add_an_oscillation_constraint(self):
        self.record(0.5, {**READING, "功率_signal": signal("monotone", "GW"),
                          "频率_signal": frequency_signal()})
        entry = self.reports()["objective:功率"]
        self.assertEqual(entry["training"], [1])
        self.assertIn("统计起点", entry["notes"][0]["reason"])

    def test_repeats_of_one_design_stay_in_and_are_reported_as_replicates(self):
        for _ in range(2):
            self.record(0.5, {**READING, "功率_signal": power_signal(), "频率_signal": frequency_signal()})
        self.record(0.8, {**READING, "功率_signal": power_signal(), "频率_signal": frequency_signal()})
        report = self.reports()["objective:功率"]
        self.assertEqual(report["count"], 3)
        self.assertEqual(report["duplicates"], [{"index": 2, "of": 1}])
        self.assertEqual(report["replicates"], 1)
        self.assertEqual(report["notes"][-1]["index"], 2)

    def test_records_without_a_diagnosis_are_admitted_and_marked_unreported(self):
        self.record(0.5, dict(READING))
        self.record(0.6, {**READING, "功率_signal": power_signal(), "频率_signal": frequency_signal()})
        reports = self.reports()
        for report in reports.values():
            self.assertEqual(report["count"], 2)
            self.assertEqual(report["unreported"], [1])
            self.assertEqual(report["excluded"], [])

    def test_a_report_says_how_many_points_were_considered_and_what_it_needs_for_a_slope(self):
        self.record(0.5, {**READING, "功率_signal": power_signal(), "频率_signal": frequency_signal()})
        report = self.reports()["constraint:频率"]
        self.assertEqual(report["total"], 1)
        self.assertEqual(report["metric"], "频率")
        self.assertEqual(report["role"], MODEL_KIND_LABELS["constraint"])
        self.assertEqual(report["direction"], "interval")
        self.assertFalse(report["slope_ready"])
        self.assertIn(str(MIN_SLOPE_SAMPLES), report["slope_reason"])
        self.assertIsNone(report["scale"])
        for x in (0.2, 0.4, 0.5, 0.6, 0.8, 0.9):
            self.record(x, {**READING, "功率_signal": power_signal(), "频率_signal": frequency_signal()})
        wide = self.reports()["constraint:频率"]
        self.assertTrue(wide["slope_ready"])
        self.assertIsNotNone(wide["scale"])
        self.assertIn("offset", wide["scale"])

    def test_every_cause_and_direction_has_a_label_on_both_sides(self):
        self.assertEqual(set(MODEL_CAUSE_LABELS),
                         {"status", "missing", "unreliable", "not_usable", "duplicate"})
        self.assertEqual(set(MODEL_DIRECTION_LABELS),
                         {"maximize", "minimize", "interval", "upper", "lower", "gradient"})
        self.assertEqual(set(MODEL_KIND_LABELS.values()), {"主目标", "约束", "辅助模型"})
        # 前端 hpm-frontend/src/utils/boPointAnalysis.js 的中文口径与后端一一对应
        source = (Path(__file__).resolve().parents[1]
                  / "hpm-frontend" / "src" / "utils" / "boPointAnalysis.js").read_text(encoding="utf-8")
        for labels in (MODEL_CAUSE_LABELS, MODEL_DIRECTION_LABELS, MODEL_KIND_LABELS):
            for text in labels.values():
                self.assertIn(f'"{text}"', source, text)


class FrequencyAuditTests(unittest.TestCase):
    def setUp(self):
        payload = config(anchor={"radius": .05}, lock={"enabled": True, "margin": .01})
        payload["targetsList"][1]["constraints"] = {}
        self.policy = ColdBO(payload)
        self.state = self.policy.new_state()
        self.records = self.state["records"]

    def add(self, x, **overrides):
        return self.policy.observe(self.state, self.policy._point([x], "sensitivity", "样例"),
                                   {**READING, **overrides}, 1)

    def add_history(self):
        for source, x in (("first", .05), ("second", .15)):
            row = self.add(x)
            self.records.pop()
            row.update(index="H1", origin="reuse", source=source, source_index=1)
            self.policy.reuse_rows.append(row)

    @staticmethod
    def constant(mean):
        model = Mock(noise_source_="fixed", alpha=1e-6)
        def predict(x, return_std=False):
            mu = np.full(len(x), mean)
            return (mu, np.full(len(x), .05)) if return_std else mu
        model.predict.side_effect = predict
        return model

    def test_bootstrap_pool_has_one_copy_of_history_and_keeps_repeat_measurements(self):
        self.add_history()
        for x in (.2, .3, .4, .5, .6, .6):
            self.add(x)
        expected = [.05, .15, .2, .3, .4, .5, .6, .6]
        self.assertEqual([row["x"][0] for row in self.policy._frequency_rows(self.records)], expected)
        with patch("engine.bo_cold.gp", return_value=self.constant(5.8)) as fit, \
                patch("engine.bo_cold.np.random.default_rng") as rng, \
                patch.object(self.policy, "BOOTSTRAP", 1):
            rng.return_value.integers.side_effect = lambda low, high, size: np.arange(size)
            prediction = self.policy.predict_point(self.records, [.99], with_slope=True)
            self.assertEqual(self.policy.frequency_moves(self.records, [.3])["points"], 8)
            self.policy._lock_pool(self.state, [[.9]], ["覆盖"], set(), [])
            for row in prediction:
                self.assertEqual(row["count"], 8)
                self.assertEqual(len(row["duplicates"]), 1)
            self.assertGreaterEqual(rng.return_value.integers.call_count, 2)
            for call in rng.return_value.integers.call_args_list:
                self.assertEqual(call.args, (0, 8, 8))
            for call in fit.call_args_list:
                np.testing.assert_allclose(np.asarray(call.args[0])[:, 0], expected)

    def test_source_task_and_local_number_disambiguate_two_history_points(self):
        self.add_history()
        self.policy.reuse_rows[1]["metrics"]["频率_signal"] = frequency_signal(peaks={"ambiguous": True})
        ledger = {item["key"]: item for item in self.policy.predict_point([], [.3])}
        power, frequency = ledger["objective:功率"], ledger["constraint:频率"]
        self.assertEqual(len(set(power["training"])), 2)
        by_label = {ref["index"]: ref for ref in frequency["sources"]}
        self.assertEqual(by_label[frequency["training"][0]]["source"], "first")
        rejected = frequency["excluded"][0]
        self.assertEqual((rejected["source"], rejected["source_index"]), ("second", 1))
        self.assertNotEqual(rejected["index"], frequency["training"][0])

    def test_ambiguous_frequency_cannot_anchor_even_without_a_side_ratio_limit(self):
        bad = self.add(.2, 频率_signal=frequency_signal(peaks={"ambiguous": True}))
        good = self.add(.8, 频率_signal=frequency_signal())
        self.assertEqual(self.policy._anchors(self.records), [good])
        got = self.policy._anchored_frequency([bad, good], [[.21], [.81]], [6., 6.], [self.constant(6.)])
        np.testing.assert_allclose(got, [6., 5.8])

    def test_anchored_frequency_and_probability_match_the_scored_candidate(self):
        self.add(.2)
        self.policy.lock_margin = None
        def fit(entry, rows):
            return self.constant(6. if entry["metric"] == "频率" else 0.), []
        with patch.object(self.policy, "_fit_entry", side_effect=fit), \
                patch.object(self.policy, "_candidate_pool", return_value=([[.21]], ["覆盖"], set())), \
                patch.object(self.policy, "_resampled_frequency_models", return_value=[self.constant(6.)]):
            picked = self.policy._search(self.state)
            audit = picked["selection_audit"]
            predicted = self.policy.predict_point(self.records, [.21])
        for ledger in (audit["models"], predicted):
            by_key = {item["key"]: item for item in ledger}
            for key in ("constraint:频率", "auxiliary:频率"):
                self.assertAlmostEqual(by_key[key]["predicted"], audit["selected_choice"]["predicted_frequency"])
                self.assertEqual(by_key[key]["raw_predicted"], 6.)
                self.assertTrue(by_key[key]["anchored"])
            combined = np.prod([r["probability"] for r in ledger if r["kind"] == "constraint"])
            self.assertAlmostEqual(combined, picked["feasibility"], places=12)

    def test_threshold_changes_apply_to_ledger_fit_bootstrap_lock_and_restart(self):
        for i in range(6):
            self.add(.1 * i)
        with patch("engine.bo_cold.MIN_SLOPE_SAMPLES", 7), patch("engine.bo_cold.gp") as fit:
            self.assertFalse(self.policy.admission(self.records)[0]["slope_ready"])
            self.assertIsNone(self.policy.frequency_moves(self.records, [.2]))
            self.assertEqual(self.policy._resampled_frequency_models(self.records), [])
            self.policy._lock_pool(self.state, [[.9]], ["覆盖"], set(), [])
            fit.assert_not_called()
        with patch.object(ColdBO, "RADIUS", .42):
            fresh = self.policy.new_state()
            self.assertEqual(fresh["radius"], .42)
            fresh.update(radius=.04, shrink_failures=3)
            self.policy.trust["shrink"] = True
            self.policy._count(fresh, False)
            self.assertEqual((fresh["radius"], fresh["restart"]), (.42, True))

    def test_missing_numeric_values_keep_signal_reasons_but_not_derived_numbers(self):
        raw = {"频率": -1, "频率_signal": signal("flat", reasons=["未检出载频"]),
               "频率_side_ratio": .1, "功率": None, "功率_fluc_rel": 1.,
               "功率_signal": power_signal(window={"samples": 10, "reason": "统计窗只有 10 个样本"})}
        for status in (None, "unavailable"):
            row = self.policy.observe(self.state, self.policy._point([.5], "sensitivity", "样例"),
                                      raw, 1, status=status)
            self.assertEqual(set(row["metrics"]), {"频率_signal", "功率_signal"})
            self.assertEqual(row["metrics"]["功率_signal"]["window"]["samples"], 10)
            self.assertIn("未检出载频", row["metrics"]["频率_signal"]["reasons"])


class PredictionTests(unittest.TestCase):
    def run_up_to_search(self):
        policy = ColdBO(config())
        state = policy.new_state()
        while True:
            proposal = policy.propose(state)
            if proposal["phase"] == "search":
                return policy, state, proposal
            policy.observe(state, proposal, {**READING}, 1)

    def test_the_recorded_prediction_equals_the_recomputation_on_the_points_before_it(self):
        policy, state, proposal = self.run_up_to_search()
        before = copy.deepcopy(state["records"])
        ledger = proposal["selection_audit"]["models"]
        recomputed = {item["key"]: item for item in policy.predict_point(before, proposal["x"])}
        self.assertTrue(ledger)
        for item in ledger:
            other = recomputed[item["key"]]
            self.assertTrue(all(index <= len(before) for index in item["training"]), item["key"])
            self.assertEqual(item["training"], other["training"])
            self.assertEqual(item["predicted"], other["predicted"])
            self.assertEqual(item["sd"], other["sd"])
            self.assertIsNotNone(item["predicted"], item["key"])

    def test_a_prediction_at_a_measured_point_returns_that_point_and_its_own_unit(self):
        policy = ColdBO(config())
        state = policy.new_state()
        policy.observe(state, policy._point([0.5], "sensitivity", "测试点"), {**READING}, 1)
        entries = {item["key"]: item for item in policy.predict_point(state["records"], [0.5])}
        self.assertAlmostEqual(entries["objective:功率"]["predicted"], 1.4, places=9)
        self.assertAlmostEqual(entries["constraint:频率"]["predicted"], 5.8, places=9)
        self.assertAlmostEqual(entries["constraint:功率_fluc_rel"]["predicted"], 0.02, places=9)
        self.assertEqual(entries["objective:功率"]["unit"], "GW")
        self.assertIsNone(entries["objective:功率"]["probability"])           # 主目标模型不给可行概率
        self.assertTrue(0 < entries["constraint:频率"]["probability"] <= 1)   # 区间约束给的是可行概率
        self.assertTrue(0 < entries["constraint:功率_fluc_rel"]["probability"] <= 1)

    def test_the_same_physical_power_in_another_unit_comes_back_in_that_unit(self):
        policy = ColdBO(config(source="mW", display="mW", multiplier=1.0))       # 功率单位就是 mW
        state = policy.new_state()
        policy.observe(state, policy._point([0.5], "sensitivity", "测试点"), {**READING}, 1)
        entry = next(item for item in policy.predict_point(state["records"], [0.5])
                     if item["key"] == "objective:功率")
        self.assertEqual(entry["unit"], "mW")
        self.assertAlmostEqual(entry["predicted"], 1.4, places=9)
        self.assertTrue(entry["unit_declared"])

    def test_an_unfittable_model_reports_why_it_has_no_prediction(self):
        policy = ColdBO(config())
        state = policy.new_state()
        policy.observe(state, policy._point([0.5], "sensitivity", "测试点"), {"error": "solver"}, 1)
        for item in policy.predict_point(state["records"], [0.5]):
            self.assertIsNone(item["predicted"], item["key"])
            self.assertIsNone(item["sd"], item["key"])
            self.assertEqual(item["count"], 0, item["key"])
            self.assertTrue(item["reason"], item["key"])

    def test_the_noise_source_and_scale_of_the_fitted_model_are_reported(self):
        policy = ColdBO(config())
        state = policy.new_state()
        for x in (0.2, 0.5, 0.8):
            policy.observe(state, policy._point([x], "sensitivity", "测试点"),
                           {"功率": 1.0 + x, "频率": 5.75 + x, "功率_fluc_rel": 0.02,
                            "频率_side_ratio": 0.03}, 1)
        entries = {item["key"]: item for item in policy.predict_point(state["records"], [0.5])}
        objective = entries["objective:功率"]
        self.assertEqual(objective["noise_source"], "likelihood")
        self.assertTrue(objective["alpha"] > 0)
        self.assertEqual(objective["training"], [1, 2, 3])
        report = next(item for item in policy.admission(state["records"]) if item["key"] == "objective:功率")
        self.assertEqual(report["values"], [[1, 1.2], [2, 1.5], [3, 1.8]])   # 入模读数按原量纲留着
        # 复测的点按组内方差估噪声，不再走边际似然
        state["records"][2]["x"] = [0.2]
        repeated = next(item for item in policy.predict_point(state["records"], [0.5])
                        if item["key"] == "objective:功率")
        self.assertEqual(repeated["noise_source"], "replicates")
        self.assertEqual(repeated["training"], [1, 2, 3])

    def test_the_slope_entry_points_are_available_on_request_only(self):
        policy = ColdBO(config())
        state = policy.new_state()
        for x in np.linspace(0.15, 0.95, 12):
            policy.observe(state, policy._point([float(x)], "sensitivity", "测试点"),
                           {"功率": 1.0 + x, "频率": 5.7 + 0.2 * x, "功率_fluc_rel": 0.02,
                            "频率_side_ratio": 0.03}, 1)
        plain = next(item for item in policy.predict_point(state["records"], [0.5])
                     if item["key"] == "auxiliary:频率")
        self.assertTrue(plain["slope_ready"])
        self.assertNotIn("slopes", plain)
        with_slope = next(item for item in policy.predict_point(state["records"], [0.5], with_slope=True)
                          if item["key"] == "auxiliary:频率")
        self.assertIn("slopes", with_slope)
        self.assertEqual(sorted(with_slope["slopes"]), ["Va"])
        self.assertTrue(all(abs(value) < 10 for value in with_slope["slopes"].values()))


class RecordAttemptTests(unittest.TestCase):
    """逐点记录与遥测：准入结论和预测跟着点走，跑的过程中就能看见，收尾时整份进归档。"""

    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)
        with self.session.begin() as db:
            db.add(Task(id="task", name="逐模型准入", cst_path="dummy.cst", config_json={}, status="running"))
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        ctx.enter_context(patch.object(task_bo, "SessionLocal", self.session))
        ctx.enter_context(patch.object(task_bo, "ARCHIVE_ROOT", Path(ctx.enter_context(TemporaryDirectory()))))
        self.policy = ColdBO(config())
        self.state = self.policy.new_state()

    def search_proposal(self):
        """跑完开局设计，拿到第一个搜索步的提案（第一点的频率诊断是异常主峰）。"""
        for attempt in range(len(self.policy.initial)):
            proposal = self.policy.propose(self.state)
            raw = {**READING, "功率_signal": power_signal(),
                   "频率_signal": (frequency_signal(peaks={"main": 6.4, "in_band": False, "masked": True,
                                                           "ambiguous": False}) if attempt == 0
                                   else frequency_signal())}
            self.policy.observe(self.state, proposal, raw, 1)
        return self.policy.propose(self.state)

    def test_the_point_carries_which_models_took_it_and_what_they_predicted(self):
        proposal = self.search_proposal()
        payload = task_bo._record_attempt("task", self.policy, self.state, proposal, {**READING}, 3.)
        self.assertIn("主目标·功率（GW） 入模 4/4 点", payload["telemetry"]["模型准入"])
        self.assertIn("约束·频率（GHz） 入模 3/4 点 · 排除 信号不可信 1", payload["telemetry"]["模型准入"])
        self.assertIn("功率 1.4 GW", payload["telemetry"]["模型预测"])
        self.assertIn("频率 5.8 GHz", payload["telemetry"]["模型预测"])
        with self.session() as db:
            archived = db.query(Individual).one().metrics_json["_bo"]
        self.assertEqual([item["key"] for item in archived["selection_audit"]["models"]],
                         [entry["key"] for entry in self.policy.model_plan()])
        frequency = next(item for item in archived["selection_audit"]["models"] if item["key"] == "constraint:频率")
        self.assertEqual((frequency["count"], frequency["total"]), (3, 4))
        self.assertEqual(frequency["excluded"][0]["cause"], "unreliable")
        self.assertEqual(frequency["training"], [2, 3, 4])
        # 预测来自该点被评估之前的模型：训练集里没有它自己
        self.assertNotIn(len(self.state["records"]) + 1, frequency["training"])

    def test_a_point_without_a_diagnosis_still_gets_the_model_lines(self):
        for attempt in range(len(self.policy.initial)):
            proposal = self.policy.propose(self.state)
            self.policy.observe(self.state, proposal, dict(READING), 1)
        payload = task_bo._record_attempt("task", self.policy, self.state, self.policy.propose(self.state),
                                          {**READING}, 3.)
        self.assertIn("主目标·功率（GW） 入模 4/4 点", payload["telemetry"]["模型准入"])
        self.assertNotIn("排除", payload["telemetry"]["模型准入"])
        self.assertIn("频率 5.8 GHz", payload["telemetry"]["模型预测"])

    def test_the_archive_keeps_the_whole_admission_report(self):
        self.policy.observe(self.state, self.search_proposal(), {**READING}, 3.)
        folder = Path(task_bo.ARCHIVE_ROOT) / "task"
        folder.mkdir(parents=True, exist_ok=True)
        task_bo._write_summary(folder, self.policy, self.state, "completed")
        written = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        reports = {item["key"]: item for item in written["models"]}
        self.assertEqual(set(reports), {entry["key"] for entry in self.policy.model_plan()})
        # 收尾时的准入结论是对全部五个点算的：第一点的异常主峰仍被频率模型排除在外
        self.assertEqual(reports["constraint:频率"]["total"], 5)
        self.assertEqual(reports["constraint:频率"]["training"], [2, 3, 4, 5])
        self.assertEqual([item["index"] for item in reports["constraint:频率"]["excluded"]], [1])
        self.assertEqual(reports["auxiliary:频率"]["used_by"], self.policy.frequency_used_by())
        self.assertEqual(reports["objective:功率"]["values"], [[1, 1.4], [2, 1.4], [3, 1.4], [4, 1.4], [5, 1.4]])
        self.assertNotIn("values", written["records"][-1]["selection_audit"]["models"][0])


if __name__ == "__main__":
    unittest.main()
