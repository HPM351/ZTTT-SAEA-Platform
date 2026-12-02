import json
import time
import unittest
import urllib.error
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engine.llm_advisor import LLMAdvisor, extract_json


def fake_response(payload):
    class Resp:
        def __init__(self, body):
            self._body = json.dumps(body).encode()
        def read(self):
            return self._body
        def __iter__(self):
            return iter([])
    return Resp(payload)


def ok_payload(text, usage=None):
    return {"choices": [{"message": {"content": text}}], "usage": usage or {"total_tokens": 1}}


def limited():
    """urllib 对 4xx/5xx 抛的就是这个异常，带 code 属性。"""
    return urllib.error.HTTPError("http://x/v4/chat/completions", 429, "Too Many Requests", {}, None)


class ExtractJsonTests(unittest.TestCase):
    def test_plain_and_fenced_json(self):
        self.assertEqual(extract_json('{"a": 1}'), {"a": 1})
        self.assertEqual(extract_json('说明文字\n```json\n{"a": [1, 2]}\n```'), {"a": [1, 2]})
        self.assertEqual(extract_json('前缀 {"a": {"b": 2}} 后缀'), {"a": {"b": 2}})

    def test_broken_json_raises(self):
        with self.assertRaises(ValueError):
            extract_json("完全没有大括号")


class AdvisorTests(unittest.TestCase):
    def make_advisor(self, folder):
        cfg = folder / "llm.json"
        cfg.write_text(json.dumps({"base_url": "http://x/v4", "api_key": "k", "model": "m"}), encoding="utf-8")
        return LLMAdvisor(task_id="sim_t", run_root=folder / "runs", config_path=cfg)

    def test_missing_config_degrades_to_none(self):
        with TemporaryDirectory() as folder:
            advisor = LLMAdvisor(task_id="t", run_root=Path(folder), config_path=Path(folder, "missing.json"))
            self.assertFalse(advisor.available)
            self.assertIsNone(advisor.ask("s", "u"))

    def test_ask_parses_json_and_logs(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            advisor = self.make_advisor(folder)
            with patch.object(advisor, "_post", return_value=fake_response(ok_payload('{"diagnosis": "好"}'))):
                result = advisor.ask("s", "u", tag="space_audit")
            self.assertEqual(result["json"], {"diagnosis": "好"})
            log = (folder / "runs" / "sim_t" / "llm" / "llm_log.jsonl").read_text(encoding="utf-8")
            entry = json.loads(log.strip().splitlines()[-1])
            self.assertEqual(entry["tag"], "space_audit")
            self.assertIn("prompt", entry)

    def test_bad_json_returns_none_but_logs_for_review(self):
        with TemporaryDirectory() as folder:
            advisor = self.make_advisor(Path(folder))
            with patch.object(advisor, "_post", return_value=fake_response(ok_payload("不是JSON"))):
                self.assertIsNone(advisor.ask("s", "u"))

    def test_transport_failure_after_retries_returns_none(self):
        with TemporaryDirectory() as folder:
            advisor = self.make_advisor(Path(folder))
            advisor_sleep = patch("engine.llm_advisor.time.sleep")
            with advisor_sleep, patch.object(advisor, "_post", side_effect=OSError("断连")):
                self.assertIsNone(advisor.ask("s", "u"))
            log = (Path(folder) / "runs" / "sim_t" / "llm" / "llm_log.jsonl").read_text(encoding="utf-8")
            self.assertIn("OSError", log)

    def test_retry_then_success(self):
        with TemporaryDirectory() as folder:
            advisor = self.make_advisor(Path(folder))
            effects = [OSError("first fails"), fake_response(ok_payload('{"ok": 1}'))]
            with patch("engine.llm_advisor.time.sleep"), \
                 patch.object(advisor, "_post", side_effect=effects):
                result = advisor.ask("s", "u")
            self.assertEqual(result["json"], {"ok": 1})


class RateLimitFallbackTests(unittest.TestCase):
    """主模型被 429 限流：换备用模型，而不是降级返回 None（实验一后半程就是这样掉成纯 BO 的）。"""

    PRIMARY, BACKUP = "glm-5.4", "glm-5.3-flash"

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.log_path = self.folder / "runs" / "sim_t" / "llm" / "llm_log.jsonl"

    def make_advisor(self, **cfg):
        path = self.folder / "llm.json"
        path.write_text(json.dumps(
            {"base_url": "http://x/v4", "api_key": "k", "model": self.PRIMARY, **cfg}), encoding="utf-8")
        return LLMAdvisor(task_id="sim_t", run_root=self.folder / "runs", config_path=path)

    def install(self, advisor, behaviour):
        """behaviour(model) -> 返回响应体 或 抛异常；同时记下每个模型被请求的顺序。"""
        seen = []

        def fake_post(payload, timeout):
            seen.append(payload["model"])
            outcome = behaviour(payload["model"])
            if isinstance(outcome, Exception):
                raise outcome
            return fake_response(ok_payload(outcome))
        patcher = patch.object(advisor, "_post", side_effect=fake_post)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("engine.llm_advisor.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen

    def test_429_switches_to_backup_without_retrying_primary(self):
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: limited() if m == self.PRIMARY else '{"ok": 1}')
        result = advisor.ask("s", "u", tag="candidates")
        self.assertEqual(result["json"], {"ok": 1})
        self.assertEqual(seen, [self.PRIMARY, self.BACKUP])
        self.assertEqual(result["meta"]["model"], self.BACKUP)
        self.assertTrue(result["meta"]["fell_back"])
        log = self.log_path.read_text(encoding="utf-8")
        self.assertIn("HTTP 429: glm-5.4 被限流", log)
        self.assertIn('"fell_back": true', log)

    def test_during_cooldown_primary_is_skipped_then_tried_first_again(self):
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: limited() if m == self.PRIMARY else '{"ok": 1}')
        advisor.ask("s", "u")
        seen.clear()
        result = advisor.ask("s", "u")                 # 冷却期内：不再去撞主模型
        self.assertEqual(seen, [self.BACKUP])
        self.assertTrue(result["meta"]["fell_back"])
        seen.clear()
        advisor._rate_limited_until[self.PRIMARY] = time.time() - 1     # 冷却期过
        advisor.ask("s", "u")
        self.assertEqual(seen[0], self.PRIMARY)        # 主模型重新排到最前

    def test_no_fallback_model_means_none(self):
        """主模型本身就是内置的备用模型时，没有下一级可降，才允许返回 None。"""
        advisor = self.make_advisor(model=self.BACKUP)
        seen = self.install(advisor, lambda m: limited())
        self.assertIsNone(advisor.ask("s", "u"))
        self.assertEqual(seen, [self.BACKUP])
        self.assertIn("无可用备用模型", self.log_path.read_text(encoding="utf-8"))

    def test_all_cooling_down_tries_the_one_expiring_soonest(self):
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: '{"ok": 1}')
        now = time.time()
        advisor._rate_limited_until = {self.PRIMARY: now + 100, self.BACKUP: now + 50}
        self.assertEqual(advisor.ask("s", "u")["meta"]["model"], self.BACKUP)
        self.assertEqual(seen, [self.BACKUP])

    def test_configured_fallback_models_are_used_in_order(self):
        advisor = self.make_advisor(fallback_models=["b-model"])
        seen = self.install(advisor, lambda m: '{"ok": 1}' if m == "b-model" else limited())
        self.assertEqual(advisor.ask("s", "u")["meta"]["model"], "b-model")
        self.assertEqual(seen, [self.PRIMARY, "b-model"])

    def test_transport_failure_still_reaches_backup(self):
        """非 429 失败（超时/断连）：主模型重试用完 retries 后，备用模型仍至少试一次。"""
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: OSError("超时") if m == self.PRIMARY else '{"ok": 1}')
        result = advisor.ask("s", "u", retries=1)
        self.assertEqual(result["json"], {"ok": 1})
        self.assertEqual(seen, [self.PRIMARY, self.PRIMARY, self.BACKUP])

    def test_total_attempts_do_not_grow_with_the_backup(self):
        """全部断连：总请求数 = 主模型 retries+1 次 + 备用 1 次，不随模型数翻倍（不拉长阻塞）。"""
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: OSError("断连"))
        self.assertIsNone(advisor.ask("s", "u", retries=1))
        self.assertEqual(seen, [self.PRIMARY, self.PRIMARY, self.BACKUP])
        self.assertIn("OSError", self.log_path.read_text(encoding="utf-8"))

    def test_backup_limited_too_returns_none(self):
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: limited())
        self.assertIsNone(advisor.ask("s", "u"))
        self.assertEqual(seen, [self.PRIMARY, self.BACKUP])
        self.assertIn("无可用备用模型", self.log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
