"""Tests for streaming LLM task chat (SSE), reasoning extraction, rich snapshot, history clear, and the saved conversation."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from database import Base, LlmCall, Task, TaskChatMessage
from engine import api_data_center, llm_store, optimization_agent, task_chat


class FakeStreamingModel:
    def stream(self, prompt):
        yield SimpleNamespace(content="", additional_kwargs={"reasoning_content": "先核对最优样本参数。"})
        yield SimpleNamespace(content="### 诊断结论\n", additional_kwargs={})
        yield SimpleNamespace(content="当前最优效率为 **54.2%**。", additional_kwargs={})


class FakeInvokeOnlyModel:
    def invoke(self, prompt):
        return SimpleNamespace(content="回退同步模型回复", additional_kwargs={})


class ChatDbCase(unittest.TestCase):
    """对话用的任务库：一个独立的内存库（表结构是真的），不碰 DB_PATH 指的那一个。"""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)
        for patcher in (patch.object(task_chat, "SessionLocal", self.session), patch.object(task_chat, "_sessions", {})):
            patcher.start()
            self.addCleanup(patcher.stop)


class TaskChatStreamingTests(ChatDbCase):
    def test_discuss_stream_emits_status_reasoning_tokens_done_and_persists_history(self):
        snapshot = {
            "任务 ID": "sim_stream_1",
            "名称": "Run_Stream",
            "状态": "completed",
            "已保存的样本数": 12,
            "有效样本数": 5,
            "已保存的批次数": 12,
            "最优样本 Top 5": [{"gen": 8, "ind": 0, "score": 0.542, "valid": True}],
        }
        with patch.object(task_chat, "_sessions", {}), patch.object(
            task_chat, "_get_llm", return_value=FakeStreamingModel()
        ):
            events = list(task_chat.discuss_stream("sim_stream_1", snapshot, "总结进展"))
            names = [e["event"] for e in events]
            self.assertEqual(names, ["status", "reasoning", "token", "token", "done"])
            self.assertGreaterEqual(len(events[0]["data"]["facts"]), 3)
            self.assertEqual(events[1]["data"]["delta"], "先核对最优样本参数。")
            self.assertEqual(events[-1]["data"]["reply"], "### 诊断结论\n当前最优效率为 **54.2%**。")

            saved = task_chat.history("sim_stream_1")
            self.assertEqual(len(saved), 2)
            self.assertEqual(saved[0]["role"], "user")
            self.assertEqual(saved[1]["role"], "ai")
            self.assertEqual(saved[1]["reasoning"], "先核对最优样本参数。")
            self.assertTrue(task_chat.clear_history("sim_stream_1"))
            self.assertEqual(task_chat.history("sim_stream_1"), [])

    def test_discuss_stream_falls_back_cleanly_when_model_has_no_stream(self):
        with patch.object(task_chat, "_sessions", {}), patch.object(
            task_chat, "_get_llm", return_value=FakeInvokeOnlyModel()
        ):
            events = list(task_chat.discuss_stream("sim_sync_1", {"任务 ID": "sim_sync_1"}, "状态"))
            names = [e["event"] for e in events]
            self.assertEqual(names, ["status", "token", "done"])
            self.assertEqual(events[-1]["data"]["reply"], "回退同步模型回复")

    def test_sse_stream_endpoint_and_delete_history_endpoint(self):
        client = TestClient(main.app)
        fake_snapshot = {
            "任务 ID": "sim_sse_demo",
            "名称": "SSE Demo",
            "状态": "completed",
            "已保存的样本数": 4,
            "有效样本数": 2,
            "已保存的批次数": 4,
        }

        class FakeSessionCtx:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, _model, task_id):
                return SimpleNamespace(id=task_id, name="SSE Demo", status="completed", config_json={})

        with patch.object(main, "SessionLocal", return_value=FakeSessionCtx()), patch.object(
            main, "_build_task_chat_snapshot", return_value=fake_snapshot
        ), patch.object(task_chat, "_sessions", {}), patch.object(
            task_chat, "_get_llm", return_value=FakeStreamingModel()
        ):
            resp = client.post(
                "/api/llm/discuss/stream",
                json={"task_id": "sim_sse_demo", "message": "给个总结"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
            raw = resp.text
            self.assertIn("event: status", raw)
            self.assertIn("event: reasoning", raw)
            self.assertIn("event: token", raw)
            self.assertIn("event: done", raw)
            self.assertIn("54.2%", raw)

            r_hist = client.get("/api/llm/history/sim_sse_demo")
            self.assertEqual(r_hist.status_code, 200)
            self.assertEqual(r_hist.json()["count"], 2)

            r_del = client.delete("/api/llm/history/sim_sse_demo")
            self.assertEqual(r_del.status_code, 200)
            self.assertTrue(r_del.json()["cleared"])

            r_hist2 = client.get("/api/llm/history/sim_sse_demo")
            self.assertEqual(r_hist2.json()["count"], 0)


class TaskChatPersistenceTests(ChatDbCase):
    """对话落库（12-10）：后端重启后内存里没有了，从库里读回来；清空和删任务时一并删。"""

    def setUp(self):
        super().setUp()
        with self.session.begin() as db:
            db.add(Task(id="sim_keep", name="keep", cst_path="a.cst", config_json={}, status="completed"))

    def test_a_turn_survives_a_restart_and_the_next_turn_sees_it(self):
        snapshot = {"任务 ID": "sim_keep", "名称": "Keep", "已保存的样本数": 3}
        with patch.object(task_chat, "_get_llm", return_value=FakeStreamingModel()):
            list(task_chat.discuss_stream("sim_keep", snapshot, "总结进展"))
        self.assertEqual(len(task_chat.history("sim_keep")), 2)
        with self.session() as db:
            rows = db.query(TaskChatMessage).order_by(TaskChatMessage.id).all()
        self.assertEqual([(row.role, row.content) for row in rows][0], ("user", "总结进展"))
        self.assertEqual(rows[1].reasoning, "先核对最优样本参数。")
        self.assertTrue(rows[1].facts_json)                       # “已查阅任务快照”那几项也留着
        # 后端重启：内存里的会话没了，面板再打开时从库里读回来；只看历史不建会话
        task_chat._sessions.clear()
        restored = task_chat.history("sim_keep")
        self.assertEqual([m["role"] for m in restored], ["user", "ai"])
        self.assertEqual(restored[1]["reasoning"], "先核对最优样本参数。")
        self.assertEqual(len(task_chat._sessions), 0)
        # 接着问：上一轮的问答进了提示词
        prompts = []

        class Echo:
            def stream(self, prompt):
                prompts.append(prompt)
                yield SimpleNamespace(content="接着说", additional_kwargs={})

        with patch.object(task_chat, "_get_llm", return_value=Echo()):
            list(task_chat.discuss_stream("sim_keep", snapshot, "继续"))
        self.assertEqual([role for role, _ in prompts[0]][-4:], ["system", "user", "ai", "user"])
        self.assertEqual(len(task_chat.history("sim_keep")), 4)
        # 清空：内存和库一起清
        self.assertTrue(task_chat.clear_history("sim_keep"))
        task_chat._sessions.clear()
        self.assertEqual(task_chat.history("sim_keep"), [])
        with self.session() as db:
            self.assertEqual(db.query(TaskChatMessage).count(), 0)
        self.assertFalse(task_chat.clear_history("sim_keep"))     # 没有可清的了

    def test_the_sync_turn_and_an_interrupted_stream_are_kept_too(self):
        with patch.object(task_chat, "_get_llm", return_value=FakeInvokeOnlyModel()):
            task_chat.discuss("sim_keep", {"任务 ID": "sim_keep"}, "同步问")
        self.assertEqual(task_chat.history("sim_keep")[-1]["content"], "回退同步模型回复")
        task_chat._sessions.clear()

        class Broken:
            def stream(self, prompt):
                yield SimpleNamespace(content="写了一半", additional_kwargs={})
                raise RuntimeError("网断了")

        with patch.object(task_chat, "_get_llm", return_value=Broken()):
            events = list(task_chat.discuss_stream("sim_keep", {"任务 ID": "sim_keep"}, "再问"))
        self.assertEqual(events[-1]["event"], "error")
        # 已经收到一半的回答也留着，并且接在上一轮后面
        self.assertEqual([m["content"] for m in task_chat.history("sim_keep")],
                         ["同步问", "回退同步模型回复", "再问", "写了一半"])

    def test_tasks_that_are_not_in_the_database_are_not_written(self):
        with patch.object(task_chat, "_get_llm", return_value=FakeStreamingModel()):
            list(task_chat.discuss_stream("sim_nope", {"任务 ID": "sim_nope"}, "问"))
        self.assertEqual(len(task_chat.history("sim_nope")), 2)       # 内存里照常有，这一轮对话不受影响
        with self.session() as db:
            self.assertEqual(db.query(TaskChatMessage).count(), 0)    # 测试里的假任务号不进库

    def test_deleting_a_task_takes_its_calls_and_chat_with_it(self):
        with patch.object(llm_store, "SessionLocal", self.session):
            llm_store.record("sim_keep", {"tag": "quota"})
        with patch.object(task_chat, "_get_llm", return_value=FakeStreamingModel()):
            list(task_chat.discuss_stream("sim_keep", {"任务 ID": "sim_keep"}, "问"))
        # 这个接口自己管提交（和页面上用的 get_db 一样），所以给它一个普通会话，不套 begin
        with self.session() as db:
            api_data_center.delete_task("sim_keep", db)
        with self.session() as db:
            self.assertIsNone(db.get(Task, "sim_keep"))
            self.assertEqual(db.query(LlmCall).count(), 0)
            self.assertEqual(db.query(TaskChatMessage).count(), 0)
        self.assertEqual(task_chat.history("sim_keep"), [])          # 任务没了，内存里和库里的都读不到了（不用等后端重启）

    def test_get_llm_refreshes_instance_when_config_changes(self):
        created = []

        class StubChatOpenAI:
            def __init__(self, **kwargs):
                created.append(kwargs)

        cfg_a = {"base_url": "https://a.example/v1", "api_key": "k1", "model": "m1"}
        cfg_b = {"base_url": "https://b.example/v1", "api_key": "k2", "model": "m2"}

        with patch.object(optimization_agent, "_llm_instance", None), patch.object(
            optimization_agent, "_llm_config_key", None
        ), patch("langchain_openai.ChatOpenAI", StubChatOpenAI):
            with patch.object(optimization_agent, "read_llm_config", return_value=cfg_a):
                first = optimization_agent._get_llm()
                second = optimization_agent._get_llm()
                self.assertIs(first, second)
                self.assertEqual(len(created), 1)
            with patch.object(optimization_agent, "read_llm_config", return_value=cfg_b):
                third = optimization_agent._get_llm()
                self.assertIsNot(first, third)
                self.assertEqual(len(created), 2)
                self.assertEqual(created[1]["model"], "m2")


if __name__ == "__main__":
    unittest.main()
