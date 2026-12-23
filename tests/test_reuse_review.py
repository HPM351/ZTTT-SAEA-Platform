"""临时库验证复验计划、来源隔离和频带变更。"""
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_task_reuse as fixtures
from engine import task_reuse as reuse
from engine.bo_cold import ColdBO
from schemas import BoConfig


class ReuseRegression(unittest.TestCase):
    def test_integer_range(self):
        for val in (True, -1, 1.9, 13, "2"):
            with self.subTest(val=val):
                with self.assertRaises(ValueError):
                    ColdBO(fixtures.current_config(reuse={"verify": val}))
                with self.assertRaises(ValueError):
                    BoConfig(reuse={"verify": val})
        for val in (0, 12):
            self.assertEqual(BoConfig(reuse={"verify": val}).reuse["verify"], val)

    def test_previous_valid(self):
        self.assertIs(reuse._previous({"_bo": {}}, SimpleNamespace(is_valid=True))["feasible"], True)

    def test_changed_band(self):
        data = {"功率": 1, "频率": 5.8, "频率_side_ratio": 0, "功率_fluc_rel": 0.02}
        curve = {"频率_curve": {"x": [5.7, 5.8, 5.83, 5.87, 6.0], "y": [0, 1, 0, 0.9, 0]}}
        for tol, expected in ((0.05, 0.9), (0.07, 0), (0.2, 0)):
            policy = ColdBO(fixtures.current_config(tol=tol))
            new = dict(data)
            reuse.update_band(policy, fixtures.old_config(), new, curve)
            self.assertAlmostEqual(new["频率_side_ratio"], expected)
            self.assertEqual(policy.assess(new)["feasible"], expected == 0)
        reuse.update_band(policy, fixtures.old_config(), data, {})
        self.assertNotIn("频率_side_ratio", data)
        self.assertFalse(policy.assess(data)["feasible"])
        self.assertEqual(policy.assess(data)["objective"], 1)

    def test_private_tasks_and_frozen_budget(self):
        dbcase = fixtures.ReusePlanTests()
        self.addCleanup(dbcase.doCleanups)
        dbcase.setUp()
        with dbcase.sessions.begin() as db:
            cfg = {**fixtures.old_config(), "cstPath": "unrelated.cst"}
            db.add(fixtures.Task(id="secret-id", cst_path="unrelated.cst", name="secret-name",
                                 config_json=cfg, status="completed"))
        cfg = fixtures.current_config(reuse={"verify": 4})
        policy = ColdBO(cfg)
        report = reuse.plan(policy, factory=dbcase.sessions)
        self.assertNotIn("secret", json.dumps(report))
        policy.adopt_reuse(report)
        saved = policy.reuse_report
        self.assertEqual(len(saved["verify"]), 1)
        self.assertEqual(sum(bool(q["reverify"]) for q in saved["candidates"]), 1)
        self.assertEqual(saved["budget"]["total"], policy.max_calls)
        self.assertEqual(saved["budget"]["verify_used"], 1)
        self.assertIn("工程文件摘要", reuse.message(saved))
        cfg["bo_reuse_plan"] = json.loads(json.dumps(saved))
        cfg["algo"]["nGen"] += 2
        resumed = ColdBO(cfg)
        self.assertEqual(resumed.max_calls, policy.max_calls + 2)
        self.assertEqual(len(resumed.reuse_points), 1)
        resumed.grid_steps = [len(resumed.initial) + resumed.search_calls - 1]
        with self.assertRaises(ValueError):
            resumed.validate_grid_budget()


if __name__ == "__main__":
    unittest.main()
