"""规律对账测试：LLM 自报"用了哪条规律"，它的候选方向是否真的与之相符。

验证对象是"LLM 倾向于多报"——用候选方向的数值核对，不读 LLM 的文字。
只对单变量单调规律判定；补偿律与定性规律记为 not_checkable，不硬凑结论。
测试不依赖真实规律库：用临时库。
"""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import law_audit  # noqa: E402

SCHEMA = """
CREATE TABLE laws (law_id TEXT PRIMARY KEY, created_at TEXT, source TEXT, source_ref TEXT,
  vars TEXT, relation TEXT, metric TEXT, statement TEXT, sign_params TEXT,
  status TEXT, alpha REAL, beta REAL);
"""

# 三条单变量单调规律 + 一条补偿律 + 一条定性律，与本机规律库同类
LAWS = [
    ("L003", '["slot_z2"]', "monotone", '{"sign": "negative"}'),          # 缝长增大 -> 频率下降
    ("L004", '["anode_cavity_r"]', "monotone", '{"sign": "negative"}'),   # 腔半径增大 -> 频率下降
    ("L006", '["cathode_r"]', "monotone", '{"sign": "positive"}'),        # 阴极半径增大 -> 功率上升
    ("L001", '["Va", "cathode_r"]', "compensating", '{"interaction_sign": {"(+,+)": "positive"}}'),
    ("L007", '["slot_angle", "slot_z2"]', "qualitative", '{}'),
]


class LawAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "laws.db"
        con = sqlite3.connect(str(self.db))
        con.executescript(SCHEMA)
        con.executemany("INSERT INTO laws VALUES (?, 't', 'measured', '', ?, ?, 'm', 's', ?, 'active', 3, 1)",
                        LAWS)
        con.commit(); con.close()
        self.addCleanup(self.tmp.cleanup)

    def _check(self, candidates, claimed, state="no_feasible_band_below"):
        return law_audit.check_candidates(candidates, claimed, state, self.db)

    def test_frequency_low_wants_shorter_slot(self):
        """频率偏低要升频。L003 缝长增大则频率下降，所以缝长应该减小。候选减小缝长 = 相符。"""
        v = self._check([{"directions": {"slot_z2": -0.8, "cathode_r": 0.2}}], ["L003"])
        self.assertEqual(v["L003"]["result"], "consistent")
        self.assertIn("应往-", v["L003"]["detail"])

    def test_opposite_direction_is_contradicted(self):
        """频率偏低，候选却增大缝长（会进一步降频）= 与自报的 L003 相反 → 多报的证据。"""
        v = self._check([{"directions": {"slot_z2": +0.8}}], ["L003"])
        self.assertEqual(v["L003"]["result"], "contradicted")

    def test_overshoot_flips_the_expected_direction(self):
        """同一个候选（减小缝长），在过冲后（要降频）就变成了不相符——期望方向由状态决定。"""
        v = self._check([{"directions": {"slot_z2": -0.8}}], ["L003"], state="no_feasible_band_above")
        self.assertEqual(v["L003"]["result"], "contradicted")
        self.assertIn("应往+", v["L003"]["detail"])

    def test_untouched_when_candidates_do_not_move_the_variable(self):
        """自报了 L004，但 5 个候选都没动腔半径 = 谈不上用没用。"""
        cands = [{"directions": {"slot_z2": -0.5}} for _ in range(5)]
        v = self._check(cands, ["L004"])
        self.assertEqual(v["L004"]["result"], "untouched")

    def test_mixed_when_candidates_disagree(self):
        cands = [{"directions": {"slot_z2": -0.5}}, {"directions": {"slot_z2": +0.5}}]
        v = self._check(cands, ["L003"])
        self.assertEqual(v["L003"]["result"], "mixed")
        self.assertEqual((v["L003"]["agree"], v["L003"]["total"]), (1, 2))

    def test_compensating_and_qualitative_are_not_auto_judged(self):
        """补偿律、定性律没有唯一的数值定义，不判定。"""
        cands = [{"directions": {"Va": 0.5, "cathode_r": 0.5, "slot_angle": 0.3, "slot_z2": 0.3}}]
        v = self._check(cands, ["L001", "L007"])
        self.assertEqual(v["L001"]["result"], "not_checkable")
        self.assertEqual(v["L007"]["result"], "not_checkable")

    def test_in_band_has_no_direction_to_check(self):
        """定值指标已在带内时，没有"该往哪边走"，不判定。"""
        v = self._check([{"directions": {"slot_z2": -0.8}}], ["L003"], state="feasible_improving")
        self.assertEqual(v["L003"]["result"], "not_checkable")

    def test_unknown_law_id(self):
        v = self._check([{"directions": {"slot_z2": -0.8}}], ["L999"])
        self.assertEqual(v["L999"]["result"], "not_checkable")

    def test_overclaiming_is_detectable(self):
        """多报的形态：LLM 报了 3 条规律，但候选只动了缝长——
        L003 真的用了（相符）；L004、L006 报了却完全没涉及。
        对账要把"报了却没涉及"单独标出来，而不是笼统算作'用了'。"""
        cands = [{"directions": {"slot_z2": -1.0, "plug_angle": 0.6}},
                 {"directions": {"slot_z2": -1.0, "cathode_r": 0.0}}]        # 显式给 0 也算没动
        v = self._check(cands, ["L003", "L004", "L006"])
        self.assertEqual(v["L003"]["result"], "consistent")
        self.assertEqual(v["L004"]["result"], "untouched")
        self.assertEqual(v["L006"]["result"], "untouched")
        s = law_audit.summarize([v])
        self.assertIn("方向相符 1", s)
        self.assertIn("候选未涉及 2", s)

    def test_full_direction_table(self):
        """一条规律在每个候选里都出现、且方向都相符，才算相符；有一个反着就是 mixed。"""
        v = self._check([{"directions": {"slot_z2": -0.3}}, {"directions": {"slot_z2": -0.9}},
                         {"directions": {"slot_z2": -0.5}}], ["L003"])
        self.assertEqual((v["L003"]["agree"], v["L003"]["total"]), (3, 3))
        v = self._check([{"directions": {"slot_z2": -0.3}}, {"directions": {"slot_z2": +0.9}}], ["L003"])
        self.assertEqual((v["L003"]["agree"], v["L003"]["total"]), (1, 2))

    def test_missing_db_does_not_crash(self):
        v = law_audit.check_candidates([{"directions": {"slot_z2": -1.0}}], ["L003"],
                                       "no_feasible_band_below", Path("Z:/nope/laws.db"))
        self.assertEqual(v["L003"]["result"], "not_checkable")

    def test_summarize_empty(self):
        self.assertIn("无法对账", law_audit.summarize([]))
        self.assertIn("无法对账", law_audit.summarize([{}]))


if __name__ == "__main__":
    unittest.main()
