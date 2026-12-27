"""运行时资料的边界。只用本地种子库的只读连接和临时记录。"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from engine import lawlib, optimization_agent, rag_local
from engine.kb_evidence import MANUAL, REVIEW, TEXTBOOK, manual_chapter
from engine.kb_sources import PAPERS
from engine.law_catalog import CATALOG
from tools.lawlib_seed import sync
from tools.release_payload import ENGINE


def hit(source, page=1, **kwargs):
    return {"source": source, "page": page, "chapter": "不可靠书签", "content": "未校对公式", **kwargs}


class EvidenceTests(unittest.TestCase):
    def test_chapter_index_follows_scan_including_missing_bookmarks(self):
        self.assertTrue(manual_chapter(85).startswith("第三章"))
        self.assertTrue(manual_chapter(86).startswith("第四章"))
        self.assertIn("第十三章", manual_chapter(464))
        self.assertIn("第十四章", manual_chapter(512))
        self.assertIn("附录", manual_chapter(562))
        result = rag_local.format_evidence([hit(MANUAL, 487)])
        self.assertIn("第十三章", result)
        self.assertIn("印刷 455、475", result)
        self.assertNotIn("未校对公式", result)
        self.assertNotIn("不可靠书签", result)

    def test_definitions_are_scoped_and_chapter_seven_is_not_a_paper(self):
        text = rag_local.format_evidence([hit(TEXTBOOK, 292), hit(MANUAL, 378), hit(REVIEW, 7)])
        for token in ("脉宽", "另行定义", "角频率", "式 (7.8)", "2r_a", "不能判定起振", "10.1063/1.5100028"):
            self.assertIn(token, text)
        self.assertNotIn("未校对公式", text)

    def test_unregistered_and_invalid_hits_do_not_authorize_a_citation(self):
        for item in (None, [], [None], [hit("伪造\n第十三章")], [hit(MANUAL, -4)], [hit(MANUAL, "487 篡改")],
                     [hit(TEXTBOOK, 277)], [hit(REVIEW, 21)], [hit(["not a name"])]):
            self.assertEqual(rag_local.format_evidence(item, "Hull"), "")

    def test_each_article_has_a_unique_doi_and_no_free_text_reaches_the_model(self):
        self.assertEqual(len({row.doi.lower() for row in PAPERS.values()}), len(PAPERS))
        for source, paper in PAPERS.items():
            with self.subTest(source=source):
                text = rag_local.format_evidence([hit(source), hit(source, paper.last_page)])
                self.assertEqual(text.count(paper.doi), 1)
                self.assertIn(paper.scope, text)
                self.assertNotIn("未校对公式", text)
                if paper.kind in {"其他器件", "传输部件"}:
                    self.assertIn("不支持磁控管整管性能结论", text)

    def test_agent_calls_the_same_evidence_filter_as_plain_review(self):
        tools, _ = optimization_agent._get_tools()
        hits = [hit(MANUAL, 40)]
        with patch.object(rag_local, "search", return_value=hits):
            self.assertEqual(tools[3].invoke({"query": "Hull"}), rag_local.format_evidence(hits, "Hull"))
        with patch.object(rag_local, "search", return_value=[]):
            self.assertIn("没有可核对", tools[3].invoke({"query": "效率"}))

    def test_release_contains_modules_and_only_the_reviewed_seed(self):
        for name in ("kb_evidence", "kb_sources", "law_catalog"):
            self.assertIn(f"engine/{name}.py", ENGINE)
        path = Path(__file__).resolve().parents[1] / "knowledge" / "lawlib.seed.db"
        self.assertNotRegex(path.read_bytes(), rb"(?i)\b(?:sim|cst)_[a-f0-9]{10,}\b")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            rows = {r["law_id"]: r for r in db.execute("SELECT * FROM laws")}
            self.assertEqual(set(rows), set(CATALOG))
            for lid, law in CATALOG.items():
                row = rows[lid]
                self.assertEqual((row["statement"], row["source_ref"], row["status"]),
                                 (law.statement, law.source_ref, law.status))
                self.assertTrue(law.matches(row))
                self.assertEqual(json.loads(row["sign_params"]), {})
            for table in ("law_bindings", "pair_proposals", "law_usage"):
                self.assertFalse(db.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_sync_and_runtime_preserve_user_edits_history_and_retired_state(self):
        with closing(sqlite3.connect(":memory:")) as db:
            self.assertEqual(set(sync(db)), set(CATALOG))
            db.execute("UPDATE laws SET statement='自定义说法' WHERE law_id='L001'")
            db.execute("UPDATE laws SET status='falsified' WHERE law_id='L002'")
            db.execute("UPDATE laws SET vars='[]' WHERE law_id='L003'")
            db.execute("UPDATE laws SET status='candidate', alpha=17 WHERE law_id='L004'")
            db.execute("INSERT INTO law_usage(law_id,evidence) VALUES ('L001','旧记录')")
            self.assertEqual(sync(db), [])
            rows = {r["law_id"]: r for r in lawlib._law_rows(db)}
            self.assertNotIn("L002", rows)
            self.assertEqual(rows["L001"]["statement"], "自定义说法")
            self.assertFalse(rows["L001"]["reviewed"])
            self.assertFalse(rows["L003"]["reviewed"])
            self.assertEqual((rows["L004"]["status"], rows["L004"]["alpha"]), ("candidate", 17))
            self.assertEqual(db.execute("SELECT evidence FROM law_usage").fetchone()[0], "旧记录")

    def test_initial_seed_text_is_upgraded_without_a_write(self):
        with closing(sqlite3.connect(":memory:")) as db:
            sync(db)
            original = "耦合缝纵向长度增加 -> 谐振频率下降（文献与实测符号一致，本机梯度最强）"
            db.execute("UPDATE laws SET statement=?,relation='monotone' WHERE law_id='L003'", (original,))
            law = next(r for r in lawlib._law_rows(db) if r["law_id"] == "L003")
            self.assertTrue(law["reviewed"])
            self.assertEqual(law["relation"], "conditional")
            self.assertIn("斜率应减半", law["statement"])
            self.assertEqual(db.execute("SELECT statement FROM laws WHERE law_id='L003'").fetchone()[0], original)
            self.assertEqual(sync(db), ["L003"])
            self.assertEqual(sync(db), [])
