import json
import unittest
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


if __name__ == "__main__":
    unittest.main()
