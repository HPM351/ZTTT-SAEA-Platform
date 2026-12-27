"""工作区端到端回归。每例独占临时数据库、设置和归档，用本地替身回答文档问题。"""

import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy.orm import sessionmaker

import database as db
import main
import project_config as pc
from engine import api_data_center, api_settings, chat_docs, job_files, lawlib, llm_store, task_bo, task_chat


class WorkspaceSeedTests(unittest.TestCase):
    def test_first_use_installs_snapshot_once_in_source_and_desktop(self):
        for desktop in (False, True):
            with self.subTest(desktop=desktop), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                data = root / "user" if desktop else root
                seed = root / "knowledge" / ("lawlib.db" if desktop else "lawlib.seed.db")
                seed.parent.mkdir()
                seed.write_bytes(b"snapshot")
                with patch.multiple(pc, APP_ROOT=root, PROJECT_ROOT=root), \
                        patch.object(pc, "get_data_dir", return_value=data), \
                        patch.object(pc, "is_desktop_mode", return_value=desktop):
                    target = pc.get_lawlib_db_path()
                    self.assertEqual(target, data / "knowledge" / "lawlib.db")
                    self.assertEqual(target.read_bytes(), b"snapshot")
                    target.write_bytes(b"user-edits")
                    self.assertEqual(pc.get_lawlib_db_path().read_bytes(), b"user-edits")
                    self.assertEqual(seed.read_bytes(), b"snapshot")

    def test_seed_copy_failure_does_not_publish_or_expose_snapshot_for_writes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            seed = root / "knowledge" / "lawlib.seed.db"
            seed.parent.mkdir()
            seed.write_bytes(b"snapshot")
            with patch.object(pc, "APP_ROOT", root), patch.object(pc, "get_data_dir", return_value=root), \
                    patch.object(pc.shutil, "copyfile", side_effect=OSError("disk full")):
                target = pc.get_lawlib_db_path()
                self.assertEqual(target, root / "knowledge" / "lawlib.db")
                self.assertFalse(target.exists())
                self.assertEqual(seed.read_bytes(), b"snapshot")


class WorkspaceWorkflowTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.target = root / "target"
        self.source = root / "source"
        self.source.mkdir()
        self.target.mkdir()
        self.source_db = self.source / "saea_data.db"
        self.target_db = self.target / "saea_data.db"
        stack.enter_context(patch.dict(os.environ, {
            "HPM_DATA_DIR": str(self.target),
            "HPM_DESKTOP_MODE": "0",
            "HPM_SETTINGS_FILE": str(self.target / "settings.json"),
            "HPM_BOOTSTRAP_FILE": str(root / "bootstrap.json"),
        }))
        for key in ("DB_PATH", "HPM_WORK_DIR", "HPM_MODELS_DIR", "HPM_ADDONS_DIR", "ERRPACK_OUT_DIR"):
            os.environ.pop(key, None)
        stack.enter_context(patch.multiple(pc, PROJECT_ROOT=self.target, APP_ROOT=self.target))
        stack.enter_context(patch.dict(main.task_status_flags, clear=True))
        stack.enter_context(patch.object(chat_docs, "_docs", {}))
        stack.enter_context(patch.object(task_chat, "_sessions", {}))
        self.model = Mock()
        self.model.invoke.return_value = SimpleNamespace(content="local answer")
        stack.enter_context(patch.object(task_chat, "_resolve_chat_client", return_value=(self.model, {})))
        for name, result in (("get_cst_probe", {}), ("get_addons_status", {}),
                             ("read_llm_config", None), ("read_chat_llm_config", None)):
            stack.enter_context(patch.object(api_settings, name, return_value=result))

        # 让 rebind_database 只释放测试引擎，不重配原有连接池。临时库切换时这些引用需共享一个工厂。
        url = f"sqlite:///{self.target_db}"
        engine = db._create_sqlite_engine(url)
        self.session = sessionmaker(bind=engine, autoflush=False)
        stack.enter_context(patch.multiple(db, DB_PATH=str(self.target_db), SQLALCHEMY_DATABASE_URL=url,
                                           engine=engine, SessionLocal=self.session))
        stack.callback(lambda: db.engine.dispose())
        for module in (main, api_data_center, task_chat, llm_store):
            stack.enter_context(patch.object(module, "SessionLocal", self.session))
        stack.enter_context(patch.object(job_files, "PROJECT_ROOT", pc.get_task_projects_dir()))
        stack.enter_context(patch.object(lawlib, "DB_PATH", pc.get_lawlib_db_path()))
        stack.enter_context(patch.object(task_bo, "ARCHIVE_ROOT", pc.get_bo_runs_dir()))
        stack.enter_context(patch.multiple(main, ARCHIVE_ROOT=pc.get_bo_runs_dir(), CONFIG_DIR=str(pc.get_configs_dir())))
        self.client = stack.enter_context(TestClient(main.app, headers={"X-HPM-Token": api_settings.get_session_token()}))

    def get(self, path):
        response = self.client.get("/api/" + path)
        self.assertEqual(response.status_code, 200, response.text[:500])
        result = response.json()
        if isinstance(result, dict):
            self.assertNotEqual(result.get("status"), "error", result)
        return result

    def post(self, path, **data):
        response = self.client.post("/api/" + path, json=data)
        self.assertEqual(response.status_code, 200, response.text[:500])
        self.assertEqual(response.json()["status"], "success")
        return response.json()

    @staticmethod
    def sample(session, name, value=1, unit="GW", year=2025, valid=True):
        metric = f"Power ({unit})"
        config = {"algo": {"type": "BO-COLD"}, "targetsList": [{"name": metric, "mode": "maximize"}]}
        session.add(db.Task(id=name, name=name, cst_path="sample.cst", status="completed",
                            created_at=datetime(year, 1, 1), config_json=config))
        session.flush()
        metrics = {metric: value}
        score = value if valid else None
        individual = db.Individual(task_id=name, gen_index=1, ind_index=1, params_json={"x": 2},
                                   score=score, metrics_json=metrics, is_valid=valid)
        session.add(individual)
        session.add(db.Generation(task_id=name, gen_index=1, best_score=score, best_metrics_json=metrics))
        session.flush()
        session.add(db.Waveform(individual_id=individual.id, task_id=name, gen_index=1, ind_index=1,
                                waves_json={"signal_curve": {"x": [0, 1], "y": [1, 2]}}))
        return individual.id

    def make_source(self):
        engine = db._create_sqlite_engine(f"sqlite:///{self.source_db}")
        try:
            db.Base.metadata.create_all(engine)
            with sessionmaker(bind=engine).begin() as session:
                self.sample(session, "sim_imported")
                session.add(db.TaskChatMessage(task_id="__docs__", role="user", content="imported question"))
        finally:
            engine.dispose()
        folder = self.source / "backups" / "bo_runs" / "sim_imported" / "llm"
        folder.mkdir(parents=True)
        (folder / "review.json").write_text('{"summary":"source report"}', encoding="utf-8")
        configs = self.source / "configs"
        configs.mkdir()
        (configs / "conf_demo.json").write_text('{"taskName":"demo"}', encoding="utf-8")
        (configs / "app_settings.json").write_text('{"work_dir":"old"}', encoding="utf-8")

    def migrate(self, preview=False):
        return self.post("settings/import_workspace", source_path=str(self.source), dry_run=preview)

    def make_magic_source(self, status="completed"):
        self.make_source()
        rid = "a"*32
        base = self.source / "magic_runs" / rid
        files = {"data.m3d": b"deck", "data.log": b"log", "data.grd": b"grd", "data.par": b"particles"}
        for n in (1, 2):
            here = base / f"attempt-{n:03d}"
            here.mkdir(parents=True)
            for name, payload in files.items():
                (here / name).write_bytes(payload)
        engine = db._create_sqlite_engine(f"sqlite:///{self.source_db}")
        try:
            with sessionmaker(bind=engine).begin() as session:
                session.add(db.MagicRun(id=rid, name="test", origin="external", status=status, batch="b"*32,
                    ordinal=1, attempt=2, task_id="sim_imported", detail={"deck":"data.m3d", "archive":str(here),
                    "hashes":{k:hashlib.sha256(v).hexdigest() for k,v in files.items()}, "has_results": True}))
        finally:
            engine.dispose()
        return base

    def test_magic_transfer_rebases_all_attempts_preserving_source_and_target_collision(self):
        base = self.make_magic_source()
        target = self.target / "magic_runs" / base.name
        target.mkdir(parents=True)
        (target / "old.txt").write_text("old")
        (base.parent / ("b"*32)).mkdir()
        preview = self.migrate(True)
        self.assertEqual(preview["source"]["magic_run_count"], 1)
        self.assertIn(str(target), preview["target_conflicts"])
        result = self.migrate()
        self.assertEqual((result["copied_magic_runs"], result["copied_runs"]), (1, 1))
        self.assertFalse((target / "old.txt").exists())
        self.assertFalse((target.parent / ("b"*32)).exists())
        self.assertTrue(any((Path(p) / "old.txt").is_file() for p in result["backup_files"]))
        for n in (1, 2):
            self.assertEqual((target / f"attempt-{n:03d}" / "data.par").read_bytes(), b"particles")
        for path, root in ((self.source_db, base), (self.target_db, target)):
            with closing(sqlite3.connect(path)) as conn:
                meta = json.loads(conn.execute("SELECT detail FROM magic_runs").fetchone()[0])
                self.assertEqual(meta["archive"], str(root / "attempt-002"))

    def test_magic_transfer_does_not_accept_missing_or_corrupt_evidence(self):
        base = self.make_magic_source()
        with self.session.begin() as session:
            self.sample(session, "sim_local")
        split = base.parent.rename(self.source / "other_magic_runs")
        self.assertIn("magic_problem", self.migrate(True)["source"])
        data = {"source_path":str(self.source)}
        self.assertEqual(self.client.post("/api/settings/import_workspace", json=data).status_code, 409)
        data["magic_runs_dir"] = str(split)
        sample = split / base.name / "attempt-002" / "data.par"
        sample.write_bytes(b"wrong")
        bad = self.client.post("/api/settings/import_workspace", json=data)
        self.assertEqual(bad.status_code, 409)
        self.assertIn("摘要", bad.json()["message"])
        self.assertEqual(self.get("tasks")[0]["id"], "sim_local")
        sample.write_bytes(b"particles")
        self.assertEqual(self.post("settings/import_workspace", **data)["copied_magic_runs"], 1)

    def test_magic_transfer_never_adopts_a_running_queue(self):
        self.make_magic_source("queued")
        self.assertIn("排队", self.migrate(True)["source"]["magic_problem"])
        res = self.client.post("/api/settings/import_workspace", json={"source_path":str(self.source)})
        self.assertEqual(res.status_code, 409)
        self.assertFalse(res.json()["target_replaced"])

    def document_turn(self):
        result = self.client.post("/api/llm/discuss", json={
            "mode": "docs", "task_id": "__docs__", "task_ids": [], "message": "original question",
        })
        self.assertEqual(result.json()["reply"], "local answer")
        self.assertEqual(self.get("llm/history/__docs__")["count"], 2)

    def test_settings_validate_database_mode_and_keep_active_database_until_restart(self):
        os.environ["HPM_DESKTOP_MODE"] = "1"
        self.make_source()
        self.post("settings", db_path=str(self.source_db))
        saved = pc.read_settings()
        self.assertEqual(saved["db_mode"], "existing")
        self.assertEqual(Path(saved["configs_dir"]), self.source / "configs")
        self.assertEqual(Path(db.DB_PATH), self.target_db)
        before = (pc.get_settings_path().read_bytes(), pc.get_bootstrap_path().read_bytes())
        invalid = self.source / "invalid.db"
        with closing(sqlite3.connect(invalid)) as conn:
            conn.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY)")
        res = self.client.post("/api/settings", json={"db_path":str(invalid)})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(before, (pc.get_settings_path().read_bytes(), pc.get_bootstrap_path().read_bytes()))
        result = self.post("settings", db_path=str(self.source / "empty"))
        self.assertTrue(result["restart_required"])
        saved = pc.read_settings()
        self.assertEqual((saved["db_mode"], saved["bo_runs_dir"], saved["configs_dir"]), ("new","",""))
        self.assertEqual(Path(saved["db_path"]), self.source / "empty" / "saea_data.db")

    def test_workspace_picker_follows_root_without_moving_the_running_library(self):
        os.environ["HPM_DESKTOP_MODE"] = "1"
        path = self.source / "HPM_Data"
        old = self.target / "magic_runs" / "existing"
        old.mkdir(parents=True)
        (old / "original.grd").write_bytes(b"untouched")
        pc.write_settings({"db_path": str(self.target_db)})
        result = self.post("settings", workspace_root=str(self.source), db_path=str(self.target_db))
        self.assertTrue(result["restart_required"])
        runtime = self.get("settings")["runtime"]
        self.assertTrue(runtime["path_restart_pending"])
        self.assertEqual(runtime["configured_data_dir"], str(path))
        self.assertEqual(runtime["configured_db_path"], str(path / "saea_data.db"))
        self.assertEqual(self.get("setup/status")["configured_db_path"], str(path / "saea_data.db"))
        self.assertEqual(runtime["data_dir"], str(self.target))
        self.assertEqual(runtime["db_path"], str(self.target_db))
        self.assertEqual(runtime["magic_runs_dir"], str(old.parent))
        self.assertEqual(pc.read_bootstrap()["data_dir"], str(path))
        self.assertEqual(pc.read_bootstrap()["db_path"], "")
        self.assertEqual(pc.read_settings()["magic_runs_dir"], "")
        self.assertFalse((path / "magic_runs").exists())
        with patch.dict(os.environ, HPM_DATA_DIR=str(path), HPM_SETTINGS_FILE=str(path / "settings.json")):
            self.assertEqual(pc.get_db_path(), path / "saea_data.db")
            self.assertEqual(pc.get_task_projects_dir(), path / "task_projects")
            self.assertEqual(pc.get_bo_runs_dir(), path / "bo_runs")
            self.assertEqual(pc.get_configs_dir(), path / "configs")
            self.assertEqual(pc.get_magic_runs_dir(), path / "magic_runs")
            self.assertEqual(pc.get_assistant_docs_dir(), path / "assistant_docs")
            self.assertEqual(pc.get_logs_dir(), path / "logs")
        self.assertEqual((old / "original.grd").read_bytes(), b"untouched")

    def test_wizard_and_settings_accept_an_existing_root_and_keep_advanced_paths(self):
        os.environ["HPM_DESKTOP_MODE"] = "1"
        path = self.source / "HPM_Data"
        path.mkdir()
        previous = path / "settings.json"
        previous.write_text('{"existing":true}', encoding="utf8")
        custom = dict(work_dir=str(self.target / "cst"), magic_runs_dir=str(self.target / "separate"),
                      assistant_docs_dir=str(self.target / "documents"), db_path=str(self.source_db),
                      bo_runs_dir=str(self.target / "bo_other"), configs_dir=str(self.target / "configs_other"))
        pc.write_settings(custom)
        result = self.post("setup/complete_cst", skip=True, workspace_root=str(path))
        self.assertTrue(result["restart_required"])
        self.assertEqual(result["db_path"], str(self.target_db))
        self.assertEqual(result["data_dir"], str(path))
        self.assertEqual(json.loads(Path(result["settings_backup"]).read_text(encoding="utf8")), {"existing": True})
        self.assertFalse((path / "HPM_Data").exists())
        fresh = json.loads(previous.read_text(encoding="utf8"))
        for name, value in custom.items():
            self.assertEqual(fresh[name], value)
        self.assertTrue(fresh["cst_setup_skipped"])

    def test_new_wizard_selects_workspace_not_just_db(self):
        os.environ["HPM_DESKTOP_MODE"] = "1"
        result = self.post("setup/complete_cst", skip=True, workspace_root=str(self.source), use_default_db=True)
        self.assertEqual(result["data_dir"], str(self.source / "HPM_Data"))
        self.assertEqual(pc.read_settings()["db_path"], "")
        self.assertEqual(pc.read_settings()["data_dir"], result["data_dir"])
        self.assertEqual(self.get("setup/status")["configured_data_dir"], result["data_dir"])
        self.assertTrue(result["restart_required"])

    def test_pending_root_keeps_open_database_and_archives_together(self):
        os.environ["HPM_DESKTOP_MODE"] = "1"
        self.make_source()
        with self.session.begin() as session:
            self.sample(session, "sim_local")
        old_bo = self.target / "current_bo"
        old_configs = self.target / "current_configs"
        pc.write_settings({"bo_runs_dir": str(old_bo), "configs_dir": str(old_configs)})
        new = self.source / "HPM_Data"
        self.post("settings", workspace_root=str(new))
        self.post("settings", project_copy_mode="clean", db_path="")
        self.assertEqual(pc.get_db_path(), self.target_db)
        self.assertEqual(pc.get_bo_runs_dir(), old_bo)
        self.assertEqual(pc.get_configs_dir(), old_configs)
        self.assertEqual(pc.read_settings()["bo_runs_dir"], "")
        for api, param in [("settings/import_workspace", {"source_path": str(self.source)}),
                           ("setup/complete_cst", {"skip": True, "db_mode": "existing", "db_path": str(self.source_db)}),
                           ("settings", {"db_path": str(self.source_db)})]:
            response = self.client.post("/api/" + api, json=param)
            self.assertEqual(response.status_code, 409, response.text)
        self.assertFalse((new / "saea_data.db").exists())
        self.assertEqual(Path(db.DB_PATH), self.target_db)
        self.assertEqual(self.get("tasks")[0]["id"], "sim_local")

    def test_workspace_picker_fails_without_replacing_files_or_pending_settings(self):
        os.environ["HPM_DESKTOP_MODE"] = "1"
        pc.write_settings({"data_dir":str(self.target)})
        before = pc.get_settings_path().read_bytes()
        path = self.source / "HPM_Data"
        path.mkdir()
        broken = path / "saea_data.db"
        broken.write_bytes(b"unrelated file")
        for bad in ("", "relative", str(self.source_db), str(path / "HPM_Data"), str(path)):
            response = self.client.post("/api/settings", json={"workspace_root": bad})
            self.assertEqual(response.status_code, 400, bad)
        with patch.object(api_settings, "get_running_task_id", return_value="busy"):
            result = self.client.post("/api/settings", json={"workspace_root":str(self.target / "other")})
            self.assertEqual(result.status_code, 400)
            self.assertIn("队列", result.json()["message"])
        self.assertEqual(before, pc.get_settings_path().read_bytes())
        self.assertEqual(broken.read_bytes(), b"unrelated file")
        self.assertFalse((path / "settings.json").exists())

    def test_destination_settings_backup_sync_and_clear(self):
        os.environ["HPM_DESKTOP_MODE"] = "1"
        root = self.source / "settings.json"
        root.write_text('{"other":"prior"}', encoding="utf-8")
        out = self.post("settings", data_dir=str(self.source), project_copy_mode="keep")
        self.assertTrue(out["restart_required"])
        self.assertEqual(json.loads(Path(out["settings_backup"]).read_text(encoding="utf-8")), {"other":"prior"})
        self.post("settings", work_dir=str(self.source / "work"))
        self.assertEqual(json.loads(root.read_text(encoding="utf-8"))["work_dir"],str(self.source / "work"))
        with patch.object(pc, "_default_desktop_data_dir", return_value=self.target):
            self.post("settings", data_dir="")
        self.assertFalse(pc.read_bootstrap()["data_dir"])
        self.assertFalse(pc.read_bootstrap()["sync_pending_settings"])

    def test_failure_writing_destination_or_bootstrap_rolls_back(self):
        os.environ["HPM_DESKTOP_MODE"] = "1"
        self.make_source()
        pc.write_settings({"work_dir":"original"})
        pc.write_bootstrap({"data_dir":str(self.target)})
        before = (pc.get_settings_path().read_bytes(), pc.get_bootstrap_path().read_bytes())
        with patch.object(api_settings.transfer,"atomic_bytes",side_effect=OSError("destination write denied")):
            res = self.client.post("/api/settings", json={"data_dir":str(self.source)})
        self.assertEqual(res.status_code,400)
        self.assertEqual(before, (pc.get_settings_path().read_bytes(), pc.get_bootstrap_path().read_bytes()))
        with patch.object(api_settings,"write_bootstrap",side_effect=PermissionError("cannot write")):
            res = self.client.post("/api/setup/complete_cst", json={"skip":True,"db_path":str(self.source_db),
                                                                   "db_mode":"existing"})
        self.assertEqual(res.status_code,409)
        self.assertEqual(Path(db.DB_PATH), self.target_db)
        self.assertEqual(before, (pc.get_settings_path().read_bytes(), pc.get_bootstrap_path().read_bytes()))

    def test_backup_conflicts_prevent_mixed_archives_and_inactive_status_is_local(self):
        self.make_source()
        with closing(sqlite3.connect(self.source_db)) as conn:
            conn.execute("UPDATE tasks SET status='running'")
            conn.commit()
        old = pc.get_default_bo_runs_dir() / "sim_imported"
        old.mkdir(parents=True)
        (old / "prior.txt").write_text("prior", encoding="utf8")
        cfg = self.target / "configs" / "conf_demo.json"
        cfg.parent.mkdir(exist_ok=True)
        cfg.write_text("old", encoding="utf8")
        (self.source / "backups" / "bo_runs").rename(self.source / "bo_runs")
        (self.source / "backups" / "bo_runs").mkdir()
        preview = self.migrate(preview=True)
        self.assertEqual(set(preview["target_conflicts"]), {str(old), str(cfg)})
        self.assertEqual(preview["source"]["sibling_bo_runs_count"],1)
        out = self.migrate()
        self.assertEqual(out["stopped_tasks"],1)
        self.assertEqual(self.get("tasks")[0]["status"],"stopped")
        self.assertFalse((old / "prior.txt").exists())
        copies = [Path(p) for p in out["backup_files"]]
        self.assertTrue(any((p / "prior.txt").is_file() for p in copies))
        self.assertTrue(any(p.is_file() and p.read_text() == "old" for p in copies))
        with closing(sqlite3.connect(self.source_db)) as conn:
            self.assertEqual(conn.execute("SELECT status FROM tasks").fetchone(), ("running",))

    def test_import_rejects_empty_business_schema_and_requires_archive_choice(self):
        self.make_source()
        (self.source / "knowledge").mkdir()
        library = self.source / "knowledge" / "lawlib.db"
        with closing(sqlite3.connect(library)) as conn:
            conn.execute("CREATE TABLE laws (id INTEGER PRIMARY KEY)")
        result = self.migrate(preview=True)
        self.assertIn("lawlib_problem",result["source"])
        self.assertEqual(self.client.post("/api/settings/import_workspace", json={"source_path":str(self.source)}).status_code,409)
        library.unlink()
        alt = self.source / "bo_runs" / "sim_imported"
        alt.mkdir(parents=True)
        (alt / "only.txt").write_text("alt",encoding="utf8")
        self.assertEqual(self.migrate(preview=True)["source_conflicts"],["sim_imported"])
        bad = self.client.post("/api/settings/import_workspace",json={"source_path":str(self.source)})
        self.assertEqual(bad.status_code,409)
        self.post("settings/import_workspace",source_path=str(self.source),archive_preference="direct")
        chosen = pc.get_default_bo_runs_dir() / "sim_imported"
        self.assertTrue((chosen / "only.txt").is_file())
        self.assertFalse((chosen / "llm").exists())

    def test_import_failures_before_and_after_file_switch_restore_every_target(self):
        base = self.make_magic_source()
        target = self.target / "magic_runs" / base.name
        target.mkdir(parents=True)
        (target / "local.txt").write_bytes(b"previous MAGIC files")
        with self.session.begin() as session:
            self.sample(session, "sim_local")
        root = pc.get_default_bo_runs_dir() / "sim_imported"
        root.mkdir(parents=True)
        (root / "previous.txt").write_text("old", encoding="utf8")
        cfg = self.target / "configs" / "conf_demo.json"
        cfg.parent.mkdir(exist_ok=True)
        cfg.write_text("prior",encoding="utf8")
        for op in ("copy2", "write_settings", "rebind_database", "clear_workspace"):
            where = {"copy2":api_settings.shutil, "write_settings":api_settings, "rebind_database":db,
                     "clear_workspace":chat_docs}[op]
            with self.subTest(op=op), patch.object(where, op, side_effect=OSError("injected failure")):
                res = self.client.post("/api/settings/import_workspace",json={"source_path":str(self.source)})
                self.assertEqual(res.status_code,409,res.text[:500])
                self.assertFalse(res.json()["target_replaced"])
                self.assertEqual(cfg.read_text(),"prior")
                self.assertEqual((target / "local.txt").read_bytes(), b"previous MAGIC files")
                self.assertFalse((target / "attempt-001").exists())
                self.assertEqual((base / "attempt-002" / "data.par").read_bytes(), b"particles")
                self.assertEqual((root/"previous.txt").read_text(),"old")
                self.assertFalse((root / "llm").exists())
                self.assertEqual(self.get("tasks")[0]["id"],"sim_local")

    def test_corrupt_companion_database_stops_import_before_activation(self):
        self.make_source()
        with self.session.begin() as session:
            self.sample(session, "sim_local")
        knowledge = self.source / "knowledge"
        knowledge.mkdir()
        (knowledge / "lawlib.db").write_bytes(b"lawlib-fixture")
        response = self.client.post("/api/settings/import_workspace", json={
            "source_path": str(self.source), "dry_run": False,
        })
        self.assertEqual(response.status_code, 409, response.text[:500])
        self.assertFalse(response.json()["target_replaced"])
        self.assertIn("规律库", response.json()["message"])
        self.assertEqual([task["id"] for task in self.get("tasks")], ["sim_local"])
        self.assertFalse(list(self.target.rglob(".import-*")))

    def test_preview_keeps_original_database_and_settings(self):
        self.make_source()
        with self.session.begin() as session:
            self.sample(session, "sim_local")
        preview = self.migrate(preview=True)
        self.assertTrue(preview["target_existing"]["has_data"])
        self.assertEqual(preview["source"]["individual_count"], 1)
        self.assertEqual(preview["source"]["sibling_configs_count"], 1)
        self.assertEqual(preview["source"]["sibling_bo_runs_count"], 1)
        self.assertEqual(self.get("tasks")[0]["id"], "sim_local")
        self.assertFalse(pc.get_settings_path().exists())
        self.assertFalse(list(self.target.glob("*.bak_*")))

    def test_import_preserves_backup_and_activates_database_and_archive(self):
        self.make_source()
        with self.session.begin() as session:
            self.sample(session, "sim_local")
        result = self.migrate()
        with closing(sqlite3.connect(result["backup_db_path"])) as conn:
            self.assertEqual(conn.execute("SELECT id FROM tasks").fetchall(), [("sim_local",)])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM waveforms").fetchone(), (1,))
        self.assertEqual([item["id"] for item in self.get("tasks")], ["sim_imported"])
        self.assertEqual(self.get("llm/records/sim_imported")["records"][0]["preview"], "source report")
        self.assertTrue((pc.get_configs_dir() / "conf_demo.json").is_file())
        self.assertFalse((pc.get_configs_dir() / "app_settings.json").exists())
        self.assertEqual(self.get("settings")["runtime"]["import_backups"]["count"], 1)

    def test_wizard_links_existing_workspace_without_overwriting_target(self):
        self.make_source()
        self.post("setup/complete_cst", skip=True, db_mode="existing", db_path=str(self.source_db))
        self.assertEqual(self.get("tasks")[0]["id"], "sim_imported")
        self.assertEqual(Path(self.get("settings")["runtime"]["db_path"]), self.source_db)
        self.assertEqual(self.get("llm/records/sim_imported")["records"][0]["preview"], "source report")
        with closing(sqlite3.connect(self.target_db)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone(), (0,))

    def import_file_only_call(self):
        self.make_source()
        log = Path("sim_imported/llm/llm_log.jsonl")
        source = self.source / "backups" / "bo_runs" / log
        source.write_text('{"ts":1,"tag":"review","model":"fixture","response":"demo"}\n', encoding="utf-8")
        self.migrate()
        self.assertEqual((pc.get_bo_runs_dir() / log).read_bytes(), source.read_bytes())

    def test_archived_call_can_be_backfilled_exactly_once(self):
        self.import_file_only_call()
        for _ in range(2):
            llm_store.import_archives(pc.get_bo_runs_dir())
        calls = self.get("llm_calls/sim_imported")["calls"]
        self.assertEqual([c["model"] for c in calls], ["fixture"])
        self.assertTrue(calls[0]["imported"])
        self.assertEqual(self.get(f"llm_calls/sim_imported/{calls[0]['id']}")["response"], "demo")

    def test_import_rejects_busy_same_or_invalid_source_and_keeps_active_rows(self):
        self.make_source()
        with self.session.begin() as session:
            self.sample(session, "sim_local")
        invalid = self.source / "other.db"
        with closing(sqlite3.connect(invalid)) as conn:
            conn.execute("CREATE TABLE unrelated (id INTEGER)")
        for path, busy, expected in [(self.source, True, 409), (self.target, False, 400), (invalid, False, 400)]:
            with self.subTest(path=path), patch.dict(main.task_status_flags, {"sim_local": "running"} if busy else {}):
                response = self.client.post("/api/settings/import_workspace",
                                            json={"source_path": str(path), "dry_run": False})
                self.assertEqual(response.status_code, expected)
                self.assertEqual([row["id"] for row in self.get("tasks")], ["sim_local"])

    def test_settings_apply_paths_and_keep_optimization_and_sweep_configs_separate(self):
        configs = self.target / "page_configs"
        documents = self.target / "documents"
        result = self.post("settings", configs_dir=str(configs), assistant_docs_dir=str(documents))
        self.assertFalse(result["restart_required"])
        self.assertEqual(self.get("settings")["runtime"]["assistant_docs_dir"], str(documents))
        self.assertEqual(chat_docs.default_folder(), documents)
        for kind in ("optimization", "sweep"):
            self.post("save_config", configType=kind, cstPath="sample.cst", taskName=kind)
        for kind in ("optimization", "sweep"):
            config = self.post("load_config", configType=kind, cstPath="sample.cst")["config"]
            self.assertEqual(config["taskName"], kind)
        self.assertEqual(len(list(configs.glob("*.json"))), 2)

    def test_busy_settings_defer_work_directory_change(self):
        previous = job_files.PROJECT_ROOT
        with patch.dict(main.task_status_flags, {"sim_active": "running"}):
            result = self.post("settings", work_dir=str(self.target / "next"))
        self.assertTrue(result["restart_required"])
        self.assertIn("work_dir", result["restart_fields"])
        self.assertEqual(job_files.PROJECT_ROOT, previous)

    def test_history_list_detail_waveform_and_excel_match(self):
        with self.session.begin() as session:
            ind = self.sample(session, "sim_history", 12)
        history = self.get("get_task_data/sim_history?include_waveforms=false")
        self.assertEqual(history["all_data_pool"], {})
        self.assertEqual(history["trend_data"]["Power (GW)"], [12])
        self.assertEqual(history["scatter_data"][0]["id"], ind)
        self.assertTrue(history["scatter_data"][0]["has_waveform"])
        row = self.get("tasks/sim_history/individuals")["individuals"][0]
        self.assertEqual(row["score"], 12)
        self.assertEqual(row["id"], ind)
        self.assertEqual(self.get(f"individuals/{ind}/waveform")["waveforms"]["signal_curve"]["y"], [1, 2])
        response = self.client.get("/api/tasks/sim_history/export")
        self.assertEqual(response.status_code, 200)
        with closing(load_workbook(io.BytesIO(response.content), read_only=True)) as book:
            headers, data = list(book.active.values)
            self.assertEqual(dict(zip(headers, data))["可行点的Power (GW)"], 12)

    def test_nn_logs_keep_generation_order_and_do_not_mix_other_runs(self):
        with self.session.begin() as session:
            for tid in ("nn_first", "nn_other"):
                session.add(db.Task(id=tid, name=tid, status="completed", config_json={}))
            session.flush()
            for tid, gen, loss, error in [("nn_first", 2, 0.5, 0), ("nn_other", 1, 9, 9),
                                          ("nn_first", 1, 1.5, 0.25)]:
                session.add(db.NnOnlineLog(task_id=tid, gen_index=gen, loss=loss, error=error))
        self.assertEqual(self.get("tasks/nn_first/nn_logs"), [
            {"gen_index": 1, "loss": 1.5, "error": 0.25}, {"gen_index": 2, "loss": 0.5, "error": 0}])
        self.assertEqual(self.client.get("/api/tasks/nn_missing/nn_logs").status_code, 404)

    def test_home_records_exclude_invalid_points_and_include_earlier_winner(self):
        with self.session.begin() as session:
            self.sample(session, "sim_old", 3)
            self.sample(session, "sim_new", 2, year=2026)
            self.sample(session, "sim_invalid", 99, year=2027, valid=False)
        result = self.get("tube_records")
        self.assertEqual(result["points"], 2)
        self.assertEqual(result["records"][0]["task_id"], "sim_old")
        self.assertEqual(self.get("recent_tasks?task_type=opt&limit=1")["tasks"][0]["id"], "sim_invalid")

    def test_document_history_survives_eviction_and_can_be_cleared_without_tasks(self):
        self.document_turn()
        self.assertEqual(self.get("tasks"), [])
        task_chat.forget("__docs__")
        self.assertEqual(self.get("llm/history/__docs__")["messages"][0]["content"], "original question")
        self.assertTrue(self.client.delete("/api/llm/history/__docs__").json()["cleared"])
        self.assertEqual(self.get("llm/history/__docs__")["messages"], [])

    def test_import_makes_legacy_file_only_calls_visible_without_a_manual_backfill(self):
        self.import_file_only_call()
        calls = self.get("llm_calls/sim_imported")["calls"]
        self.assertEqual([c["model"] for c in calls], ["fixture"])

    def test_partial_log_backfill_is_idempotent_and_preserves_live_row(self):
        self.make_source()
        with closing(sqlite3.connect(self.source_db)) as conn:
            conn.execute("""INSERT INTO llm_calls (task_id, ts, tag, model, response, explanation)
                            VALUES ('sim_imported', 1, 'review', 'one', 'A', 'original')""")
            conn.commit()
        log = self.source / "backups/bo_runs/sim_imported/llm/llm_log.jsonl"
        log.write_text('{"ts":1,"tag":"review","model":"one","response":"A"}\n'
                       '{"ts":2,"tag":"review","model":"two","response":"B"}\n', encoding="utf-8")
        for _ in range(2):
            self.assertEqual(self.migrate()["imported_calls"], 1)
            self.assertEqual(llm_store.import_archives(pc.get_bo_runs_dir()), {})
            calls = self.get("llm_calls/sim_imported")["calls"]
            self.assertEqual([(row["model"], row["imported"]) for row in calls], [("two", True), ("one", False)])
            self.assertEqual(calls[1]["explanation"], "original")

    def test_clearing_desktop_database_restores_the_default_for_next_start(self):
        os.environ["HPM_DESKTOP_MODE"] = "1"
        self.make_source()
        self.post("setup/complete_cst", skip=True, db_mode="existing", db_path=str(self.source_db))
        self.assertEqual(pc.get_db_path(), self.source_db)
        saved = self.post("settings", db_path="")
        self.assertEqual(pc.get_db_path(), self.target_db)
        self.assertEqual(pc.read_bootstrap()["db_path"], "")
        if Path(db.DB_PATH) != self.target_db:
            self.assertIn("db_path", saved["restart_fields"])

    def test_import_backs_up_document_history_even_when_task_count_is_zero(self):
        self.make_source()
        self.document_turn()
        preview = self.migrate(preview=True)
        result = self.migrate()
        self.assertTrue(preview["target_existing"]["has_data"])
        self.assertEqual(preview["target_existing"]["chat_count"], 2)
        self.assertTrue(result["backup_db_path"])
        with closing(sqlite3.connect(result["backup_db_path"])) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM task_chat_messages").fetchone(), (2,))

    def test_backup_failure_aborts_before_overwriting_log_only_database(self):
        self.make_source()
        with self.session.begin() as session:
            session.add(db.LlmCall(task_id="_precheck_local", tag="precheck", response="only record"))
        preview = self.migrate(preview=True)["target_existing"]
        self.assertTrue(preview["has_data"])
        self.assertEqual((preview["task_count"], preview["llm_call_count"]), (0, 1))
        with patch.object(api_settings, "_sqlite_safe_copy", side_effect=sqlite3.OperationalError("busy")) as copy:
            response = self.client.post("/api/settings/import_workspace",
                                        json={"source_path": str(self.source), "dry_run": False})
        self.assertEqual(response.status_code, 409)
        copy.assert_called_once()
        self.assertEqual(copy.call_args.args[0], self.target_db)
        self.assertFalse(list(self.target.glob("*.bak_*")))
        self.assertFalse(pc.get_settings_path().exists())
        with self.session() as session:
            self.assertEqual(session.query(db.LlmCall).one().response, "only record")

    def test_database_switch_replaces_cached_document_conversation(self):
        self.make_source()
        self.document_turn()
        chat_docs.add_documents("__docs__", [("old.txt", b"old workspace")])
        self.assertTrue(chat_docs.list_documents("__docs__"))
        self.migrate()
        self.assertEqual(chat_docs.list_documents("__docs__"), [])
        with self.session() as session:
            self.assertEqual(session.query(db.TaskChatMessage).one().content, "imported question")
        messages = self.get("llm/history/__docs__")["messages"]
        self.assertEqual([m["content"] for m in messages], ["imported question"])

    def test_late_stream_does_not_write_old_turn_to_new_workspace(self):
        self.make_source()
        previous = db.engine
        self.model.stream.return_value = [SimpleNamespace(content="old response")]
        stream = task_chat.discuss_stream("__docs__", {}, "old question", mode="docs")
        self.assertEqual(next(stream)["event"], "status")
        self.assertEqual(next(stream)["event"], "token")
        self.post("setup/complete_cst", skip=True, db_mode="existing", db_path=str(self.source_db))
        list(stream)
        with self.session() as session:
            self.assertEqual(session.query(db.TaskChatMessage).one().content, "imported question")
        self.assertEqual(self.get("llm/history/__docs__")["count"], 1)
        with self.assertRaisesRegex(RuntimeError, "工作区已切换"):
            task_chat.discuss("__docs__", {}, "stale question", mode="docs", workspace=previous)
        with self.assertRaises(chat_docs.WorkspaceChanged):
            chat_docs.add_documents("__docs__", [("late.txt", b"old")], workspace=previous)
        self.assertEqual(chat_docs.list_documents("__docs__"), [])

    def test_unrecognized_schema_is_rejected_before_import_or_link(self):
        with self.session.begin() as session:
            self.sample(session, "sim_local")
        with closing(sqlite3.connect(self.source_db)) as conn:
            conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, other TEXT)")
        for path, body in [
            ("settings/import_workspace", {"source_path": str(self.source), "dry_run": False}),
            ("setup/complete_cst", {"skip": True, "db_mode": "existing", "db_path": str(self.source_db)}),
        ]:
            response = self.client.post("/api/" + path, json=body)
            self.assertEqual(response.status_code, 400)
            self.assertIn("不兼容", response.json()["message"])
            self.assertEqual(self.get("tasks")[0]["id"], "sim_local")
            self.assertFalse(pc.get_settings_path().exists())
            self.assertFalse(list(self.target.glob("*.bak_*")))

    def test_legacy_import_must_migrate_columns_or_decline_before_replacement(self):
        with self.session.begin() as session:
            self.sample(session, "sim_local")
        with closing(sqlite3.connect(self.source_db)) as conn:
            conn.executescript("""
                CREATE TABLE tasks (id TEXT PRIMARY KEY, name TEXT, status TEXT);
                CREATE TABLE individuals (id INTEGER PRIMARY KEY, task_id TEXT);
                INSERT INTO tasks VALUES ('sim_legacy','legacy','completed');
                INSERT INTO individuals VALUES (1,'sim_legacy');
            """)
        response = self.client.post("/api/settings/import_workspace",
                                    json={"source_path": str(self.source), "dry_run": False})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.get("tasks")[0]["id"], "sim_legacy")
        self.assertEqual(self.get("tasks/sim_legacy/individuals")["stats"]["totalInds"], 1)

    def test_home_compares_consistent_units_before_selecting_record(self):
        with self.session.begin() as session:
            self.sample(session, "sim_previous", 700, "MW")
            self.sample(session, "sim_latest", 1, "GW", year=2026)
        record = self.get("tube_records")["records"][0]
        self.assertEqual((record["task_id"], record["value"], record["unit"]), ("sim_latest", 1, "GW"))

    def test_default_source_mode_reads_the_archive_it_imported(self):
        self.make_source()
        os.environ.pop("HPM_DATA_DIR")
        self.assertEqual(pc.get_data_dir(), self.target)
        self.assertEqual(self.migrate()["copied_runs"], 1)
        self.assertEqual([r["preview"] for r in self.get("llm/records/sim_imported")["records"]], ["source report"])
