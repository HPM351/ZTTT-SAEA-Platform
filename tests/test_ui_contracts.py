"""User-visible API contracts, exercised with disposable storage and no external services."""

import asyncio
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

import main
from database import Base, Generation, Individual, Task
from engine import api_data_center as archive
from engine import api_settings, desktop_updater, home_summary, nn_service, task_chat


class UiContracts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        engine = create_engine(f"sqlite:///{self.folder / 'test.db'}")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)

    def test_release_without_a_reference_hash_does_not_claim_verification_or_launch(self):
        with patch.object(desktop_updater.tempfile, "gettempdir", return_value=str(self.folder)), \
                patch("urllib.request.urlopen", return_value=io.BytesIO(b"fixture")):
            result = desktop_updater.download_and_launch_installer(
                "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/download/v1/test.exe", launch=False)
        self.assertFalse(result["launched"])
        self.assertFalse(result["verified"])
        self.assertNotIn("通过", result["message"])

    def test_web_mode_install_rejects_before_downloading(self):
        with patch.object(api_settings, "is_desktop_mode", return_value=False), \
                patch.object(desktop_updater, "download_and_launch_installer") as install:
            response = asyncio.run(api_settings.api_desktop_install_update({"download_url": "test"}))
        self.assertEqual(response.status_code, 409)
        install.assert_not_called()

    def test_export_handles_partial_audit_metadata_in_an_old_sample(self):
        with self.sessions.begin() as db:
            db.add(Task(id="sim_old", status="completed"))
            db.add(Individual(task_id="sim_old", gen_index=1, ind_index=1, params_json={"x": 10},
                              metrics_json={"_bo": {"phase": "archive"}}, is_valid=True))
        with self.sessions() as db:
            response = archive.export_to_excel("sim_old", db)

        async def body():
            return b"".join([chunk async for chunk in response.body_iterator])

        sheet = load_workbook(io.BytesIO(asyncio.run(body()))).active
        headers, row = list(sheet.values)
        self.assertEqual(row[headers.index("阶段")], "archive")
        self.assertIsNone(row[headers.index("目标预测")])

    def test_missing_trend_value_is_distinct_from_recorded_zero(self):
        with self.sessions.begin() as db:
            db.add(Task(id="sim_old", config_json={"targetsList": [{"name": "metric"}]}))
            db.add(Generation(task_id="sim_old", gen_index=1, best_metrics_json={}))
            db.add(Generation(task_id="sim_old", gen_index=2, best_metrics_json={"metric": 0}))
        with patch.object(main, "SessionLocal", self.sessions):
            result = asyncio.run(main.get_task_data("sim_old", include_waveforms=False))
        self.assertEqual(result["trend_data"]["metric"], [None, 0])

    def test_failed_compaction_still_reports_committed_deletion(self):
        with self.sessions.begin() as db:
            db.add(Task(id="sim_archive", status="completed"))
        with self.sessions() as db:
            original_execute = db.execute

            def execute(statement, *args, **kwargs):
                if str(statement) == "VACUUM":
                    raise OperationalError("VACUUM", {}, Exception("busy"))
                return original_execute(statement, *args, **kwargs)

            with patch.object(db, "execute", side_effect=execute):
                result = archive.delete_task("sim_archive", db)
        self.assertEqual((result["status"], result["compacted"]), ("success", False))
        with self.sessions() as db:
            self.assertIsNone(db.get(Task, "sim_archive"))

    def test_stopping_task_is_protected_even_if_stored_status_has_changed(self):
        with self.sessions.begin() as db:
            db.add(Task(id="sim_pending", status="stopped"))
        with self.sessions() as db, patch.dict(archive.task_status_flags, {"sim_pending": "stopping"}):
            with self.assertRaises(HTTPException) as refused:
                archive.delete_task("sim_pending", db)
            self.assertEqual(refused.exception.status_code, 409)
            self.assertIsNotNone(db.get(Task, "sim_pending"))

    def test_nn_progress_uses_the_configured_budget_and_stored_samples(self):
        with self.sessions.begin() as db:
            db.add(Task(id="nn_live", status="running", config_json={"n_gen": 12}))
            db.add(Individual(task_id="nn_live", gen_index=3, ind_index=1, score=2))
        with self.sessions() as db:
            progress = home_summary.running_task(db, "nn_live")
            self.assertEqual((progress["currentGen"], progress["totalGen"]), (3, 12))
        with patch.object(main, "get_running_task_id", return_value="nn_live"), \
                patch.object(main, "SessionLocal", self.sessions), \
                patch.dict(nn_service.task_status_flags, {"nn_live": "running"}), \
                patch.dict(nn_service._nn_task_metadata, {"nn_live": {"currentGen": 4, "totalGen": 12}}):
            self.assertEqual(main.get_running_task()["currentGen"], 4)

    def test_model_catalog_lists_only_loadable_bundles_and_keeps_legacy_ids(self):
        for stem, manifest in (("legacy", {}), ("bundle", {"model_id": "declared"}), ("incomplete", {})):
            (self.folder / f"{stem}.json").write_text(json.dumps(manifest), encoding="utf-8")
            if stem != "incomplete":
                for suffix in ("_traced.pt", "_meta.pth"):
                    (self.folder / f"{stem}{suffix}").touch()
        with patch.object(nn_service, "_active_models_dir", return_value=self.folder), \
                patch.object(nn_service, "is_desktop_mode", return_value=False):
            catalog = nn_service._model_catalog()
        self.assertEqual(set(catalog), {"declared", "legacy"})
        self.assertEqual(catalog["legacy"][0]["model_id"], "legacy")
        self.assertEqual(catalog["declared"][1].name, "bundle_traced.pt")

    def test_failed_history_delete_leaves_the_conversation_visible(self):
        conversation = task_chat.TaskConversation()
        conversation.messages = [{"role": "user", "content": "keep"}]
        with patch.dict(task_chat._sessions, {"fixture": conversation}), \
                patch.object(task_chat, "_delete_messages", side_effect=RuntimeError("busy")):
            reply = asyncio.run(main.llm_clear_history("fixture"))
            self.assertEqual(reply["status"], "error")
            self.assertEqual(task_chat.history("fixture")[0]["content"], "keep")
