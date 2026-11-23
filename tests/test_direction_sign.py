"""_directions 的方向语义测试：定值型（mode=target）目标的方向必须随出发点实测值翻转。

按用户 2026-11-24 的要求：哪些目标"要看方向"完全由配置的 mode 决定，后端不得写死"频率"。
因此这里特意用一个与频率无关的定值目标做主验证。
"""
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.bo_cold import ColdBO  # noqa: E402


def params(name, low, base, high):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": True}


def config(target_name="某指标", target_method="time_mean", extra_targets=()):
    """两变量问题：x 增大则功率增大、目标指标也增大（梯度同号）。"""
    targets = [
        {"name": "功率", "path": "p", "mode": "maximize"},
        {"name": target_name, "path": "t", "mode": "target", "target_val": 10.0, "tolerance": 1.0,
         "extractMethod": target_method},
        *extra_targets,
    ]
    return {
        "cstPath": "dummy.cst", "taskName": "dir test", "env": {"stableTime": 20},
        "paramsList": [params("a", 0, 5, 10), params("b", 0, 5, 10)],
        "targetsList": targets,
        "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 2, "bo": {"confirmationCount": 0}},
    }


def _rec(x, policy, power, target_name, target_value, feasible, axis=None, label="sensitivity"):
    """按运行时记录的真实字段构造一条记录（与 task_bo._record_attempt 写入的字段一致）。"""
    metrics = {"功率": power, target_name: target_value}
    return {"x": list(x), "axis": axis, "label": label, "phase": "sensitivity", "status": "ok",
            "metrics": metrics, "objective": power if feasible else None, "feasible": feasible,
            "constraints": {target_name: target_value, "功率": power}}


def records_for(policy, target_name, target_at_base):
    """构造敏感度阶段的记录（两变量 a、b）。

    响应设计：功率主要随 a 增大，目标指标主要随 b 增大——两者梯度不共线，
    这样才能在生成的方向里把"定值方向"和"功率方向"区分开。
    斜率取得足够小，保证 ± 一个扰动步长（0.1）不会跨进目标带 [9, 11]：
    基准 5 时最高到 6，基准 15 时最低到 14，敏感度阶段没有任何点命中目标。
    目标指标在基准处取 target_at_base；所有点标为不可行。
    """
    anchor = policy.anchor
    recs = [_rec(anchor, policy, 1.0, target_name, target_at_base, feasible=False, axis=None)]
    for i in range(len(policy.names)):
        for sign in (-1, 1):
            x = list(anchor)
            x[i] = np.clip(x[i] + sign * policy.step, 0, 1)
            dx = x[i] - anchor[i]
            power = 1.0 + (5.0 if i == 0 else 1.0) * dx * 10
            value = target_at_base + (2.0 if i == 0 else 10.0) * dx       # a: 斜率 2，b: 斜率 10（每步 1 个单位）
            recs.append(_rec(x, policy, power, target_name, value, feasible=False, axis=i))
    return recs


class DirectionSignTests(unittest.TestCase):
    def _target_direction(self, policy, recs):
        """返回定值方向向量及该指标的原始梯度。

        定值方向 = 与"归一化后的指标梯度"逐元素最接近的那个方向（它就是这个梯度乘 ±1 再归一化）。
        不能用"最共线"来找：功率方向可能与指标梯度高度共线，并列时会取错。
        """
        dirs = policy._directions(recs)
        name = next(iter(policy.target_centers))
        grad, _ = policy._sensitivities(recs, name)
        grad = np.asarray(grad, dtype=float)
        unit = grad / np.max(np.abs(grad))
        best = min(dirs, key=lambda d: min(np.max(np.abs(d - unit)), np.max(np.abs(d + unit))))
        return np.asarray(best), grad

    def test_below_target_points_up(self):
        p = ColdBO(config())
        recs = records_for(p, "某指标", target_at_base=5.0)          # 5 < 目标带下沿 9 → 需要增大
        d, grad = self._target_direction(p, recs)
        self.assertGreater(np.dot(d, grad), 0, "低于目标时方向应沿梯度（指标增大）")

    def test_overshoot_points_back(self):
        p = ColdBO(config())
        recs = records_for(p, "某指标", target_at_base=15.0)         # 15 > 目标带上沿 11 → 已过冲，需要减小
        d, grad = self._target_direction(p, recs)
        self.assertLess(np.dot(d, grad), 0, "过冲后方向应反向（指标减小）")

    def test_flip_is_driven_by_latest_measurement_not_by_anchor(self):
        """敏感度记录仍是"基准偏低"（最近点偏离 3），但搜索阶段测到一个过冲点（偏离 1.5，更近）→
        它成为信赖域中心，方向必须按它的实测值翻转，而不是按最初的敏感度记录。"""
        p = ColdBO(config())
        recs = records_for(p, "某指标", target_at_base=5.0)
        over = [0.5, 0.95]                                            # 沿 b（主斜率方向）大幅推进 → 冲过目标带
        recs.append(_rec(over, p, 2.0, "某指标", 12.5, feasible=False, label="search"))   # 偏离 1.5 < 敏感度点的 3
        self.assertEqual(p._center(recs).tolist(), over, "前提：过冲点应成为信赖域中心")
        d, grad = self._target_direction(p, recs)
        self.assertLess(np.dot(d, grad), 0, "出发点已过冲，方向应反向")

    def test_center_in_band_gives_no_bias(self):
        """出发点已在目标带内（恰在中心）时，方向不带倾向（不翻转）。"""
        p = ColdBO(config())
        recs = records_for(p, "某指标", target_at_base=5.0)
        inside = [0.5, 0.8]
        recs.append(_rec(inside, p, 2.0, "某指标", 10.0, feasible=True, label="search"))
        self.assertEqual(p._center(recs).tolist(), inside)
        d, grad = self._target_direction(p, recs)
        self.assertGreater(np.dot(d, grad), 0, "出发点等于目标中心时不翻转")

    def test_not_hardcoded_to_frequency(self):
        """指标名不叫频率、提取方法也不是频谱 → 只要 mode=target 就同样处理。"""
        for name, method in (("输出电压", "time_mean"), ("相位", "0d_scalar"), ("任意量", "custom")):
            p = ColdBO(config(target_name=name, target_method=method))
            self.assertEqual(p.target_centers, {name: 10.0}, f"{name} 未被识别为定值目标")
            self.assertIsNone(p.frequency, "非频谱指标不应被当作载频")
            recs = records_for(p, name, target_at_base=5.0)
            d, grad = self._target_direction(p, recs)
            self.assertGreater(np.dot(d, grad), 0)
            recs2 = records_for(p, name, target_at_base=15.0)
            d2, grad2 = self._target_direction(p, recs2)
            self.assertLess(np.dot(d2, grad2), 0)

    def test_maximize_only_config_has_no_signed_target_direction(self):
        cfg = config()
        cfg["targetsList"] = [{"name": "功率", "path": "p", "mode": "maximize"}]
        p = ColdBO(cfg)
        self.assertEqual(p.target_centers, {})
        recs = records_for(p, "功率", 1.0)
        self.assertTrue(len(p._directions(recs)) >= 1)               # 仍能生成主目标方向，不报错
    def test_directions_are_repeatable(self):
        """_directions 必须是纯函数：同一批记录多次调用结果一致。"""
        p = ColdBO(config())
        recs = records_for(p, "某指标", target_at_base=15.0)
        a = [d.tolist() for d in p._directions(recs)]
        b = [d.tolist() for d in p._directions(recs)]
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
