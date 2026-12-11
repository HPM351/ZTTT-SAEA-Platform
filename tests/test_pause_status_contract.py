"""Pause commands and visible task status share the runtime contract, using disposable storage."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import main
from database import Base, Task
from engine import api_data_center
from engine.task_runtime import task_status_flags, waiting_at_pause


class PauseStatusContract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        engine = create_engine(f"sqlite:///{self.folder / 'tasks.db'}")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        for mock in (patch.object(main, "SessionLocal", self.sessions),
                     patch.object(api_data_center, "SessionLocal", self.sessions),
                     patch.object(main, "ARCHIVE_ROOT", self.folder), patch.dict(task_status_flags, clear=True)):
            mock.start()
            self.addCleanup(mock.stop)
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)

    def add_task(self, task_id, algorithm="BO-COLD", status="running"):
        with self.sessions.begin() as db:
            db.add(Task(id=task_id, name="fixture", status=status, config_json={"algo": {"type": algorithm}}))
        task_status_flags[task_id] = status
        return self.folder / task_id / "pause_requested"

    def command(self, route, task_id):
        response = self.client.post(f"/api/{route}/{task_id}")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_supported_task_can_request_and_cancel_a_pause(self):
        for task_id, algorithm in [("sim_one", "BO-COLD"), ("sim_two", "BO-ONLINE")]:
            with self.subTest(algorithm=algorithm):
                marker = self.add_task(task_id, algorithm)
                self.assertEqual(self.command("pause_optimization", task_id)["status"], "success")
                self.assertTrue(marker.is_file())
                pending = self.client.get("/api/get_running_task").json()
                self.assertEqual((pending["pause_state"], pending["pause_requested"], pending["paused"]),
                                 ("pending", True, False))
                self.assertEqual(self.command("resume_pause", task_id)["message"], "已撤销暂停请求")
                self.assertFalse(marker.exists())
                self.assertEqual(self.command("resume_pause", task_id)["message"], "当前没有暂停请求")
                task_status_flags.pop(task_id)

    def test_reconnect_sees_the_acknowledged_wait_until_the_worker_leaves(self):
        task_id = "sim_wait"
        self.add_task(task_id)
        self.command("pause_optimization", task_id)
        with waiting_at_pause(task_id):
            snapshot = self.client.get("/api/get_running_task").json()
            self.assertEqual((snapshot["pause_state"], snapshot["pause_requested"], snapshot["paused"]),
                             ("paused", True, True))
            response = self.command("resume_pause", task_id)
            self.assertEqual((response["pause_state"], response["pause_requested"], response["paused"]),
                             ("resuming", False, True))
        self.assertEqual(self.client.get("/api/get_running_task").json()["pause_state"], "none")

    def test_other_and_inactive_tasks_do_not_create_pause_files(self):
        for task_id, algorithm, status in [("sweep_one", "BO-COLD", "running"), ("nn_one", "BO-COLD", "running"),
                                            ("sim_other", "SAEA-GA", "running"), ("sim_idle", "BO-COLD", "stopped")]:
            with self.subTest(task_id=task_id):
                marker = self.add_task(task_id, algorithm, status)
                for route in ("pause_optimization", "resume_pause"):
                    self.assertEqual(self.command(route, task_id)["status"], "error")
                self.assertFalse(marker.exists())
        self.assertEqual(self.command("pause_optimization", "sim_missing")["status"], "error")

    def test_stopping_is_visible_everywhere_even_with_a_remaining_marker(self):
        task_id = "sim_busy"
        marker = self.add_task(task_id)
        self.command("pause_optimization", task_id)
        self.command("stop_optimization", task_id)
        self.assertTrue(marker.exists())
        with waiting_at_pause(task_id):
            current = self.client.get("/api/get_running_task").json()
        self.assertEqual((current["task_status"], current["paused"], current["pause_state"]), ("stopping", False, "none"))
        for route in ("pause_optimization", "resume_pause"):
            data = self.command(route, task_id)
            self.assertEqual(data["status"], "error")
            self.assertIn("正在停止", data["message"])
        self.assertEqual(self.client.get("/api/tasks").json()[0]["status"], "stopping")
        self.assertEqual(self.client.get("/api/recent_tasks").json()["tasks"][0]["status"], "stopping")
        task_status_flags[task_id] = "stopped"
        with self.sessions.begin() as db:
            db.get(Task, task_id).status = "stopped"
        self.assertEqual(self.client.get("/api/recent_tasks").json()["tasks"][0]["status"], "stopped")
