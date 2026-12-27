"""Review regressions for the GP report. Only synthetic observations are used."""
import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.bo_replay import gp_fixtures as gf
from tools.bo_replay import gp_report as gp


def observed(bundle):
    return gp.records_from_points(bundle["config"], bundle["points"], origin="fixture")[0]


class InputTests(unittest.TestCase):
    def test_stored_diagnostics_and_failed_status_survive_reconstruction(self):
        b = gf.late_settling()
        b["points"][0]["metrics"]["_bo"] = {"status": "interrupted"}
        b["points"][1]["metrics"][gf.POWER + "_signal"] = {"kind": "weak"}
        b["points"][2]["metrics"][gf.POWER + "_signal"] = {"kind": "weak"}
        b["points"][2]["curves"] = {}
        b["points"][3]["metrics"]["error"] = "failed"
        rows, meta = gp.records_from_points(b["config"], b["points"])
        self.assertEqual(rows[0]["status"], "interrupted")
        self.assertEqual(rows[3]["status"], "solve_error")
        self.assertEqual(meta["failures"], 2)
        self.assertEqual([gp.signal_of(r, gf.POWER)["kind"] for r in rows[1:3]], ["weak", "weak"])
        self.assertEqual(rows[1]["signal_source"][gf.POWER], "stored")
        self.assertIsNotNone(rows[1]["recomputed"][gf.POWER])
        entry = gp.bo_cold.ColdBO(b["config"]).admission(rows)[0]
        self.assertEqual(entry["training"], [2, 3])
        self.assertEqual([q["cause"] for q in entry["excluded"]], ["status", "status"])

    def test_worktree_predictions_include_the_actual_admission_and_replicates(self):
        b = gf.no_waveforms()
        b["points"][0]["metrics"][gf.POWER + "_signal"] = {"kind": "weak"}
        b["points"][0]["metrics"][gf.FREQ + "_signal"] = {
            "kind": "anomalous_peak", "peaks": {"ambiguous": True}}
        b["points"][2]["params"] = dict(b["points"][1]["params"])
        rows = observed(b)
        bo = gp.bo_cold.ColdBO(b["config"])
        ledger = {p["key"]: p for p in bo.predict_point(rows[:3], rows[3]["x"])}
        result = gp.version_rows(b["config"], rows, [4], labels=["worktree"])
        self.assertEqual(len(result), 2)
        for r in result:
            self.assertEqual(r["training"], [1, 2, 3] if r["model"].startswith("objective:") else [2, 3])
            for key in ("predicted", "noise_source", "sd", "alpha"):
                self.assertEqual(r[key], ledger[r["model"]][key])

    def test_same_generation_is_never_training_data(self):
        b = gf.no_waveforms()
        for i, point in enumerate(b["points"]):
            point.update(gen=1 + i // 2, ind=1 + i % 2)
        rows = observed(b)
        current = gp.model_rows(gp.bo_cold, b["config"], rows, [1, 2, 3, 4])
        versions = gp.version_rows(b["config"], rows, [1, 2, 3, 4], labels=["worktree"])
        for result in (current, versions):
            targets = [r for r in result if r["model"] == "objective:" + gf.POWER]
            self.assertEqual([r["training_count"] for r in targets], [0, 0, 2, 2])
            self.assertEqual(targets[2]["training"], targets[3]["training"])


class WindowTests(unittest.TestCase):
    def test_explicit_time_axis_can_be_recut_and_downsampled_preview_cannot(self):
        config = gf.config(freq_method="time_fft")
        curves = {gf.FREQ + "_time_curve": {**gf.time_curve(), "axis_unit": "ns"},
                  gf.POWER + "_curve": {**gf.time_curve(), "preview": True}}
        readings, _ = gp.extract_readings(config, curves, stable_start=2.0)
        self.assertAlmostEqual(readings[gf.FREQ], 0.4, delta=0.01)
        self.assertIsNone(readings[gf.POWER])

    def test_archived_fft_and_frequency_points_are_not_time_series(self):
        config = gf.config(freq_method="time_fft")
        config["targetsList"][2].update(extractMethod="freq_point", target_freq=3.5)
        curves = {gf.FREQ + "_curve": gf.spectrum(peaks=[(5.8, 1, 0.1)]),
                  gf.EFF + "_curve": {"x": list(range(15)), "y": list(range(15))}}
        with patch.object(gp.evaluator, "analyze_time_spectrum", wraps=gp.evaluator.analyze_time_spectrum) as fft, \
                patch.object(gp.evaluator, "get_time_domain_metric", wraps=gp.evaluator.get_time_domain_metric) as mean:
            readings, _ = gp.extract_readings(config, curves, stable_start=1.0)
        self.assertEqual((fft.call_count, mean.call_count), (0, 0))
        self.assertAlmostEqual(readings[gf.FREQ], 5.8, delta=0.03)
        self.assertAlmostEqual(readings[gf.EFF], 350)
        self.assertIsNone(readings[gf.POWER])

    def test_window_limit_counts_distinct_points_and_only_supported_windows(self):
        b = gf.late_settling()
        b["points"] = [deepcopy(b["points"][0]) for _ in range(13)]
        for p in b["points"]:
            p["metrics"][gf.POWER + "_signal"] = {"kind": "unknown"}
        c = b["config"]
        c["targetsList"].reverse()
        sample = gp.window_rows(c, observed(b), limit=12)
        points = {r["point"] for r in sample}
        self.assertEqual(len(points), 12)
        self.assertTrue({1, 13} <= points)
        for row in sample:
            if row["metric"] == gf.POWER and row["window"] in {"onset", "steady"}:
                self.assertIsNone(row["mean"])
                self.assertFalse(row["eligible"])
                self.assertTrue(row["unavailable_reason"])
            if row["metric"] == gf.FREQ:
                self.assertFalse(row["eligible"])

    def test_missing_or_different_truth_cannot_form_a_pair(self):
        rows = [dict(task="t", point=3, model="a", observed=i, version=i, predicted=9) for i in (1, 2)]
        self.assertEqual(gp.mark_comparable(rows, [1, 2]), 0)

    def test_switch_grid_scores_each_frequency_once_and_keeps_truth_fixed(self):
        b = gf.no_waveforms()
        records = observed(b)
        full = deepcopy(records)
        full[3]["objective"] = 123.4
        with patch.object(gp, "window_records", side_effect=lambda c, r, w: full if w == "full" else r):
            rows, _ = gp.switch_rows(b["config"], records, [4])
        freq = [row for row in rows if row["outcome"] == "frequency_error"]
        self.assertEqual(len(freq), 16)
        self.assertEqual({r["scored"] for r in freq}, {1})
        self.assertEqual({tuple(r["points"]) for r in freq}, {(4,)})
        self.assertEqual(len({r["mae"] for r in rows if r["outcome"] == "objective_error"}), 1)

    def test_factor_coding_reconstructs_balanced_tables_only(self):
        for fn in (lambda a, b: 1, lambda a, b: a, lambda a, b: a * b):
            cells = {gp.cell_key({"confidence": a, "power": b}): fn(a, b)
                     for a in [0, 1] for b in [0, 1]}
            eff = gp.effects_of(cells)
            self.assertEqual(eff["residual_max"], 0)
        self.assertEqual(eff["interaction_contrasts"]["confidence x power"], 0.5)
        cells.popitem()
        partial = gp.effects_of(cells)
        self.assertIsNone(partial["residual_max"])
        self.assertIsNone(partial["main_effects"]["confidence"]["value"])
        self.assertIsNone(partial["interactions"]["confidence x power"]["value"])


def domain_bundle(task, project, powers, coords, *, unit="MW", origin="fixture", low=25):
    config = gf.config(power_unit=unit, power_min=0, project=project)
    config["paramsList"][0]["min"] = low
    points = []
    for c, p in zip(coords, powers):
        name = config["targetsList"][0]["name"]
        points.append(gf.point({"anode_r": c, "slot_angle": 7.0},
                               metrics={name: p, name + "_fluc_rel": 0.1, gf.FREQ: 5.8,
                                        gf.FREQ + "_side_ratio": 0.1}))
    b = dict(config=config, task=task, cst_path=config["cstPath"], origin=origin, points=points)
    records = gp.records_from_points(config, points, origin=origin)[0]
    models = gp.model_rows(gp.bo_cold, config, records, [len(points)])
    holdout = gp.holdout_row(config, records, bundle=b)
    return gp.cross_payload(b, records, {"models": models, "holdout": holdout})


class ProjectTests(unittest.TestCase):
    def test_project_holdout_excludes_duplicate_designs_and_aligns_units(self):
        items = {
            "a1": domain_bundle("a1", "A_12cavity", [1, 1, 1], [25, 26, 27]),
            "a2": domain_bundle("a2", "A_12cavity", [7, 7], [28, 29]),
            "b": domain_bundle("b", "B_12cavity", [0.001] * 5, [27, 28, 30, 30, 31], unit="GW", low=24),
            "live": domain_bundle("live", "C_12cavity", [9, 9], [28.2, 28.3], origin="live_db"),
        }
        row = next(row for row in gp.cross_domain(items) if row["task"] == "a1")
        self.assertEqual(row["pool_points"], 2)
        self.assertEqual(json.loads(row["pool_from"]), [{"task": "b", "points": 2}])
        self.assertEqual(row["holdout_points"], 1)
        self.assertEqual(row["holdout_error"], 0)
        self.assertEqual(row["in_domain_error"], 0)


if __name__ == "__main__":
    unittest.main()
