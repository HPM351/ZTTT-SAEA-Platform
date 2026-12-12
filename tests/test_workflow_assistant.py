"""Exercise the assistant through HTTP, with a temporary SQLite file and offline model."""

import itertools
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

import database
import main
from database import Individual, Task, TaskChatMessage
from engine import api_data_center, api_settings, chat_docs, task_chat, task_runtime


class OfflineModel:
    reply = "# 结果\n\n已核对样本。"

    def __init__(self):
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return SimpleNamespace(content=self.reply)

    def stream(self, prompt):
        self.prompts.append(prompt)
        yield SimpleNamespace(content="", additional_kwargs={"reasoning_content": "核对中"})
        yield SimpleNamespace(content="# 结果\n\n")
        yield SimpleNamespace(content="已核对样本。")

    def latest_snapshot(self):
        system = self.prompts[-1][0][1]
        return json.loads(system[system.index("{"):])


class AssistantWorkflowTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        db_path = self.root / "assistant.db"
        stack.enter_context(patch.dict(os.environ, {
            "DB_PATH": str(db_path),
            "HPM_DATA_DIR": str(self.root),
            "HPM_SETTINGS_FILE": str(self.root / "settings.json"),
            "HPM_BOOTSTRAP_FILE": str(self.root / "bootstrap.json"),
            "HPM_LLM_CONFIG": str(self.root / "absent-advisor.json"),
        }))
        engine = database._create_sqlite_engine(f"sqlite:///{db_path}")
        stack.callback(engine.dispose)
        self.session = sessionmaker(bind=engine)
        for module in (database, main, api_data_center, task_chat):
            stack.enter_context(patch.object(module, "SessionLocal", self.session))
        stack.enter_context(patch.object(database, "engine", engine))
        stack.enter_context(patch.object(database, "DB_PATH", str(db_path)))
        flags = {}
        for module in (task_runtime, main, api_data_center):
            stack.enter_context(patch.object(module, "task_status_flags", flags))
        for module, field in ((task_chat, "_sessions"), (chat_docs, "_docs"),
                              (api_settings, "_REMOTE_MODELS_CACHE")):
            stack.enter_context(patch.object(module, field, {}))
        stack.enter_context(patch.object(chat_docs, "_ids", itertools.count(1)))
        self.remote = stack.enter_context(patch.object(api_settings, "_fetch_remote_models", return_value=["extra"]))
        self.model = OfflineModel()
        self.build = stack.enter_context(patch.object(task_chat, "_build_chat_openai", return_value=self.model))
        # Start the real app only after its startup hook and all worker sessions use the test database.
        self.client = stack.enter_context(TestClient(main.app))
        token = self.client.get("/api/auth/session").json()["token"]
        self.client.headers["X-HPM-Token"] = token
        self.post("/api/settings", {"chat_llm": {
            "mode": "custom", "base_url": "https://offline.invalid/v1", "api_key": "fixture-key",
            "model": "primary", "fallback_models": ["backup"], "thinking_effort": "low",
        }})
        self.seed_tasks()

    def seed_tasks(self):
        bo = {"algo": {"type": "BO-COLD", "bo": {"objective": "cost"}},
              "targetsList": [{"name": "cost", "mode": "minimize"}]}
        sweep = {"algo": {"type": "SWEEP"}, "paramsList": [
            {"name": "x", "isSweep": True, "points": 2}, {"name": "fixed", "isSweep": False}]}
        with self.session.begin() as db:
            for offset, (key, config) in enumerate([("sim_a", bo), ("sweep_b", sweep), ("sim_empty", {})]):
                db.add(Task(id=key, name=key, cst_path="sample.cst", status="completed",
                            config_json=config, created_at=datetime(2025, 1, 1) + timedelta(days=offset)))
            db.flush()
            for step, value in enumerate((5.0, 9.0), 1):
                # task_bo._record_attempt stores the signed score and unsigned original measurement.
                db.add(Individual(task_id="sim_a", gen_index=step, ind_index=1, params_json={"x": step},
                                  metrics_json={"cost": value, "_bo": {"phase": "search", "status": "feasible"}},
                                  score=-value, is_valid=True))
                # task_sweep stores the step in ind_index, with a fixed generation and zero score.
                db.add(Individual(task_id="sweep_b", gen_index=1, ind_index=step,
                                  params_json={"x": step, "fixed": 10}, metrics_json={"效率": value},
                                  score=0.0, is_valid=True))

    def post(self, url, body):
        response = self.client.post(url, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data.get("error"), data)
        self.assertNotEqual(data.get("status"), "error", data)
        return data

    def history(self, key):
        data = self.client.get(f"/api/llm/history/{key}").json()
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["count"], len(data["messages"]))
        return data["messages"]

    def stream(self, **overrides):
        payload = {"task_id": "sim_a", "message": "概括一下", **overrides}
        response = self.client.post("/api/llm/discuss/stream", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/event-stream", response.headers["content-type"])
        events = []
        for frame in response.text.strip().split("\n\n"):
            fields = dict(line.split(": ", 1) for line in frame.splitlines())
            events.append((fields["event"], json.loads(fields["data"])))
        return events

    def upload(self, *files):
        response = self.client.post("/api/desktop/chat_docs/upload", data={"conversation": "__docs__"},
                                    files=[("files", item) for item in files])
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_picker_comparison_followup_and_clear_are_isolated_from_single_task(self):
        rows = self.client.get("/api/llm/chat_tasks").json()["tasks"]
        self.assertEqual([(r["id"], r["points"], r["type"]) for r in rows],
                         [("sweep_b", 2, "sweep"), ("sim_a", 2, "opt")])
        self.post("/api/llm/discuss", {"task_id": "sim_a", "message": "单独分析"})
        key = "multi.sim_a.sweep_b"
        events = self.stream(task_id=key, task_ids=["sweep_b", "sim_a", "sweep_b"], message="比较")
        self.assertEqual([name for name, _ in events], ["status", "reasoning", "token", "token", "done"])
        done = events[-1][1]
        self.assertEqual("".join(data["delta"] for name, data in events if name == "token"), done["reply"])
        self.assertEqual((done["history_count"], done["reasoning"]), (2, "核对中"))
        snapshot = self.model.latest_snapshot()
        self.assertEqual([r["任务"] for r in snapshot["任务概览"]], ["sweep_b", "sim_a"])
        self.assertEqual([r["任务 ID"] for r in snapshot["任务详细快照"]], ["sweep_b", "sim_a"])
        task_chat._sessions.clear()
        restored = self.history(key)
        self.assertEqual(restored[1]["reasoning"], done["reasoning"])
        self.assertEqual(restored[1]["contextFacts"], done["context_facts"])
        followup = self.post("/api/llm/discuss", {"task_id": key, "task_ids": ["sim_a", "sweep_b"], "message": "继续"})
        self.assertEqual(followup["history_count"], 4)
        self.assertEqual(self.model.prompts[-1][1:], [("user", "比较"), ("ai", done["reply"]), ("user", "继续")])
        self.assertTrue(self.client.delete(f"/api/llm/history/{key}").json()["cleared"])
        task_chat._sessions.clear()
        self.assertEqual(self.history(key), [])
        self.assertEqual(self.history("sim_a")[0]["content"], "单独分析")

    def test_missing_task_never_invokes_provider_or_records_a_turn(self):
        self.assertEqual([name for name, _ in self.stream(task_id="missing")], ["error"])
        self.assertTrue(self.client.post("/api/llm/discuss", json={"task_id": "missing", "message": "?"}).json()["error"])
        self.build.assert_not_called()
        with self.session() as db:
            self.assertEqual(db.query(TaskChatMessage).count(), 0)

    def test_task_deletion_removes_its_combined_history_only(self):
        self.stream(task_id="sim_a")
        self.stream(task_id="sweep_b")
        self.stream(task_ids=["sim_a", "sweep_b"])
        key = "multi.sim_a.sweep_b"
        self.assertEqual(len(self.history(key)), 2)
        self.assertEqual(self.client.delete("/api/tasks/sim_a").json()["status"], "success")
        self.assertEqual(self.history(key), [])
        with self.session() as db:
            self.assertEqual([m.task_id for m in db.query(TaskChatMessage).all()], ["sweep_b", "sweep_b"])

    def test_saved_provider_discovery_and_fallback_are_used_by_the_stream(self):
        options = self.client.get("/api/llm/chat_options").json()
        self.assertEqual((options["default_model"], options["default_effort"]), ("primary", "low"))
        self.assertIn("extra", options["groups"][0]["models"])
        self.assertNotIn("fixture-key", json.dumps(options))
        self.client.get("/api/llm/chat_options")
        self.remote.assert_called_once()

        def unavailable(prompt):
            raise TimeoutError("offline fixture")

        self.build.side_effect = [SimpleNamespace(stream=unavailable), self.model]
        events = self.stream(provider_id=options["default_provider_id"])
        self.assertEqual([call.args[2:] for call in self.build.call_args_list], [("primary", "low"), ("backup", "auto")])
        self.assertEqual(events[1][1]["stage"], "fallback")
        self.assertEqual((events[-1][0], events[-1][1]["model"]), ("done", "backup"))
        self.assertEqual(len(self.history("sim_a")), 2)

    def test_partial_stream_is_preserved_without_appending_another_models_reply(self):
        def interrupted(prompt):
            yield SimpleNamespace(content="未完成的段落")
            raise TimeoutError("offline fixture")

        self.build.return_value = SimpleNamespace(stream=interrupted)
        events = self.stream()
        self.assertEqual([kind for kind, _ in events], ["status", "token", "error"])
        self.build.assert_called_once()
        task_chat._sessions.clear()
        self.assertEqual(self.history("sim_a")[1]["content"], "未完成的段落")

    def test_upload_replace_remove_and_task_context_follow_document_mode(self):
        result = self.upload(("note.txt", b"first"), ("empty.txt", b""))
        self.assertEqual((len(result["docs"]), len(result["errors"])), (1, 1))
        self.upload(("note.txt", "新材料".encode("utf-8")))
        doc, = self.client.get("/api/llm/docs/__docs__").json()["docs"]
        self.assertNotEqual(doc["id"], result["docs"][0]["id"])
        self.stream(mode="docs", task_id="__docs__", task_ids=["sim_a"])
        snapshot = self.model.latest_snapshot()
        self.assertEqual(snapshot["用户上传的文档"][0]["内容"], "新材料")
        self.assertEqual(snapshot["任务概览"][0]["任务"], "sim_a")
        self.stream()
        self.assertNotIn("用户上传的文档", self.model.latest_snapshot())
        removed = self.post("/api/desktop/chat_docs/remove", {"conversation": "__docs__", "doc_id": doc["id"]})
        self.assertEqual((removed["removed"], removed["docs"]), (True, []))
        self.stream(mode="docs", task_id="__docs__", task_ids=[])
        self.assertEqual(self.model.latest_snapshot()["用户上传的文档"], [])
        self.assertNotIn("任务概览", self.model.latest_snapshot())
        task_chat._sessions.clear()
        self.assertEqual((len(self.history("__docs__")), len(self.history("sim_a"))), (4, 2))

    @unittest.skipUnless(os.name == "nt", "文档保存接口只接受 Windows 本地磁盘路径")
    def test_save_reply_to_configured_folders_and_read_word_back(self):
        reply = self.stream(mode="docs", task_id="__docs__", task_ids=[])[-1][1]["reply"]
        body = {"content": reply, "filename": "摘要", "format": "md"}
        for fmt in ("md", "docx"):
            folder = self.root / fmt
            self.post("/api/settings", {"assistant_docs_dir": str(folder)})
            body["format"] = fmt
            saved = Path(self.post("/api/desktop/chat_docs/save", body)["path"])
            self.assertEqual(saved, folder / f"摘要.{fmt}")
            self.assertEqual(Path(self.post("/api/desktop/chat_docs/save", body)["path"]), folder / f"摘要 (2).{fmt}")
            if fmt == "md":
                self.assertEqual(saved.read_text(encoding="utf-8"), reply)
            else:
                self.assertEqual(self.upload((saved.name, saved.read_bytes()))["errors"], [])
                self.stream(mode="docs", task_id="__docs__", task_ids=[])
                self.assertEqual(self.model.latest_snapshot()["用户上传的文档"][0]["内容"], "结果\n已核对样本。")

    def test_minimize_summary_matches_the_highest_signed_score(self):
        self.stream()
        snapshot = self.model.latest_snapshot()
        top = snapshot["任务详细快照"][0]["最优样本 Top 5"][0]
        self.assertEqual((top["gen"], top["metrics"]["cost"]), (1, 5.0))
        best = snapshot["任务概览"][0]["最佳点"]
        self.assertEqual((best["第几个点"], best["值"]), (1, 5.0))

    def test_sweep_summary_uses_step_and_efficiency_instead_of_placeholder_score(self):
        self.stream(task_id="sweep_b")
        summary = self.model.latest_snapshot()["任务概览"][0]
        best = summary["最佳点"]
        self.assertEqual((best["第几个点"], best["效率"]), (2, 9.0))
        self.assertEqual(summary["优化变量"], ["x"])
        detail = self.model.latest_snapshot()["任务详细快照"][0]
        self.assertEqual([p["ind"] for p in detail["最优样本 Top 5"]], [2, 1])
        self.assertEqual([p["name"] for p in detail["算法与配置摘要"]["优化变量"]], ["x"])


if __name__ == "__main__":
    unittest.main()
