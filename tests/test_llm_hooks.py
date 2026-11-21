"""LLM-0 事前体检与 LLM-1 空间审计：prompt 锚定数据、降级安全、状态持久化。"""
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
    def __init__(self, payload=None, fail=False):
        self.payload, self.fail = payload, fail
        self.calls = []

    def ask(self, system, user, **kwargs):
        self.calls.append((system, user, kwargs))
        if self.fail:
            return None
        return {"text": "json", "json": self.payload, "meta": {"latency_s": 1, "usage": {}}}


def sensitivity_records(policy):
    """用真实 initial 点（带 axis 元数据）造全不可行的敏感度记录，频率全部出带。"""
    state = policy.new_state()
    for p in policy.initial:
        policy.observe(state, p, {"Eff": 30 + 40 * p["x"][0], "Freq": 6.5}, 1)
    return state


class PromptTests(unittest.TestCase):
    def test_precheck_prompt_covers_bounds_and_constraints(self):
        policy = ColdBO(config())
        text = llm_hooks.precheck_prompt(policy)
        self.assertIn("400000", text)            # 变量范围
        self.assertIn("Freq", text)              # 约束指标
        self.assertIn("risk_level", text)        # 输出契约

    def test_space_audit_prompt_carries_hits_gradients_and_verdict_schema(self):
        policy = ColdBO(config())
        state = sensitivity_records(policy)
        text = llm_hooks.space_audit_prompt(policy, state["records"])
        self.assertIn(f"可行点数量: 0/{len(policy.initial)}", text)  # 全部不可行的事实必须呈现
        self.assertIn("Va=", text)               # 灵敏度梯度
        self.assertIn("out_of_bounds", text)     # 判定枚举
        self.assertIn("new_bound", text)         # 提案字段


class HookBehaviorTests(unittest.TestCase):
    def test_none_advisor_degrades_to_none(self):
        policy = ColdBO(config())
        state = sensitivity_records(policy)
        self.assertIsNone(llm_hooks.run_precheck(policy, None))
        self.assertIsNone(llm_hooks.run_space_audit(policy, state, None))

    def test_space_audit_result_is_stored_in_state_for_checkpoint(self):
        policy = ColdBO(config())
        state = sensitivity_records(policy)
        payload = {"verdict": "out_of_bounds",
                   "proposals": [{"variable": "Va", "new_bound": [400000, 620000], "reason": "r"}]}
        advisor = FakeAdvisor(payload=payload)
        result = llm_hooks.run_space_audit(policy, state, advisor)
        self.assertEqual(result["json"], payload)
        self.assertEqual(state["space_audit"], payload)
        self.assertEqual(advisor.calls[0][2]["tag"], "space_audit")

    def test_advisor_degrade_returns_none_without_touching_state(self):
        policy = ColdBO(config())
        state = sensitivity_records(policy)
        self.assertIsNone(llm_hooks.run_space_audit(policy, state, FakeAdvisor(fail=True)))
        self.assertNotIn("space_audit", state)


if __name__ == "__main__":
    unittest.main()
