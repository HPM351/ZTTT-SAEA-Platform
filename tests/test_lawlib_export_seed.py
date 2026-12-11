"""规律库的发布快照：只带整理好的规律，不带本机运行记下来的绑定、配对建议和用法账本。"""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import lawlib_export_seed  # noqa: E402


class LawlibExportSeedTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.source, self.target = root / "lawlib.db", root / "knowledge" / "lawlib.seed.db"
        db = sqlite3.connect(self.source)
        db.executescript("""
            CREATE TABLE laws (law_id TEXT PRIMARY KEY, statement TEXT, status TEXT);
            INSERT INTO laws VALUES ('L001', '规律一', 'active'), ('L003', '规律三', 'candidate');
            CREATE TABLE law_bindings (vars_key TEXT, law_id TEXT, mapping TEXT);
            INSERT INTO law_bindings VALUES ('abc', 'L001', '{"Va": "Va"}');
            CREATE TABLE law_usage (usage_id INTEGER PRIMARY KEY AUTOINCREMENT, law_id TEXT, task_id TEXT);
            INSERT INTO law_usage (law_id, task_id) VALUES ('L003', 'sim_demo');
            CREATE TABLE pair_proposals (vars_key TEXT, pair TEXT);
            INSERT INTO pair_proposals VALUES ('abc', '["a", "b"]');
            CREATE INDEX laws_status ON laws(status);
        """)
        db.commit()
        db.close()

    def rows(self, path):
        db = sqlite3.connect(path)
        try:
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {table: db.execute("SELECT * FROM " + table).fetchall() for table in tables}
        finally:
            db.close()

    def test_the_snapshot_keeps_the_laws_and_the_schema_but_none_of_the_local_records(self):
        laws, removed = lawlib_export_seed.export_seed(self.source, self.target)
        self.assertEqual((laws, removed), (2, 3))
        kept = self.rows(self.target)
        self.assertEqual(kept["laws"], [("L001", "规律一", "active"), ("L003", "规律三", "candidate")])
        self.assertEqual({table: kept[table] for table in ("law_bindings", "law_usage", "pair_proposals")},   # tables stay, rows go
                         {"law_bindings": [], "law_usage": [], "pair_proposals": []})
        indexes = sqlite3.connect(self.target).execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        self.assertIn(("laws_status",), indexes)

    def test_the_database_in_use_is_left_alone(self):
        lawlib_export_seed.export_seed(self.source, self.target)
        source = self.rows(self.source)
        self.assertEqual(len(source["laws"]), 2)
        self.assertEqual(len(source["law_bindings"]), 1)
        self.assertEqual(len(source["law_usage"]), 1)

    def test_a_missing_source_raises_and_writes_nothing(self):
        with self.assertRaises(FileNotFoundError):
            lawlib_export_seed.export_seed(self.source.parent / "nowhere.db", self.target)
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
