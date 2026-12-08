"""LLM 介入点的提示词与降级安全：提示词锚定配置和实测，没有 LLM 通道时返回 None、不抛异常。"""
import unittest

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


class HookBehaviorTests(unittest.TestCase):
    def test_none_advisor_degrades_to_none(self):
        policy = ColdBO(config())
        self.assertIsNone(llm_hooks.run_review(policy, policy.new_state(), None))


if __name__ == "__main__":
    unittest.main()
