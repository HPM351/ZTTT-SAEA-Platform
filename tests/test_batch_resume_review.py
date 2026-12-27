"""按代任务恢复的定向回归。沿用临时库、合成工程和模拟求解器。"""
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient
from sqlalchemy import text

import test_task_extend as api
import test_task_storage as storage
from database import Checkpoint, Generation, Individual, Task
from engine import task_saea


class BatchResumeReview(unittest.TestCase):
    def fixture(self, cls):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_pso_post_uses_latest_positions_with_older_personal_and_global_bests(self):
        case = self.fixture(api.ExtendTests)
        # 粒子 2 从 (1, 2) 飞到 (5, 5)，得分下降，个体最优仍在首代。
        case.batch_solver.side_effect = lambda _p, p, *_: {"value": {4.: 10., 1.: 9.}.get(p["x"], 2.)}
        with (patch.object(np.random, "uniform", return_value=np.array([[4., 4.], [1., 2.]])),
              patch.object(np.random, "rand", return_value=np.ones((2, 1)))):
            task_id = case.batch_task(kind="PSO")
        before = case.rows(task_id)
        self.assertEqual(before[-1]["params_json"], {"x": 5., "y": 5.})
        self.assertGreater(before[1]["score"], before[3]["score"])
        with patch.object(np.random, "rand", side_effect=[np.full((2, 1), r) for r in (.25, .5)]):
            response = case.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(case.status(task_id), "completed")
        after = case.rows(task_id)
        self.assertEqual(after[:4], before)
        self.assertEqual([(r["gen_index"], r["ind_index"]) for r in after[4:]], [(3, 1), (3, 2)])
        # 初速度为零，两个加速度系数分别为 1.5 * .25 和 1.5 * .5。
        self.assertEqual([r["params_json"] for r in after[4:]],
                         [{"x": 4., "y": 4.}, {"x": 2.75, "y": 3.125}])

    def test_batch_bo_tells_all_saved_points_to_the_optimizer_before_asking(self):
        from skopt import Optimizer

        case = self.fixture(api.ExtendTests)
        task_id = case.batch_task(kind="BO")
        before = case.rows(task_id)
        original = Optimizer.tell
        observed = []

        def tell(optimizer, x, y, *args, **kwargs):
            observed.append(deepcopy((x, y)))
            return original(optimizer, x, y, *args, **kwargs)

        with patch.object(Optimizer, "tell", tell):
            response = case.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(case.status(task_id), "completed")
        self.assertEqual(observed[0], ([[r["params_json"][k] for k in ("x", "y")] for r in before],
                                       [-r["score"] for r in before]))
        self.assertEqual(len(case.rows(task_id)), 6)

    def assert_post_rejected(self, case, task_id):
        def saved():
            with case.sessions() as db:
                task = db.get(Task, task_id)
                ckpt = db.get(Checkpoint, task_id)
                return (task.status, task.config_json, case.rows(task_id),
                        (ckpt.finished, ckpt.gen, ckpt.state_json) if ckpt else None)
        before = saved()
        case.batch_solver.reset_mock()
        response = case.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertTrue(response.json()["message"])
        self.assertEqual(saved(), before)
        case.batch_solver.assert_not_called()

    def test_duplicate_last_particle_rejected_before_append(self):
        case = self.fixture(api.ExtendTests)
        task_id = case.batch_task(kind="PSO")
        with case.sessions.begin() as db:
            db.query(Individual).filter_by(task_id=task_id, gen_index=2, ind_index=2).one().ind_index = 1
        self.assert_post_rejected(case, task_id)

    def test_short_finished_ga_checkpoint_rejected_before_append(self):
        case = self.fixture(api.ExtendTests)
        task_id = case.batch_task()
        with case.sessions.begin() as db:
            ckpt = db.get(Checkpoint, task_id)
            ckpt.gen = 1
            ckpt.state_json = {**ckpt.state_json, "gen": 1}
        self.assert_post_rejected(case, task_id)

    def test_legacy_rank_can_be_upgraded_only_when_both_generation_and_scores_match(self):
        case = self.fixture(storage.TaskStorageTests)
        case.run_batch()
        with case.sessions.begin() as db:
            first, second = db.query(Individual).order_by(Individual.ind_index).all()
            first.score, first.is_valid = -2e7, True
            second.score, second.is_valid = -1e7, False
            db.flush()
            ckpt = db.get(Checkpoint, "demo")
            ckpt.state_json = {**ckpt.state_json, "cache_key_version": 2, "FitnV": [[1.], [2.]]}
            task_saea.validate_batch_resume(db, "demo", case.config, ckpt)
            state = dict(ckpt.state_json)
            for k in ("Chrom", "FitnV"):
                state[k] = np.asarray(state[k])
            rank = task_saea.validate_ga_checkpoint(case.config, state, db, "demo")
            np.testing.assert_array_equal(rank, [[1.], [0.]])
            self.assertEqual(ckpt.state_json["FitnV"], [[1.], [2.]])
            with self.assertRaises(ValueError):
                task_saea.validate_ga_checkpoint(case.config, dict(state, FitnV=rank + 33), db, "demo")
            with self.assertRaises(ValueError):
                task_saea.validate_ga_checkpoint(case.config, dict(state, cache_key_version=3), db, "demo")
            with self.assertRaises(ValueError):
                task_saea.validate_ga_checkpoint(case.config, dict(state, Chrom=state["Chrom"][::-1]), db, "demo")

    def test_negative_valid_scores_survive_restoration_for_all_three_batch_algorithms(self):
        case = self.fixture(storage.TaskStorageTests)
        case.run_batch()
        with case.sessions.begin() as db:
            first, second = db.query(Individual).order_by(Individual.ind_index).all()
            first.score, first.is_valid = -2e7, True
            second.score, second.is_valid = -1e7, False
            db.flush()
            def restore(kind):
                return task_saea._restore_batch(db, "demo", kind, ["x"], 2)[1]
            self.assertEqual(np.argmax(restore("SAEA-GA")["FitnV"]), 0)
            self.assertEqual(restore("BO"), {"X": [[1.]], "Y": [2e7]})
            self.assertEqual(restore("PSO")["gbest_X"].tolist(), [1.])
            first.is_valid = False
            db.flush()
            self.assertFalse(restore("SAEA-GA")["FitnV"].any())
            self.assertEqual(restore("BO"), {"X": [], "Y": []})
            self.assertIsNone(restore("PSO")["gbest_X"])

    def test_preflight_checks_position_rank_binding_and_cache(self):
        case = self.fixture(storage.TaskStorageTests)
        case.run_batch()
        with case.sessions() as db:
            ckpt = db.get(Checkpoint, "demo")
            original = ckpt.state_json
            task_saea.validate_batch_resume(db, "demo", case.config, ckpt)
            for change in ({"algo_type": "PSO"}, {"opt_names": ["z"]}, {"pending_gen": 2},
                           {"Chrom": [[2.], [1.]]}, {"FitnV": [[2.], [1.]]}, {"cache": [[[], {}]]},
                           {"cache": [[[[1.]], {}]]}):
                with self.subTest(change=change):
                    ckpt.state_json = {**original, **change}
                    with self.assertRaises(ValueError):
                        task_saea.validate_batch_resume(db, "demo", case.config, ckpt)

    def test_legacy_ga_rejects_unusable_ranking_and_conflicting_summary(self):
        case = self.fixture(storage.TaskStorageTests)
        case.run_batch()
        with case.sessions() as db:
            db.delete(db.get(Checkpoint, "demo"))
            with patch.object(task_saea.ea, "ranking", return_value=np.full((2, 1), np.nan)):
                with self.subTest("nonfinite"), self.assertRaises(ValueError):
                    task_saea.validate_batch_resume(db, "demo", case.config)
            db.add(Generation(task_id="demo", gen_index=2))
            with self.subTest("unexpected generation"), self.assertRaises(ValueError):
                task_saea.validate_batch_resume(db, "demo", case.config)

    def test_pending_first_generation_commits_summary_and_cache_without_solving_again(self):
        case = self.fixture(storage.TaskStorageTests)
        case.assert_ga_write_failure("generations", 2)
        with case.sessions.begin() as db:
            db.execute(text("DROP TRIGGER fail_write"))
            original = [r.id for r in db.query(Individual).order_by(Individual.id)]
        case.flags["demo"] = "running"
        solver = Mock()
        case.run_batch(solver)
        solver.assert_not_called()
        case.positions.assert_called_once()
        self.assertEqual(case.flags["demo"], "completed")
        with case.sessions() as db:
            self.assertEqual([r.id for r in db.query(Individual).order_by(Individual.id)], original)
            self.assertEqual(db.query(Generation).count(), 1)
            self.assertEqual(db.query(Generation).one().best_score, 2.)
            ckpt = db.get(Checkpoint, "demo")
            self.assertEqual((ckpt.gen, ckpt.finished), (1, True))
            self.assertNotIn("pending_gen", ckpt.state_json)
            self.assertEqual(ckpt.state_json["cache"], [[[1.], {"value": 1.}], [[2.], {"value": 2.}]])

    def test_exception_during_ga_extension_leaves_checkpoint_visible(self):
        case = self.fixture(storage.TaskStorageTests)
        case.run_batch()
        case.flags["demo"] = "running"
        case.config["algo"].update(nGen=2, ga={"pm": 0, "pc": 0, "recCode": "xovdp", "mutCode": "mutuni"})
        with patch.object(task_saea.ea, "selecting", side_effect=RuntimeError("synthetic failure")):
            case.run_batch()
        self.assertEqual(case.flags["demo"], "error")
        with case.sessions() as db:
            ckpt = db.get(Checkpoint, "demo")
            self.assertEqual((ckpt.gen, ckpt.finished), (1, False))

    def check_restart(self, first_saved):
        case = self.fixture(api.ExtendTests)
        task_id = case.batch_task(n_gen=1)
        evaluate = task_saea.eval_pop

        class SimulatedPowerLoss(BaseException):
            """跳过任务的常规异常处理，保留数据库中断电时实际可见的状态。"""

        def one_position(population, *args, **kwargs):
            evaluate(population[:1], *args, **kwargs)
            raise SimulatedPowerLoss()

        def interrupted_worker(*args, **kwargs):
            if first_saved:
                with patch.object(task_saea, "eval_pop", one_position), self.assertRaises(SimulatedPowerLoss):
                    task_saea.run_optimization_task(*args, **kwargs)

        with patch.object(api.main, "run_optimization_task", interrupted_worker):
            response = case.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
        self.assertEqual(response.status_code, 200, response.text)
        with case.sessions() as db:
            self.assertEqual(db.get(Task, task_id).status, "running")
            self.assertFalse(db.get(Checkpoint, task_id).finished)
            self.assertEqual(db.query(Individual).count(), 2 + int(first_saved))
        with TestClient(api.main.app) as restarted:
            task, = restarted.get("/api/tasks").json()
            self.assertEqual((task["status"], task["has_checkpoint"]), ("stopped", True))
            resume = restarted.post(f"/api/resume_optimization/{task_id}")
            self.assertEqual(resume.status_code, 200, resume.text)
            self.assertEqual(resume.json()["resume_gen"], 2)
            done, = restarted.get("/api/tasks").json()
            self.assertEqual((done["status"], done["has_checkpoint"]), ("completed", False))
        with case.sessions() as db:
            ckpt = db.get(Checkpoint, task_id)
            self.assertEqual((ckpt.gen, ckpt.finished), (2, True))
            self.assertEqual(db.query(Individual).count(), 4)

    def test_ga_extension_can_restart_immediately_after_acceptance(self):
        self.check_restart(first_saved=False)

    def test_ga_extension_can_restart_after_committing_the_first_position(self):
        self.check_restart(first_saved=True)

    def test_legacy_runtime_does_not_restart_when_earlier_generation_is_missing(self):
        case = self.fixture(storage.TaskStorageTests)
        case.config["algo"]["nGen"] = 3
        case.config["extend"] = [{"added": 1, "from_budget": 2, "completed": 2, "to_budget": 3}]
        with case.sessions.begin() as db:
            for i in (1, 2):
                db.add(Individual(task_id="demo", gen_index=2, ind_index=i,
                                  params_json={"x": i}, score=float(i), metrics_json={}))
        solver = Mock()
        case.run_batch(solver)
        self.assertEqual(case.flags["demo"], "error")
        self.assertEqual(case.paths, [])
        solver.assert_not_called()
        with case.sessions() as db:
            self.assertEqual(db.query(Individual).count(), 2)
            self.assertIsNone(db.get(Checkpoint, "demo"))
