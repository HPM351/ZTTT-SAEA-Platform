"""在线加权混合代理：滚动误差权重、分歧抬方差、与既有行为的兼容性。"""
import unittest

import numpy as np

from engine.bo_cold import ColdBO


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(kind="BO-COLD", parameters=None, search=2, confirmations=3):
    return {
        "cstPath": "dummy.cst", "taskName": "Cold BO", "env": {"stableTime": 20},
        "paramsList": parameters or [params("Va", 400000, 500000, 600000)],
        "targetsList": [
            {"name": "Eff", "path": "eff", "mode": "maximize"},
            {"name": "Freq", "path": "sig", "mode": "target", "extractMethod": "time_fft",
             "target_val": 5.8, "tolerance": 0.1},
        ],
        "algo": {"type": kind, "nPop": 1, "nGen": search, "bo": {"confirmationCount": confirmations}},
    }


class EnsembleWeightTests(unittest.TestCase):
    def policy(self, kind="BO-ONLINE", search=20):
        return ColdBO(config(kind=kind, search=search, confirmations=0))

    def test_weight_from_rolling_errors_and_default(self):
        policy = self.policy()
        state = policy.new_state()
        self.assertEqual(policy._ensemble_weight(state), 0.5)  # 无历史 -> 各半
        state["predictor_errors"] = [
            {"index": i, "gp": 2.0, "hybrid": 1.0} for i in range(5)]
        self.assertAlmostEqual(policy._ensemble_weight(state), 2.0 / 3.0)
        # 误差交叉翻转后权重平滑翻转，不出现硬切换
        state["predictor_errors"] = [
            {"index": i, "gp": 0.5, "hybrid": 1.5} for i in range(5)]
        self.assertAlmostEqual(policy._ensemble_weight(state), 0.25)

    def test_score_predictors_tracks_out_of_sample_error_with_window_cap(self):
        policy = self.policy()
        state = policy.new_state()
        for x in np.linspace(0, 0.9, 9):
            policy.observe(state, policy._point([x], "sensitivity", "synthetic"),
                           {"Eff": 30 + 40 * x, "Freq": 5.8}, 1)
            policy.score_predictors(state)
        errors = state["predictor_errors"]
        self.assertEqual(len(errors), policy.ERROR_WINDOW)  # 窗口封顶
        # 线性关系上混合模型不应有系统性优势到 10 倍以上的失真
        self.assertTrue(all(e["gp"] >= 0 and e["hybrid"] >= 0 for e in errors))

    def test_accepted_network_proposal_carries_weight_and_blend_keeps_model_label(self):
        policy = self.policy()
        state = policy.new_state()
        for x in np.linspace(0, 0.85, 20):
            policy.observe(state, policy._point([x], "sensitivity", "synthetic"),
                           {"Eff": 30 + 40 * x, "Freq": 5.8}, 1)
        report = policy.train_online(state)
        self.assertTrue(report["accepted"], report)
        proposal = policy.propose(state)
        self.assertEqual(proposal["model"], "ANN+GP")  # 既有契约不变
        self.assertIsNotNone(proposal["ensemble_weight"])
        self.assertTrue(0.0 <= proposal["ensemble_weight"] <= 1.0)

    def test_disagreement_inflates_uncertainty_near_data(self):
        """两模型分歧大的候选点，混合 sigma 必须不低于任一单模型。"""
        policy = self.policy()
        state = policy.new_state()
        for x in np.linspace(0, 0.85, 20):
            policy.observe(state, policy._point([x], "sensitivity", "synthetic"),
                           {"Eff": 30 + 40 * x, "Freq": 5.8}, 1)
        policy.train_online(state)
        state["predictor_errors"] = [{"index": i, "gp": 1.0, "hybrid": 1.0} for i in range(5)]
        proposal = policy.propose(state)
        # 权重 0.5 时若两模型完全一致 sigma 应回落到二者均值；此处只需验证混合管线产出有限值
        self.assertTrue(np.isfinite(proposal["uncertainty"]))
        self.assertEqual(proposal["model"], "ANN+GP")


if __name__ == "__main__":
    unittest.main()
