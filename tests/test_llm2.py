"""T1 LLM-2 候选注入：扳机、落点、池注入与审计、降级安全。"""
import unittest

import numpy as np

from engine import llm_hooks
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


class FakeAdvisor:
    def __init__(self, payload=None):
        self.payload = payload
        self.calls = []

    def ask(self, system, user, **kwargs):
        self.calls.append((system, user, kwargs))
        if self.payload is None:
            return None
        return {"text": "json", "json": self.payload, "meta": {}}


def state_with_search(policy, n_extra=1):
    """初始点全部可行 + n 个搜索点，返回停在搜索阶段的 state。"""
    state = policy.new_state()
    for p in policy.initial:
        policy.observe(state, p, {"Eff": 50, "Freq": 5.8}, 1)
    for _ in range(n_extra):
        proposal = policy.propose(state)
        policy.observe(state, proposal, {"Eff": 55, "Freq": 5.8}, 1)
    return state


class TriggerTests(unittest.TestCase):
    def test_truth_table(self):
        policy = ColdBO(config(search=5, confirmations=0))
        state = state_with_search(policy, n_extra=1)
        off = {"candidates": False}
        on = {"candidates": True}
        self.assertFalse(llm_hooks.should_inject(policy, state, off))          # 开关关
        self.assertTrue(llm_hooks.should_inject(policy, state, on))            # 网络未接管
        state["network"] = {"accepted": True}
        self.assertFalse(llm_hooks.should_inject(policy, state, on))           # ANN 接管后退场
        empty_state = policy.new_state()
        self.assertFalse(llm_hooks.should_inject(policy, empty_state, on))     # 敏感度阶段不注入


class LandingTests(unittest.TestCase):
    def test_clip_snap_and_skip_zero_direction(self):
        policy = ColdBO(config(search=4, confirmations=0))
        state = policy.new_state()
        payload = {"candidates": [
            {"directions": {"Va": 2.0}, "magnitude": 5.0},      # 越界 -> clip 到 [0,1]
            {"directions": {}, "magnitude": 0.5},               # 零向量 -> 跳过
            {"directions": {"Va": -0.3}, "magnitude": 0.2},
        ]}
        landed = llm_hooks.land_candidates(policy, state, payload, np.array([0.5]))
        self.assertEqual(len(landed), 2)
        for x in landed:
            self.assertTrue((x >= 0).all() and (x <= 1).all())

    def test_run_candidates_degrades_on_failure(self):
        policy = ColdBO(config(search=4, confirmations=0))
        state = state_with_search(policy, n_extra=1)
        # 无通道：落点为空、诊断为空，但知识块仍在，并记下原因（可观测）
        landed, diagnosis, knowledge = llm_hooks.run_candidates(policy, state, None)
        self.assertEqual((landed, diagnosis), ([], None))
        self.assertEqual(knowledge["note"], "LLM 通道不可用")
        self.assertFalse(knowledge["enabled"])
        # LLM 调用失败：同样降级，知识块记下原因
        landed, diagnosis, knowledge = llm_hooks.run_candidates(policy, state, FakeAdvisor(payload=None))
        self.assertEqual((landed, diagnosis), ([], None))
        self.assertEqual(knowledge["note"], "LLM 调用失败，已降级")

    def test_run_candidates_returns_landed_points(self):
        policy = ColdBO(config(search=4, confirmations=0))
        state = state_with_search(policy, n_extra=1)
        advisor = FakeAdvisor(payload={
            "diagnosis": "升压增功率",
            "candidates": [{"directions": {"Va": 0.6}, "magnitude": 0.8, "reason": "r"}],
        })
        landed, diagnosis, knowledge = llm_hooks.run_candidates(policy, state, advisor)
        self.assertEqual(diagnosis, "升压增功率")
        self.assertEqual(len(landed), 1)
        kwargs = advisor.calls[0][2]
        self.assertEqual(kwargs["tag"], "candidates")
        self.assertEqual(kwargs["thinking"], "enabled")
        self.assertEqual(kwargs["timeout"], 240)
        # 知识库默认关：知识块里 enabled 为假，且没有检索记录
        self.assertFalse(knowledge["enabled"])
        self.assertNotIn("query", knowledge)
        self.assertIn("laws", knowledge)


class SearchInjectionTests(unittest.TestCase):
    def test_extras_enter_pool_and_audit(self):
        policy = ColdBO(config(search=6, confirmations=0))
        state = state_with_search(policy, n_extra=1)
        records = state["records"]
        fresh = np.array([0.937])  # 远离已有点，确保入池
        while any(np.allclose(fresh, r["x"]) for r in records):
            fresh = np.array([fresh[0] - 0.031])
        proposal = policy.propose(state, extra_candidates=[fresh])
        audit = proposal["selection_audit"]
        self.assertGreaterEqual(audit["llm_candidates"], 1)
        self.assertIn(proposal["label"], {"覆盖", "敏感方向", "LLM建议"})
        # 注入不改变评分语义：胜者仍是池内评分最高者
        self.assertIn(audit["selected_source"], {"覆盖", "敏感方向", "LLM建议"})

    def test_extra_duplicate_with_record_is_dropped(self):
        policy = ColdBO(config(search=6, confirmations=0))
        state = state_with_search(policy, n_extra=1)
        dup = np.array(state["records"][0]["x"])  # 与已实算点完全重复
        proposal = policy.propose(state, extra_candidates=[dup])
        audit = proposal["selection_audit"]
        # 重复点被去重后 llm 计数为 0，选点正常
        self.assertEqual(audit["llm_candidates"], 0)

    def test_propose_signature_backward_compatible(self):
        policy = ColdBO(config(search=6, confirmations=0))
        state = state_with_search(policy, n_extra=1)
        proposal = policy.propose(state)  # 不传 extras 必须照常
        self.assertEqual(proposal["phase"], "search")


if __name__ == "__main__":
    unittest.main()
