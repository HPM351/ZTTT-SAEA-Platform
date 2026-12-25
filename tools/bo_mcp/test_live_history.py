"""Only synthetic, temporary workspaces. Run with either the MCP or project Python."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest


HERE = Path(__file__).resolve().parent
DEFAULT_ENGINE = HERE.parents[1] / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
ENGINE = os.environ.get("BO_ENGINE_PYTHON") or str(DEFAULT_ENGINE)


class LiveHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / "工作 #1%.db"
        self.project = self.root / "A.cst"
        self.project.write_bytes(b"fixture")
        other = self.root / "private" / self.project.name
        other.parent.mkdir()
        other.write_bytes(self.project.read_bytes())
        self.other = str(other)
        self.config = {
            "taskName": "fixture", "cstPath": str(self.project),
            "projectRevision": hashlib.sha256(self.project.read_bytes()).hexdigest(),
            "env": {"stableTime": 1},
            "paramsList": [dict(name="x", id="x", min=0, max=1, val=.5, opt=True)],
            "targetsList": [dict(name="Power", path="p", mode="maximize")],
            "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 1,
                     "bo": {"objective": "Power", "hybridRandom": 1, "confirmationCount": 0,
                            "jointPerturbation": False, "maxCalls": 3, "reuse": {"enabled": True, "verify": 0}}},
        }
        model = self.project.with_suffix("") / "Model"
        model.mkdir(parents=True)
        (model / "Parameters.json").write_text('{"parameters":[{"name":"x","expr":"0.5"}]}', encoding="utf8")
        self.env = dict(os.environ, HPM_DATA_DIR=str(self.root), HPM_SETTINGS_FILE=str(self.root / "settings.json"),
                        HPM_BOOTSTRAP_FILE=str(self.root / "bootstrap.json"), DB_PATH=str(self.root / "default.db"))

    def database(self, wal=True):
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        if wal:
            self.assertEqual(db.execute("pragma journal_mode=WAL").fetchone()[0], "wal")
            db.execute("pragma wal_autocheckpoint=0")
        db.executescript("""
            create table tasks (id text primary key, name text, cst_path text, status text,
                                config_json text, created_at datetime);
            create table individuals (id integer primary key, task_id text, gen_index integer, ind_index integer,
                params_json text, score real, metrics_json text, is_valid boolean);
            create table waveforms (id integer primary key, individual_id integer, task_id text, gen_index integer,
                ind_index integer, waves_json text);
        """)
        return db

    def insert(self, db, key, source=None, config_path=None):
        cfg = dict(self.config, cstPath=config_path or str(self.project))
        db.execute("insert into tasks values (?, ?, ?, 'completed', ?, NULL)",
                   (key, key, source or str(self.project), json.dumps(cfg)))
        db.execute("insert into individuals (task_id, gen_index,ind_index,params_json,metrics_json) "
                   "values (?,1,1,?,?)", (key, '{"x":0.5}', '{"Power":2}'))

    def call(self, action, flag="--history-db"):
        args = [ENGINE, "-I", "-B", "-X", "utf8", str(HERE / "worker.py"), action]
        if action != "probe":
            args.extend(["--project", str(self.project)])
        if flag:
            args.extend([flag, str(self.path)])
        result = subprocess.run(args, cwd=self.root, input=json.dumps(self.config), encoding="utf8",
                                env=self.env, capture_output=True, check=True, timeout=45)
        return json.loads(result.stdout)

    def test_live_snapshot_reads_committed_wal_and_only_same_project(self):
        db = self.database()
        self.insert(db, "a")
        self.insert(db, "private-other", self.other, self.other)
        self.insert(db, "private-conflicting-source", source=self.other)
        self.insert(db, "private-conflicting-config", config_path=self.other)
        db.commit()
        self.insert(db, "b")
        wal = Path(str(self.path) + "-wal")
        before = self.path.read_bytes(), wal.read_bytes()
        self.assertEqual(self.call("probe"), {"status": "success"})
        history = self.call("history")
        self.assertEqual([r["task"] for r in history["recent"]], ["a"], history)
        self.assertEqual(history["recent"][0]["points"], 1)
        self.assertEqual(history["revision_counts"], {"same": 1, "different": 0, "unknown": 0})
        self.assertNotIn("private", str(history))
        report = self.call("preview")
        self.assertEqual([r["task"] for r in report["history"]["sources"]], ["a"], report)
        self.assertNotIn("private", str(report))
        self.assertEqual(self.call("history", "--db")["status"], "blocked")
        self.assertEqual(before, (self.path.read_bytes(), wal.read_bytes()))
        db.commit()
        self.assertEqual([r["task"] for r in self.call("history")["recent"]], ["b", "a"])
        self.assertFalse((self.root / "default.db").exists())

    def test_revision_exclusions_count_all_tasks_not_just_recent_and_do_not_mix_projects(self):
        db = self.database()
        empty = self.call("history")
        self.assertEqual(empty["revision_points"], {"same": 0, "different": 0, "unknown": 0})
        self.assertIsNone(empty["comparison"])
        self.assertEqual(empty["exclusions"], [])
        for n in range(501):
            self.insert(db, f"current-{n}")
        self.config.pop("projectRevision")
        self.insert(db, "before-revisions")
        self.config["projectRevision"] = hashlib.sha256(b"old").hexdigest()
        self.insert(db, "a-old")
        self.insert(db, "private-wrong-source", source=self.other)
        self.insert(db, "private-other", self.other, self.other)
        db.execute("insert into individuals (task_id) values ('a-old')")
        db.commit()
        report = self.call("history")
        self.assertEqual(report["status"], "ok", report)
        self.assertEqual(len(report["recent"]), 20)
        self.assertEqual(report["revision_counts"], {"same": 501, "different": 1, "unknown": 1})
        self.assertEqual(report["revision_points"], {"same": 501, "different": 2, "unknown": 1})
        self.assertEqual([(r["revision"], r["points"]) for r in report["exclusions"]],
                         [("different", 2), ("unknown", 1)])
        self.assertEqual(report["comparison"]["task"], "a-old")
        self.assertEqual(report["comparison"]["status"], "unavailable")
        self.assertNotIn("private", str(report))
        self.assertIn("排除 1 项任务、2 条记录", report["notice"])
        self.assertIn("缺少工程版本摘要", report["notice"])

    def test_compare_the_most_recent_different_model_using_only_digests(self):
        db = self.database()
        self.insert(db, "z-current")
        self.config["projectRevision"] = hashlib.sha256(b"old").hexdigest()
        self.insert(db, "a-old")
        self.config["projectEvidence"] = {
            "version": 1, "parameters": {"x": "0" * 64, "old": "1" * 64},
            "history": {"count": 1, "digest": "f" * 64}}
        self.insert(db, "b-old")
        db.commit()
        model = self.project.with_suffix("") / "Model" / "3D"
        model.mkdir()
        (model / "ModelHistory.json").write_text('{"history":[{"code":"PRIVATE"},{}]}', encoding="utf8")
        report = self.call("history")
        self.assertEqual(report["status"], "ok", report)
        self.assertNotIn("PRIVATE", str(report))
        comparison = report["comparison"]
        self.assertEqual(comparison["task"], "b-old")
        self.assertEqual(comparison["status"], "ok")
        self.assertEqual(comparison["parameters"], {"status": "changed", "added": [],
                                                     "changed": ["x"], "removed": ["old"]})
        self.assertEqual(comparison["history"], {"status": "changed", "previous_count": 1, "current_count": 2})

    def test_probe_needs_no_project_checks_schema_and_never_reads_task_payloads(self):
        self.assertEqual(self.call("probe", None), {"status": "success"})
        self.assertEqual(self.call("probe")["status"], "blocked")
        self.assertFalse(self.path.exists())
        db = self.database(wal=False)
        db.execute("insert into tasks (id, config_json) values ('private', 'broken payload')")
        db.commit()
        before = self.path.read_bytes()
        self.assertEqual(self.call("probe"), {"status": "success"})
        self.assertEqual(self.path.read_bytes(), before)
        db.execute("update tasks set config_json='{}', created_at='PRIVATE-RAW-CONTENT'")
        db.commit()
        failure = self.call("history")
        self.assertEqual(failure["status"], "blocked")
        self.assertNotIn("PRIVATE-RAW-CONTENT", str(failure))
        db.execute("drop table waveforms")
        db.commit()
        before = self.path.read_bytes()
        self.assertEqual(self.call("probe")["status"], "blocked")
        self.assertEqual(self.path.read_bytes(), before)

    def test_no_writes_and_consistent_read_even_if_writer_commits_after_begin(self):
        self.database()
        # Exercise the SQLAlchemy adapter with the application's dependencies.
        script = """
from pathlib import Path
import sqlite3, sys
sys.path.insert(0, sys.argv[1])
from worker import history_session, history_uri
from sqlalchemy.exc import OperationalError
path = Path(sys.argv[2])
uri = history_uri(path, live=True)
writer = sqlite3.connect(path)
with history_session(path, uri, live=True) as session:
    writer.execute("insert into tasks(id) values ('b')")
    writer.commit()
    sql = session.connection().exec_driver_sql
    assert sql('pragma query_only').scalar() == 1
    assert sql('select count(*) from tasks').scalar() == 0
    sql('pragma query_only=off')
    try:
        sql("insert into tasks(id) values ('forbidden')")
    except OperationalError:
        pass
    else:
        raise AssertionError("SQLite connection must be read-only")
with history_session(path, uri, live=True) as session:
    assert session.connection().exec_driver_sql("select id from tasks").all() == [('b',)]
writer.close()
"""
        result = subprocess.run([ENGINE, "-I", "-B", "-X", "utf8", "-c", script, str(HERE), str(self.path)],
                                cwd=self.root, env=self.env, capture_output=True, encoding="utf8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
