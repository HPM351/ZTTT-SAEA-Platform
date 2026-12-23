"""仅用合成夹具检查 GP 回放、窗口与缓存，无需历史数据库或 Git 对象。"""
from __future__ import annotations

import math
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.bo_replay import gp_fixtures as gf
from tools.bo_replay import gp_report as gp


class CacheTests(unittest.TestCase):
    def test_build_preserves_legacy_and_reuses_only_identical_inputs(self):
        bundle = gf.no_waveforms()
        bundle.update(origin="fixture", points=bundle["points"][:1])
        with tempfile.TemporaryDirectory() as out, redirect_stdout(StringIO()), \
                patch.object(gp, "fixture_bundles", return_value=[bundle]), \
                patch.object(gp, "bundle_payload", wraps=gp.bundle_payload) as compute:
            legacy = gp.write_cache(out, bundle["task"], {"points": ["旧批次"]})
            old_bytes = legacy.read_bytes()
            args = dict(out=out, positions=1, with_versions=False)
            original = gp.build(**args)
            reused = gp.build(**args)
            self.assertEqual(original["cache_labels"], {"computed": 1})
            self.assertEqual(reused["cache_labels"], {"hit": 1})
            self.assertEqual(original["points"], reused["points"])
            self.assertEqual(compute.call_count, 1)
            bundle["config"]["env"]["stableTime"] += 1
            self.assertEqual(gp.build(**args)["cache_labels"], {"computed": 1})
            bundle["config"]["env"]["stableTime"] -= 1
            self.assertEqual(gp.build(**args)["cache_labels"], {"hit": 1})
            self.assertEqual(compute.call_count, 2)
            self.assertEqual(legacy.read_bytes(), old_bytes)

    def test_same_length_changed_curve_reading_or_config_rejects_cache(self):
        bundle = gf.late_settling()
        records, _ = gp.records_from_points(bundle["config"], bundle["points"][:1])
        args = dict(positions=1, window_points=1, with_switches=False, with_windows=True,
                    with_versions=False, seed=0, records=records, config=bundle["config"])
        saved = {"compute": gp.compute_of(**args)}
        self.assertEqual(gp.cache_label(saved, gp.compute_of(**args))[0], "hit")
        for mutation in ("curve", "reading", "config"):
            changed = deepcopy(args)
            record = changed["records"][0]
            if mutation == "curve":
                record["curves"][gf.POWER + "_curve"]["y"][0] += 1
            elif mutation == "reading":
                record["readings"][gf.FREQ] += 0.01
            else:
                changed["config"]["env"]["stableTime"] += 1
            with self.subTest(mutation=mutation):
                self.assertEqual(gp.cache_label(saved, gp.compute_of(**changed))[0], "recomputed")

    def test_changed_options_and_missing_identity_never_hit(self):
        requested = gp.compute_of(positions=1, window_points=1, with_switches=False,
                                  with_windows=True, with_versions=False, seed=0, records=[])
        self.assertEqual(gp.cache_label({}, requested)[0], "recomputed")
        for key in ("positions", "window_points", "switches", "windows", "versions", "seed"):
            value = requested[key]
            changed = {**requested, key: not value if isinstance(value, bool) else value + 1}
            with self.subTest(key=key):
                self.assertEqual(gp.cache_label({"compute": changed}, requested)[0], "recomputed")


class WindowAndMetricTests(unittest.TestCase):
    def test_fixture_unit_tables_and_determinism(self):
        self.assertEqual(gf.POWER_UNITS, gp.bo_cold.UNIT_SCALES["power"])
        self.assertEqual(gf.FREQUENCY_UNITS, gp.bo_cold.UNIT_SCALES["frequency"])
        self.assertEqual(gf.EFFICIENCY_UNITS, gp.bo_cold.UNIT_SCALES["efficiency"])
        self.assertEqual(gf.anomalous_peak(), gf.anomalous_peak())

    def test_missing_and_solver_failure_are_not_measurements(self):
        bundle = gf.no_waveforms()
        points = [{"params": bundle["points"][0]["params"], "metrics": {}},
                  {"params": bundle["points"][1]["params"], "error": "solver failed"}]
        rows, meta = gp.records_from_points(bundle["config"], points, origin="fixture")
        self.assertEqual([row["status"] for row in rows], ["unavailable", "solve_error"])
        self.assertEqual(meta["readings"], 0)
        self.assertEqual(gp.window_rows(bundle["config"], rows), [])

    def test_time_window_changes_power_but_not_spectrum_peak(self):
        bundle = gf.late_settling()
        config = bundle["config"]
        records, _ = gp.records_from_points(config, bundle["points"][:1], origin="fixture")
        rows = gp.window_rows(config, records)
        means = {(row["metric"], row["window"]): row["mean"] for row in rows}
        self.assertNotAlmostEqual(means[gf.POWER, "full"], means[gf.POWER, "user"])
        peak = means[gf.FREQ, "user"]
        self.assertGreater(peak, 0)
        for window in gp.WINDOW_RULES:
            self.assertEqual(peak, means[gf.FREQ, window])

    def test_point_selection_and_prefix_exclude_current_and_future(self):
        bundle = gf.no_waveforms()
        config = bundle["config"]
        records, _ = gp.records_from_points(config, bundle["points"], origin="fixture")
        self.assertEqual(gp.pick_positions(records, 2), [1, 3])
        bo = gp.bo_cold.ColdBO(config)
        with patch.object(gp, "policy_bo", return_value=bo), \
                patch.object(bo, "_admission_rows", wraps=bo._admission_rows) as admit:
            rows = gp.model_rows(gp.bo_cold, config, records, [1, 3],
                                 keys=["objective:" + gf.POWER])
        self.assertEqual([call.args[0] for call in admit.call_args_list], [[], records[:2]])
        self.assertIsNone(rows[0]["predicted"])
        self.assertEqual(rows[1]["total"], 2)
        self.assertTrue(gp.unit_check(bundle, records)["passed"])

    def test_accuracy_separates_tasks_and_counts_failed_predictions(self):
        base = dict(task="a", version="worktree", model="power", metric=gf.POWER, unit="MW")
        rows = [dict(base, observed=1, predicted=2, covered=True),
                dict(base, observed=5, predicted=2, covered=False),
                dict(base, observed=1, predicted=None, reason="无历史"),
                dict(base, task="b", observed=20, predicted=20)]
        a, b = gp.accuracy(rows)
        self.assertEqual((a["scored"], a["failed"], a["unit"]), (2, 1, "MW"))
        self.assertEqual(a["reasons"], {"无历史": 1})
        self.assertEqual(a["mae"], 2)
        self.assertAlmostEqual(a["rmse"], math.sqrt(5))
        self.assertEqual(a["coverage"], 0.5)
        self.assertEqual(b["mae"], 0)

    def test_shared_points_need_predictions_from_every_version(self):
        rows = [dict(task="a", model="power", point=point, observed=1, version=version,
                     predicted=None if point == 2 and version == "old" else 1)
                for point in [1, 2] for version in ["old", "new"]]
        self.assertEqual(gp.mark_comparable(rows, ["old", "new"]), 2)
        self.assertEqual([row["comparable"] for row in rows], [True, True, False, False])

    def test_factorial_effects_count_only_available_pairs(self):
        cells = {gp.cell_key({"confidence": a, "power": b}): 2 * a + b + 3 * a * b
                 for a in [0, 1] for b in [0, 1]}
        effects = gp.effects_of(cells)
        self.assertEqual(effects["main_effects"]["confidence"], {"value": 3.5, "pairs": 2})
        self.assertEqual(effects["interactions"]["confidence x power"], {"value": 3, "corners": 1})
        self.assertIsNone(effects["main_effects"]["outlier"]["value"])


if __name__ == "__main__":
    unittest.main()
