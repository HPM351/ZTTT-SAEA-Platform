"""AI 助手的两种工作模式（12-12）：只读快照读的一个或几个任务（概览加详细快照）、面板里选任务用的清单、
文档模式的上传与存文档（位置取自设置）、对话按模式记。"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import List
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from database import Base, Individual, Task
from engine import chat_context, chat_docs, task_chat


def bo_config(llm: bool) -> dict:
    return {
        "cstPath": "tube.cst", "taskName": "x", "env": {"stableTime": 20, "useStableTime": True},
        "paramsList": [{"name": "Va", "min": 1, "max": 2, "val": 1, "opt": True},
                       {"name": "cathode_r", "min": 1, "max": 2, "val": 1, "opt": True},
                       {"name": "fixed", "min": 1, "max": 1, "val": 1, "opt": False}],
        "targetsList": [{"name": "效率", "path": "eff", "mode": "maximize"},
                        {"name": "功率", "path": "power", "mode": "maximize"},
                        {"name": "频率", "path": "freq", "mode": "target", "target_val": 2.9, "tolerance": 0.05}],
        "algo": {"type": "BO-COLD", "nGen": 3, "bo": {"llmAssist": {"enabled": llm}}},
    }


def point(gen: int, metrics: dict, score=None, valid: bool = True):
    return Individual(gen_index=gen, ind_index=1, params_json={"Va": 200000}, score=score,
                      is_valid=valid, metrics_json=metrics)


def bo_metrics(status: str, efficiency, power=180.0, freq=2.88, label="覆盖"):
    return {"效率": efficiency, "功率": power, "频率": freq,
            "_bo": {"phase": "search", "label": label, "status": status}}


class TaskDbCase(unittest.TestCase):
    """独立的内存库：一个混合 BO（两个可行点）、一个没有可行点的普通 BO、一个遗传算法、一个扫参、一个没有点的任务。"""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)
        start = datetime(2026, 12, 12, 3, 33, 22)
        plain = {**bo_config(False), "taskName": "plain"}
        ga = {**bo_config(False), "algo": {"type": "SAEA-GA", "nGen": 5}}
        sweep = {"cstPath": "D:/Sample Projects/SampleSweep.cst", "taskName": "sweep", "env": {}, "paramsList": [], "targetsList": [],
                 "algo": {"type": "SWEEP", "nGen": 1, "nPop": 1}, "task_type": "sweep"}
        rows = [
            Task(id="sim_a", name="混合 BO 甲", cst_path="D:\\Sample Projects\\Sample A.cst", status="completed",
                 config_json=bo_config(True), created_at=start),
            Task(id="sim_b", name="普通 BO 乙", cst_path="D:\\Sample Projects\\Sample A.cst", status="completed",
                 config_json=plain, created_at=start - timedelta(days=1)),
            Task(id="sim_c", name="GA 丙", cst_path="D:\\Sample Projects\\Sample A.cst", status="completed",
                 config_json=ga, created_at=start - timedelta(days=2)),
            Task(id="sweep_d", name="扫参 丁", cst_path="D:\\Sample Projects\\SampleSweep.cst", status="completed",
                 config_json=sweep, created_at=start - timedelta(days=3)),
            Task(id="sim_empty", name="没有点", cst_path="D:\\Sample Projects\\Sample A.cst", status="stopped",
                 config_json=plain, created_at=start - timedelta(hours=1)),
            Task(id="sim_old", name="归档日志", cst_path="", status="archived_logs", config_json={}, created_at=start),
        ]
        points = [
            point(1, bo_metrics("infeasible", 12.0, label="基准")),
            point(2, bo_metrics("feasible", 30.0, label="名额·LLM·改进")),
            point(3, bo_metrics("feasible", 50.0, power=205.0, label="换片区落点")),
            point(4, bo_metrics("infeasible", 99.0, freq=2.5)),
            point(5, bo_metrics("feasible", 51.0, label="最佳候选复算"), valid=True),
        ]
        points[4].metrics_json["_bo"]["phase"] = "confirmation"
        plain_points = [point(1, bo_metrics("infeasible", 40.0)), point(2, bo_metrics("infeasible", 41.0))]
        ga_points = [point(1, {"效率": 0.5, "功率": 3.0}, score=-10000000.0, valid=False),
                     point(2, {"效率": 12.0, "功率": 3.2}, score=0.8),
                     point(3, {"效率": 20.0, "功率": 3.4}, score=0.95)]
        sweep_points = [point(1, {"效率": 5.0, "功率": 1.0}), point(2, {"效率": 9.0, "功率": 1.2})]
        with self.session.begin() as db:
            db.add_all(rows)
            for task_id, items in (("sim_a", points), ("sim_b", plain_points), ("sim_c", ga_points), ("sweep_d", sweep_points)):
                for item in items:
                    item.task_id = task_id
                    db.add(item)


class ChatContextTests(TaskDbCase):
    def test_bo_detail_uses_the_measured_objective_and_ignores_saved_scoring_weights(self):
        with self.session() as db:
            task = db.get(Task, "sim_a")
            cfg = bo_config(True)
            cfg["algo"]["bo"]["objective"] = "功率"
            cfg["targetsList"][1].update(mode="minimize", outputUnit="MW", quantity="power", weight=5)
            task.config_json = cfg
            first = db.query(Individual).filter_by(task_id=task.id, gen_index=2).one()
            first.metrics_json = bo_metrics("feasible", 30.0, power=1.234567891e-6)
            first.score = -1.234567891e-6
            first.params_json = {"small": 1e-8}
            snapshot = main._chat_context(db, main.LlmDiscussRequest(task_id=task.id, message="q"))
        summary, detail = snapshot["任务概览"][0], snapshot["任务详细快照"][0]
        config = detail["算法与配置摘要"]
        self.assertEqual((config["主目标"], config["优化方向"]), ("功率", "最小化"))
        self.assertFalse(any("weight" in target for target in config["目标指标"]))
        self.assertEqual(config["目标指标"][1]["outputUnit"], "MW")
        self.assertEqual(config["目标指标"][2]["tolerance"], 0.05)
        self.assertEqual(summary["最佳点"]["值"], 1.2345679e-6)
        self.assertIn("最佳功率 1.2345679e-06 MW", task_chat._summary_line(summary))
        for sample in (detail["最优样本 Top 5"][0], detail["最近 5 条评估记录"][1]):
            self.assertNotIn("score", sample)
            self.assertEqual(sample["主目标值"], summary["最佳点"]["值"])
            self.assertEqual(sample["metrics"]["功率"], summary["最佳点"]["值"])
            self.assertEqual(sample["params"]["small"], 1e-8)
        self.assertEqual(detail["最近 5 条评估记录"][-1]["阶段"], "confirmation")
        self.assertNotIn(5, [row["gen"] for row in detail["最优样本 Top 5"]])

    def test_detail_keeps_weights_for_ga_and_omits_placeholder_scores_for_sweeps(self):
        with self.session() as db:
            ga, sweep = db.get(Task, "sim_c"), db.get(Task, "sweep_d")
            cfg = bo_config(False)
            cfg["targetsList"][0].update(weight=3, outputUnit="%", extractMethod="time_mean")
            cfg["targetsList"][2].update(extractMethod="freq_peak", constraints={"min": 2})
            ga.config_json = {**cfg, "algo": {"type": "SAEA-GA"}}
            sweep.config_json = cfg  # 复用优化配置时按扫参任务处理
            ga_detail = main._build_task_chat_snapshot(db, ga)
            sweep_detail = main._build_task_chat_snapshot(db, sweep)
            sweep_summary = chat_context.task_summary(db, sweep, 2)
        self.assertEqual(ga_detail["算法与配置摘要"]["目标指标"][0]["weight"], 3)
        self.assertEqual(ga_detail["最优样本 Top 5"][0]["score"], 0.95)
        self.assertNotIn("主目标", ga_detail["算法与配置摘要"])
        self.assertEqual(sweep_detail["算法与配置摘要"]["算法"], "联合扫参")
        self.assertNotIn("weight", sweep_detail["算法与配置摘要"]["目标指标"][0])
        self.assertEqual(sweep_detail["算法与配置摘要"]["目标指标"][2], {"name": "频率", "mode": "freq_peak"})
        self.assertEqual(sweep_summary["指标单位"], {"效率": "%"})
        self.assertIsNone(sweep_summary["频率目标"])
        self.assertNotIn("score", sweep_detail["最优样本 Top 5"][0])
        self.assertNotIn("主目标值", sweep_detail["最近 5 条评估记录"][0])

    def test_a_hybrid_run_is_summarised_from_its_feasible_points_only(self):
        with self.session() as db:
            summary = chat_context.task_summary(db, db.get(Task, "sim_a"), 5)
        self.assertEqual((summary["算法"], summary["管子"], summary["状态"], summary["点数"]), ("混合 BO", "Sample A", "completed", 5))
        self.assertEqual((summary["可行点"], summary["首次可行点"]), (3, 2))
        # the 99 % point is infeasible (its frequency is far out of band), so it is never the best point;
        # the closing re-run of the best design (51 %) is the same design again and does not count as a new best
        self.assertEqual(summary["最佳点"], {"第几个点": 3, "来源": "换片区落点", "主目标": "效率", "值": 50.0,
                                         "效率": 50.0, "功率": 205.0, "频率": 2.88})
        self.assertEqual(summary["频率目标"], "2.9 ± 0.05")
        self.assertEqual(summary["优化变量"], ["Va", "cathode_r"])           # fixed parameters are left out

    def test_other_algorithms_pick_their_best_point_their_own_way(self):
        with self.session() as db:
            plain = chat_context.task_summary(db, db.get(Task, "sim_b"), 2)
            ga = chat_context.task_summary(db, db.get(Task, "sim_c"), 3)
            sweep = chat_context.task_summary(db, db.get(Task, "sweep_d"), 2)
        self.assertEqual((plain["算法"], plain["可行点"], plain["最佳点"]), ("普通 BO", 0, None))
        self.assertEqual((ga["算法"], ga["最佳点"]["代号"], ga["最佳点"]["效率"]), ("SAEA-GA", 3, 20.0))
        self.assertNotIn("可行点", ga)                                          # only the BO records feasibility
        self.assertEqual((sweep["算法"], sweep["最佳点"]["效率"]), ("联合扫参", 9.0))

    def test_the_picker_lists_tasks_that_have_points_newest_first(self):
        with self.session() as db:
            rows = chat_context.chat_task_rows(db)
        self.assertEqual([row["id"] for row in rows], ["sim_a", "sim_b", "sim_c", "sweep_d"])
        self.assertEqual((rows[0]["name"], rows[0]["points"], rows[0]["type"], rows[0]["algorithm"]),
                         ("混合 BO 甲", 5, "opt", "混合 BO"))
        self.assertEqual((rows[1]["algorithm"], rows[3]["type"], rows[3]["tube"]), ("普通 BO", "sweep", "SampleSweep"))

    def test_the_snapshot_holds_the_chosen_tasks_each_with_a_summary_and_a_detail(self):
        def detail(task):
            return {"任务 ID": task.id, "名称": task.name}

        with self.session() as db:
            both = chat_context.build_tasks_snapshot(db, [db.get(Task, "sim_b"), db.get(Task, "sim_a")], detail)
            one = chat_context.build_tasks_snapshot(db, [db.get(Task, "sim_a")], detail)
            empty = chat_context.build_tasks_snapshot(db, [], detail)
        # the order the caller gave is kept, and the summaries and the details line up
        self.assertEqual([row["任务"] for row in both["任务概览"]], ["sim_b", "sim_a"])
        self.assertEqual([item["任务 ID"] for item in both["任务详细快照"]], ["sim_b", "sim_a"])
        self.assertEqual((both["任务数"], both["任务概览"][0]["可行点"], both["任务概览"][1]["最佳点"]["值"]), (2, 0, 50.0))
        self.assertEqual((one["任务数"], len(one["任务概览"]), len(one["任务详细快照"])), (1, 1, 1))
        self.assertEqual((empty["任务数"], empty["任务概览"], empty["任务详细快照"]), (0, [], []))
        self.assertIn("口径", both["说明"])

    def test_no_more_than_six_tasks_are_taken(self):
        seen: List[str] = []
        ids = ["sim_a", "sim_b", "sim_c", "sweep_d", "sim_empty", "sim_old"]
        with self.session() as db:
            snapshot = chat_context.build_tasks_snapshot(
                db, [db.get(Task, task_id) for task_id in ids + ["sim_a"]],
                lambda task: seen.append(task.id) or {"任务 ID": task.id})
        self.assertEqual((chat_context.MAX_TASKS, snapshot["任务数"], seen), (6, 6, ids))

    def test_the_context_is_chosen_by_mode_and_the_key_by_the_chosen_tasks(self):
        request, key = main.LlmDiscussRequest, main._chat_key
        with self.session() as db:
            single = main._chat_context(db, request(task_id="sim_a", message="q"))              # what the old panel sent
            chosen = main._chat_context(db, request(task_id="whatever", message="q", task_ids=["sim_b", "nope", "sim_a"]))
            documents = main._chat_context(db, request(task_id=task_chat.DOCS_CONVERSATION, message="q", mode="docs",
                                                        task_ids=["sim_c"]))
            bare_documents = main._chat_context(db, request(task_id=task_chat.DOCS_CONVERSATION, message="q", mode="docs"))
            unknown_mode = main._chat_context(db, request(task_id="sim_a", message="q", mode="nonsense", task_ids=["sim_a", "sim_b"]))
            missing = main._chat_context(db, request(task_id="sim_missing", message="q"))
            all_missing = main._chat_context(db, request(task_id="x", message="q", task_ids=["nope", "sim_missing"]))
            running = main._chat_context(db, request(task_id="sim_empty", message="q"))          # a task that has no points yet
        self.assertEqual((single["任务数"], single["任务概览"][0]["任务"], single["任务详细快照"][0]["已保存的样本数"]), (1, "sim_a", 5))
        self.assertEqual([row["任务"] for row in chosen["任务概览"]], ["sim_b", "sim_a"])          # unknown ids are skipped
        self.assertEqual((documents["任务概览"][0]["任务"], documents["用户上传的文档"]), ("sim_c", []))
        self.assertEqual((bare_documents.get("任务概览"), bare_documents["用户上传的文档"]), (None, []))
        self.assertEqual([row["任务"] for row in unknown_mode["任务概览"]], ["sim_a", "sim_b"])  # an unknown mode means read-only
        self.assertIsNone(missing)
        self.assertIsNone(all_missing)
        self.assertEqual((running["任务数"], running["任务概览"][0]["点数"]), (1, 0))
        # one task keeps its own conversation; several share one that does not depend on the order they were picked in
        self.assertEqual(key(request(task_id="whatever", message="q", task_ids=["sim_b", "sim_a"])), "multi.sim_a.sim_b")
        self.assertEqual(key(request(task_id="sim_a", message="q")), "sim_a")
        self.assertEqual(key(request(task_id="whatever", message="q", task_ids=["sim_a", " sim_a ", ""])), "sim_a")
        self.assertEqual(key(request(task_id="anything", message="q", mode="docs")), task_chat.DOCS_CONVERSATION)
        self.assertEqual(key(request(task_id="whatever", message="q", task_ids=[])), "")

    def test_the_task_list_endpoint_reports_what_the_picker_needs(self):
        client = TestClient(main.app)
        with patch.object(main, "SessionLocal", self.session):
            data = client.get("/api/llm/chat_tasks").json()
        self.assertEqual((data["status"], data["total"]), ("success", 4))
        self.assertEqual(data["tasks"][0]["id"], "sim_a")


class ChatDocStoreTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(chat_docs, "_docs", {})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_text_is_read_as_utf8_chinese_windows_or_unicode(self):
        self.assertEqual(chat_docs.extract_text("a.txt", "效率 54%".encode("utf-8-sig")), "效率 54%")
        self.assertEqual(chat_docs.extract_text("a.md", "阴极半径".encode("gb18030")), "阴极半径")
        self.assertEqual(chat_docs.extract_text("a.log", "电压".encode("utf-16")), "电压")
        with self.assertRaises(ValueError):
            chat_docs.extract_text("a.exe", b"MZ")

    def test_a_word_document_is_read_by_its_paragraphs(self):
        try:
            import docx
        except ImportError:
            self.skipTest("python-docx is not installed")
        document = docx.Document()
        document.add_paragraph("第一段：阴极半径 4.6 mm")
        document.add_paragraph("")
        document.add_paragraph("第二段")
        buffer = io.BytesIO()
        document.save(buffer)
        self.assertEqual(chat_docs.extract_text("报告.docx", buffer.getvalue()), "第一段：阴极半径 4.6 mm\n第二段")

    def test_documents_are_kept_per_conversation_within_the_limits(self):
        result = chat_docs.add_documents("c1", [("notes.txt", b"hello"), ("bad.exe", b"x"), ("empty.txt", b"   "),
                                                ("dir/第二份.txt", "字".encode("utf-8"))])
        self.assertEqual([doc["name"] for doc in result["docs"]], ["notes.txt", "dir_第二份.txt"])   # no path separator survives
        self.assertIn("bad.exe", result["errors"][0])
        self.assertIn("empty.txt", result["errors"][1])
        self.assertEqual(chat_docs.list_documents("other"), [])               # another conversation sees none of them
        long = chat_docs.add_documents("c1", [("long.txt", ("字" * (chat_docs.MAX_CHARS + 500)).encode("utf-8"))])["docs"]
        self.assertEqual((long[-1]["chars"], long[-1]["truncated"]), (chat_docs.MAX_CHARS, True))
        for index in range(chat_docs.MAX_DOCS):
            chat_docs.add_documents("c1", [(f"n{index}.txt", b"x")])
        self.assertEqual(len(chat_docs.list_documents("c1")), chat_docs.MAX_DOCS)
        first = chat_docs.list_documents("c1")[0]["id"]
        self.assertTrue(chat_docs.remove_document("c1", first))
        self.assertFalse(chat_docs.remove_document("c1", first))

    def test_uploading_the_same_name_again_updates_that_copy(self):
        chat_docs.add_documents("c1", [("a.txt", b"old"), ("b.txt", b"b")])
        result = chat_docs.add_documents("c1", [("a.txt", b"new text")])
        self.assertEqual([(doc["name"], doc["chars"]) for doc in result["docs"]], [("a.txt", 8), ("b.txt", 1)])   # still in its place
        # a copy that yields no text leaves the earlier one in place
        result = chat_docs.add_documents("c1", [("a.txt", b"   ")])
        self.assertIn("a.txt", result["errors"][0])
        self.assertEqual([doc["name"] for doc in chat_docs.list_documents("c1")], ["a.txt", "b.txt"])
        # with the conversation full, an update still goes through and a new name does not
        while len(chat_docs.list_documents("c1")) < chat_docs.MAX_DOCS:
            chat_docs.add_documents("c1", [(f"extra{len(chat_docs.list_documents('c1'))}.txt", b"x")])
        result = chat_docs.add_documents("c1", [("a.txt", b"newer"), ("one more.txt", b"x")])
        self.assertEqual([doc["name"] for doc in result["docs"]][:2], ["a.txt", "b.txt"])
        self.assertIn("one more.txt", result["errors"][0])

    def test_documents_go_into_the_context_in_order_until_the_total_runs_out(self):
        chat_docs.add_documents("c1", [("a.txt", b"a" * 25000), ("b.txt", b"b" * 25000), ("c.txt", b"c" * 25000)])
        context, omitted = chat_docs.documents_context("c1")
        self.assertEqual(([item["文件名"] for item in context], omitted), (["a.txt", "b.txt"], 1))
        snapshot = chat_docs.build_docs_snapshot("c1", {"任务 ID": "sim_a", "名称": "甲"})
        self.assertEqual((snapshot["任务 ID"], len(snapshot["用户上传的文档"])), ("sim_a", 2))
        self.assertTrue(snapshot["没附上的文档"].startswith("还有 1 份"))

    def test_saving_writes_the_named_file_and_never_overwrites(self):
        folder = Path(tempfile.mkdtemp())
        with patch.object(chat_docs, "get_assistant_docs_dir", return_value=folder):
            saved = chat_docs.save_document("# 报告\n\n正文", "对比: 分析", "md")
            self.assertEqual((saved["name"], Path(saved["path"]).read_text(encoding="utf-8")), ("对比_ 分析.md", "# 报告\n\n正文"))
            # a colon after one word is not a drive letter, and a folder written in front of the name is dropped
            again = chat_docs.save_document("第二份", "dir/../对比: 分析", "md")
            self.assertEqual(again["name"], "对比_ 分析 (2).md")
            word = chat_docs.save_document("# 标题\n\n正文", "", "docx")
            self.assertTrue(word["name"].startswith("AI助手文档_") and word["name"].endswith(".docx"))
        with zipfile.ZipFile(word["path"]) as archive:
            self.assertIn("word/document.xml", archive.namelist())
            ElementTree.fromstring(archive.read("word/document.xml"))

    def test_the_save_location_is_the_settings_value_read_at_each_save(self):
        with tempfile.TemporaryDirectory() as temp:
            first, second = Path(temp) / "a", Path(temp) / "b"
            with patch.object(chat_docs, "get_assistant_docs_dir", return_value=first):
                self.assertEqual(Path(chat_docs.save_document("一", "x", "md")["path"]).parent, first)
            with patch.object(chat_docs, "get_assistant_docs_dir", return_value=second):
                self.assertEqual(Path(chat_docs.save_document("二", "x", "md")["path"]).parent, second)

    def test_saving_refuses_what_it_should(self):
        with tempfile.TemporaryDirectory() as temp:
            a_file = Path(temp) / "file.txt"
            a_file.write_text("x", encoding="utf-8")
            for folder in ("relative/path", "\\\\server\\share\\docs"):
                with patch.object(chat_docs, "get_assistant_docs_dir", return_value=Path(folder)):
                    with self.assertRaisesRegex(ValueError, "完整文件夹"):
                        chat_docs.save_document("正文", "a", "md")
            with patch.object(chat_docs, "get_assistant_docs_dir", return_value=a_file):
                with self.assertRaisesRegex(ValueError, "同名文件"):
                    chat_docs.save_document("正文", "a", "md")
            with patch.object(chat_docs, "get_assistant_docs_dir", return_value=Path(temp)):
                with self.assertRaisesRegex(ValueError, "空的"):
                    chat_docs.save_document("   ", "a", "md")
                with self.assertRaisesRegex(ValueError, "格式"):
                    chat_docs.save_document("正文", "a", "exe")
            self.assertEqual(os.listdir(temp), ["file.txt"])                  # nothing was written on the way

    def test_markdown_becomes_a_word_document_with_headings_lists_and_tables(self):
        markdown = (
            "# 对比报告\n\n第一段，含 **粗体**、`code` 和 [链接](https://example.com)。\n\n"
            "## 结果\n\n- 项目甲\n- 项目乙\n  1. 子项一\n\n| 任务 | 效率 |\n|---|---:|\n| 甲 | 50 |\n| 乙 | 30 |\n\n"
            "> 引用的一句话\n\n```python\nprint('<>&')\n```\n\n---\n\n收尾。"
        )
        payload = chat_docs.markdown_to_docx(markdown)
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(sorted(archive.namelist()), ["[Content_Types].xml", "_rels/.rels", "word/_rels/document.xml.rels",
                                                          "word/document.xml", "word/styles.xml"])
            for name in archive.namelist():
                ElementTree.fromstring(archive.read(name))
            body = archive.read("word/document.xml").decode("utf-8")
        self.assertIn("&lt;&gt;&amp;", body)                                   # code keeps its characters, escaped
        self.assertIn('<w:tblStyle w:val="TableGrid"/>', body)
        self.assertNotIn("https://example.com", body)                          # a link keeps its text only
        self.assertEqual([kind for kind, _ in chat_docs._blocks(markdown)],
                         ["h", "p", "h", "li", "li", "li", "table", "quote", "code", "hr", "p"])
        self.assertEqual(chat_docs._blocks("- 甲\n- 乙")[0][1], ("• ", "甲", 0))
        self.assertEqual(chat_docs.markdown_to_docx("").count(b"<w:tbl>"), 0)  # an empty reply still makes a valid file
        try:
            import docx
        except ImportError:
            return
        document = docx.Document(io.BytesIO(payload))
        self.assertEqual((document.paragraphs[0].text, document.paragraphs[0].style.name.lower()), ("对比报告", "heading 1"))
        texts = [paragraph.text for paragraph in document.paragraphs]
        for expected in ("• 项目甲", "1. 子项一", "print('<>&')", "引用的一句话"):
            self.assertIn(expected, texts)
        self.assertEqual([[cell.text for cell in row.cells] for row in document.tables[0].rows],
                         [["任务", "效率"], ["甲", "50"], ["乙", "30"]])

    def test_the_document_endpoints_need_the_token_only_for_writes(self):
        client = TestClient(main.app)
        listed = client.get("/api/llm/docs/__docs__").json()
        self.assertEqual((listed["status"], listed["docs"], listed["formats"]),
                         ("success", [], [{"value": "docx", "label": "Word"}, {"value": "md", "label": "Markdown"}]))
        upload = {"data": {"conversation": "__docs__"}, "files": [("files", ("说明.txt", "阴极半径 4.6 mm".encode("utf-8"), "text/plain"))]}
        self.assertEqual(client.post("/api/desktop/chat_docs/upload", **upload).status_code, 403)
        headers = {"X-HPM-Token": client.get("/api/auth/session").json()["token"]}
        result = client.post("/api/desktop/chat_docs/upload", headers=headers, **upload).json()
        self.assertEqual((result["status"], [doc["name"] for doc in result["docs"]]), ("success", ["说明.txt"]))
        bad_key = {"data": {"conversation": "bad key"}, "files": [("files", ("a.txt", b"a", "text/plain"))]}
        self.assertEqual(client.post("/api/desktop/chat_docs/upload", headers=headers, **bad_key).status_code, 400)
        with tempfile.TemporaryDirectory() as temp:
            chosen = Path(temp) / "documents"
            with patch.object(chat_docs, "get_assistant_docs_dir", return_value=chosen):
                # the location is the settings value; a "folder" in the request is not a field of this endpoint and changes nothing
                saved = client.post("/api/desktop/chat_docs/save", headers=headers,
                                    json={"content": "# 标题", "folder": temp, "filename": "报告", "format": "docx"}).json()
                self.assertEqual((saved["status"], saved["name"]), ("success", "报告.docx"))
                self.assertEqual(Path(saved["path"]).parent, chosen)
                self.assertEqual([item.name for item in Path(temp).iterdir()], ["documents"])
                with patch.object(chat_docs, "get_assistant_docs_dir", return_value=Path("relative")):
                    self.assertEqual(client.post("/api/desktop/chat_docs/save", headers=headers,
                                                 json={"content": "x", "format": "md"}).status_code, 400)
            self.assertEqual(client.post("/api/desktop/chat_docs/save", json={"content": "x", "format": "md"}).status_code, 403)
        removed = client.post("/api/desktop/chat_docs/remove", headers=headers,
                              json={"conversation": "__docs__", "doc_id": result["docs"][0]["id"]}).json()
        self.assertEqual((removed["removed"], removed["docs"]), (True, []))


class FakeStreamingModel:
    def stream(self, prompt):
        yield SimpleNamespace(content="好的。", additional_kwargs={})


class ChatModeTests(unittest.TestCase):
    """两种工作模式（12-12 晚把全局分析并进了只读快照）：文档模式有一条固定的对话；只读快照对着几个任务时按任务组合记一条；
    开场白按模式换。"""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)
        for patcher in (patch.object(task_chat, "SessionLocal", self.session), patch.object(task_chat, "_sessions", {})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_key_of_a_conversation_follows_the_tasks_and_not_their_order(self):
        self.assertEqual(task_chat.CHAT_MODES, ("task", "docs"))
        self.assertEqual(task_chat.conversation_key(["sim_b", "sim_a"]), "multi.sim_a.sim_b")
        self.assertEqual(task_chat.conversation_key(["sim_a"]), "sim_a")             # one task keeps its own conversation
        self.assertEqual(task_chat.conversation_key([" sim_a ", "", "sim_a"]), "sim_a")
        self.assertEqual(task_chat.conversation_key([]), "")
        self.assertEqual(task_chat.key_task_ids("multi.sim_a.sim_b"), ["sim_a", "sim_b"])
        self.assertEqual(task_chat.key_task_ids("sim_a"), [])

    def test_each_mode_has_its_own_introduction_and_context_label(self):
        snapshot = {"名称": "甲"}
        prompts = {mode: task_chat._build_prompt(snapshot, [], "问", mode)[0][1] for mode in task_chat.CHAT_MODES}
        context = json.dumps(snapshot, ensure_ascii=False)
        self.assertTrue(prompts["task"].startswith("你是 HPM-OPT Lab 高功率微波仿真与优化工作台的只读任务分析助手。"))
        self.assertIn("比较之前先核对口径", prompts["task"])                      # several tasks may sit in one snapshot now
        self.assertTrue(prompts["task"].endswith("任务快照：" + context))
        self.assertIn("文档助手", prompts["docs"])
        self.assertTrue(prompts["docs"].endswith("资料：" + context))
        self.assertEqual(task_chat._build_prompt(snapshot, [], "问", "nonsense")[0][1], prompts["task"])

    def test_summary_chips_use_recorded_units_without_assuming_percent(self):
        for units, value, expected in [
            ({}, 0.42, "最优点效率 0.42"),
            ({"效率": "1"}, 0.42, "最优点效率 0.42（比值）"),
            ({"效率": "%"}, 42.0, "最优点效率 42.0%"),
        ]:
            row = {"指标单位": units, "最佳点": {"效率": value}}
            self.assertEqual(task_chat._summary_line(row), expected)
        bo = {"指标单位": {"主目标": "MW"}, "最佳点": {"主目标": "功率 (MW)", "值": 15.0}}
        self.assertEqual(task_chat._summary_line(bo), "最佳功率 15.0 MW")

    def test_the_chips_say_what_was_read(self):
        run = {"任务": "sim_a", "名称": "甲", "点数": 48, "可行点": 24,
               "最佳点": {"第几个点": 42, "主目标": "效率", "值": 53.27, "效率": 53.27}}
        detail = {"名称": "甲", "状态": "completed", "已保存的样本数": 48, "有效样本数": 40, "已保存的批次数": 3,
                  "算法与配置摘要": {"算法": "混合 BO"}, "最近 5 条评估记录": [1, 2]}
        # one task: its detail chips as before, with the headline numbers from its summary added
        self.assertEqual(task_chat._summarize_snapshot_facts({"任务概览": [run], "任务详细快照": [detail]}),
                         ["任务：甲（completed）", "要点：48 个点，可行 24 个，最佳效率 53.27（第 42 个点）",
                          "样本记录：共 48 个（有效 40 个）", "迭代批次：3 轮", "优化算法：混合 BO", "已载入最近 2 步评估轨迹"])
        # several tasks: which ones, then one line each
        other = {"任务": "sim_c", "名称": "GA 丙", "点数": 3, "最佳点": {"第几个点": 3, "效率": 20.0}}
        self.assertEqual(task_chat._summarize_snapshot_facts({"任务概览": [run, other], "任务详细快照": [{}, {}]}),
                         ["选了 2 个任务：甲、GA 丙", "甲：48 个点，可行 24 个，最佳效率 53.27（第 42 个点）",
                          "GA 丙：3 个点，最优点效率 20.0（第 3 个点）"])
        self.assertEqual(task_chat._summarize_snapshot_facts({"任务概览": [{"名称": "空"}], "任务详细快照": [{}]}),
                         ["任务：空", "要点：没有可用的点"])
        # documents first, then the tasks that were picked alongside them
        chips = task_chat._summarize_snapshot_facts({**detail, "用户上传的文档": [{"文件名": "a.pdf", "字数": 12}]})
        self.assertEqual(chips[:2], ["已读入文档：a.pdf（12 字）", "任务：甲（completed）"])
        self.assertEqual(task_chat._summarize_snapshot_facts({"用户上传的文档": []}), ["还没有上传文档"])

    def test_conversations_are_kept_under_their_key_and_only_for_tasks_that_exist(self):
        from database import Task, TaskChatMessage
        with self.session.begin() as db:
            for task_id, name in (("sim_a", "甲"), ("sim_b", "乙")):
                db.add(Task(id=task_id, name=name, cst_path="", status="completed", config_json={}))
        group = task_chat.conversation_key(["sim_b", "sim_a"])
        with patch.object(task_chat, "_get_llm", return_value=FakeStreamingModel()):
            events = list(task_chat.discuss_stream(task_chat.DOCS_CONVERSATION, {"用户上传的文档": []}, "总结", mode="docs"))
            list(task_chat.discuss_stream(group, {"任务数": 2}, "比较"))
            list(task_chat.discuss_stream("sim_not_in_db", {"任务数": 0}, "问"))
            list(task_chat.discuss_stream(task_chat.conversation_key(["sim_a", "sim_not_in_db"]), {"任务数": 2}, "问"))
        self.assertEqual(events[0]["data"]["label"], "已查阅资料（1 项上下文）")
        self.assertEqual(task_chat.history(task_chat.DOCS_CONVERSATION)[0]["content"], "总结")
        self.assertEqual([message["content"] for message in task_chat.history(group)], ["比较", "好的。"])
        with self.session() as db:
            stored = {task_id for (task_id,) in db.query(TaskChatMessage.task_id).distinct()}
        # the fixed conversation and the group of two real tasks are written; an unknown task, alone or in a group, is not
        self.assertEqual(stored, {task_chat.DOCS_CONVERSATION, group})
        # deleting one task of the group takes the rows of that conversation and its in-memory copy with it
        with self.session.begin() as db:
            stale = task_chat.composite_keys(db, "sim_b")
            self.assertEqual(stale, [group])
            db.query(TaskChatMessage).filter(TaskChatMessage.task_id == group).delete(synchronize_session=False)
            db.query(Task).filter(Task.id == "sim_b").delete(synchronize_session=False)
        task_chat.forget("sim_b", stale)
        self.assertNotIn(group, task_chat._sessions)
        self.assertEqual(task_chat.history(group), [])              # one member is gone: what is left cannot be continued
        self.assertTrue(task_chat.clear_history(task_chat.DOCS_CONVERSATION))
        self.assertEqual(task_chat.history(task_chat.DOCS_CONVERSATION), [])


class AssistantDocsSettingTests(unittest.TestCase):
    """文档保存位置是设置里的一项（设置页“数据与存储 → 高级设置”）：改了立刻生效，不用重启；没定就是数据目录下的 assistant_docs。"""

    def test_the_setting_is_shown_and_saved_and_takes_effect_at_once(self):
        import project_config
        from engine import api_settings
        client = TestClient(main.app)
        self.addCleanup(client.close)
        with tempfile.TemporaryDirectory() as temp:
            data_dir, settings_file = Path(temp) / "data", Path(temp) / "settings.json"
            chosen = Path(temp) / "documents"
            env = {"HPM_SETTINGS_FILE": str(settings_file), "HPM_DATA_DIR": str(data_dir),
                   "HPM_LLM_CONFIG": str(Path(temp) / "no_model.json")}      # the model config on this machine stays unread
            headers = {"X-HPM-Token": api_settings.get_session_token()}
            with patch.dict(os.environ, env), patch.object(api_settings, "get_cst_probe", AsyncMock(return_value={})):
                self.assertEqual(project_config.get_assistant_docs_dir(), data_dir / "assistant_docs")
                self.assertEqual(Path(client.get("/api/settings").json()["runtime"]["assistant_docs_dir"]),
                                 data_dir / "assistant_docs")
                result = client.post("/api/settings", headers=headers, json={"assistant_docs_dir": str(chosen)}).json()
                self.assertEqual((result["status"], result["restart_required"]), ("success", False))
                self.assertEqual(project_config.get_assistant_docs_dir(), chosen)
                self.assertEqual(Path(client.get("/api/settings").json()["runtime"]["assistant_docs_dir"]), chosen)
                client.post("/api/settings", headers=headers, json={"assistant_docs_dir": "  "})
                self.assertEqual(project_config.get_assistant_docs_dir(), data_dir / "assistant_docs")
        self.assertEqual(client.post("/api/settings", json={"assistant_docs_dir": "D:\\文档"}).status_code, 403)   # writes need the token


if __name__ == "__main__":
    unittest.main()
