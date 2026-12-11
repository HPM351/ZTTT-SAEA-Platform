"""前端 AI 助手的备用模型（12-12 接线）：设置页配了 chat_llm.fallback_models 时，主模型请求失败自动换备用模型重试。
之前的现状是字段只存不用；这里定住接线后的行为：同步和流式都换、流式只在一个字都没发出去时换、
换成功后面板和入库记录写的是真模型；参数不被接受仍然先同模型关思考重试，备用链在它后面。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Base
from engine import task_chat

PRIMARY = "glm-5.4"
BACKUP = "glm-5.3-flash"
CFG = {"base_url": "http://x/v4", "api_key": "k", "model": PRIMARY, "thinking_effort": "high",
       "fallback_models": [BACKUP], "provider_id": "p1"}


class Broken:
    """主模型：一问就炸（限流/服务端错误的典型样子）。"""

    def invoke(self, prompt):
        raise RuntimeError("HTTP 429: too many requests")

    def stream(self, prompt):
        raise RuntimeError("HTTP 429: too many requests")
        yield  # noqa: 让它成为生成器：流式也是一读就炸


class PartialThenBroken:
    def stream(self, prompt):
        yield SimpleNamespace(content="写了一半", additional_kwargs={})
        raise RuntimeError("HTTP 502: bad gateway")


class ThinkingRejector:
    def invoke(self, prompt):
        raise RuntimeError("400 Unsupported parameter: reasoning_effort")

    def stream(self, prompt):
        raise RuntimeError("400 Unsupported parameter: reasoning_effort")
        yield  # noqa: 同上


class Ok:
    def __init__(self, reply="备用模型的回答"):
        self.reply = reply

    def invoke(self, prompt):
        return SimpleNamespace(content=self.reply, additional_kwargs={})

    def stream(self, prompt):
        yield SimpleNamespace(content=self.reply, additional_kwargs={})


class ChatFallbackTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)
        self.built = []                       # (model, effort)：_build_chat_openai 被要求构建过的客户端
        self.clients = {}                     # (model, effort) -> 客户端
        for patcher in (
            patch.object(task_chat, "SessionLocal", self.session),
            patch.object(task_chat, "_sessions", {}),
            patch.object(task_chat, "resolve_chat_llm_config", return_value=dict(CFG)),
            patch.object(task_chat, "_build_chat_openai", side_effect=self._build),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        task_chat._chat_llm_cache.clear()
        self.addCleanup(task_chat._chat_llm_cache.clear)

    def _build(self, base_url, api_key, model, effort):
        self.built.append((model, effort))
        return self.clients[(model, effort)]

    def test_sync_turn_switches_to_the_fallback_model(self):
        self.clients = {(PRIMARY, "high"): Broken(), (BACKUP, "auto"): Ok()}
        result = task_chat.discuss("sim_fb_1", {"任务 ID": "sim_fb_1"}, "总结进展")
        self.assertEqual(result["reply"], "备用模型的回答")
        facts = "。".join(a["tool"] for a in result["actions"])
        self.assertIn("对话模型：glm-5.3-flash", facts)                   # 面板看到的上下文也是真模型
        self.assertEqual(self.built, [(PRIMARY, "high"), (BACKUP, "auto")])

    def test_stream_switches_and_reports_the_switch(self):
        self.clients = {(PRIMARY, "high"): Broken(), (BACKUP, "auto"): Ok()}
        events = list(task_chat.discuss_stream("sim_fb_2", {"任务 ID": "sim_fb_2"}, "总结进展"))
        self.assertEqual([e["event"] for e in events], ["status", "status", "token", "done"])
        self.assertEqual(events[0]["data"]["model"], PRIMARY)             # 开头报的还是主模型
        self.assertIn(f"对话模型：{PRIMARY}（", "。".join(events[0]["data"]["facts"]))
        self.assertEqual(events[1]["data"]["stage"], "fallback")
        self.assertEqual(events[1]["data"]["model"], BACKUP)              # 随后告诉前端换到备用了
        self.assertIn(f"对话模型：{BACKUP}（", "。".join(events[1]["data"]["facts"]))
        self.assertEqual(events[-1]["data"]["reply"], "备用模型的回答")
        self.assertEqual(events[-1]["data"]["model"], BACKUP)             # done 里也是真模型
        self.assertIn("对话模型：glm-5.3-flash", "。".join(events[-1]["data"]["context_facts"]))

    def test_a_partial_reply_is_kept_and_no_fallback_is_tried(self):
        self.clients = {(PRIMARY, "high"): PartialThenBroken()}
        events = list(task_chat.discuss_stream("sim_fb_3", {"任务 ID": "sim_fb_3"}, "总结进展"))
        self.assertEqual([e["event"] for e in events], ["status", "token", "error"])   # 没换备用
        self.assertIn("模型响应中断", events[-1]["data"]["message"])
        self.assertEqual(task_chat.history("sim_fb_3")[-1]["content"], "写了一半")      # 半截回复照原样留住
        self.assertEqual(self.built, [(PRIMARY, "high")])                 # 备用客户端根本没构建

    def test_partial_backup_reply_is_kept_with_its_actual_model(self):
        self.clients = {(PRIMARY, "high"): Broken(), (BACKUP, "auto"): PartialThenBroken()}
        cfg = {**CFG, "fallback_models": [BACKUP, "next"]}
        with patch.object(task_chat, "resolve_chat_llm_config", return_value=cfg):
            events = list(task_chat.discuss_stream("sim_partial_backup", {}, "test"))
        self.assertEqual([e["event"] for e in events], ["status", "status", "token", "error"])
        self.assertEqual(self.built, [(PRIMARY, "high"), (BACKUP, "auto")])
        saved = task_chat.history("sim_partial_backup")[-1]
        self.assertEqual(saved["content"], "写了一半")
        self.assertIn(f"对话模型：{BACKUP}（", "。".join(saved["contextFacts"]))

    def test_thinking_retry_comes_before_the_fallback_chain(self):
        self.clients = {(PRIMARY, "high"): ThinkingRejector(), (PRIMARY, "auto"): Ok("关思考重试成功"),
                        (BACKUP, "auto"): Ok()}
        events = list(task_chat.discuss_stream("sim_fb_4", {"任务 ID": "sim_fb_4"}, "总结进展"))
        self.assertEqual(events[-1]["data"]["reply"], "关思考重试成功")
        self.assertEqual([b for b in self.built if b[0] == BACKUP], [])   # 备用链没动用
        self.assertEqual([e["event"] for e in events], ["status", "status", "token", "done"])
        self.assertEqual(events[1]["data"]["stage"], "fallback")          # 同样的换模型提示，只是文案不同
        self.assertEqual(events[1]["data"]["model"], PRIMARY)

    def test_fallback_also_failing_reports_an_error(self):
        self.clients = {(PRIMARY, "high"): Broken(), (BACKUP, "auto"): Broken()}
        events = list(task_chat.discuss_stream("sim_fb_5", {"任务 ID": "sim_fb_5"}, "总结进展"))
        self.assertEqual([e["event"] for e in events][-1], "error")
        with self.assertRaises(RuntimeError):
            task_chat.discuss("sim_fb_5", {"任务 ID": "sim_fb_5"}, "总结进展")

    def test_no_fallback_configured_keeps_the_old_behavior(self):
        self.clients = {(PRIMARY, "high"): Broken(), (BACKUP, "auto"): Ok()}
        with patch.object(task_chat, "resolve_chat_llm_config",
                          return_value={**CFG, "fallback_models": []}):
            with self.assertRaises(RuntimeError):
                task_chat.discuss("sim_fb_6", {"任务 ID": "sim_fb_6"}, "总结进展")
        self.assertEqual(self.built, [(PRIMARY, "high")])                 # 只构建过主模型


if __name__ == "__main__":
    unittest.main()
