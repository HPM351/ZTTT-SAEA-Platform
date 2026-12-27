import math
import importlib.util
import sys
import types
import unittest

import numpy as np

if importlib.util.find_spec("scipy") is None:
    scipy_stub = types.ModuleType("scipy")
    signal_stub = types.ModuleType("scipy.signal")

    def _find_peaks(values, height=None, **_kwargs):
        values = np.asarray(values)
        minimum = -math.inf if height is None else float(height)
        peaks = [
            index
            for index in range(1, len(values) - 1)
            if values[index] > values[index - 1]
            and values[index] > values[index + 1]
            and values[index] >= minimum
        ]
        return np.asarray(peaks, dtype=int), {}

    signal_stub.find_peaks = _find_peaks
    scipy_stub.signal = signal_stub
    sys.modules["scipy"] = scipy_stub
    sys.modules["scipy.signal"] = signal_stub

from engine.evaluator import (
    analyze_spectrum,
    calc_score,
    score_and_validity,
    extract_bandwidth,
    extract_freq_extremum,
    extract_freq_point,
    get_time_domain_metric,
)


class _FakeItem:
    def __init__(self, x, y):
        self._x = x
        self._y = y

    def get_xdata(self):
        return self._x

    def get_ydata(self):
        return self._y


class _Fake3D:
    def __init__(self, item):
        self._item = item

    def get_result_item(self, _path):
        return self._item


class _FakeResults:
    def __init__(self, x=None, y=None, item=True):
        self._item = _FakeItem(x, y) if item else None

    def get_3d(self):
        return _Fake3D(self._item)


class CalcScoreTests(unittest.TestCase):
    def test_measured_low_score_is_distinct_from_solver_failure(self):
        targets = [{"name": "value", "mode": "maximize", "reference_scale": 1}]
        self.assertEqual(score_and_validity({"error": "offline"}, targets, "BO"), (-50000, False))
        self.assertEqual(score_and_validity({"value": None}, targets, "BO"), (-50000, False))
        score, valid = score_and_validity({"value": -20000}, targets, "BO")
        self.assertLess(score, -1e6)
        self.assertTrue(valid)

    def test_fatal_simulation_error_uses_algorithm_specific_sentinel(self):
        targets = [{"name": "power", "mode": "maximize"}]
        self.assertEqual(calc_score({"error": "solver failed"}, targets, "SAEA-GA"), -1e7)
        self.assertEqual(calc_score({"error": "solver failed"}, targets, "PSO"), -1e7)
        self.assertEqual(calc_score({"error": "solver failed"}, targets, "BO"), -50000.0)

    def test_empty_and_display_only_targets_do_not_change_score(self):
        self.assertEqual(calc_score({}, [], "SAEA-GA"), 0.0)
        targets = [{"name": "preview", "mode": "display_only", "weight": 999}]
        self.assertEqual(calc_score({}, targets, "SAEA-GA"), 0.0)

    def test_basic_modes_aggregate_exactly(self):
        metrics = {"max": 2.0, "min": 1.0, "target": 10.05}
        targets = [
            {"name": "max", "mode": "maximize", "reference_scale": 4.0, "weight": 3.0},
            {"name": "min", "mode": "minimize", "reference_scale": 4.0, "weight": 2.0},
            {
                "name": "target",
                "mode": "target",
                "reference_scale": 2.0,
                "weight": 4.0,
                "target_val": 10.0,
                "tolerance": 0.1,
            },
        ]
        # 1.5 + 1.5 + 4.0, then the global x100 terrain multiplier.
        self.assertAlmostEqual(calc_score(metrics, targets), 700.0, places=6)

    def test_target_outside_tolerance_uses_continuous_base_formula(self):
        target = {
            "name": "frequency",
            "mode": "target",
            "reference_scale": 1.0,
            "weight": 2.0,
            "target_val": 3.0,
            "tolerance": 0.1,
        }
        # diff=0.4 -> [1 - (0.4-0.1)/1] * 2 = 1.4, then x100.
        self.assertAlmostEqual(calc_score({"frequency": 3.4}, [target]), 140.0, places=6)

    def test_hard_min_max_and_target_constraints_eliminate_ga_and_pso(self):
        cases = [
            ({"x": 0.9}, {"name": "x", "mode": "maximize", "constraints": {"enable": True, "min": 1.0}}),
            ({"x": 2.1}, {"name": "x", "mode": "minimize", "constraints": {"enable": True, "max": 2.0}}),
            (
                {"x": 3.31},
                {
                    "name": "x",
                    "mode": "target",
                    "target_val": 3.0,
                    "tolerance": 0.05,
                    "constraints": {"enable": True, "max_diff": 0.3},
                },
            ),
        ]
        for algo in ("SAEA-GA", "PSO"):
            for metrics, target in cases:
                with self.subTest(algo=algo, target=target):
                    self.assertEqual(calc_score(metrics, [target], algo), -1e7)

    def test_exact_hard_boundaries_are_valid(self):
        min_target = {
            "name": "x",
            "mode": "maximize",
            "reference_scale": 1.0,
            "constraints": {"enable": True, "min": 1.0},
        }
        target_target = {
            "name": "f",
            "mode": "target",
            "reference_scale": 1.0,
            "target_val": 3.0,
            "tolerance": 0.0,
            "constraints": {"enable": True, "max_diff": 0.3},
        }
        self.assertAlmostEqual(calc_score({"x": 1.0}, [min_target]), 100.0, places=6)
        self.assertNotEqual(calc_score({"f": 3.3}, [target_target]), -1e7)

    def test_closed_frequency_and_wave_boundaries_are_unit_invariant(self):
        for unit in (1., 1e9):
            target = dict(name="F", mode="target", extractMethod="freq_peak", target_val=5.8 * unit,
                          tolerance=.1 * unit, constraints=dict(enable=True, max_diff=.1 * unit,
                                                                max_side_ratio=10, max_side_ratio_B=10))
            for algo in ("SAEA-GA", "PSO", "BO"):
                at_edge = {"F": 5.9 * unit, "F_side_ratio": .1 + 1e-17}
                self.assertTrue(score_and_validity(at_edge, [target], algo)[1])
                for outside in (dict(F=5.90000001 * unit), dict(F_side_ratio=.10000001)):
                    self.assertFalse(score_and_validity({**at_edge, **outside}, [target], algo)[1])
                wave = dict(name="P", mode="maximize", constraints=dict(enable=True, max_fluc=10))
                raw = {"P": 1., "P_fluc_rel": .1 + .2}
                self.assertTrue(score_and_validity(raw, [wave], algo)[1])
                self.assertFalse(score_and_validity(dict(raw, P_fluc_rel=.300001), [wave], algo)[1])

    def test_non_frequency_point_does_not_require_an_old_extremum_marker(self):
        target = dict(name="P", mode="maximize", extractMethod="time_mean", require_extremum=True,
                      constraints=dict(enable=True, max_fluc=10))
        for algo in ("SAEA-GA", "PSO", "BO"):
            valid = score_and_validity({"P":2., "P_fluc_rel":.01}, [target], algo)[1]
            self.assertTrue(valid)

    def test_bo_penalty_is_continuous_at_hard_boundary(self):
        target = {
            "name": "x",
            "mode": "maximize",
            "reference_scale": 10.0,
            "constraints": {"enable": True, "min": 10.0},
        }
        at_boundary = calc_score({"x": 10.0}, [target], "BO")
        just_outside = calc_score({"x": 9.999999}, [target], "BO")
        self.assertAlmostEqual(at_boundary, 100.0, places=6)
        self.assertLess(just_outside, at_boundary)
        self.assertLess(abs(at_boundary - just_outside), 0.01)

    def test_freq_peak_failure_and_zero_bandwidth_are_dead(self):
        peak = {"name": "f", "mode": "target", "extractMethod": "freq_peak"}
        self.assertEqual(calc_score({"f": -1}, [peak], "SAEA-GA"), -1e7)
        self.assertEqual(calc_score({"f": -1}, [peak], "BO"), -50000.0)
        for mode in ("maximize", "minimize", "target"):
            bandwidth = {"name": "bw", "mode": mode, "extractMethod": "bandwidth"}
            with self.subTest(mode=mode):
                self.assertEqual(calc_score({"bw": 0}, [bandwidth], "SAEA-GA"), -1e7)
                self.assertEqual(calc_score({"bw": 0}, [bandwidth], "BO"), -50000.0)

    def test_relative_fluctuation_soft_penalty(self):
        target = {
            "name": "power",
            "mode": "maximize",
            "reference_scale": 1.0,
            "weight": 10.0,
            "constraints": {"enable": True, "max_fluc": 10.0, "fluc_type": "relative"},
        }
        # A=.1, B=.3, actual=.2 -> 47.5% reduction; 10 * .525 * 100.
        score = calc_score({"power": 1.0, "power_fluc_rel": 0.2}, [target])
        self.assertAlmostEqual(score, 525.0, places=5)

    def test_absolute_fluctuation_uses_absolute_metric(self):
        target = {
            "name": "power",
            "mode": "maximize",
            "reference_scale": 1.0,
            "weight": 10.0,
            "constraints": {"enable": True, "max_fluc": 2.0, "fluc_type": "absolute"},
        }
        score = calc_score({"power": 1.0, "power_fluc_abs": 4.0}, [target])
        self.assertAlmostEqual(score, 525.0, places=5)

    def test_fluctuation_above_hard_threshold_is_dead(self):
        target = {
            "name": "power",
            "mode": "maximize",
            "reference_scale": 1.0,
            "constraints": {"enable": True, "max_fluc": 10.0},
        }
        metrics = {"power": 1.0, "power_fluc_rel": 0.31}
        self.assertEqual(calc_score(metrics, [target], "SAEA-GA"), -1e7)
        self.assertTrue(math.isfinite(calc_score(metrics, [target], "BO")))

    def test_side_ratio_default_hard_threshold_is_three_times_soft_threshold(self):
        target = {
            "name": "frequency",
            "mode": "maximize",
            "reference_scale": 1.0,
            "weight": 10.0,
            "constraints": {"enable": True, "max_side_ratio": 10.0},
        }
        # A=.1, default B=.3, actual=.2 -> 25% reduction.
        score = calc_score({"frequency": 1.0, "frequency_side_ratio": 0.2}, [target])
        self.assertAlmostEqual(score, 750.0, places=5)

    def test_side_ratio_accepts_explicit_hard_threshold(self):
        target = {
            "name": "frequency",
            "mode": "maximize",
            "reference_scale": 1.0,
            "weight": 10.0,
            "constraints": {
                "enable": True,
                "max_side_ratio": 10.0,
                "max_side_ratio_B": 40.0,
            },
        }
        # A=.1, B=.4, actual=.25 -> 25% reduction.
        score = calc_score({"frequency": 1.0, "frequency_side_ratio": 0.25}, [target])
        self.assertAlmostEqual(score, 750.0, places=5)

    def test_null_side_ratio_threshold_falls_back_to_ten_percent(self):
        target = {
            "name": "frequency",
            "mode": "maximize",
            "reference_scale": 1.0,
            "weight": 10.0,
            "constraints": {"enable": True, "max_side_ratio": None},
        }
        score = calc_score({"frequency": 1.0, "frequency_side_ratio": 0.2}, [target])
        self.assertAlmostEqual(score, 750.0, places=5)

    def test_side_ratio_above_hard_threshold_is_dead(self):
        target = {
            "name": "frequency",
            "mode": "maximize",
            "reference_scale": 1.0,
            "constraints": {"enable": True, "max_side_ratio": 10.0},
        }
        self.assertEqual(
            calc_score({"frequency": 1.0, "frequency_side_ratio": 0.31}, [target], "PSO"),
            -1e7,
        )

    def test_required_extremum_applies_eighty_percent_soft_penalty(self):
        target = {
            "name": "s11",
            "mode": "minimize",
            "extractMethod": "freq_point",
            "reference_scale": 10.0,
            "weight": 1.0,
            "require_extremum": True,
            "constraints": {"enable": True},
        }
        metrics = {"s11": 0.0, "s11_is_extremum": 0.0}
        self.assertAlmostEqual(calc_score(metrics, [target]), 20.0, places=6)

    def test_disabled_constraints_do_not_apply_quality_or_hard_penalties(self):
        target = {
            "name": "x",
            "mode": "maximize",
            "reference_scale": 1.0,
            "constraints": {"enable": False, "min": 100, "max_fluc": 1, "max_side_ratio": 1},
        }
        metrics = {"x": 1.0, "x_fluc_rel": 10.0, "x_side_ratio": 10.0}
        self.assertAlmostEqual(calc_score(metrics, [target]), 100.0, places=6)

    def test_null_constraints_are_treated_as_disabled(self):
        target = {"name": "x", "mode": "maximize", "reference_scale": 1.0, "constraints": None}
        self.assertAlmostEqual(calc_score({"x": 1.0}, [target]), 100.0, places=6)

    def test_null_targets_are_treated_as_an_empty_objective_set(self):
        self.assertEqual(calc_score({}, None), 0.0)

    def test_missing_metric_and_malformed_target_data_fail_closed(self):
        target = {"name": "x", "mode": "maximize", "reference_scale": 1.0}
        self.assertEqual(calc_score({}, [target], "SAEA-GA"), -1e7)
        self.assertEqual(calc_score({"x": None}, [target], "SAEA-GA"), -1e7)
        self.assertEqual(calc_score({"x": 1.0}, "not-a-list", "BO"), -50000.0)
        self.assertEqual(calc_score({"x": 1.0}, [None], "SAEA-GA"), -1e7)

    def test_numeric_strings_are_parsed_but_invalid_numeric_configuration_fails_closed(self):
        valid = {
            "name": "x",
            "mode": "maximize",
            "reference_scale": "2",
            "weight": "3",
        }
        self.assertAlmostEqual(calc_score({"x": "1"}, [valid]), 150.0, places=6)

        invalid_cases = [
            ({"name": "x", "mode": "maximize", "reference_scale": 0.0}, {"x": 1.0}),
            ({"name": "x", "mode": "maximize", "reference_scale": 1.0, "weight": -1.0}, {"x": 1.0}),
            ({"name": "x", "mode": "unknown"}, {"x": 1.0}),
            ({"name": "x", "mode": "maximize", "constraints": {"enable": "yes"}}, {"x": 1.0}),
            (
                {
                    "name": "x",
                    "mode": "maximize",
                    "constraints": {"enable": True, "max_fluc": 10.0, "fluc_type": "mystery"},
                },
                {"x": 1.0, "x_fluc_rel": 0.1},
            ),
            (
                {"name": "x", "mode": "maximize", "constraints": {"enable": True, "min": 2.0, "max": 1.0}},
                {"x": 1.5},
            ),
            (
                {
                    "name": "x",
                    "mode": "target",
                    "target_val": 1.0,
                    "tolerance": 0.2,
                    "constraints": {"enable": True, "max_diff": 0.1},
                },
                {"x": 1.0},
            ),
            (
                {
                    "name": "x",
                    "mode": "maximize",
                    "constraints": {"enable": True, "max_side_ratio": 20.0, "max_side_ratio_B": 10.0},
                },
                {"x": 1.0, "x_side_ratio": 0.15},
            ),
        ]
        for target, metrics in invalid_cases:
            with self.subTest(target=target):
                self.assertEqual(calc_score(metrics, [target], "SAEA-GA"), -1e7)

    def test_soft_penalty_never_improves_an_already_negative_score(self):
        target = {
            "name": "x",
            "mode": "maximize",
            "reference_scale": 1.0,
            "weight": 10.0,
            "constraints": {"enable": True, "max_fluc": 10.0, "fluc_type": "relative"},
        }
        unpenalized = calc_score({"x": -1.0, "x_fluc_rel": 0.0}, [target])
        penalized = calc_score({"x": -1.0, "x_fluc_rel": 0.2}, [target])
        self.assertLess(penalized, unpenalized)

    def test_negative_quality_metrics_fail_closed(self):
        fluctuation = {
            "name": "x",
            "mode": "maximize",
            "constraints": {"enable": True, "max_fluc": 10.0},
        }
        side_ratio = {
            "name": "x",
            "mode": "maximize",
            "constraints": {"enable": True, "max_side_ratio": 10.0},
        }
        self.assertEqual(calc_score({"x": 1.0, "x_fluc_rel": -0.1}, [fluctuation]), -1e7)
        self.assertEqual(calc_score({"x": 1.0, "x_side_ratio": -0.1}, [side_ratio]), -1e7)

    def test_bo_dead_zone_score_matches_base_minus_depth_penalty(self):
        target = {
            "name": "x",
            "mode": "maximize",
            "reference_scale": 10.0,
            "constraints": {"enable": True, "min": 10.0},
        }
        base = 9.0 / 10.0
        depth = (10.0 - 9.0) / 10.0
        expected = (base - 500.0 * depth) * 100.0
        self.assertAlmostEqual(calc_score({"x": 9.0}, [target], "BO"), expected, places=6)

    def test_zero_scale_and_zero_constraint_reference_remain_finite(self):
        zero_scale = {"name": "x", "mode": "maximize", "reference_scale": 0.0}
        zero_min = {
            "name": "x",
            "mode": "maximize",
            "reference_scale": 1.0,
            "constraints": {"enable": True, "min": 0.0},
        }
        self.assertEqual(calc_score({"x": 1.0}, [zero_scale]), -1e7)
        self.assertTrue(math.isfinite(calc_score({"x": -1.0}, [zero_min], "BO")))

    def test_non_finite_metric_never_escapes_as_non_finite_score(self):
        target = {"name": "x", "mode": "maximize", "reference_scale": 1.0}
        self.assertEqual(calc_score({"x": float("nan")}, [target], "SAEA-GA"), -1e7)
        self.assertEqual(calc_score({"x": float("inf")}, [target], "BO"), -50000.0)


class ExtractionTests(unittest.TestCase):
    pass

    def test_time_domain_metric_uses_only_stable_window(self):
        x = np.arange(0.0, 20.0)
        y = np.concatenate([np.full(9, 99.0), np.arange(11.0)])
        result = get_time_domain_metric(_FakeResults(x, y), "path", stable_start=8.0)
        stable = y[x > 8.0]
        expected_mean = float(np.mean(stable))
        expected_deviation = float(np.max(np.abs(stable - expected_mean)))
        self.assertTrue(result["valid"])
        self.assertAlmostEqual(result["mean"], expected_mean)
        self.assertAlmostEqual(result["fluc_abs"], expected_deviation)
        self.assertAlmostEqual(result["fluc_rel"], expected_deviation / abs(expected_mean))

    def test_time_domain_metric_rejects_too_short_stable_window(self):
        result = get_time_domain_metric(_FakeResults([0, 1, 2], [1, 2, 3]), "path", stable_start=1)
        self.assertFalse(result["valid"])
        self.assertEqual(result["mean"], 0.0)

    def test_spectrum_finds_main_peak_and_side_ratio_outside_blind_band(self):
        result = _FakeResults([1, 2, 3, 4, 5], [0, 10, 0, 2, 0])
        main, side_ratio, curve = analyze_spectrum(result, "path", target_freq=2.0, gap_blind=0.5)
        self.assertEqual(main, 2)
        self.assertAlmostEqual(side_ratio, 0.2)
        self.assertEqual(curve["x"], [1, 2, 3, 4, 5])

    def test_spectrum_returns_failure_sentinel_for_zero_signal(self):
        main, side_ratio, curve = analyze_spectrum(_FakeResults([1, 2, 3], [0, 0, 0]), "path")
        self.assertEqual(main, -1)
        self.assertIsNone(side_ratio)
        self.assertIsNotNone(curve)

    def test_extremum_extracts_minimum_and_maximum(self):
        result = _FakeResults([1, 2, 3], [5, -2, 4])
        minimum = extract_freq_extremum(result, "path", "min")
        maximum = extract_freq_extremum(result, "path", "max")
        self.assertTrue(minimum["valid"])
        self.assertEqual((minimum["freq"], minimum["value"]), (2.0, -2.0))
        self.assertEqual((maximum["freq"], maximum["value"]), (1.0, 5.0))

    def test_bandwidth_selects_longest_contiguous_band(self):
        result = _FakeResults([0, 1, 2, 3, 4, 5, 6], [-5, -12, -13, -5, -11, -12, -13])
        band = extract_bandwidth(result, "path", threshold=-10.0, compare="less")
        self.assertTrue(band["valid"])
        self.assertEqual(band["value"], 2.0)
        self.assertEqual((band["start_freq"], band["end_freq"], band["center_freq"]), (4.0, 6.0, 5.0))

    def test_frequency_point_supports_interpolation_and_nearest_sample(self):
        result = _FakeResults([1.0, 2.0, 3.0], [10.0, 20.0, 40.0])
        interpolated = extract_freq_point(result, "path", 2.5, interp=True)
        nearest = extract_freq_point(result, "path", 2.6, interp=False)
        self.assertEqual((interpolated["value"], interpolated["actual_freq"]), (30.0, 2.5))
        self.assertEqual((nearest["value"], nearest["actual_freq"]), (40.0, 3.0))

    def test_extractors_fail_closed_when_result_item_is_missing(self):
        missing = _FakeResults(item=False)
        self.assertFalse(get_time_domain_metric(missing, "path", 0.0)["valid"])
        self.assertFalse(extract_freq_extremum(missing, "path")["valid"])
        self.assertFalse(extract_bandwidth(missing, "path", -10.0)["valid"])
        self.assertFalse(extract_freq_point(missing, "path", 2.0)["valid"])


if __name__ == "__main__":
    unittest.main()
