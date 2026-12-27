"""Synthetic archived CST runs and a disposable database. No solver or live workspace."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from database import Base, Individual, Task, Waveform
from engine import cst_dataset, cst_external, precheck, task_reuse
from engine.bo_cold import ColdBO
from schemas import OptimizationConfig
from tools.bo_mcp import dataset_bridge as bridge
from tools.bo_mcp.history_trial import simulate


class DatasetBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.path = root / "工作库 #1%.db"
        self.project = root / "工程.cst"
        self.project.write_bytes(b"fixture")
        params = self.project.with_suffix("") / "Model" / "Parameters.json"
        params.parent.mkdir(parents=True)
        params.write_text('{"parameters":[{"name":"x","expr":"0.5"}]}', encoding="utf8")
        self.config = {
            "taskName": "优化任务", "cstPath": str(self.project),
            "projectRevision": sha256(self.project.read_bytes()).hexdigest(),
            "env": {"stableTime": 1},
            "paramsList": [dict(name="x", id="x", min=0, max=1, val=.5, opt=True)],
            "targetsList": [dict(name="Power", path="p", mode="maximize", constraints=dict(enable=True, min=2))],
            "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 1,
                     "bo": {"objective": "Power", "hybridRandom": 1, "confirmationCount": 0,
                            "jointPerturbation": False, "maxCalls": 3, "reuse": {"enabled": True, "verify": 0}}},
        }
        self.engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(self.path))
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.runs = [dict(run_id=i, params=dict(x=x), metrics=dict(
            Power=i, Power_curve=dict(x=[0, 1, 2], y=[0, i, i]))) for i, x in enumerate((.1, .7, 2), 1)]
        reader = patch.object(cst_external, "read_cst_runs", side_effect=lambda cfg: {
            "runs": deepcopy(self.runs), "skipped": [dict(run_id=0, reason="重复")]})
        self.reader = reader.start()
        self.addCleanup(reader.stop)

    def save(self, report, **kwargs):
        return bridge.commit(self.config, self.path, report["fingerprint"], report["evidence_fingerprint"], **kwargs)

    def counts(self):
        with Session(self.engine) as db:
            return [db.query(model).count() for model in (Task, Individual, Waveform)]

    def test_trial_no_default_database_and_read_failures_are_unknown(self):
        before = deepcopy(self.config)
        with patch("database.SessionLocal", side_effect=AssertionError("implicit database access")):
            result = simulate(self.config, None)
        self.assertEqual(result["database"], "not_configured")
        for key in ("current", "projected", "added_usable", "overlap"):
            self.assertIsNone(result[key])
        dataset = result["dataset"]
        self.assertIsNone(dataset["duplicate"])
        self.assertEqual([dataset[k] for k in ("total", "accepted", "skipped", "usable", "feasible")],
                         [4, 2, 2, 2, 1])
        self.assertNotIn("Power_curve", json.dumps(result, allow_nan=False))
        self.assertEqual(before, self.config)
        with Session(self.engine) as db, patch.object(task_reuse, "screen_history", side_effect=ValueError("PRIVATE_DATA")):
            with self.assertRaisesRegex(ValueError, "增量未知") as error:
                simulate(self.config, db)
            self.assertNotIn("PRIVATE_DATA", str(error.exception))

    def test_trial_dedup_and_model_admission_match_real_import(self):
        self.save(bridge.preview(self.config, None))
        # Same design as an older record. Later Run 4 supersedes Run 3 and is unreliable.
        self.runs = [
            dict(run_id=3, params=dict(x=.7), metrics=dict(Power=9)),
            dict(run_id=4, params=dict(x=.7), metrics=dict(Power=1, Power_signal=dict(kind="weak"))),
            dict(run_id=5, params=dict(x=.4), metrics=dict(Power=3)),
        ]
        self.config["algo"]["bo"]["reuse"]["enabled"] = False
        before = deepcopy(self.config)
        with Session(self.engine) as db, patch.object(ColdBO, "_initial_points", side_effect=AssertionError("opening")):
            db.connection().exec_driver_sql("PRAGMA query_only=ON")
            result = simulate(self.config, db)
            db.connection().exec_driver_sql("PRAGMA query_only=OFF")
        self.assertEqual(self.config, before)
        self.assertEqual(self.counts(), [1, 2, 2])
        self.assertEqual(result["current"]["usable"], 2)
        self.assertEqual(result["dataset"]["accepted"], 3)
        self.assertEqual(result["dataset"]["duplicates"], 1)
        self.assertEqual(result["dataset"]["usable"], 2)
        self.assertFalse(result["dataset"]["duplicate"])
        self.assertEqual((result["added_usable"], result["overlap"]), (1, 1))
        self.assertEqual((result["projected"]["usable"], result["projected"]["feasible"]), (3, 1))
        self.assertTrue(result["projected"]["models"])
        # 正值弱信号仍有可用的均值，是否满足最低功率独立判定。
        self.assertTrue(all(m["count"] == 3 and m["excluded"] == 0 for m in result["projected"]["models"]))
        self.save(bridge.preview(self.config, None))
        with Session(self.engine) as db:
            actual = simulate(self.config, db)
            cfg = OptimizationConfig.model_validate(self.config).model_dump()
            cfg["algo"]["bo"]["reuse"]["enabled"] = True
            policy = ColdBO(cfg)
            policy.adopt_reuse(task_reuse.plan(policy, db=db))
            models = {m["key"]: m["count"] for m in policy.admission([])}
        self.assertEqual(len(policy.reuse_rows), result["projected"]["usable"])
        self.assertEqual(models, {m["key"]: m["count"] for m in result["projected"]["models"]})
        self.assertEqual(actual["current"], result["projected"])
        self.assertTrue(actual["dataset"]["duplicate"])
        self.assertEqual(actual["added_usable"], 0)
        self.assertEqual(actual["projected"], actual["current"])
        self.assertEqual(self.counts(), [2, 5, 2])

    def test_trial_unreadable_results_do_not_erase_current_history(self):
        self.save(bridge.preview(self.config, None))
        with Session(self.engine) as db:
            self.reader.side_effect = cst_external.NoSavedResults("empty")
            result = simulate(self.config, db)
            self.assertEqual(result["dataset"]["status"], "missing")
            self.project.with_suffix("").joinpath("Result").mkdir()
            self.reader.side_effect = ValueError("not readable")
            result = simulate(self.config, db)
            self.assertEqual(result["dataset"]["status"], "unverified")
            self.assertEqual(result["current"]["usable"], 2)
            self.assertIsNone(result["added_usable"])
            self.assertIsNone(result["projected"])
            self.project.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "重新读取"):
                simulate(self.config, db)

    def test_trial_runs_inside_restricted_readonly_worker(self):
        child = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tools.bo_mcp import worker
path = Path(sys.argv[2])
payload = json.load(sys.stdin)
uri = worker.history_uri(path, live=True)
worker.restrict_worker(uri)
from engine import cst_external
from tools.bo_mcp.history_trial import simulate
cst_external.read_cst_runs = lambda cfg: payload["extracted"]
with worker.history_session(path, uri, live=True) as db:
    report = simulate(payload["config"], db)
    assert report["current"]["usable"] == 0 and report["added_usable"] == 2
    assert report["projected"]["usable"] == 2
    json.dumps(report, allow_nan=False)
"""
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", child, str(root), str(self.path)],
                                input=json.dumps(dict(config=self.config, extracted=self.reader(self.config))),
                                env=dict(os.environ, HPM_DATA_DIR=str(self.path.parent)),
                                cwd=self.path.parent, encoding="utf8", capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_preview_import_and_adopt_same_as_data_center(self):
        before = deepcopy(self.config)
        with patch.object(precheck, "get_bo_runs_dir", side_effect=AssertionError("foreign role mapping")):
            self.assertIsNone(bridge.preview(self.config, None)["duplicate"])
            with Session(self.engine) as db:
                report = bridge.preview(self.config, db)
            self.assertFalse(report["duplicate"])
            self.assertEqual([report[key] for key in ("total", "accepted", "skipped", "feasible", "infeasible")],
                             [4, 2, 2, 1, 1])
            self.assertNotIn("Power_curve", json.dumps(report, allow_nan=False))
            self.assertEqual(self.counts(), [0, 0, 0])
            result = self.save(report)
            self.assertEqual(result["status"], "imported")
            self.assertFalse(result["duplicate"])
            self.assertTrue(self.save(report)["duplicate"])
        self.assertEqual(self.config, before)
        self.assertEqual(self.counts(), [1, 2, 2])
        config = OptimizationConfig.model_validate(self.config).model_dump()
        web, _, _ = cst_dataset.inspect_dataset(config, run_root=self.project)
        self.assertEqual(web["fingerprint"], report["fingerprint"])
        with Session(self.engine) as db:
            self.assertTrue(bridge.preview(self.config, db)["duplicate"])
            self.assertEqual(db.get(Task, result["task_id"]).status, "imported")
            plan = task_reuse.plan(ColdBO(config), db=db)
            self.assertEqual(len(plan["candidates"]), 2)
            self.assertEqual(plan["candidates"][0]["source"], result["task_id"])

    def test_unavailable_rows_do_not_create_empty_dataset(self):
        self.runs.clear()
        report = bridge.preview(self.config, None)
        self.assertEqual(report["accepted"], 0)
        with self.assertRaisesRegex(ValueError, "没有可入库"):
            self.save(report)
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_preview_samples_include_late_rejections_without_truncating_totals(self):
        self.runs = [dict(self.runs[0], run_id=i) for i in range(1, 215)]
        report = bridge.preview(self.config, None)
        self.assertEqual((report["accepted"], report["infeasible"], report["skipped"]), (214, 214, 1))
        self.assertEqual(len(report["rows"]), 5)
        self.assertEqual(report["rows"][-1]["reason"], "重复")
        self.assertNotIn("200", str(report["warnings"]))
        web, _, _ = cst_dataset.inspect_dataset(OptimizationConfig.model_validate(self.config).model_dump(),
                                                 run_root=self.project)
        self.assertEqual(len(web["rows"]), 200)
        self.assertEqual(web["fingerprint"], report["fingerprint"])

    def test_malformed_collision_is_not_echoed_or_overwritten(self):
        report = bridge.preview(self.config, None)
        with self.engine.begin() as db:
            db.exec_driver_sql("INSERT INTO tasks(id,created_at) VALUES(?,?)",
                               (cst_dataset.dataset_id(report["fingerprint"]), "PRIVATE_DATA"))
        with Session(self.engine) as db, self.assertRaises(ValueError) as error:
            bridge.preview(self.config, db)
        self.assertNotIn("PRIVATE_DATA", str(error.exception))
        with self.assertRaises(ValueError) as error:
            self.save(report)
        self.assertNotIn("PRIVATE_DATA", str(error.exception))
        self.assertEqual(self.counts(), [1, 0, 0])

    def test_preview_pins_waveform_evidence_and_project_revision(self):
        report = bridge.preview(self.config, None)
        self.assertIsNotNone(report["evidence_fingerprint"])
        with self.assertRaisesRegex(ValueError, "重新预览"):
            self.save(dict(report, evidence_fingerprint="bad"))
        history = self.project.with_suffix("") / "Model" / "Model.par"
        history.write_bytes(b"new sidecar")
        with self.assertRaisesRegex(ValueError, "重新预览"):
            self.save(report)
        history.unlink()
        self.runs[0]["metrics"]["Power_curve"]["y"][0] = 1
        with self.assertRaisesRegex(ValueError, "重新预览"):
            self.save(report)
        self.project.write_bytes(b"modified in place")
        with self.assertRaisesRegex(ValueError, "工程文件"):
            self.save(report)
        self.config.pop("projectRevision")
        with self.assertRaisesRegex(ValueError, "工程摘要"):
            self.save(report)
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_never_create_migrate_or_follow_replaced_database(self):
        report = bridge.preview(self.config, None)
        with self.assertRaisesRegex(ValueError, "更换"):
            self.save(report, expected_db_identity=[-1, -1])
        self.assertEqual(self.counts(), [0, 0, 0])
        self.path = self.path.with_name("missing.db")
        with self.assertRaises(ValueError):
            self.save(report)
        self.assertFalse(self.path.exists())
        self.path.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "缺少数据表"):
            self.save(report)
        self.assertEqual(self.path.read_bytes(), b"")

    def test_block_trigger_and_rollback_all_observations(self):
        with self.engine.begin() as db:
            # Trigger is attached to the last table, and even targets an allowed table.
            db.exec_driver_sql("""CREATE TRIGGER unwanted AFTER INSERT ON waveforms BEGIN
                                INSERT INTO tasks (id) VALUES ('extra'); END""")
        with self.assertRaisesRegex(ValueError, "导入失败"):
            self.save(bridge.preview(self.config, None))
        self.assertEqual(self.counts(), [0, 0, 0])

    def test_isolated_worker_admits_only_the_confirmed_connection(self):
        # The audit hook lasts for the process lifetime. Exercise the real transition
        # in a subprocess, stubbing only CST reads and the OS confirmation dialog.
        child = """
import json, sqlite3, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tools.bo_mcp import worker
db = Path(sys.argv[2])
payload = json.load(sys.stdin)
cfg, ticket = payload["config"], payload["ticket"]
enable = worker.restrict_worker(None, import_path=db)
from engine import cst_external
cst_external.read_cst_runs = lambda cfg: payload["extracted"]
def refuse(path):
    try:
        sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
    except PermissionError:
        return
    raise AssertionError("unexpected access")
worker.confirm_import = lambda *a: False
assert worker.import_dataset(cfg, db, ticket, enable)["status"] == "cancelled"
refuse(db)
worker.confirm_import = lambda *a: True
assert worker.import_dataset(cfg, db, ticket, enable)["status"] == "imported"
refuse(db.with_name("unrelated.db"))
"""
        with Session(self.engine) as db:
            ticket = bridge.preview(self.config, db)
        info = self.path.stat()
        ticket["db_identity"] = [info.st_dev, info.st_ino]
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", child, str(root), str(self.path)],
                                input=json.dumps(dict(config=self.config, extracted=self.reader(self.config),
                                                      ticket=ticket)),
                                env=dict(os.environ, HPM_DATA_DIR=str(self.path.parent)),
                                cwd=self.path.parent, encoding="utf8", capture_output=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.counts(), [1, 2, 2])
