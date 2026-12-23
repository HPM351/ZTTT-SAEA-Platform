"""规律库运行时接口测试：语义绑定的三级匹配与验收闸、prompt 注入。运行中回写和配对建议已随清洗删除。"""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import lawlib  # noqa: E402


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


class SemanticBindingTests(unittest.TestCase):
    """语义绑定三级匹配与验收闸。"""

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

    def test_load_laws_filters_by_variable(self):
        # LX 两个变量都在任务里才载入；可信度是 Beta 后验
        laws = lawlib.load_laws(["Va", "cathode_r", "slot_z2"])
        self.assertEqual([l["law_id"] for l in laws], ["LX"])
        self.assertAlmostEqual(laws[0]["cred"], 0.75, places=2)

    def test_normalized_matching(self):
        # cathode_radius ≈ cathode_r，anode_voltage ≈ Va（归一化匹配）
        laws = lawlib.load_laws(["cathode_radius", "anode_voltage", "slot_z2"])
        ids = {l["law_id"] for l in laws}
        self.assertIn("LX", ids)
        self.assertNotIn("LW", ids)     # weird_len 无对应任务变量

    def test_no_prefix_matches_or_ambiguous_aliases(self):
        self.assertEqual(lawlib.load_laws(["vacuum", "cathode_rod"]), [])
        self.assertEqual(lawlib.load_laws(["Va", "cathode-radius", "cathode_radius"]), [])
        hit = lawlib.load_laws(["Va", "cathode_radius", "cathode_r"])
        self.assertEqual(hit[0]["mapping"]["cathode_r"], "cathode_r")

    def test_explicit_exclusion_replaces_only_this_projects_cached_semantics(self):
        names = ["Va", "w"]
        work, _ = lawlib.binding_block(names)
        one, two = "first/tube.cst", "second/tube.cst"
        item = {"law_id": "LW", "mapping": {"Va": "Va", "weird_x": "w"}, "confidence": "high"}
        self.assertEqual(lawlib.store_binding(names, work, {"bindings": [item]}, scope=one), 1)
        self.assertEqual(lawlib.load_laws(names, scope=one)[0]["law_id"], "LW")
        self.assertEqual(lawlib.load_laws(names, scope=two), [])
        self.assertEqual(lawlib.load_laws(names), [])
        item["mapping"]["weird_x"] = None
        self.assertEqual(lawlib.store_binding(names, work, {"bindings": [item]}, scope=one), 0)
        self.assertEqual(lawlib.load_laws(names, scope=one), [])

    def test_dormant_laws_are_absent_from_both_binding_and_prompt(self):
        with self._db() as db:
            db.execute("UPDATE laws SET status = 'dormant' WHERE law_id='LX'")
        names = ["Va", "cathode_r"]
        self.assertEqual(lawlib.load_laws(names), [])
        self.assertNotIn("LX", lawlib.binding_block(names)[1])

    def test_agent_binding_via_cache(self):
        task_vars = ["cathode_radius", "anode_voltage", "weird_length"]
        advisor = type("A", (), {})()
        advisor.ask = lambda *a, **k: {"json": {
            "bindings": [{"law_id": "LW", "mapping": {"weird_x": "weird_length", "Va": "anode_voltage"},
                          "confidence": "medium", "adapted_statement": "异名律(已适配)"}]}}
        n_bind = lawlib.agent_bind(task_vars, advisor)
        self.assertEqual(n_bind, 1)
        laws = lawlib.load_laws(task_vars)
        lw = next(l for l in laws if l["law_id"] == "LW")
        self.assertTrue(lw["bound"])
        self.assertEqual(lw["statement"], "异名律")
        self.assertEqual(lw["mapping"]["weird_x"], "weird_length")
        self.assertFalse(lw["reviewed"])

    def _db(self):
        db = sqlite3.connect(str(self.db_path))
        self.addCleanup(db.close)
        return db

    def test_confidence_gate_blocks_low(self):
        """置信度闸：agent 自报 low 的绑定只留档，不进 prompt。"""
        task_vars = ["Va", "cathode_r", "weird_length"]
        advisor = type("A", (), {})()
        advisor.ask = lambda *a, **k: {"json": {
            "bindings": [{"law_id": "LW", "mapping": {"weird_x": "weird_length", "Va": "Va"},
                          "confidence": "low", "adapted_statement": "低置信"}]}}
        lawlib.agent_bind(task_vars, advisor)
        db = sqlite3.connect(str(self.db_path))
        n = db.execute("SELECT COUNT(*) FROM law_bindings WHERE law_id='LW'").fetchone()[0]
        db.close()
        self.assertEqual(n, 1)                                   # 留档
        self.assertNotIn("LW", {l["law_id"] for l in lawlib.load_laws(task_vars)})   # 不采用

    def test_consistency_gate_blocks_split_binding(self):
        """一致性闸：同一规律变量被绑到两个不相关任务变量 -> 两条规律整组作废。

        复现 ACO-RM-PIC 实测错绑：L001.cathode_r->R_cath_emit，L006.cathode_r->rcathode。
        """
        key = lawlib._vars_key(["Va", "R_cath_emit", "rcathode", "weird_length"])
        db = sqlite3.connect(str(self.db_path))
        db.execute("INSERT INTO laws VALUES ('LZ','t0','measured','','[\"weird_x\",\"Va\"]',"
                   "'compensating','Eff','异名律','{}','active',3.0,1.0)")
        db.execute("INSERT INTO laws VALUES ('LSPLIT','t0','measured','','[\"cathode_r\",\"Va\"]',"
                   "'compensating','Eff','同物律','{}','active',3.0,1.0)")
        # 复现 ACO-RM-PIC 实测错绑：两条规律都含 cathode_r，agent 却绑到了两个不同任务变量
        db.execute("INSERT INTO law_bindings VALUES (?,?,?,?,?,?)",
                   (key, "LX", json.dumps({"Va": "Va", "cathode_r": "R_cath_emit"}), "high", "", "t"))
        db.execute("INSERT INTO law_bindings VALUES (?,?,?,?,?,?)",
                   (key, "LSPLIT", json.dumps({"Va": "Va", "cathode_r": "rcathode"}), "high", "", "t"))
        db.execute("INSERT INTO law_bindings VALUES (?,?,?,?,?,?)",
                   (key, "LZ", json.dumps({"weird_x": "weird_length", "Va": "Va"}), "high", "", "t"))
        db.commit()
        db.close()
        ids = {l["law_id"] for l in lawlib.load_laws(["Va", "R_cath_emit", "rcathode", "weird_length"])}
        self.assertNotIn("LX", ids)      # cathode_r 分裂：两条都作废（哪怕各自信报 high）
        self.assertNotIn("LSPLIT", ids)
        self.assertIn("LZ", ids)         # 不涉及该变量的规律不受牵连

    def test_numeric_sanity_blocks_implausible_values(self):
        """数值健全性：阴极/腔半径比明显不合理 -> 作废；合理 -> 放行。"""
        task_vars = ["Va", "cathode_r", "anode_cavity_r"]
        key = lawlib._vars_key(task_vars)
        db = sqlite3.connect(str(self.db_path))
        db.execute("INSERT INTO laws VALUES ('LQ','t0','measured','','[\"anode_cavity_r\",\"cathode_r\"]',"
                   "'compensating','Eff','腔阴律','{}','active',3.0,1.0)")
        db.execute("INSERT INTO law_bindings VALUES (?,?,?,?,?,?)",
                   (key, "LQ", json.dumps({"anode_cavity_r": "anode_cavity_r",
                                            "cathode_r": "cathode_r"}), "high", "", "t"))
        db.commit()
        db.close()
        good = {"Va": 500000, "cathode_r": 11.0, "anode_cavity_r": 28.0}     # 比 0.39
        bad = {"Va": 500000, "cathode_r": 5.0, "anode_cavity_r": 60.0}       # 比 0.08
        self.assertIn("LQ", {l["law_id"] for l in lawlib.load_laws(task_vars, values=good)})
        self.assertNotIn("LQ", {l["law_id"] for l in lawlib.load_laws(task_vars, values=bad)})
        self.assertIn("LQ", {l["law_id"] for l in lawlib.load_laws(task_vars)})   # 无值则放行

    def test_numeric_sanity_blocks_voltage_magnitude(self):
        """数值健全性：电压量级不符（把 Va 绑到非电压变量）-> 作废。"""
        task_vars = ["Vaa", "cathode_r"]
        key = lawlib._vars_key(task_vars)
        db = sqlite3.connect(str(self.db_path))
        db.execute("INSERT INTO law_bindings VALUES (?,?,?,?,?,?)",
                   (key, "LX", json.dumps({"Va": "Vaa", "cathode_r": "cathode_r"}), "high", "", "t"))
        db.commit()
        db.close()
        self.assertIn("LX", {l["law_id"] for l in lawlib.load_laws(task_vars, values={"Vaa": 450000, "cathode_r": 8.0})})
        self.assertNotIn("LX", {l["law_id"] for l in lawlib.load_laws(task_vars, values={"Vaa": 12.5, "cathode_r": 8.0})})


if __name__ == "__main__":
    unittest.main()
