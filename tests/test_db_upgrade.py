"""Release upgrade checks. All database and workspace paths live in a temporary directory."""
import json
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import database
import project_config as config
from engine import db_upgrade


class DatabaseUpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, HPM_SETTINGS_FILE=str(self.root / "settings.json"),
                         HPM_BOOTSTRAP_FILE=str(self.root / "bootstrap.json"), HPM_DESKTOP_MODE="0")
        env.start()
        self.addCleanup(env.stop)
        self.file = self.root / "历史 #1.db"
        self.backups = self.root / "backups/db_upgrades"
        self.engine = database._create_sqlite_engine(f"sqlite:///{self.file}")
        self.addCleanup(self.engine.dispose)

    def initialize(self):
        with patch.multiple(database, DB_PATH=str(self.file), engine=self.engine, _RAW_DB_ENV=""):
            database.init_db()

    def legacy(self):
        # 0.7.1 through 0.7.5 had this same checkpoint layout.
        db = sqlite3.connect(self.file)
        self.addCleanup(db.close)
        db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA wal_autocheckpoint=0;
            CREATE TABLE checkpoints (
                task_id VARCHAR PRIMARY KEY, algo_type VARCHAR NOT NULL,
                gen INTEGER NOT NULL, state_json JSON NOT NULL, updated_at DATETIME
            );
            CREATE TABLE old_custom_table(legacy_value TEXT);
        """)
        database.Base.metadata.create_all(self.engine)
        db.executescript("""
            BEGIN;
            INSERT INTO tasks (id,name,status,config_json) VALUES ('t','历史','completed','{"model":"legacy"}');
            INSERT INTO checkpoints VALUES ('t','bo',2,'{"x":[7]}',NULL);
            INSERT INTO individuals (id,task_id,params_json) VALUES (12,'t','{"v":100}');
            INSERT INTO waveforms (individual_id,task_id,waves_json) VALUES (12,'t','{"y":[42]}');
            INSERT INTO task_chat_messages (task_id,role,content) VALUES ('t','user','历史对话');
            INSERT INTO old_custom_table VALUES ('扩展数据');
            COMMIT;
        """)
        return db

    def assert_history(self, db, migrated):
        self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
        self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (800 if migrated else 0,))
        self.assertEqual(db.execute("SELECT name,config_json FROM tasks").fetchall(), [("历史", '{"model":"legacy"}')])
        self.assertEqual(db.execute("SELECT params_json FROM individuals").fetchall(), [('{"v":100}',)])
        self.assertEqual(db.execute("SELECT waves_json FROM waveforms").fetchall(), [('{"y":[42]}',)])
        self.assertEqual(db.execute("SELECT content FROM task_chat_messages").fetchall(), [("历史对话",)])
        self.assertEqual(db.execute("SELECT * FROM old_custom_table").fetchall(), [("扩展数据",)])
        self.assertEqual(db.execute("SELECT state_json FROM checkpoints").fetchall(), [('{"x":[7]}',)])
        columns = {r[1] for r in db.execute("PRAGMA table_info(checkpoints)")}
        self.assertEqual("finished" in columns, migrated)
        if migrated:
            self.assertIsNone(db.execute("SELECT finished FROM checkpoints").fetchone()[0])

    def test_wal_backup_is_restorable_and_workspace_settings_survive_two_starts(self):
        db = self.legacy()
        self.assertGreater(Path(str(self.file) + "-wal").stat().st_size, 0)
        settings = self.root / "settings.json"
        bootstrap = self.root / "bootstrap.json"
        raw = json.dumps({"db_path": str(self.file), "db_mode": "existing", "desktop": {"auto_check_update": False},
                          "custom_pref": 73}).encode()
        settings.write_bytes(raw)
        bootstrap.write_bytes(b'{"other":"retained"}')
        with patch.dict(os.environ, HPM_DESKTOP_MODE="1", HPM_SETTINGS_FILE=str(settings),
                        HPM_BOOTSTRAP_FILE=str(bootstrap), DB_PATH=""):
            self.assertEqual(config.get_db_path(), self.file)
            self.initialize()
            self.initialize()
            self.assertFalse(config.read_settings()["desktop"]["auto_check_update"])
        self.assertEqual(settings.read_bytes(), raw)
        self.assertEqual(bootstrap.read_bytes(), b'{"other":"retained"}')
        self.assert_history(db, True)
        backup, = self.backups.glob("*.db")
        with closing(sqlite3.connect(backup.as_uri() + "?mode=ro&immutable=1", uri=True)) as saved:
            self.assert_history(saved, False)

    def test_incomplete_backup_prevents_all_schema_changes(self):
        db = self.legacy()
        with patch.object(db_upgrade, "_check_integrity", side_effect=sqlite3.DatabaseError("bad snapshot")):
            with self.assertRaisesRegex(sqlite3.DatabaseError, "bad snapshot"):
                self.initialize()
        self.assert_history(db, False)
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_failed_post_migration_check_rolls_back_ddl_and_keeps_the_backup(self):
        db = self.legacy()
        with patch.object(db_upgrade, "_check_integrity", side_effect=[None, sqlite3.DatabaseError("post check")]):
            with self.assertRaisesRegex(sqlite3.DatabaseError, "post check"):
                self.initialize()
        self.assert_history(db, False)
        backup, = self.backups.glob("*.db")
        with closing(sqlite3.connect(backup)) as copy:
            self.assert_history(copy, False)

    def test_lost_rows_in_a_migration_are_detected_and_rolled_back(self):
        db = self.legacy()
        db.executescript("""
            INSERT INTO nn_online_logs (task_id) VALUES ('missing');
            CREATE TRIGGER unexpected_change AFTER INSERT ON tasks BEGIN DELETE FROM waveforms; END;
        """)
        with self.assertRaisesRegex(sqlite3.DatabaseError, "记录数量"):
            self.initialize()
        self.assert_history(db, False)

    def test_fresh_workspace_and_detached_import_do_not_generate_redundant_copies(self):
        self.initialize()
        self.initialize()
        detached = self.root / "detached.import_tmp"
        with closing(sqlite3.connect(detached)) as db:
            db.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY, name TEXT, status TEXT)")
        database.prepare_import(detached)
        with closing(sqlite3.connect(detached)) as db:
            self.assertIn("config_json", {r[1] for r in db.execute("PRAGMA table_info(tasks)")})
        self.assertFalse(self.backups.exists())

    def test_unavailable_linked_database_does_not_become_an_empty_workspace(self):
        with patch.object(database, "is_desktop_mode", return_value=True), \
                patch.object(database, "read_settings", return_value={"db_mode": "existing"}):
            with self.assertRaisesRegex(ValueError, "已关联"):
                self.initialize()
        self.assertFalse(self.file.exists())

    def test_foreign_sqlite_file_is_not_repurposed(self):
        with closing(sqlite3.connect(self.file)) as db:
            db.execute("CREATE TABLE unrelated(n INTEGER)")
            with self.assertRaisesRegex(ValueError, "不含 HPM"):
                self.initialize()
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [("unrelated",)])

    def test_unwritable_existing_install_workspace_is_not_replaced_by_an_empty_fallback(self):
        data = self.root / "data"
        data.mkdir()
        (data / "settings.json").write_text("{}", encoding="utf-8")
        with patch.object(config, "_DEFAULT_DESKTOP_DATA_DIR", None), \
                patch.object(config, "_default_user_app_dir", return_value=self.root / "legacy"), \
                patch.object(config, "_packaged_install_dir", return_value=self.root), \
                patch.object(config, "_can_write_in", return_value=False):
            self.assertEqual(config._default_desktop_data_dir(), data)
        with patch.object(Path, "iterdir", side_effect=PermissionError()):
            self.assertTrue(config._folder_in_use(data))
