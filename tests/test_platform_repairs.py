import asyncio
import os
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from dotenv import dotenv_values
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
import main
import setup_env
from engine import optimization_agent, task_chat
from project_config import read_llm_config


class ConfigurationTests(unittest.TestCase):
    def test_explicit_json_config_does_not_mix_with_env_credentials(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, clear=True):
            os.environ.update(LLM_API_KEY="local-test", LLM_BASE_URL="https://first.invalid",
                              LLM_MODEL="alpha")
            self.assertEqual(read_llm_config()["model"], "alpha")
            path = Path(tmp) / "provider.json"
            os.environ["HPM_LLM_CONFIG"] = str(path)
            self.assertIsNone(read_llm_config())
            path.write_text('{"api_key":"second-test","base_url":"https://second.invalid","model":"beta"}')
            self.assertEqual(read_llm_config(), {"api_key":"second-test",
                             "base_url":"https://second.invalid","model":"beta"})

    def test_setup_skipping_key_preserves_existing_settings(self):
        with TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("LLM_API_KEY='existing-test'\nDB_PATH='sqlite:///other.db'\n")
            with patch.object(setup_env, "ENV_FILE", env_file), patch("builtins.input", return_value=tmp), \
                    patch.object(setup_env, "getpass", return_value=""):
                setup_env.run_setup()
            cfg = dotenv_values(env_file)
            self.assertEqual(cfg["CST_PYTHON_PATH"], Path(tmp).as_posix())
            self.assertEqual(cfg["LLM_API_KEY"], "existing-test")
            self.assertEqual(cfg["DB_PATH"], "sqlite:///other.db")


class HistoryRecoveryTests(unittest.TestCase):
    def test_orphan_recovery_is_idempotent_and_preserves_log_ids(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            engine = create_engine("sqlite:///" + path.as_posix())
            try:
                database.Base.metadata.create_all(engine)
                with closing(sqlite3.connect(path)) as conn, conn:
                    conn.executemany("INSERT INTO nn_online_logs(id,task_id,gen_index) VALUES(?,?,?)",
                                     [(41, "nn_old", 1), (42, "nn_old", 2)])
                with patch.object(database, "engine", engine):
                    database.init_db()
                    database.init_db()
                with closing(sqlite3.connect(path)) as conn, conn:
                    self.assertEqual(conn.execute("SELECT id,status,cst_path,created_at FROM tasks").fetchall(),
                                     [("nn_old", "archived_logs", None, None)])
                    self.assertEqual(conn.execute("SELECT id FROM nn_online_logs ORDER BY id").fetchall(), [(41,), (42,)])
                    self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                    database._enable_foreign_keys(conn, None)
                    with self.assertRaises(sqlite3.IntegrityError):
                        conn.execute("INSERT INTO nn_online_logs(task_id) VALUES('missing')")
            finally:
                engine.dispose()


class ConversationTests(unittest.TestCase):
    def test_cached_tools_keep_each_background_report_with_its_task(self):
        tools, bind = optimization_agent._get_tools()
        ready = threading.Barrier(2)

        class Graph:
            def invoke(self, messages, config):
                ready.wait(timeout=5)
                report = tools[0].invoke({"query": "状态"})
                return {"messages": [SimpleNamespace(content=report)]}

        with patch.object(optimization_agent, "get_agent", return_value=(Graph(), bind)):
            with ThreadPoolExecutor(2) as pool:
                futures = [pool.submit(optimization_agent.run_agent, name, None,
                                       {"records": [None] * count}, "状态")
                           for name, count in [("case-A", 2), ("case-B", 1)]]
                self.assertEqual([future.result()["reply"] for future in futures],
                                 ["任务 case-A，已记录 2 个样本。", "任务 case-B，已记录 1 个样本。"])
            self.assertIn("没有活跃", tools[0].invoke({"query": "状态"}))

    def test_concurrent_conversations_stay_with_their_task(self):
        ready = threading.Barrier(2)

        class Model:
            def invoke(self, messages):
                ready.wait(timeout=5)
                return SimpleNamespace(content=messages[0][1])

        with patch.object(task_chat, "_sessions", {}), patch.object(task_chat, "_get_llm", return_value=Model()):
            with ThreadPoolExecutor(2) as pool:
                futures = {task: pool.submit(task_chat.discuss, task, {"任务 ID": task}, "状态")
                           for task in ("case-A", "case-B")}
                for task, future in futures.items():
                    self.assertIn(task, future.result()["reply"])
            self.assertNotIn("case-B", task_chat.history("case-A")[1]["content"])
            self.assertEqual(len(task_chat.history("case-B")), 2)

    def test_pending_chat_leaves_the_event_loop_available(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        sessions = sessionmaker(bind=engine)
        database.Base.metadata.create_all(engine)
        with sessions.begin() as db:
            db.add(database.Task(id="synthetic", name="demo", status="stopped"))
        started, release = threading.Event(), threading.Event()

        class Model:
            def invoke(self, _):
                started.set()
                if not release.wait(4):
                    raise RuntimeError("test deadline")
                return SimpleNamespace(content="收到")

        async def requests():
            import httpx
            # 后端只听本机时会拒绝非本机的 Host，假主机名用 testserver（和 TestClient 一致）
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://testserver") as client:
                req = asyncio.create_task(client.post("/api/llm/discuss", json={"task_id":"synthetic","message":"进度"}))
                try:
                    self.assertTrue(await asyncio.to_thread(started.wait, 2))
                    self.assertFalse(req.done())
                    status = await asyncio.wait_for(client.get("/api/get_running_task"), 1)
                    self.assertEqual(status.status_code, 200)
                finally:
                    release.set()
                self.assertEqual((await req).json()["reply"], "收到")
        try:
            with patch.object(main, "SessionLocal", sessions), patch.object(task_chat, "_sessions", {}), \
                    patch.object(task_chat, "_get_llm", return_value=Model()):
                asyncio.run(requests())
        finally:
            release.set()
            engine.dispose()
