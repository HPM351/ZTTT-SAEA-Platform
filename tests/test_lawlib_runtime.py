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
CREATE TABLE law_bindings (
  vars_key TEXT, law_id TEXT, mapping TEXT, confidence TEXT, adapted TEXT, ts TEXT,
  UNIQUE(vars_key, law_id));
CREATE TABLE pair_proposals (
  vars_key TEXT, pair TEXT, reason TEXT, ts TEXT, UNIQUE(vars_key, pair));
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


class SemanticBindingTests(unittest.TestCase):
    """语义绑定三级匹配与配对建议。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "lawlib.db"
        db = sqlite3.connect(str(self.db_path))
        db.executescript(SCHEMA)
        db.execute("INSERT INTO laws VALUES ('LX','t0','measured','','[\"Va\",\"cathode_r\"]',"
                   "'compensating','Eff','测律','{\"interaction_sign\": {\"(+,+)\": \"positive\"}}',"
                   "'active',3.0,1.0)")
        db.execute("INSERT INTO laws VALUES ('LW','t0','measured','','[\"weird_x\",\"Va\"]',"
                   "'compensating','Eff','异名律','{}','active',3.0,1.0)")
        db.commit()
        db.close()
        patcher = patch.object(lawlib, "DB_PATH", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_normalized_matching(self):
        # cathode_radius ≈ cathode_r，anode_voltage ≈ Va（归一化匹配）
        laws = lawlib.load_laws(["cathode_radius", "anode_voltage", "slot_z2"])
        ids = {l["law_id"] for l in laws}
        self.assertIn("LX", ids)
        self.assertNotIn("LW", ids)     # weird_len 无对应任务变量

    def test_agent_binding_via_cache(self):
        task_vars = ["cathode_radius", "anode_voltage", "weird_length"]
        advisor = type("A", (), {})()
        advisor.ask = lambda *a, **k: {"json": {
            "bindings": [{"law_id": "LW", "mapping": {"weird_len": "weird_length", "Va": "anode_voltage"},
                          "confidence": "medium", "adapted_statement": "异名律(已适配)"}],
            "pairs": [{"vars": ["cathode_radius", "weird_length"], "reason": "测试提案"}]}}
        n_bind, n_pair = lawlib.agent_bind(task_vars, advisor)
        self.assertEqual((n_bind, n_pair), (1, 1))
        laws = lawlib.load_laws(task_vars)
        lw = next(l for l in laws if l["law_id"] == "LW")
        self.assertTrue(lw["bound"])
        self.assertIn("已适配", lw["statement"])

    def _db(self):
        db = sqlite3.connect(str(self.db_path))
        self.addCleanup(db.close)
        return db

    def test_suggest_pairs_laws_then_proposals(self):
        # 规律对（归一化匹配）+ agent 提案补位
        key = lawlib._vars_key(["cathode_radius", "anode_voltage", "weird_length"])
        db = self._db()
        db.execute("INSERT INTO pair_proposals VALUES (?,?,?,?)",
                   (key, '["cathode_radius", "weird_length"]', "r", "t"))
        db.commit()
        pairs = lawlib.suggest_pairs(["cathode_radius", "anode_voltage", "weird_length"])
        self.assertEqual(pairs, [("anode_voltage", "cathode_radius"),
                                 ("cathode_radius", "weird_length")])
        # 可信度不足的律不参与：LX 降到 40%
        db.execute("UPDATE laws SET alpha=1.0, beta=1.5 WHERE law_id='LX'")
        db.commit()
        pairs2 = lawlib.suggest_pairs(["cathode_radius", "anode_voltage", "weird_length"])
        self.assertEqual(pairs2, [("cathode_radius", "weird_length")])

    def test_coldbo_pairs_gate(self):
        def cfg(law_pairs=False):
            c = two_var_config()
            c["algo"]["bo"]["lawAssist"] = {"pairs": law_pairs}
            return c

        # 开关门控：关 -> 硬编码回退（Va+cathode_r 恰好是硬编码对，点数相同）
        p_off = ColdBO(cfg(law_pairs=False))
        labels_off = [pt["label"] for pt in p_off.initial if "联合扰动" in pt["label"]]
        # 规律库当前指向测试库（LX 补偿律 Va⊗cathode_r active 75%）
        p_on = ColdBO(cfg(law_pairs=True))
        labels_on = [pt["label"] for pt in p_on.initial if "联合扰动" in pt["label"]]
        self.assertEqual(len(labels_off), 2)
        self.assertEqual(len(labels_on), 2)     # 同一对，来源不同
        # 惰性求值等价性：max_calls 与预算公式一致
        self.assertEqual(p_on.max_calls, len(p_on.initial) + p_on.search_calls + p_on.confirm_calls)


if __name__ == "__main__":
    unittest.main()
