"""进带局部投影。用已知响应检查步长、方向、网格和候选复核。"""
import json
import unittest
from unittest.mock import patch

import numpy as np

from engine.bo_cold import ColdBO


class Response:
    def __init__(self, x, slope, interaction=0):
        self.x, self.slope, self.interaction = x, slope, interaction

    def predict(self, X):
        dx = X - self.x
        # 故意让模型的绝对读数偏离实测，只有频移预测可信。
        return dx @ self.slope + self.interaction * dx[:, 0] * dx[:, 1]


def problem(origin=(.9, .1), shift=.14, tolerance=.02, unit=1, width=1, decimals=2):
    policy = ColdBO({
        "paramsList": [{"name": n, "val": w / 2, "min": 0, "max": w, "opt": True}
                       for n, w in zip(("gap", "angle"), (width, 1))],
        "targetsList": [
            {"name": "P", "mode": "maximize", "path": "P"},
            {"name": "peak", "mode": "target", "path": "spectrum", "extractMethod": "freq_peak",
             "target_val": (10 + shift) * unit, "tolerance": tolerance * unit}],
        "algo": {"type": "BO-COLD", "nGen": 10, "bo": {
            "parameterDecimals": decimals, "band": {"pullIn": True, "rescue": False}}}})
    bound = next(b for b in policy.limits if b.metric == policy.frequency)
    records = [{"index": i, "constraints": {"peak": 10 * unit}, "x": list(x)}
               for i, x in enumerate([(0, 0), (.1, .2), (.2, .3), (.3, .4), (.4, .5), origin])]
    return policy, records, bound


def pull(policy, records, bound, models):
    with patch("engine.bo_cold.gp", return_value=models[0]), \
            patch.object(policy, "_resampled_frequency_models", return_value=models):
        return policy._pull_in(records, records[5], bound)


class JointRepairTests(unittest.TestCase):
    def test_two_axes_reach_center_from_either_side_in_different_units(self):
        for side, unit, width in [(1, 1, 1), (-1, 1000, 100)]:
            with self.subTest(side=side):
                p, rows, bound = problem(shift=side * .14, unit=unit, width=width)
                model = Response(rows[5]["x"], [side * unit, -side * unit])
                x, note = pull(p, rows, bound, [model])
                self.assertEqual(note["positions"], p.physical(x))
                self.assertEqual(note["position"], note["positions"][note["variable"]])
                np.testing.assert_allclose(x, [.97, .03], atol=.005)
                self.assertAlmostEqual(note["predicted_frequency"] / unit,
                                       10 + model.predict(x[None, :])[0] / unit)
                self.assertEqual(bound.violation(note["predicted_frequency"]), 0)
                json.dumps(note, allow_nan=False)

    def test_saturated_axis_leaves_the_rest_of_the_step_to_the_other(self):
        p, rows, bound = problem((.95, .1), shift=.17)
        x, note = pull(p, rows, bound, [Response(rows[5]["x"], [2, -1])])
        np.testing.assert_allclose(x, [1, .03])
        self.assertAlmostEqual(note["predicted_frequency"], 10.17)

    def test_narrow_band_between_coarse_axis_samples_in_both_directions(self):
        for side in (1, -1):
            p, rows, bound = problem((.5, .5), shift=side * .001, tolerance=.00045, width=10)
            model = Response(rows[5]["x"], [1, 0])
            x, note = pull(p, rows, bound, [model, model])
            np.testing.assert_allclose(x, [.5 + side * .001, .5])
            self.assertEqual(note["positions"], {"gap": 5 + side * .01})
            self.assertAlmostEqual(note["predicted_frequency"], 10 + side * .001)
            rows.append({"x": x, "index": 6, "error": "failed"})
            self.assertEqual(pull(p, rows, bound, [model]), (None, {}))

    def test_narrow_joint_path_keeps_distance_order_and_rechecks_interactions(self):
        p, rows, bound = problem((.5, .5), shift=.0002, tolerance=.00008, decimals=4)
        model = Response(rows[5]["x"], [-1, 1])
        x, note = pull(p, rows, bound, [model])
        np.testing.assert_allclose(x, [.4999, .5001])
        self.assertEqual(note["positions"], p.physical(x))
        # 曲线首段受交互项影响，插值得到的联合点自身不入带，应保留单轴解。
        curved = Response(rows[5]["x"], [-1, 1], 2500)
        x, note = pull(p, rows, bound, [curved])
        self.assertEqual(len(note["positions"]), 1)
        self.assertEqual(bound.violation(10 + curved.predict(x[None, :])[0]), 0)

    def test_excludes_failed_grid_points_and_does_not_repeat_the_origin(self):
        p, rows, bound = problem()
        model = Response(rows[5]["x"], [1, -1])
        first, _ = pull(p, rows, bound, [model])
        rows.append({"x": (first + .001).tolist(), "error": "failed", "index": 6})
        second, _ = pull(p, rows, bound, [model])
        self.assertNotIn(p._point_key(second), [p._point_key(r["x"]) for r in rows])
        p, rows, bound = problem(shift=.003, tolerance=.001)
        self.assertEqual(pull(p, rows, bound, [model]), (None, {}))

    def test_retry_can_change_from_joint_to_single_and_back(self):
        p, rows, bound = problem(origin=(.5, .5))
        model = Response(rows[5]["x"], [1, -1])
        first, joint = pull(p, rows, bound, [model])
        self.assertEqual(len(joint["positions"]), 2)
        rows.append({"x": first, "index": 6, "error": "failed",
                     "band": {"kind": "pullIn", "from": 5, **joint}})
        second, single = pull(p, rows, bound, [model])
        self.assertEqual(len(single["positions"]), 1)
        # 旧版记录只有 variable，没有 positions。
        rows[-1] = {"x": second, "index": 6, "error": "failed",
                    "band": {"kind": "pullIn", "from": 5, "variable": single["variable"]}}
        np.testing.assert_allclose(pull(p, rows, bound, [model])[0], first)

    def test_no_joint_extrapolation_or_unstable_direction(self):
        p, rows, bound = problem()
        origin = rows[5]["x"]
        model = Response(origin, [1, -1])
        # 单轴预测相加能入带，但整点复核时两轴相互抵消。
        self.assertEqual(pull(p, rows, bound, [Response(origin, [1, -1], 20)]), (None, {}))
        self.assertEqual(pull(p, rows, bound, [model, model, Response(origin, [1, 1])]), (None, {}))
        with patch.object(p, "LOCK_REACH", .05):
            self.assertEqual(pull(p, rows, bound, [model]), (None, {}))
        with patch.dict(p.band, pullIn=False):
            self.assertEqual(pull(p, rows, bound, [model]), (None, {}))

    def test_single_axis_fallback_when_interaction_prevents_joint_repair(self):
        p, rows, bound = problem(origin=(.5, .5))
        x, note = pull(p, rows, bound, [Response(rows[5]["x"], [1, -1], 20)])
        self.assertEqual(len(note["positions"]), 1)
        self.assertAlmostEqual(note["predicted_frequency"], 10.14)
        self.assertEqual(np.count_nonzero(x != rows[5]["x"]), 1)

    def test_single_axis_uses_the_next_untried_grid_point_inside_the_band(self):
        # 带下限落在两格之间。向近处取整会越界，首次中心已失败时还可退到带内另一格。
        p, rows, bound = problem((.5, .5), shift=.139, tolerance=.018)
        model = Response(rows[5]["x"], [1, 0])
        grids = set()
        for index in range(6, 9):
            x, note = pull(p, rows, bound, [model])
            self.assertEqual(note["positions"], {"gap": x[0]})
            self.assertEqual(bound.violation(10 + x[0] - .5), 0)
            grids.add(x[0])
            rows.append({"x": x.tolist(), "index": index, "error": "failed",
                         "band": {"kind": "pullIn", "from": 5, **note}})
        self.assertEqual(grids, {.63, .64, .65})
        self.assertEqual(pull(p, rows, bound, [model]), (None, {}))
