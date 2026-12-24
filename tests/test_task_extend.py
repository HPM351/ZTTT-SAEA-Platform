"""已完成任务追加点数或代数：可用条件、预算口径、增量校验与续跑状态。

全部走临时库、临时工程副本和替身求解器：不启动 CST、不调外部模型、不写活库。
两个运行器（混合 BO 的逐点任务、按批的 GA / PSO / BO）共用同一套替身。
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import ModuleType
import json
import sys
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

import database
import main
from database import Checkpoint, Individual, Task, Waveform
from engine import api_data_center, checkpoint_manager, job_files, llm_store, precheck, task_bo, task_saea


class FakeModeler:
    """工程对象上的求解器接口：一律报空闲，重开工程的分支才不会误判。"""

    def is_solver_running(self):
        return False

    def get_solver_run_info(self):
        return {"state": "FINISHED"}


class FakeProject:
    def __init__(self, path):
        self.path = str(path)
        self.model3d = FakeModeler()

    def close(self):
        pass


class FakeEnvironment:
    """cst.interface.DesignEnvironment 的替身。两个运行器都通过它开工程。"""

    opened = []

    @staticmethod
    def new():
        return FakeEnvironment()

    def __init__(self):
        FakeEnvironment.opened = []

    def set_quiet_mode(self, value):
        pass

    def pid(self):
        return 0

    def open_project(self, path):
        FakeEnvironment.opened.append(str(path))
        return FakeProject(path)

    def close(self):
        pass


def point_sample(project, parameters, targets, env, path, environment):
    return {"cost": 1.0 + 0.1 * parameters["x"]}


def batch_sample(project, parameters, targets, env, path):
    return {"value": parameters["x"] + parameters["y"], "value_curve": {"x": [0, 1], "y": [0, 1]}}


class ExtendTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory()))
        self.source = root / "synthetic.cst"
        self.source.write_bytes(b"source")
        self.archive = root / "runs"
        engine = database._create_sqlite_engine(f"sqlite:///{(root / 'test.db').as_posix()}")
        stack.callback(engine.dispose)
        self.sessions = sessionmaker(bind=engine, autoflush=False)
        stack.enter_context(patch.object(database, "engine", engine))
        for module in (database, main, api_data_center, checkpoint_manager, task_bo, task_saea, llm_store):
            stack.enter_context(patch.object(module, "SessionLocal", self.sessions))
        for module in (main, task_bo):
            stack.enter_context(patch.object(module, "ARCHIVE_ROOT", self.archive))
        stack.enter_context(patch.object(job_files, "PROJECT_ROOT", root / "jobs"))
        stack.enter_context(patch.object(main, "CONFIG_DIR", str(root / "configs")))
        stack.enter_context(patch.object(main, "manager", main.ConnectionManager()))
        stack.enter_context(patch.dict(main.task_status_flags, clear=True))

        # 两个运行器读法不同：task_bo 是 from cst.interface import DesignEnvironment，
        # task_saea 是 import cst.interface 后用 cst.interface.DesignEnvironment()。同一份替身挂两处。
        package = ModuleType("cst")
        interface = ModuleType("cst.interface")
        interface.DesignEnvironment = FakeEnvironment
        package.interface = interface
        for name, module in (("cst", package), ("cst.interface", interface)):
            if name in sys.modules:
                stack.callback(sys.modules.__setitem__, name, sys.modules[name])
            else:
                stack.callback(sys.modules.pop, name, None)
            sys.modules[name] = module
        self.point_solver = stack.enter_context(patch.object(task_bo, "run_single_simulation",
                                                            side_effect=point_sample))
        self.batch_solver = stack.enter_context(patch.object(task_saea, "run_single_simulation",
                                                            side_effect=batch_sample))
        for module in (task_saea,):
            stack.enter_context(patch.object(module, "ErrorPackager"))
        advisor = Mock(available=False, model="offline", fallback_models=[])
        stack.enter_context(patch.object(main, "precheck_advisor", return_value=advisor))
        stack.enter_context(patch.object(task_bo, "LLMAdvisor", return_value=advisor))
        stack.enter_context(patch.object(task_bo, "release_rag_model"))
        stack.enter_context(patch.object(precheck.tube_describe, "describe", return_value=("", {}, {})))
        stack.enter_context(patch.object(precheck.lawlib, "binding_block", return_value=(None, "")))
        stack.enter_context(patch.object(precheck.lawlib, "agent_bind"))
        self.client = stack.enter_context(TestClient(main.app))

    # ---- 请求与读取 ----
    def point_task(self, n_gen=1, decimals=None, span=1, confirmations=0, kind="BO-COLD", max_calls=None):
        parameter = {"id": "x", "name": "x", "min": 0, "max": span, "val": span / 2, "opt": True}
        if decimals is not None:
            parameter.update(min=0, max=span, val=span / 2)
        bo = {"hybridRandom": 1, "jointPerturbation": False, "confirmationCount": confirmations,
              "objective": "cost", "band": {"enabled": False}, "lock": {"enabled": False},
              "physics": {"workingRatio": False}, "trust": {"challengers": False}}
        if decimals is not None:
            bo["parameterDecimals"] = decimals
        if max_calls is not None:
            bo["maxCalls"] = max_calls
        payload = {
            "cstPath": str(self.source), "taskName": "逐点追加",
            "env": {"stableTime": 3.0},
            "algo": {"type": kind, "nPop": 1, "nGen": n_gen, "bo": bo},
            "paramsList": [parameter],
            "targetsList": [{"name": "cost", "mode": "minimize", "path": "synthetic"}],
        }
        response = self.client.post("/api/start_optimization", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["task_id"]

    def batch_task(self, kind="SAEA-GA", n_pop=2, n_gen=2):
        payload = {
            "cstPath": str(self.source), "taskName": "按代追加",
            "env": {"stableTime": 3.0},
            "algo": {"type": kind, "nPop": n_pop, "nGen": n_gen,
                     "ga": {"recCode": "xovdp", "pc": .7, "mutCode": "mutuni", "pm": .25},
                     "pso": {"w": .8, "c1": 1.5, "c2": 1.5},
                     "bo": {"useAutoAcq": False, "acqFunc": "EI"}},
            "paramsList": [{"id": name, "name": name, "min": 0, "max": 5, "val": 1, "opt": True}
                           for name in ("x", "y")],
            "targetsList": [{"name": "value", "path": "synthetic", "mode": "maximize",
                             "weight": 1, "reference_scale": 10}],
        }
        response = self.client.post("/api/start_optimization", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["task_id"]

    def availability(self, task_id):
        response = self.client.get(f"/api/extend_optimization/{task_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def rows(self, task_id):
        return [row for row in self.client.get(f"/api/tasks/{task_id}/individuals").json()["individuals"]]

    def status(self, task_id):
        return self.client.get("/api/tasks").json() and next(
            task["status"] for task in self.client.get("/api/tasks").json() if task["id"] == task_id)

    # ---- 用例 ----
    def test_explicit_extension_updates_locked_budget_including_new_confirmations(self):
        task_id = self.point_task(confirmations=1, max_calls=4)
        self.assertEqual(len(self.rows(task_id)), 4)
        response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 2})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(self.rows(task_id)), 7)
        with self.sessions() as db:
            self.assertEqual(db.get(Task, task_id).config_json["algo"]["bo"]["maxCalls"], 7)

    def test_extra_search_after_confirmation(self):
        for kind in ("BO-COLD", "BO-ONLINE"):
            with self.subTest(kind=kind):
                task_id = self.point_task(confirmations=2, kind=kind)
                before = self.rows(task_id)
                self.assertEqual([q["metrics_json"]["_bo"]["phase"] for q in before][-2:], ["confirmation"] * 2)
                for n in (1, 2):
                    response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": n})
                    self.assertEqual(response.status_code, 200, response.text)
                    after = self.rows(task_id)
                    self.assertEqual([q["metrics_json"]["_bo"]["phase"] for q in after[len(before):]],
                                     ["search"] * n + ["confirmation"] * 2)
                    self.assertEqual(len(after), response.json()["new_total"])
                    self.assertEqual(after[:len(before)], before)
                    before = after

    def test_reject_incomplete_history_and_unidentified_project(self):
        for fault in ("missing_phase", "short_snapshot", "no_revision", "numbering"):
            with self.subTest(fault=fault):
                task_id = self.point_task()
                with self.sessions.begin() as db:
                    cp = db.get(Checkpoint, task_id)
                    task = db.get(Task, task_id)
                    if fault == "short_snapshot":
                        cp.gen -= 1
                    else:
                        db.delete(cp)
                    rows = db.query(Individual).filter_by(task_id=task_id).all()
                    if fault == "missing_phase":
                        metrics = dict(rows[0].metrics_json)
                        metrics["_bo"] = {k:v for k,v in metrics["_bo"].items() if k != "phase"}
                        rows[0].metrics_json = metrics
                    if fault == "no_revision":
                        task.config_json = {k:v for k,v in task.config_json.items() if k != "projectRevision"}
                    if fault == "numbering":
                        rows[1].gen_index = rows[0].gen_index
                    config = task.config_json
                calls = self.point_solver.call_count
                self.assertFalse(self.availability(task_id)["extendable"])
                response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(self.point_solver.call_count, calls)
                with self.sessions() as db:
                    self.assertEqual(db.get(Task, task_id).config_json, config)

    def test_cleanup_gate_and_active_snapshot(self):
        entered, release = Event(), Event()
        def hold(*args, **kwargs):
            entered.set()
            release.wait(timeout=12)
        with patch.object(task_bo, "closing_review", side_effect=hold), ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.point_task)
            try:
                self.assertTrue(entered.wait(timeout=10))
                with self.sessions() as db:
                    task_id = db.query(Task).one().id
                self.assertFalse(self.availability(task_id)["extendable"])
                self.assertEqual(self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1}).status_code, 409)
            finally:
                release.set()
            task_id = job.result(timeout=10)
        flags = []
        def record(*args, **kwargs):
            with self.sessions() as db:
                flags.append(db.get(Checkpoint, task_id).finished)
            return point_sample(*args, **kwargs)
        self.point_solver.side_effect = record
        self.assertEqual(self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 2}).status_code, 200)
        self.assertEqual(flags, [False, False])
        with self.sessions() as db:
            self.assertTrue(db.get(Checkpoint, task_id).finished)

    def test_a_finished_point_task_reports_its_budget_and_can_be_extended(self):
        task_id = self.point_task()
        self.assertEqual(self.status(task_id), "completed")
        report = self.availability(task_id)
        self.assertEqual((report["status"], report["unit"], report["algo_type"]),
                         ("success", "点", "BO-COLD"))
        # 原预算就是 algo.nGen（逐点任务的选点点数）；总预算还要加开局点
        self.assertEqual((report["budget"], report["total"], report["completed"]), (1, 3, 3))
        self.assertEqual((report["snapshot"], report["resume"], report["extendable"]), (True, "precise", True))
        self.assertIsNone(report["reason"])
        with self.sessions() as db:
            self.assertIsNotNone(db.get(Checkpoint, task_id))


    def test_appending_points_to_a_finished_task_runs_only_the_new_points(self):
        task_id = self.point_task()
        before = self.rows(task_id)
        calls = self.point_solver.call_count
        response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 2})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual((data["status"], data["unit"], data["added"], data["budget"], data["new_budget"]),
                         ("success", "点", 2, 1, 3))
        self.assertEqual((data["total"], data["resume"]), (3, "precise"))
        self.assertEqual(self.status(task_id), "completed")
        after = self.rows(task_id)
        self.assertEqual([row["gen_index"] for row in after], [1, 2, 3, 4, 5])
        # 原来的三条记录一个字没动，新做的两次仿真只算新工作
        self.assertEqual([(row["params_json"], row["score"]) for row in after[:3]],
                         [(row["params_json"], row["score"]) for row in before])
        self.assertEqual(self.point_solver.call_count, calls + 2)
        with self.sessions() as db:
            row = db.get(Checkpoint, task_id)
            self.assertTrue(row.finished)
            self.assertEqual(row.gen, 5)
            self.assertEqual(len(json.loads(json.dumps(row.state_json))["bo_state"]["records"]), 5)
        summary = json.loads((self.archive / task_id / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual((summary["completed"], summary["budget"], summary["status"]), (5, 5, "completed"))
        # 追加记录进配置与摘要：原预算、增量、当时做到第几个点都在案
        config = next(task["config_json"] for task in self.client.get("/api/tasks").json()
                      if task["id"] == task_id)
        self.assertEqual((config["algo"]["nGen"], config["bo_total_calls"]), (3, 5))
        self.assertEqual([(item["added"], item["from_budget"], item["to_budget"], item["completed"])
                          for item in config["extend"]], [(2, 1, 3, 3)])

    def test_a_finished_batch_task_can_be_extended_by_generations(self):
        task_id = self.batch_task()
        self.assertEqual(self.status(task_id), "completed")
        report = self.availability(task_id)
        self.assertEqual((report["unit"], report["algo_type"], report["budget"], report["completed"],
                          report["total"], report["resume"]), ("代", "SAEA-GA", 2, 2, 2, "precise"))
        response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["new_budget"], response.json()["total"],
                          response.json()["new_total"]), (3, 2, 3))
        after = self.rows(task_id)
        self.assertEqual([(row["gen_index"], row["ind_index"]) for row in after],
                         [(gen, ind) for gen in (1, 2, 3) for ind in (1, 2)])
        self.assertEqual(self.status(task_id), "completed")
        with self.sessions() as db:
            self.assertEqual(db.get(Checkpoint, task_id).gen, 3)

    # ---- 可用条件、非法增量与并发 ----
    def test_an_unfinished_task_points_at_resume_instead_of_extending(self):
        self.point_solver.side_effect = [InterruptedError("fixture"), {"cost": 2.0}, {"cost": 1.9}, {"cost": 1.8}]
        task_id = self.point_task()
        self.assertEqual(self.status(task_id), "stopped")
        report = self.availability(task_id)
        self.assertFalse(report["extendable"])
        self.assertEqual(report["unit"], "点")
        self.assertIn("断点续跑", report["reason"])
        refused = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.json()["message"], report["reason"])
        # 断点还在：停在半路的任务照旧从断点续跑
        resumed = self.client.post(f"/api/resume_optimization/{task_id}")
        self.assertEqual(resumed.json()["resume_gen"], 2)
        self.assertEqual(self.status(task_id), "completed")

    def test_a_duplicate_submit_while_the_appended_run_goes_is_refused(self):
        task_id = self.point_task()
        entered, release = Event(), Event()

        def blocked(*args):
            entered.set()
            self.assertTrue(release.wait(10))
            return point_sample(*args)

        self.point_solver.side_effect = blocked
        with ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(self.client.post, f"/api/extend_optimization/{task_id}", json={"extra": 1})
            try:
                self.assertTrue(entered.wait(10))
                running = self.availability(task_id)
                self.assertFalse(running["extendable"])
                self.assertEqual(running["reason"], "任务仍在运行，先停止或等它退出后再追加")
                again = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
                self.assertEqual(again.status_code, 409)
            finally:
                release.set()
            self.assertEqual(future.result(10).status_code, 200)
        self.assertEqual(self.status(task_id), "completed")
        self.assertEqual([row["gen_index"] for row in self.rows(task_id)], [1, 2, 3, 4])

    def test_invalid_increments_are_refused_before_anything_changes(self):
        task_id = self.point_task()
        before = self.rows(task_id)
        for body in ({"extra": 0}, {"extra": -2}, {"extra": 1.5}, {"extra": None}, {"extra": 1001}, {}):
            with self.subTest(body=body):
                response = self.client.post(f"/api/extend_optimization/{task_id}", json=body)
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.rows(task_id), before)
        self.assertEqual(self.status(task_id), "completed")
        with self.sessions() as db:
            self.assertEqual(db.get(Checkpoint, task_id).gen, 3)
        self.assertIsNone(self.availability(task_id)["reason"])

    def test_appending_more_points_than_the_precision_grid_holds_is_refused(self):
        # 固定 2 位小数、范围只有 0.04：整个空间只有 5 个坐标，追加 10 个选点放不下
        self.point_solver.side_effect = [{"cost": 2.0}] * 3
        task_id = self.point_task(n_gen=1, decimals=2, span=0.04)
        report = self.availability(task_id)
        self.assertTrue(report["extendable"], report)
        response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 10})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("参数组合", response.json()["message"])
        self.assertEqual(self.rows(task_id), self.rows(task_id))
        with self.sessions() as db:
            self.assertEqual(db.get(Checkpoint, task_id).gen, 3)

    def test_a_replaced_working_copy_stops_the_append(self):
        task_id = self.point_task()
        (self.archive / task_id / self.source.name).write_bytes(b"unrelated-tube")
        response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("副本", response.json()["message"])
        self.assertEqual(self.status(task_id), "completed")
        self.assertEqual(len(self.rows(task_id)), 3)

    # ---- 重复追加、重启与旧任务 ----
    def test_appending_twice_counts_only_new_work_each_time(self):
        task_id = self.point_task()
        first = self.rows(task_id)
        for extra in (1, 2):
            response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": extra})
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.status(task_id), "completed")
        after = self.rows(task_id)
        self.assertEqual([row["gen_index"] for row in after], [1, 2, 3, 4, 5, 6])
        self.assertEqual([(row["params_json"], row["score"]) for row in after[:3]],
                         [(row["params_json"], row["score"]) for row in first])
        config = next(task["config_json"] for task in self.client.get("/api/tasks").json()
                      if task["id"] == task_id)
        self.assertEqual([(item["added"], item["from_budget"], item["to_budget"])
                          for item in config["extend"]], [(1, 1, 2), (2, 2, 4)])
        summary = json.loads((self.archive / task_id / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual([(item["added"], item["to_budget"]) for item in summary["extensions"]],
                         [(1, 2), (2, 4)])

    def test_an_appended_run_can_be_stopped_and_resumed_from_its_checkpoint(self):
        task_id = self.point_task()
        # 追加 3 点（预算 1 → 4，总点数 2+4=6）：跑到第 5 点时停下
        stop_at = [5, False]

        def stopper(*args):
            result = point_sample(*args)
            if self.point_solver.call_count >= stop_at[0] and not stop_at[1]:
                stop_at[1] = True              # 只在追加那一段停一次，续跑时不再停
                main.task_status_flags[task_id] = "stopping"
            return result

        self.point_solver.side_effect = stopper
        response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 3})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.status(task_id), "stopped")
        with self.sessions() as db:
            row = db.get(Checkpoint, task_id)
            self.assertFalse(row.finished)          # 停下的不是完成快照，是断点
            self.assertEqual(row.gen, 5)
        self.assertIn("断点续跑", self.availability(task_id)["reason"])
        resumed = self.client.post(f"/api/resume_optimization/{task_id}")
        self.assertEqual((resumed.status_code, resumed.json()["resume_gen"]), (200, 6))
        self.assertEqual(self.status(task_id), "completed")
        self.assertEqual([row["gen_index"] for row in self.rows(task_id)], [1, 2, 3, 4, 5, 6])
        with self.sessions() as db:
            self.assertTrue(db.get(Checkpoint, task_id).finished)

    def test_an_old_task_without_a_snapshot_extends_from_its_records(self):
        task_id = self.point_task()
        with self.sessions.begin() as db:              # 早于追加功能的旧任务：完成时没留下快照
            db.query(Checkpoint).filter(Checkpoint.task_id == task_id).delete()
        report = self.availability(task_id)
        self.assertEqual((report["snapshot"], report["resume"], report["extendable"]), (False, "inherited", True))
        self.assertIn("完成快照", report["resume_note"])
        response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["resume"], len(self.rows(task_id))), ("inherited", 4))
        self.assertEqual(self.status(task_id), "completed")

    def test_an_old_batch_task_extends_from_the_records_of_its_last_generation(self):
        task_id = self.batch_task()
        with self.sessions.begin() as db:
            db.get(Checkpoint, task_id).finished = False      # 半路停下的断点：不是完成快照
        report = self.availability(task_id)
        self.assertEqual((report["snapshot"], report["resume"]), (False, "inherited"))
        response = self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual((response.json()["resume"], len(self.rows(task_id))), ("inherited", 6))
        self.assertEqual([(row["gen_index"], row["ind_index"]) for row in self.rows(task_id)][-2:],
                         [(3, 1), (3, 2)])

    def test_a_half_finished_generation_says_why_it_cannot_be_extended(self):
        task_id = self.batch_task(n_pop=3)
        with self.sessions.begin() as db:
            db.query(Waveform).filter(Waveform.task_id == task_id, Waveform.gen_index == 2,
                                      Waveform.ind_index == 3).delete(synchronize_session=False)
            db.query(Individual).filter(Individual.task_id == task_id, Individual.gen_index == 2,
                                        Individual.ind_index == 3).delete(synchronize_session=False)
            db.get(Checkpoint, task_id).finished = False
        report = self.availability(task_id)
        self.assertFalse(report["extendable"])
        self.assertIn("无法安全重建种群", report["reason"])
        self.assertEqual(self.client.post(f"/api/extend_optimization/{task_id}", json={"extra": 1}).status_code, 409)


if __name__ == "__main__":
    unittest.main()
