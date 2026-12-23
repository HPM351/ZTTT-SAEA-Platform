"""首次可行前的约束比较、候选覆盖、进带重试和停滞状态。只用合成读数。"""
import copy
import json
import unittest
from unittest.mock import patch

import numpy as np

from engine.bo_cold import ColdBO, Limit


def policy(factor=1, absolute=False, maximum=10, span=1, window=0.2):
    return ColdBO({
        "paramsList": [{"name": n, "val": span / 2, "min": 0, "max": span, "opt": True} for n in ("a", "b")],
        "targetsList": [
            {"name": "P", "mode": "maximize", "path": "value",
             "constraints": {"enable": True, "min": 500 * factor,
                             "fluc_type": "absolute" if absolute else "relative", "max_fluc": maximum}},
            {"name": "F", "mode": "target", "path": "signal", "extractMethod": "freq_peak",
             "target_val": 5.8, "tolerance": 0.1,
             "constraints": {"enable": True, "max_side_ratio": 10, "max_diff": window}},
        ],
        "algo": {"type": "BO-COLD", "nGen": 24, "bo": {
            "seed": 4, "parameterDecimals": 2, "band": {"pullIn": True, "rescue": False},
            "trust": {"challengers": True}, "lock": {"enabled": False}}},
    })


def result(power=600, freq=5.8, fluc=0.06, side=0.05):
    return {"P": power, "P_fluc_rel": fluc, "F": freq, "F_side_ratio": side}


def observe(p, state, raw, location=0.5, **meta):
    return p.observe(state, p._point([location, location], "search", "test", **meta), raw, 1)


class FirstFeasibleTests(unittest.TestCase):
    def test_miss_counted_once_only_if_the_main_peak_is_in_the_side_statistic(self):
        p = policy(window=None)
        rec = observe(p, p.new_state(), result(freq=5.69, side=1))
        self.assertAlmostEqual(rec["progress"]["distance"], .05)
        self.assertEqual(rec["progress"]["blocked"], ["F", "F_side_ratio"])
        self.assertEqual(rec["progress"]["linked_side_ratios"], ["F_side_ratio"])
        self.assertFalse(rec["feasible"])
        # 更宽的杂模统计窗口包含该主峰，读数 100% 代表另一个等高峰，必须独立计入。
        wider = policy(window=.2)
        rec = observe(wider, wider.new_state(), result(freq=5.69, side=1))
        self.assertAlmostEqual(rec["progress"]["distance"], 9.05)
        self.assertNotIn("linked_side_ratios", rec["progress"])
        rec = observe(p, p.new_state(), result(freq=5.9, side=1))
        self.assertEqual(rec["progress"]["blocked"], ["F_side_ratio"])
        self.assertFalse(rec["feasible"])
        self.assertTrue(p.assess(result(freq=5.9))["feasible"])
        self.assertFalse(p.assess(result(freq=5.900001))["feasible"])

    def test_coarse_grid_samples_other_region_and_audits_only_contributing_origins(self):
        p = policy(span=.06)
        state = p.new_state()
        observe(p, state, result(freq=5.69), 1 / 6)
        observe(p, state, result(power=450), 5 / 6)
        origins = []
        pool, _, _ = p._candidate_pool(state, near_indices=origins)
        self.assertIn(2, origins)
        self.assertTrue(any(np.min(x) >= 4 / 6 for x in pool))
        self.assertTrue(all(np.max(np.abs(x - 5 / 6)) <= 1 / 6 + 1e-12
                            for x in pool if np.min(x) >= 4 / 6))

    def test_full_restart_can_find_an_unsampled_last_grid_point(self):
        p = policy(span=.09)
        state = p.new_state()
        state["restart"] = True
        for a in range(10):
            for b in range(10):
                if (a, b) != (9, 9):
                    p.observe(state, p._point([a / 9, b / 9], "sensitivity", "test"), result(freq=5.6), 1)
        with patch("engine.bo_cold.qmc.Sobol") as sampler:
            sampler.return_value.random_base2.return_value = np.zeros((512, 2))
            pool, _, _ = p._candidate_pool(state)
        np.testing.assert_array_equal(pool, [[1, 1]])

    def test_a_missing_jump_measurement_does_not_invoke_the_advisor_repeatedly(self):
        p = policy()
        state = p.new_state()
        for rec in p.initial:
            p.observe(state, rec, result(freq=5.1), 1)
        state["failures"] = p.challenger["stall"]
        self.assertTrue(p.jump_wanted(state))
        observe(p, state, {"P": 600}, quota={"role": "jump"})
        self.assertFalse(p.jump_wanted(state))
        self.assertEqual(state["failures"], p.challenger["stall"])
        observe(p, state, result(freq=5.1))
        self.assertTrue(p.jump_wanted(state))

    def test_normalization_uses_declared_limits_in_both_fluctuation_modes(self):
        for factor in (1, 1e6):
            for absolute in (True, False):
                p = policy(factor, absolute, 10 * factor if absolute else 10)
                raw = result(490 * factor, 5.68, .12, .13)
                if absolute:
                    raw["P_fluc_abs"] = 12 * factor
                rec = observe(p, p.new_state(), raw)
                self.assertAlmostEqual(rec["progress"]["distance"], .02 + .1 + .2 + .3)
                self.assertIsNone(rec["objective"])  # 波动超限仍按原规则不进目标 GP
                self.assertFalse(rec["feasible"])
        self.assertEqual(Limit("q", "q", high=-4).scale([-600, 1]), 4)
        self.assertEqual(Limit("q", "q", -10, 2).scale([-600, 1]), 12)

    def test_zero_limit_uses_median_and_rescores_both_sides_of_comparison(self):
        bound = Limit("y", "y", high=0)
        self.assertEqual(bound.scale([0, 0]), 1)
        self.assertEqual(bound.scale([-2, 4, 10000, 0]), 4)
        p = policy(maximum=0)
        state = p.new_state()
        observe(p, state, result(fluc=.01))
        rec = observe(p, state, result(fluc=.02))
        self.assertEqual(rec["progress"]["kind"], "no_progress")
        self.assertAlmostEqual(rec["progress"]["distance"], 4 / 3)
        self.assertTrue(observe(p, state, result(fluc=0))["feasible"])

    def test_extreme_fluctuation_cannot_hide_a_near_frequency_miss(self):
        p = policy()
        for outlier in (False, True):
            state = p.new_state()
            if outlier:
                observe(p, state, result(10, 5.2, 5.9032, 1))
            earlier = observe(p, state, result(489.75, 5.84, .1798))
            state["failures"] = 3
            later = observe(p, state, result(600.58, 5.694498, .0529), quota={"proposer": "llm"})
            self.assertIs(p._nearest_constraints(state["records"]), later)
            self.assertAlmostEqual(earlier["progress"]["distance"], .8185)
            self.assertAlmostEqual(later["progress"]["distance"], .02751)
            self.assertEqual((later["progress"]["kind"], state["failures"]), ("nearer", 0))

    def test_new_competitive_single_miss_resets_stall_once_per_direction_and_improvement(self):
        p = policy()
        state = p.new_state()
        observe(p, state, result(499, 5.8, .101))
        state["failures"] = 3
        for freq, expected, failures in [(5.4, "no_progress", 4), (5.66, "single_constraint", 0),
                                        (5.66, "no_progress", 1), (5.64, "no_progress", 2),
                                        (5.67, "single_constraint", 0), (5.95, "single_constraint", 0)]:
            rec = observe(p, state, result(freq=freq))
            self.assertEqual((rec["progress"]["kind"], state["failures"]), (expected, failures))
        self.assertEqual(p._nearest_constraints(state["records"])["index"], 1)

    def test_multiple_regions_keep_global_best_and_diverse_local_starts_on_grid(self):
        p = policy()
        state = p.new_state()
        observe(p, state, result(freq=5.69), .08)
        observe(p, state, result(freq=5.68), .09)  # 同侧相邻
        observe(p, state, result(freq=5.67), .92)
        observe(p, state, result(power=450), .55)
        # 另一个超限组合的距离更近，也不能挤掉异地只差一项的点。
        observe(p, state, result(power=490, fluc=.105), .35)
        origins = []
        pool, labels, _ = p._candidate_pool(state, near_indices=origins)
        self.assertEqual(origins, [1, 4, 3])
        self.assertLessEqual(labels.count("覆盖"), 512)
        self.assertTrue(any(np.min(x) > .85 for x in pool))
        np.testing.assert_allclose(p._snap(np.array(pool)), pool)
        self.assertEqual(len({p._point_key(x) for x in pool}), len(pool))
        self.assertEqual(p._search(state)["selection_audit"]["near_centers"], origins)
        # 明确指定中心、全域重启和找到可行解之后均不再拆分候选池。
        for case, center in ((state, [.08, .08]), ({**state, "restart": True}, None)):
            check = []
            p._candidate_pool(case, center, near_indices=check)
            self.assertEqual(check, [])
        rec = observe(p, state, result(), .1)
        self.assertEqual(rec["progress"]["kind"], "first_feasible")
        after = p._search(state)
        self.assertNotIn("near_centers", after["selection_audit"])
        self.assertTrue(np.max(np.abs(np.array(after["x"]) - .1)) <= state["radius"])
        self.assertIsNone(p._band_step(state))

    def test_solver_failure_incomplete_data_and_interruption_preserve_stall_and_session(self):
        p = policy()
        state = p.new_state()
        state.update(failures=3, restart=True, sessions_failed=1, challenger={"left": 2})
        for raw, status in [({"error": "timeout"}, None), (result(), "interrupted"),
                            ({"P": 480, "F": 5.6}, None), (result(), "solve_error"), ({}, None)]:
            rec = p.observe(state, p._point([.2, .7], "search", "test", challenger={"left": 2}), raw, 1, status)
            self.assertFalse(rec["feasible"])
            self.assertEqual(rec["progress"], {"kind": "unmeasured", "failures": 3})
        self.assertEqual(state["challenger"]["left"], 2)
        self.assertTrue(state["restart"])
        self.assertEqual(state["sessions_failed"], 1)
        self.assertIsNone(p._nearest_constraints(state["records"]))

    def test_jump_and_session_progress_do_not_record_false_failures(self):
        p = policy()
        state = p.new_state()
        observe(p, state, result(410), .25)
        state["failures"] = 4
        observe(p, state, result(freq=5.69), quota={"role": "jump"})
        self.assertEqual((state["failures"], state["sessions_failed"]), (0, 0))
        self.assertNotIn("challenger", state)
        state["challenger"] = {"left": 1, "source": "llm", "best_before": None}
        observe(p, state, result(freq=5.695), challenger=state["challenger"].copy())
        self.assertNotIn("challenger", state)
        self.assertEqual(state["sessions_failed"], 0)

    def test_band_prefers_only_frequency_and_falls_through_to_next_target(self):
        p = policy()
        state = p.new_state()
        observe(p, state, result(499, 5.699), .1)
        observe(p, state, result(freq=5.68), .3)
        observe(p, state, result(freq=5.66), .6)
        self.assertEqual(p._band_target(state)[1]["index"], 2)
        original = copy.deepcopy(state)
        with patch.object(p, "_pull_in", side_effect=[(None, {}), ([.7, .8], {})] * 2):
            self.assertTrue(p.band_ready(state))
            self.assertEqual(original, state)
            proposal = p._band_step(state)
        self.assertEqual((proposal["band"]["from"], proposal["band_skipped"]), (3, [2]))
        p.observe(state, proposal, {"error": "timeout"}, 1)
        self.assertEqual(p._band_target(state)[1]["index"], 3)
        observe(p, state, result(freq=5.2))
        self.assertEqual(p._band_target(state)[1]["index"], 3)
        observe(p, state, result(freq=5.3))
        restored = json.loads(json.dumps(state))
        self.assertEqual(p._band_target(restored)[1]["index"], 2)

    def test_only_two_distinct_submissions_per_start_even_after_reload(self):
        p = policy()
        state = p.new_state()
        observe(p, state, result(freq=5.69), .2)
        for x in ([.3, .2], [.4, .25]):
            with patch.object(p, "_pull_in", return_value=(x, {})):
                proposal = p._band_step(state)
            self.assertEqual(proposal["band"]["from"], 1)
            p.observe(state, proposal, {"error": "timeout"}, 1)
            state = json.loads(json.dumps(state))
        self.assertEqual(p._band_target(state), (None, None))

    def test_repeated_coordinate_is_never_submitted_and_measured_retry_waits(self):
        p = policy()
        state = p.new_state()
        observe(p, state, result(freq=5.69), .2)
        with patch.object(p, "_pull_in", return_value=([.25, .2], {})):
            p.observe(state, p._band_step(state), result(freq=5.2), 1)
            self.assertIsNone(p._band_step(state))
            observe(p, state, result(freq=5.3))
            self.assertEqual(p._band_target(state)[1]["index"], 1)
            self.assertIsNone(p._band_step(state))  # 已算过同一网格点
