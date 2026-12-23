"""仅使用临时合成数据库验证历史回放的只读行为。"""
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.bo_replay.trajectory import open_readonly


class HistoryReadOnlyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="bo_history_")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "轨迹 #1%.db"

    def writer(self, *, wal):
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        if wal:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("CREATE TABLE samples (value INTEGER)")
        db.execute("INSERT INTO samples VALUES (1)")
        db.commit()
        return db

    def test_missing_path_is_not_created(self):
        with self.assertRaises(sqlite3.OperationalError):
            open_readonly(self.path)
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_rollback_journal_database_is_readonly_even_without_query_only(self):
        self.writer(wal=False)
        reader, _ = open_readonly(self.path)
        with closing(reader):
            self.assertEqual(reader.execute("SELECT value FROM samples").fetchone(), (1,))
            self.assertEqual(reader.execute("PRAGMA query_only").fetchone(), (1,))
            with self.assertRaises(sqlite3.OperationalError):
                reader.execute("CREATE TABLE accidental (i INTEGER)")
            reader.execute("PRAGMA query_only=OFF")
            with self.assertRaises(sqlite3.OperationalError):
                reader.execute("UPDATE samples SET value=99")
        self.assertFalse(Path(str(self.path) + "-wal").exists())

    def test_wal_contains_committed_data_and_remains_readonly(self):
        writer = self.writer(wal=True)
        wal = Path(str(self.path) + "-wal")
        self.assertGreater(wal.stat().st_size, 0)
        writer.execute("INSERT INTO samples VALUES (2)")  # 未提交
        before = self.path.read_bytes(), wal.read_bytes()
        reader, note = open_readonly(self.path)
        with closing(reader):
            self.assertIn("WAL", note)
            self.assertEqual(reader.execute("PRAGMA query_only").fetchone(), (1,))
            self.assertEqual(reader.execute("SELECT value FROM samples").fetchall(), [(1,)])
            self.assertEqual(Path(reader.execute("PRAGMA database_list").fetchone()[2]),
                             self.path.resolve())
            with self.assertRaises(sqlite3.OperationalError):
                reader.execute("INSERT INTO samples VALUES (3)")
        self.assertEqual(before, (self.path.read_bytes(), wal.read_bytes()))

    def test_snapshot_is_pinned_before_first_caller_query(self):
        writer = self.writer(wal=True)
        reader, _ = open_readonly(self.path)
        with closing(reader):
            self.assertTrue(reader.in_transaction)
            writer.execute("INSERT INTO samples VALUES (2)")
            writer.commit()
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM samples").fetchone(), (1,))
            newer, _ = open_readonly(self.path)
            with closing(newer):
                self.assertEqual(newer.execute("SELECT COUNT(*) FROM samples").fetchone(), (2,))
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM samples").fetchone(), (1,))


if __name__ == "__main__":
    unittest.main()
