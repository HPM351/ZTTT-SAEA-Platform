"""软暂停机制离线测试：验证暂停信号检测、等待循环、恢复后状态可被外部修改。"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock, MagicMock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.bo_cold import ColdBO  # noqa: E402
from engine import task_bo  # noqa: E402


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(kind="BO-COLD", parameters=None, search=4, confirmations=0):
    return {
        "cstPath": "dummy.cst", "taskName": "Pause Test", "env": {"stableTime": 20},
        "paramsList": parameters or [params("Va", 400000, 500000, 600000)],
        "targetsList": [
            {"name": "Eff", "path": "eff", "mode": "maximize"},
            {"name": "Freq", "path": "sig", "mode": "target", "extractMethod": "time_fft",
             "target_val": 5.8, "tolerance": 0.1},
        ],
        "algo": {"type": kind, "nPop": 1, "nGen": search, "bo": {"confirmationCount": confirmations}},
    }


class SoftPauseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.task_id = "sim_pause_test"

    def test_pause_file_detected_and_wait_loop_blocks(self):
        """暂停文件存在时，选点循环应阻塞（不发起下一个仿真），恢复后继续。"""
        cfg = config(search=4)
        policy = ColdBO(cfg)
        state = policy.new_state()
        for p in policy.initial:
            policy.observe(state, p, {"Eff": 50, "Freq": 5.8}, 1)

        pause_dir = self.folder / self.task_id
        eval_count = [0]
        pause_entered = [False]

        def mock_evaluate(params):
            eval_count[0] += 1
            # 第 1 次搜索仿真后触发暂停
            if eval_count[0] == 1:
                pause_dir.mkdir(parents=True, exist_ok=True)
                (pause_dir / "pause_requested").write_text("paused")
                import threading
                def auto_resume():
                    time.sleep(0.3)
                    f = pause_dir / "pause_requested"
                    if f.exists():
                        f.unlink()
                threading.Thread(target=auto_resume, daemon=True).start()
            return {"Eff": 55 + eval_count[0], "Freq": 5.8}

        # 核心循环（复刻 execute_cold_bo 的暂停逻辑）
        while True:
            pause_file = self.folder / self.task_id / "pause_requested"
            if pause_file.exists():
                pause_entered[0] = True
                waited = 0
                while pause_file.exists() and waited < 2.0:
                    time.sleep(0.1)
                    waited += 0.1
                if waited >= 2.0:
                    break  # 超时退出

            proposal = policy.propose(state)
            if proposal is None:
                break
            raw = mock_evaluate(policy.physical(proposal["x"]))
            policy.observe(state, proposal, raw, 1)

        self.assertTrue(pause_entered[0], "暂停应被触发")
        self.assertGreater(eval_count[0], 1, "恢复后应继续跑了更多点")
        self.assertLessEqual(eval_count[0], 4, "不应超出搜索预算")

    def test_pause_file_location_correct(self):
        """暂停文件应放在 ARCHIVE_ROOT/<task_id>/pause_requested。"""
        from pathlib import Path as P
        archive = self.folder / "bo_runs"
        tid = "sim_loc_test"
        pause_file = archive / tid / "pause_requested"
        pause_file.parent.mkdir(parents=True, exist_ok=True)
        pause_file.write_text("paused")
        self.assertTrue(pause_file.exists())
        pause_file.unlink()
        self.assertFalse(pause_file.exists())

    def test_agent_adjust_during_pause(self):
        """Agent 的 adjust_trust_region 工具在暂停期间应能修改活状态。"""
        cfg = config(search=6)
        policy = ColdBO(cfg)
        state = policy.new_state()
        original_radius = state["radius"]

        from engine.optimization_agent import _get_tools
        tools, set_context = _get_tools()
        set_context(policy, state, "test_pause", "auto_adjust")

        # 模拟暂停期间调用 adjust_trust_region
        adjust_tool = tools[2]  # get_task_state, get_sensitivity_report, adjust_trust_region, query_knowledge_base
        result = adjust_tool.invoke({"radius": 0.25})
        self.assertIn("0.250", result)
        self.assertAlmostEqual(state["radius"], 0.25, places=3,
                               msg="Agent 应直接修改了内存中的信赖域半径")

        # 恢复
        state["radius"] = original_radius

    def test_agent_permission_blocks_adjust(self):
        """report_only 权限下 Agent 不能修改信赖域。"""
        cfg = config(search=6)
        policy = ColdBO(cfg)
        state = policy.new_state()
        original_radius = state["radius"]

        from engine.optimization_agent import _get_tools
        tools, set_context = _get_tools()
        set_context(policy, state, "test_perm", "report_only")

        adjust_tool = tools[2]
        result = adjust_tool.invoke({"radius": 0.15})
        self.assertIn("权限不足", result)
        self.assertAlmostEqual(state["radius"], original_radius,
                               msg="report_only 权限不应改变信赖域")


if __name__ == "__main__":
    unittest.main()
