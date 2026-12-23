import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from database import Base, Checkpoint, Generation, Individual, Task, Waveform
from engine import checkpoint_manager, job_files, task_saea, task_sweep


class TaskStorageTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.source = folder / "sample.cst"
        self.source.write_bytes(b"original")
        engine = create_engine(f"sqlite:///{folder / 'synthetic.db'}")
        stack.callback(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        for mod in (checkpoint_manager, task_saea, task_sweep):
            stack.enter_context(patch.object(mod, "SessionLocal", self.sessions))
        stack.enter_context(patch.object(job_files, "PROJECT_ROOT", folder / "copies"))
        environment = Mock()
        self.paths = []
        def open_document(name):
            self.paths.append(Path(name))
            Path(name).write_bytes(b"edited working copy")
            return Mock()
        environment.open_project.side_effect = open_document
        interface = SimpleNamespace(DesignEnvironment=lambda: environment)
        stack.enter_context(patch.dict(sys.modules, {"cst": SimpleNamespace(interface=interface),
                                                     "cst.interface": interface}))
        stack.enter_context(patch.object(task_saea, "ErrorPackager"))
        self.positions = stack.enter_context(patch.object(task_saea.ea, "crtpc",
                                                         return_value=np.array([[1.], [2.]])))
        stack.enter_context(patch.object(task_saea.ea, "crtfld", return_value=None))
        stack.enter_context(patch.object(task_saea.ea, "ranking", return_value=np.array([[1.], [2.]])))
        stack.enter_context(patch.object(task_saea, "score_and_validity", side_effect=lambda m, *_: (m["value"], True)))
        stack.enter_context(patch.object(asyncio, "run_coroutine_threadsafe",
                                         side_effect=lambda coro, loop: asyncio.run(coro)))
        self.messages = []
        async def receive(payload, _task):
            self.messages.append(json.loads(payload)["type"])
        self.ws = SimpleNamespace(send_to_task=receive)
        self.config = {"taskName": "sample", "cstPath": str(self.source), "targetsList": [],
                       "paramsList": [{"name": "x", "min": 0, "max": 4, "opt": True,
                                       "isSweep": True, "points": 2}],
                       "algo": {"type": "SAEA-GA", "nPop": 2, "nGen": 1, "ga": {"pm": 0.1}}}
        self.flags = {"demo": "running"}
        with self.sessions.begin() as db:
            db.add(Task(id="demo", name="sample", status="running", config_json=self.config))

    def run_batch(self, evaluate=None):
        if evaluate is None:
            evaluate = lambda _doc, params, *_: {"value": params["x"]}
        with patch.object(task_saea, "run_single_simulation", side_effect=evaluate):
            task_saea.run_optimization_task("demo", self.config, self.ws, None, self.flags)

    def fail_inserts(self, table):
        # These fixed trigger conditions belong only to the temporary test database.
        when = {"individuals": "", "generations": "", "checkpoints": " WHEN NEW.gen = 1"}
        verb = "UPDATE" if table == "checkpoints" else "INSERT"
        with self.sessions.begin() as db:
            db.execute(text(f"CREATE TRIGGER fail_write BEFORE {verb} ON {table}{when[table]} "
                            "BEGIN SELECT RAISE(ABORT, 'test storage failure'); END"))

    def test_first_batch_resume_reuses_plan_and_committed_position(self):
        calls = []
        def evaluate(_doc, params, *_):
            calls.append(params["x"])
            if len(calls) == 1:
                self.flags["demo"] = "stopping"
            return {"value": params["x"], "value_curve": {"y": [params["x"]]}}
        self.run_batch(evaluate)
        self.assertEqual(self.flags["demo"], "stopped")
        with self.sessions() as db:
            first_id = db.query(Individual).one().id
            self.assertEqual(db.get(Checkpoint, "demo").state_json["pending_gen"], 1)
        self.flags["demo"] = "running"
        self.run_batch(evaluate)
        self.assertEqual(self.flags["demo"], "completed")
        self.assertEqual(calls, [1, 2])
        self.positions.assert_called_once()
        self.assertEqual(len(set(self.paths)), 1)
        self.assertNotEqual(self.paths[0], self.source)
        self.assertEqual(self.source.read_bytes(), b"original")
        with self.sessions() as db:
            self.assertEqual(db.query(Individual).filter_by(ind_index=1).one().id, first_id)
            self.assertEqual(db.query(Waveform).count(), 2)
            self.assertEqual(db.query(Generation).count(), 1)
            # 跑完留下的不是断点，是完成快照（追加代数时照它接着算）
            self.assertEqual(db.get(Checkpoint, "demo").gen, 1)
            self.assertTrue(db.get(Checkpoint, "demo").finished)

    def test_old_checkpoint_keeps_a_previous_partial_batch(self):
        self.config["algo"].update(nGen=2, ga={"pm": 0, "pc": 0, "recCode": "dummy", "mutCode": "dummy"})
        checkpoint_manager.save_checkpoint("demo", "SAEA-GA", 1, np.array([[0.], [1.]]),
                                           np.array([[1.], [2.]]), ["x"], {})
        with self.sessions.begin() as db:
            previous = Individual(task_id="demo", gen_index=2, ind_index=1, params_json={"x": 3.},
                                  metrics_json={"value": 3.}, score=3.)
            db.add(previous)
            db.flush()
            previous_id = previous.id
        with (patch.object(task_saea.ea, "selecting", return_value=np.array([0])),
              patch.object(task_saea.ea, "recombin", return_value=np.array([[2.]])),
              patch.object(task_saea.ea, "mutate", return_value=np.array([[2.]]))):
            self.run_batch()
        self.assertEqual(self.flags["demo"], "completed")
        with self.sessions() as db:
            samples = db.query(Individual).order_by(Individual.ind_index).all()
            self.assertEqual([s.params_json for s in samples], [{"x": 3.}, {"x": 2.}])
            self.assertEqual(samples[0].id, previous_id)

    def test_conflicting_historical_rows_are_preserved(self):
        with self.sessions.begin() as db:
            for value in (1., 2.):
                db.add(Individual(task_id="demo", gen_index=1, ind_index=1,
                                  params_json={"x": value}, metrics_json={}, score=value))
        evaluate = Mock()
        self.run_batch(evaluate)
        evaluate.assert_not_called()
        self.assertEqual(self.flags["demo"], "error")
        with self.sessions() as db:
            self.assertEqual(db.query(Individual).count(), 2)
            self.assertEqual(db.query(Generation).count(), 0)

    def assert_ga_write_failure(self, table, samples):
        self.fail_inserts(table)
        self.run_batch()
        self.assertEqual(self.flags["demo"], "error")
        self.assertNotIn("finish", self.messages)
        self.assertNotIn("progress", self.messages)
        with self.sessions() as db:
            self.assertEqual(db.get(Task, "demo").status, "error")
            self.assertEqual(db.get(Checkpoint, "demo").gen, 0)
            self.assertEqual(db.query(Individual).count(), samples)
            self.assertEqual(db.query(Generation).count(), 0)

    def test_sample_failure_aborts_batch(self):
        self.assert_ga_write_failure("individuals", 0)

    def test_generation_failure_retains_pending_checkpoint(self):
        self.assert_ga_write_failure("generations", 2)

    def test_checkpoint_failure_rolls_back_generation(self):
        self.assert_ga_write_failure("checkpoints", 2)

    def test_completed_checkpoint_can_finish_after_status_write_failure(self):
        with self.sessions.begin() as db:
            db.execute(text("CREATE TRIGGER fail_finish BEFORE UPDATE ON tasks "
                            "WHEN NEW.status='completed' BEGIN SELECT RAISE(ABORT, 'busy'); END"))
        self.run_batch()
        self.assertEqual(self.flags["demo"], "error")
        self.assertNotIn("finish", self.messages)
        with self.sessions.begin() as db:
            self.assertEqual(db.get(Checkpoint, "demo").gen, 1)
            db.execute(text("DROP TRIGGER fail_finish"))
        self.flags["demo"] = "running"
        evaluate = Mock()
        self.run_batch(evaluate)
        evaluate.assert_not_called()
        self.assertEqual(self.flags["demo"], "completed")
        with self.sessions() as db:
            snapshot = db.get(Checkpoint, "demo")
            self.assertEqual((snapshot.gen, bool(snapshot.finished)), (1, True))
            self.assertEqual(db.query(Individual).count(), 2)

    def test_sweep_write_failure_protects_source_and_reports_error(self):
        self.fail_inserts("individuals")
        with patch.object(task_sweep, "run_single_simulation", return_value={"value": 1.}):
            task_sweep.run_sweep_task("demo", self.config, self.ws, None, self.flags)
        self.assertEqual(self.flags["demo"], "error")
        self.assertEqual(self.messages, ["error"])
        self.assertNotEqual(self.paths[0], self.source)
        self.assertEqual(self.source.read_bytes(), b"original")
        with self.sessions() as db:
            self.assertEqual(db.get(Task, "demo").status, "error")
            self.assertEqual(db.query(Individual).count(), 0)
