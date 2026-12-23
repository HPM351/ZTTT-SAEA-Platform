"""Independent unit, model, selection, persistence and legacy batch BO regressions."""
import copy
import json
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
from threadpoolctl import threadpool_limits

from engine import task_bo, task_saea
from engine.bo_cold import ColdBO, GP_JITTER, gp, validate_cst_targets
from engine.evaluator import score_and_validity
from schemas import OptimizationConfig


def variable(name, lo=0, center=.5, hi=1, opt=True):
    return dict(id=name, name=name, min=lo, val=center, max=hi, opt=opt)


def config(**options):
    return {
        "taskName": "simple", "cstPath": "sample.cst", "env": {"stableTime": 1},
        "paramsList": [variable("gap")],
        "targetsList": [
            {"name": "P", "mode": "maximize", "path": "P"},
            {"name": "f", "mode": "target", "path": "f", "extractMethod": "freq_peak",
             "target_val": 2.4, "tolerance": .03}],
        "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 2, "bo": {
            "trust": {"challengers": False}, "lock": {"enabled": False},
            "band": {"enabled": False}, "hybridRandom": 2, **options}}}


def measured(policy, state, x, raw, phase="sensitivity"):
    return policy.observe(state, policy._point([x], phase, "test"), raw, .1)


class ScaleTests(unittest.TestCase):
    def setUp(self):
        ctx = threadpool_limits(limits=1)
        self.addCleanup(ctx.restore_original_limits)

    def test_size_guard_distinguishes_no_information_from_a_noise_measurement(self):
        for x, y, source in [([[0]], [8], "flat"), ([[0], [1]], [0, 10], "sparse"),
                             (np.eye(8)[:3], [0, 20, 10], "sparse")]:
            model = gp(x, y)
            self.assertEqual(model.alpha, GP_JITTER)
            self.assertEqual(model.noise_source_, source)

    def test_true_repeats_estimate_pooled_within_location_variance(self):
        x = [[0], [0], [.4], [.4], [.4], [1]]
        y = np.array([9., 11., 30., 31., 32., 80.])
        for factor in (1., 1e-6, 1e6):
            fit = gp(x, y*factor)
            self.assertEqual(fit.noise_source_, "replicates")
            self.assertAlmostEqual(fit.alpha, (2 + 2) / 3 / np.var(y), places=10)

    def test_learned_noise_is_local_and_not_added_to_latent_uncertainty(self):
        from sklearn.gaussian_process.kernels import Matern
        x = np.linspace(0, 1, 24).reshape(-1, 1)
        y = np.sin(x[:, 0] * 4)
        clean = gp(x, y)
        noisy = gp(x, y + np.random.default_rng(19).normal(0, .18, len(y)))
        self.assertEqual(noisy.noise_source_, "likelihood")
        self.assertGreater(noisy.alpha, clean.alpha)
        self.assertIsInstance(noisy.kernel_, Matern)
        _, cov = noisy.predict(x, return_cov=True)
        kernel = noisy.kernel_(x)
        expected = kernel - kernel @ np.linalg.solve(kernel + noisy.alpha*np.eye(len(x)), kernel)
        np.testing.assert_allclose(cov, expected * noisy.scale_**2, atol=1.e-10)

    def test_bootstrap_repetitions_do_not_become_fake_replicates(self):
        policy = ColdBO(config())
        rows = [{"x": [i/15], "constraints": {"f": 2 + i/10 + (-1)**i * .12}} for i in range(16)]
        fit = gp([r["x"] for r in rows], [r["constraints"]["f"] for r in rows])
        with patch.object(policy, "BOOTSTRAP", 4):
            models = policy._resampled_frequency_models(rows)
        self.assertTrue(models)
        self.assertTrue(all(m.noise_source_ == "fixed" and m.alpha == fit.alpha for m in models))

    def test_pinned_noise_applies_to_objective_constraints_and_local_models(self):
        from engine.task_bo import _bo_binding
        policy = ColdBO(OptimizationConfig(**config(gpAlpha=.025)).model_dump())
        state = policy.new_state()
        for i in range(12):
            measured(policy, state, i/12, {"P": i, "f": 2.4 + np.sin(i) * .05})
        snapshot = policy._search(state)["selection_audit"]["gp"]
        for info in [snapshot["objective"], *snapshot["constraints"].values()]:
            self.assertEqual((info["noise_source"], info["alpha"]), ("fixed", .025))
        with patch.object(policy, "BOOTSTRAP", 3):
            models = policy._resampled_frequency_models(state["records"])
        self.assertTrue(models and all(m.alpha == .025 for m in models))
        self.assertEqual(_bo_binding(policy)["gpAlpha"], .025)
        for value in (0, -1, np.inf, np.nan, 1.e-20, True):
            with self.assertRaises(ValueError):
                ColdBO(config(gpAlpha=value))

    def test_same_fit_in_watts_megawatts_and_gigawatts(self):
        rng = np.random.default_rng(23)
        X = rng.random((15, 8))
        y = np.array([.12, 520, 5, 3, 189, 264, 43, 61, 537, 5, 3, 3, 344, 281, 529])
        query = np.vstack([X, rng.random((17, 8))])
        model = gp(X, y)
        mu, sd = model.predict(query, return_std=True)
        self.assertGreater(np.ptp(mu[:len(y)]), 500)
        for factor in (1e6, 1e-3, 1e-12):
            other = gp(X, factor * y)
            self.assertEqual(other.alpha, model.alpha)
            self.assertEqual(other.noise_source_, "likelihood")
            y2, std = other.predict(query, return_std=True)
            np.testing.assert_allclose(y2 / factor, mu, atol=1e-7)
            np.testing.assert_allclose(std / factor, sd, atol=1e-7)
            _, cov = other.predict(query, return_cov=True)
            np.testing.assert_allclose(np.sqrt(np.diag(cov)) / factor, sd, atol=1e-7)

    def test_flat_and_repeated_observations_do_not_create_a_trend(self):
        for y in ([0], [523.75], [7, 7, 7]):
            model = gp([[.4]] * len(y), y, flat_scale=4)
            mu, sd = model.predict([[0], [.4], [1]], return_std=True)
            np.testing.assert_allclose(mu, y[0])
            self.assertTrue(np.all((sd > 0) & (sd <= 4)))
        for invalid in ([], [np.inf], [np.nan]):
            with self.assertRaises(ValueError):
                gp([[.4]], invalid)

    @staticmethod
    def search(p_scale=1., f_scale=1.):
        cfg = config()
        power, freq = cfg["targetsList"]
        power.update(multiplier=p_scale, constraints={"enable": True, "min": 35*p_scale,
                                                     "max_fluc": 10, "fluc_type": "relative"})
        freq.update(multiplier=f_scale, target_val=2.4*f_scale, tolerance=.03*f_scale)
        policy = ColdBO(cfg)
        state = policy.new_state()
        for i, (p, f, fluc) in enumerate([(46, 2.42, .05), (200, 2.48, .12), (27, 2.38, .06),
                                           (184, 2.39, .03), (43, 2.37, None), (141, 2.43, .03)]):
            measured(policy, state, .1 + .15*i, {"P": p*p_scale, "P_fluc_rel": fluc, "f": f*f_scale})
        return policy, state, policy._search(state)

    def test_selected_point_and_constraint_probabilities_survive_changes_of_unit(self):
        _, _, first = self.search()
        _, _, other = self.search(.001, 1000.)
        self.assertEqual(first["strategy"], "cEI")
        np.testing.assert_allclose(first["x"], other["x"], atol=1e-10)
        self.assertAlmostEqual(first["prediction"], other["prediction"] * 1000, places=5)
        self.assertAlmostEqual(first["feasibility"], other["feasibility"], places=6)
        evidence = first["selection_audit"]["gp"]
        self.assertEqual(evidence["objective"]["count"], 4)
        self.assertEqual(evidence["objective"]["noise_source"], "likelihood")
        self.assertGreaterEqual(evidence["objective"]["alpha"], GP_JITTER)
        self.assertEqual(evidence["objective"]["sd"], first["uncertainty"])
        self.assertEqual({k: v["count"] for k, v in evidence["constraints"].items()},
                         {"P": 6, "f": 6, "P_fluc_rel": 5})

    def test_forced_point_has_its_own_evidence(self):
        policy, state, _ = self.search()
        forced = policy.forced_point(state, [.356783], "名额", {"role": "test"})
        audit = forced["selection_audit"]
        self.assertEqual(audit["gp"]["objective"]["count"], 4)
        self.assertEqual(audit["gp"]["objective"]["sd"], forced["uncertainty"])
        self.assertEqual(audit["gp"]["frequency_sd"], audit["gp_judge"]["frequency_sd"])
        json.dumps(forced, allow_nan=False)

    def test_no_valid_resample_does_not_invent_a_knob(self):
        policy = ColdBO(config())
        state = policy.new_state()
        for i in range(6):
            measured(policy, state, i/10, {"P": i, "f": 2.1+i*.01})
        with patch.object(policy, "BOOTSTRAP", 0):
            info = policy.frequency_moves(state["records"], [.2], at=2.12)
            self.assertEqual(info["stability"], {"gap": 0.0})
            self.assertEqual(info["moves"], {})
        for _ in range(5):
            measured(policy, state, .5, {"P": 6, "f": 2.16})
        self.assertEqual(policy._resampled_frequency_models(state["records"][3:]), [])

    def test_forced_judgement_does_not_consume_a_challenger_session(self):
        policy = ColdBO(config(trust={"challengers": True}))
        state = policy.new_state()
        measured(policy, state, .1, {"P": 1, "f": 2.41})
        measured(policy, state, .9, {"P": 2, "f": 2.6})
        state["failures"] = policy.challenger["stall"]
        before = copy.deepcopy(state)
        policy.forced_point(state, [.567], "名额", {"role": "test"})
        self.assertEqual(state, before)

    def test_empty_local_grid_does_not_fit_on_empty_pool_or_retry_the_same_session(self):
        cfg = config(parameterDecimals=2, lock={"enabled": True})
        cfg["paramsList"] = [variable("gap", 0, .05, .10)]
        policy = ColdBO(cfg)
        state = policy.new_state()
        for i in range(6):
            measured(policy, state, i/10, {"P": 10-i, "f": 2.41})
        state["challenger"] = policy._session(state["records"][0], "blocked", [], state["records"])
        chosen = policy._search(state)
        self.assertTrue(chosen["restart"])
        self.assertGreater(chosen["x"][0], .5)
        self.assertIsNone(state.get("challenger"))


class TransferTests(unittest.TestCase):
    def test_measurement_contract_and_precedence_survive_custom_names(self):
        from engine.archived_slopes import matching_metric
        cfg = config(roleMode="project")
        cfg["paramsList"][0]["name"] = "Va"
        cfg["targetsList"][0].update(name="旧效率", quantity="power", sourceUnit="W", outputUnit="MW",
                                     multiplier=1.e-6)
        cfg["targetsList"].append(dict(name="Y", quantity="efficiency", sourceUnit="1", outputUnit="%",
                                       multiplier=100, path="value", mode="maximize"))
        freq = cfg["targetsList"][1]
        freq.update(quantity="frequency", sourceUnit="MHz", sourceFrequencyUnit="MHz",
                    outputUnit="GHz", multiplier=.001)
        model = ColdBO(OptimizationConfig(**cfg).model_dump())
        self.assertEqual(model.objective, "Y")
        self.assertIsNone(model.named("voltage"))
        self.assertFalse(matching_metric({**freq, "outputUnit": "MHz"}, freq))
        for changes in [dict(outputUnit="V"), dict(multiplier=1.), dict(sourceFrequencyUnit="kHz")]:
            with self.assertRaises(ValueError):
                validate_cst_targets([{**freq, **changes}])

    def test_archived_slopes_require_the_same_project_revision(self):
        from engine.archived_slopes import _same_setup
        cfg = {**config(), "projectRevision": "current"}
        policy = ColdBO(cfg)
        self.assertTrue(_same_setup(cfg, policy))
        self.assertFalse(_same_setup(config(), policy))
        self.assertFalse(_same_setup({**cfg, "projectRevision": "previous"}, policy))

    def test_multiple_carriers_select_one_for_physics_keep_both_constraints(self):
        cfg = config(frequencyMetric="g")
        cfg["targetsList"].append({**cfg["targetsList"][1], "name": "g", "target_val": 4.5})
        policy = ColdBO(OptimizationConfig(**cfg).model_dump())
        self.assertEqual(policy.frequency, "g")
        self.assertEqual([b.metric for b in policy.limits], ["f", "g"])
        self.assertFalse(policy.assess({"P": 4, "f": 2.6, "g": 4.5})["feasible"])
        cfg["algo"]["bo"]["frequencyMetric"] = "P"
        with self.assertRaisesRegex(ValueError, "频率指标"):
            ColdBO(cfg)

    def test_native_spectrum_and_display_unit_independently_convert_for_bh(self):
        results = []
        for unit, multiplier, center in [("GHz", 1., 2.4), ("MHz", .001, 2.4),
                                         ("GHz", 1000., 2400.), ("Hz", 1e-6, 2400.)]:
            cfg = config(roles={"voltage": "gap"}, cavities=12,
                         physics={"workingRatio": {"rA": 22, "rC": 12, "b": .5}})
            cfg["paramsList"] = [variable("gap", 100000, 200000, 300000)]
            cfg["targetsList"][1].update(sourceFrequencyUnit=unit, multiplier=multiplier,
                                         target_val=center, tolerance=center/100)
            policy = ColdBO(OptimizationConfig(**cfg).model_dump())
            self.assertAlmostEqual(policy.frequency_to_ghz(center), 2.4)
            self.assertAlmostEqual(policy.frequency_from_ghz(2.4), center)
            self.assertAlmostEqual(policy.physics["workingRatio"]["f0"], 2.4)
            results.append(policy.working_ratio_at(policy.anchor))
        self.assertIsNotNone(results[0])
        np.testing.assert_allclose(results, results[0])
        cfg["targetsList"][1]["sourceFrequencyUnit"] = "wrong"
        with self.assertRaisesRegex(ValueError, "横轴"):
            ColdBO(cfg)

    def test_no_double_role_even_after_geometry_detection(self):
        cfg = config(physics={"workingRatio": {"rA": 22, "rC": 12, "b": .5, "n": 12}})
        cfg["paramsList"] = [variable("Va", 21, 22, 23)]
        policy = ColdBO(cfg)
        policy.set_tube_parameters(anode_inner_radius_variable="Va")
        self.assertIsNone(policy.working_ratio_at(policy.anchor))
        self.assertIn("电压", " ".join(policy._tube_missing()))
        cfg["algo"]["bo"]["roles"] = {"voltage": "Va", "magnetic_field": "Va"}
        with self.assertRaisesRegex(ValueError, "多个物理角色"):
            ColdBO(cfg)

    def test_custom_centered_slot(self):
        cfg = config(centeredSlot=True, slotParameters={"start": "a", "end": "b", "height": "h"})
        cfg["paramsList"] = [variable("a", center=2, opt=False), variable("b", 6, 7, 8),
                             variable("h", center=8, opt=False)]
        policy = ColdBO(OptimizationConfig(**cfg).model_dump())
        self.assertEqual(policy.physical([1]), {"a": 1, "b": 8, "h": 8})
        cfg["paramsList"][2]["val"] = 7
        with self.assertRaisesRegex(ValueError, "阳极高度"):
            ColdBO(cfg)

    def test_reserved_or_derived_name_cannot_overwrite_real_target(self):
        for name in ("P", "error", "_bo", "axis", "P_fluc_rel", "f_side_ratio", "f_curve", "__proto__"):
            cfg = config()
            cfg["targetsList"].append({"name": name, "mode": "display_only"})
            with self.subTest(name=name), self.assertRaises(ValueError):
                ColdBO(cfg)
        with self.assertRaisesRegex(ValueError, "提取规则"):
            validate_cst_targets([{"name": "P", "extractMethod": "invalid"}])

    def test_missing_parent_does_not_remove_other_metrics_with_common_prefix(self):
        cfg = config(objective="P_out")
        cfg["targetsList"].append({"name": "P_out", "path": "p_out", "mode": "maximize",
                                   "constraints": {"enable": True, "max_fluc": 15}})
        policy = ColdBO(cfg)
        r = measured(policy, policy.new_state(), .1, {"P_out": 4, "f": 2.41, "P_out_fluc_rel": .11,
                                                     "P_fluc_rel": .23})
        self.assertTrue(r["feasible"])
        self.assertEqual(r["metrics"]["P_out_fluc_rel"], .11)
        self.assertNotIn("P_fluc_rel", r["metrics"])

    def test_display_target_does_not_add_stale_limits(self):
        cfg = config()
        cfg["targetsList"].append({"name": "old", "mode": "display_only", "path": "log",
                                   "constraints": {"enable": True, "min": 42}})
        policy = ColdBO(cfg)
        self.assertTrue(policy.assess({"P": 10, "f": 2.4})["feasible"])
        row = measured(policy, policy.new_state(), .1, {"P": 10})
        self.assertFalse(policy.landing_ok(row, [row]))

    def test_challenger_improvement_respects_direction_and_negative_best(self):
        for mode, best, better, worse in [("maximize", -10, -7, -11), ("minimize", 10, 7, 11),
                                          ("minimize", -10, -14, -7)]:
            cfg = config(trust={"challengers": True, "margin": .2})
            cfg["targetsList"][0]["mode"] = mode
            policy = ColdBO(cfg)
            state = policy.new_state()
            first = measured(policy, state, .1, {"P": best, "f": 2.4})
            second = measured(policy, state, .2, {"P": better, "f": 2.6})
            measured(policy, state, .3, {"P": worse, "f": 2.6})
            self.assertEqual([r for r, _ in policy.blocked_high_value(state["records"])], [second])
            measured(policy, state, .2, {"P": better, "f": 2.4}, "confirmation")
            self.assertIs(policy.best(state["records"]), first)

    def test_joint_design_and_grid_have_no_duplicate_points(self):
        cfg = config(parameterDecimals=2, hybridRandom=12, perturbation=.5)
        cfg["paramsList"] = [variable(k, .01, .02, .03) for k in ("g1", "g2")]
        policy = ColdBO(cfg)
        coords = [tuple(p["x"]) for p in policy.initial]
        self.assertEqual(len(coords), len(set(coords)))
        self.assertIn((0., 0.), coords)
        self.assertIn((1., 1.), coords)

    def test_finite_grid_capacity_excludes_repeat_budget(self):
        cfg = config(parameterDecimals=2, hybridRandom=1, confirmationCount=3)
        cfg["paramsList"] = [variable("gap", .01, .02, .03)]
        cfg["algo"]["nGen"] = 4
        with self.assertRaisesRegex(ValueError, "最多有 3"):
            ColdBO(cfg).validate_grid_budget()
        cfg["algo"]["nGen"] = 1
        ColdBO(cfg).validate_grid_budget()

    def test_resume_checks_definition_and_legacy_records_without_rewriting(self):
        cfg = config()
        policy = ColdBO(cfg)
        state = policy.new_state()
        measured(policy, state, .1, {"P": 90., "f": 2.4})
        envelope = {"bo_state": state, "gen": 1, "algo_type": "BO-COLD"}
        self.assertIs(task_bo.validate_resume(policy, envelope), state)
        envelope["bo_binding"] = copy.deepcopy(task_bo._bo_binding(policy))
        state["pending"] = policy.initial[1]
        task_bo.validate_resume(policy, envelope)
        for key in ["paramsList", "targetsList"]:
            changed = copy.deepcopy(cfg)
            changed[key][0]["name"] = "other"
            with self.assertRaisesRegex(ValueError, "不一致"):
                task_bo.validate_resume(ColdBO(changed), envelope)
        for key, value in (("index", 3), ("x", [0, 1]), ("x", [np.nan]), ("x", [-.1]), ("constraints", {})):
            bad = copy.deepcopy(envelope)
            bad["bo_state"]["records"][0][key] = value
            with self.assertRaises(ValueError):
                task_bo.validate_resume(policy, bad)
        self.assertEqual(state["records"][0]["index"], 1)


class BatchTests(unittest.TestCase):
    def test_batch_exact_cache_distinguishes_small_parameters(self):
        run = MagicMock(side_effect=[{"P": 1}, {"P": 2}])
        cache = {}
        with patch.object(task_saea, "SessionLocal"), patch.object(task_saea, "run_single_simulation", run), \
                patch.object(task_saea.asyncio, "run_coroutine_threadsafe"):
            task_saea.SessionLocal.begin.return_value.__enter__.return_value.query.return_value.filter_by.return_value.first.return_value = None
            fit, _, _ = task_saea.eval_pop(np.array([[1e-8], [2e-8], [1e-8]]), 1, ["x"], {}, None,
                                            [{"name": "P"}], {}, "a.cst", MagicMock(), "t", None, {}, "BO", cache)
        np.testing.assert_allclose(fit.ravel(), [100, 200, 100])
        self.assertEqual(run.call_count, 2)

    def test_batch_penalty_respects_units_and_requires_declared_measurements(self):
        for factor in (1, 1e-12, 1e6):
            t = {"name": "P", "reference_scale": 10*factor, "constraints": {"enable": True, "min": 10*factor}}
            score, valid = score_and_validity({"P": 9*factor}, [t], "BO")
            self.assertFalse(valid)
            self.assertAlmostEqual(score, (.9 - .1 * 500) * 100)
        for method, key in [("time_mean", "max_fluc"), ("freq_peak", "max_side_ratio"), ("freq_point", None)]:
            t = {"name": "P", "extractMethod": method, "constraints": {"enable": True, key: 1},
                 "require_extremum": key is None}
            self.assertFalse(score_and_validity({"P": 1}, [t], "BO")[1])
