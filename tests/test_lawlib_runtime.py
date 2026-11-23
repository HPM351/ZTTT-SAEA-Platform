"""规律库运行时接口测试：交互项计算、Beta 回写、双轨退役、prompt 注入降级。"""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.bo_cold import ColdBO  # noqa: E402
from engine import lawlib  # noqa: E402


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def two_var_config():
    return {
        "cstPath": "dummy.cst", "taskName": "lawlib test", "env": {"stableTime": 20},
        "paramsList": [params("Va", 400000, 500000, 600000), params("cathode_r", 10, 11, 12)],
        "targetsList": [
            {"name": "Eff", "path": "eff", "mode": "maximize"},
            {"name": "Freq", "path": "sig", "mode": "target", "extractMethod": "time_fft",
             "target_val": 5.8, "tolerance": 0.1},
        ],
        "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 2, "bo": {"confirmationCount": 0}},
    }


class InteractionReportTests(unittest.TestCase):
    def _records(self, policy):
        x0 = policy.anchor
        i_va, i_ca = policy.names.index("Va"), policy.names.index("cathode_r")
        s = policy.step

        def pt(mods, eff, axis=None, pair=None):
            x = list(x0)
            for i, d in mods:
                x[i] = x[i] + d * s
            return {"x": x, "metrics": {"Eff": eff}, "label": "t", "axis": axis, "pair": pair}

        # base=10, Va+ 主效应 -2, cath+ 主效应 -1, 联合(++) 0 -> 交互 = 0-(-2)-(-1) = +3
        return [
            pt([], 10.0),
            pt([(i_va, +1)], 8.0, axis=i_va),
            pt([(i_va, -1)], 12.0, axis=i_va),
            pt([(i_ca, +1)], 9.0, axis=i_ca),
            pt([(i_ca, -1)], 11.0, axis=i_ca),
            pt([(i_va, +1), (i_ca, +1)], 10.0, pair=[i_va, i_ca]),
        ]

    def test_interaction_values(self):
        policy = ColdBO(two_var_config())
        recs = self._records(policy)
        rep = policy.interaction_report(recs)
        self.assertIn("Eff", rep)
        key = [k for k in rep["Eff"] if k[2] > 0][0]
        v = rep["Eff"][key]
        self.assertAlmostEqual(v["main_a"], -2.0, places=6)
        self.assertAlmostEqual(v["main_b"], -1.0, places=6)
        self.assertAlmostEqual(v["joint"], 0.0, places=6)
        self.assertAlmostEqual(v["interaction"], 3.0, places=6)
        self.assertAlmostEqual(v["ratio"], 1.0, places=6)

    def test_empty_when_no_pairs(self):
        policy = ColdBO(two_var_config())
        rep = policy.interaction_report([{"x": list(policy.anchor),
                                          "metrics": {"Eff": 1.0}}])
        self.assertEqual(rep, {})


SCHEMA = """
CREATE TABLE laws (
  law_id TEXT PRIMARY KEY, created_at TEXT,
  source TEXT, source_ref TEXT,
  vars TEXT, relation TEXT, metric TEXT,
  statement TEXT, sign_params TEXT,
  status TEXT, alpha REAL, beta REAL);
CREATE TABLE law_usage (
  usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
  law_id TEXT, ts TEXT, task_id TEXT,
  binding TEXT, applied_as TEXT,
  outcome TEXT DEFAULT 'no_data', evidence TEXT);
"""


class LawlibRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "lawlib.db"
        db = sqlite3.connect(str(self.db_path))
        db.executescript(SCHEMA)
        db.execute("INSERT INTO laws VALUES ('LX','t0','measured','','[\"Va\",\"cathode_r\"]',"
                   "'compensating','Eff','测律','{\"interaction_sign\": {\"(+,+)\": \"positive\"}}',"
                   "'active',2.0,1.0)")
        db.execute("INSERT INTO laws VALUES ('LY','t0','measured','','[\"slot_z2\"]',"
                   "'monotone','频率','缝长降频','{\"sign\": \"negative\"}','active',2.0,1.0)")
        db.commit()
        db.close()
        patcher = patch.object(lawlib, "DB_PATH", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_load_laws_filters(self):
        laws = lawlib.load_laws(["Va", "cathode_r"])
        self.assertEqual([l["law_id"] for l in laws], ["LX"])   # LY 变量不匹配
        self.assertAlmostEqual(laws[0]["cred"], 2 / 3, places=2)

    def test_confirmed_updates_alpha(self):
        lawlib.record_outcome("LX", "taskA", "pair_probe", "confirmed", {})
        db = sqlite3.connect(str(self.db_path))
        a, b = db.execute("SELECT alpha, beta FROM laws WHERE law_id='LX'").fetchone()
        db.close()
        self.assertEqual((a, b), (3.0, 1.0))

    def test_falsify_needs_two_distinct_tasks(self):
        lawlib.record_outcome("LX", "taskA", "pair_probe", "violated", {})
        db = sqlite3.connect(str(self.db_path))
        status = db.execute("SELECT status FROM laws WHERE law_id='LX'").fetchone()[0]
        db.close()
        self.assertEqual(status, "active")       # 单任务反证不定罪
        lawlib.record_outcome("LX", "taskB", "pair_probe", "violated", {})
        db = sqlite3.connect(str(self.db_path))
        status = db.execute("SELECT status FROM laws WHERE law_id='LX'").fetchone()[0]
        db.close()
        self.assertEqual(status, "falsified")    # 跨任务 x2 触发证伪

    def test_dormant_after_five_flat_uses(self):
        for _ in range(5):
            lawlib.record_outcome("LY", "taskZ", "monotone_check", "neutral", {})
        db = sqlite3.connect(str(self.db_path))
        status = db.execute("SELECT status FROM laws WHERE law_id='LY'").fetchone()[0]
        db.close()
        self.assertEqual(status, "dormant")

    def test_writeback_pair_probe(self):
        policy = ColdBO(two_var_config())
        i_va, i_ca = policy.names.index("Va"), policy.names.index("cathode_r")
        s = policy.step
        x0 = policy.anchor

        def pt(mods, eff, axis=None, pair=None):
            x = list(x0)
            for i, d in mods:
                x[i] = x[i] + d * s
            return {"x": x, "metrics": {"Eff": eff}, "label": "t", "axis": axis, "pair": pair}

        recs = [
            pt([], 10.0),
            pt([(i_va, +1)], 8.0, axis=i_va), pt([(i_va, -1)], 12.0, axis=i_va),
            pt([(i_ca, +1)], 9.0, axis=i_ca), pt([(i_ca, -1)], 11.0, axis=i_ca),
            # 联合(++) = 20 -> 交互 = 10 - (-2) - (-1) = +13，同向显著 -> LX confirmed
            pt([(i_va, +1), (i_ca, +1)], 20.0, pair=[i_va, i_ca]),
        ]
        lawlib.writeback_task_outcomes("taskW", policy, recs)
        db = sqlite3.connect(str(self.db_path))
        rows = db.execute("SELECT outcome, applied_as FROM law_usage WHERE law_id='LX'").fetchall()
        a = db.execute("SELECT alpha FROM laws WHERE law_id='LX'").fetchone()[0]
        db.close()
        self.assertEqual(rows, [("confirmed", "pair_probe")])
        self.assertEqual(a, 3.0)

    def test_writeback_degrades_without_db(self):
        with patch.object(lawlib, "DB_PATH", Path("Z:/nonexistent/lawlib.db")):
            lawlib.writeback_task_outcomes("t", ColdBO(two_var_config()), [])  # 不抛异常即通过


if __name__ == "__main__":
    unittest.main()
