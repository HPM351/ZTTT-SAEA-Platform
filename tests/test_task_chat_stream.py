"""Tests for streaming LLM task chat (SSE), reasoning extraction, rich snapshot, and history clear."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from engine import optimization_agent, task_chat


class FakeStreamingModel:
    def stream(self, prompt):
        yield SimpleNamespace(content="", additional_kwargs={"reasoning_content": "先核对最优样本参数。"})
        yield SimpleNamespace(content="### 诊断结论\n", additional_kwargs={})
        yield SimpleNamespace(content="当前最优效率为 **54.2%**。", additional_kwargs={})


class FakeInvokeOnlyModel:
    def invoke(self, prompt):
        return SimpleNamespace(content="回退同步模型回复", additional_kwargs={})


class TaskChatStreamingTests(unittest.TestCase):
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
