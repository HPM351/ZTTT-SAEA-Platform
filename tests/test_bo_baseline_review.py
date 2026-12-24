"""首点核验的真实 HTTP / 数据库路径，单次求解和 CST 结果文件均用本地替身。"""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import main
import test_workflow_bo as workflow
import test_reuse_edge_cases as reuse
from database import Checkpoint, Task
from engine import cst_external, cst_wrapper


class SavedBaseline:
    def __init__(self):
        self.params = {"x": .5}
        self.path = r"Tables\1D Results\Actual"
        self.ids = [0]
        self.reads = []

    def get_3d(self):
        return self

    def get_tree_items(self):
        return [self.path]

    def get_run_ids(self, name):
        return self.ids if name == self.path else []

    def get_parameter_combination(self, index):
        return self.params

    def get_result_item(self, name, index):
        self.reads.append((name, index))
        return SimpleNamespace(run_id=index, treepath=name, get_xdata=lambda: list(range(20)),
                               get_ydata=lambda: [5.] * 20, get_parameter_combination=lambda: self.params)


class BaselineReviewTests(unittest.TestCase):
    def setUp(self):
        self.case = case = workflow.PointWorkflowTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.saved = SavedBaseline()
        self.reader = patch.object(cst_external, "_open_project", return_value=self.saved)
        self.reader.start()
        self.addCleanup(self.reader.stop)
        case.options["maxCalls"] = 3

    def pause(self, missing=None):
        case = self.case
        case.solver.side_effect = [missing if missing is not None else {"cost": None}, {"cost": 4}, {"cost": 3}]
        sent = []
        async def capture(message, task_id):
            sent.append(json.loads(message))
        with patch.object(main.manager, "begin_run", return_value=SimpleNamespace(send_to_task=capture)):
            task = case.start()
        self.assertEqual(case.solver.call_count, 1)
        self.assertTrue(case.solver.call_args.args[3]["verifyBaseline"])
        self.assertEqual(sent[-1]["type"], "stopped")
        self.assertEqual(sent[-1]["baseline_review"]["targets"][0]["name"], "cost")
        with case.sessions() as db:
            self.assertEqual(db.get(Task, task).status, "stopped")
            self.assertEqual(db.get(Checkpoint, task).gen, 1)
            self.assertIn("baseline_review", db.get(Checkpoint, task).state_json["bo_state"])
        return task

    def test_pause_correct_same_run_resume_and_append(self):
        case = self.case
        task = self.pause()
        original = case.rows(task)[0]
        review = case.request("GET", f"bo/baseline_review/{task}")["baseline_review"]
        self.assertEqual(review["targets"][0]["path"], "synthetic")
        self.assertEqual(review["paths"], [self.saved.path])
        result = case.request("POST", f"resume_optimization/{task}", json={"paths": {"cost": self.saved.path}})
        self.assertEqual(result["resume_gen"], 2)
        self.assertEqual(case.solver.call_count, 3)
        self.assertEqual(case.solver.call_args.args[2][0]["path"], self.saved.path)
        self.assertFalse(case.solver.call_args.args[3]["verifyBaseline"])
        self.assertEqual(self.saved.reads, [(self.saved.path, 0)])
        first, second, last = case.rows(task)
        self.assertEqual(first["metrics_json"]["cost"], 5.)
        self.assertEqual(first["metrics_json"]["_bo"]["seconds"], original["metrics_json"]["_bo"]["seconds"])
        self.assertEqual([r["score"] for r in [first,second,last]], [-5,-4,-3])
        self.assertIsNone(case.request("GET", f"bo/baseline_review/{task}")["baseline_review"])
        with case.sessions() as db:
            cfg = db.get(Task, task).config_json
            self.assertEqual(db.get(Task, task).status, "completed")
            self.assertEqual(db.get(Checkpoint, task).gen, 3)
            self.assertEqual(cfg["targetsList"][0]["path"], self.saved.path)
            self.assertEqual(cfg["bo_total_calls"], 3)
            self.assertEqual(cfg["algo"]["bo"]["maxCalls"], 3)
            self.assertTrue(db.get(Checkpoint, task).finished)
        info = case.request("GET", f"extend_optimization/{task}")
        self.assertTrue(info["extendable"], info)

    def test_no_implicit_continue_and_invalid_repair_not_persisted(self):
        case = self.case
        task = self.pause()
        before = case.rows(task)
        for payload, expected in ((None,409), ({"paths":{"cost":"unknown"}},409), ({"paths":{"other":"x"}},409),
                                  ({"paths":{"cost": " "}},409), ({"paths":{},"algo":{}},422)):
            response = case.client.post(f"/api/resume_optimization/{task}", json=payload)
            self.assertEqual(response.status_code, expected, response.text)
        self.saved.params = {"x": .7}
        response = case.client.post(f"/api/resume_optimization/{task}", json={"paths":{"cost":self.saved.path}})
        self.assertEqual(response.status_code, 409)
        self.assertIn("参数", response.json()["message"])
        copy = case.archive / task / case.source.name
        copy.write_bytes(b"changed")
        response = case.client.post(f"/api/resume_optimization/{task}", json={"paths":{"cost":self.saved.path}})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(case.solver.call_count, 1)
        self.assertEqual(before, case.rows(task))
        with case.sessions() as db:
            self.assertEqual(db.get(Task, task).config_json["targetsList"][0]["path"], "synthetic")
            self.assertEqual(db.get(Task, task).status, "stopped")

    def test_original_path_can_be_read_without_new_solve_and_numbered_run_cannot_fall_back(self):
        case = self.case
        self.saved.path = "synthetic"
        task = self.pause({"cost":None, "_bo":{"baseline":{"run_id":7}}})
        response = case.client.post(f"/api/resume_optimization/{task}", json={"paths":{}})
        self.assertEqual(response.status_code, 409)
        self.assertFalse(self.saved.reads)
        self.saved.ids = [0,7]
        case.request("POST", f"resume_optimization/{task}", json={"paths":{}})
        self.assertEqual(self.saved.reads, [("synthetic",7)])
        self.assertEqual(case.solver.call_count, 3)

    def test_missing_required_derived_reading_pauses_but_outside_limits_does_not(self):
        case = self.case
        case.payload["targetsList"][0]["constraints"] = {"enable": True, "max_fluc":10, "fluc_type":"relative"}
        task = self.pause({"cost":9})
        review = case.request("GET", f"bo/baseline_review/{task}")["baseline_review"]
        self.assertIn("cost_fluc_rel", review["targets"][0]["reason"])
        case.solver.side_effect = [{"cost": 9, "cost_fluc_rel":.24}]*3
        other = case.start()
        self.assertEqual(len(case.rows(other)), 3)
        self.assertFalse(case.rows(other)[0]["is_valid"])
        self.assertIsNone(case.request("GET", f"bo/baseline_review/{other}")["baseline_review"])

    def test_pic_repair_requires_same_recorded_template(self):
        case = self.case
        self.saved.ids = [0, 7]
        task = self.pause({"error": "Terminated on unknown error",
                           "_bo": {"baseline": {"run_id": 7, "evaluated": ["actual"]}}})
        expected_path = self.saved.path
        for miss in ("not_a_table", expected_path + "_other"):
            self.saved.path = miss
            result = case.client.post(f"/api/resume_optimization/{task}", json={"paths": {"cost": miss}})
            self.assertEqual(result.status_code, 409)
            self.assertIn("模板", result.json()["message"])
        self.assertFalse(self.saved.reads)
        self.saved.path = expected_path
        case.request("POST", f"resume_optimization/{task}", json={"paths": {"cost": expected_path}})
        self.assertEqual(self.saved.reads, [(expected_path, 7)])
        self.assertEqual(case.solver.call_count, 3)

    def test_saved_pic_without_run_zero_must_match_both_fresh_logs(self):
        case = self.case
        folder = case.source.parent
        log = folder / "Model.log"
        overview = folder / "simulation_overview.json"
        log.write_text("solver finished successfully\nCreating parametric 1D results for Run ID 7")
        before = {"Model.log": None, "simulation_overview.json": None}
        for index, expected in [(6, None), (7, 7)]:
            with overview.open("a") as stream:
                json.dump({"solver_runs_and_tasks": {"solver_run": {
                    "return_code": 1, "opt_par_run_id": index}}}, stream)
            self.assertEqual(cst_wrapper._saved_baseline_id(folder, before), expected)
        before[overview.name] = overview.stat().st_mtime_ns
        self.assertIsNone(cst_wrapper._saved_baseline_id(folder, before))
        self.saved.ids = [7]
        task = self.pause({"cost": None, "_bo": {"baseline": {"run_id": 7, "saved_pic": True}}})
        case.request("POST", f"resume_optimization/{task}", json={"paths": {"cost": self.saved.path}})
        self.assertEqual(self.saved.reads, [(self.saved.path, 7)])
        self.assertEqual(case.solver.call_count, 3)

    def test_first_run_solver_error_does_not_trigger_more_solves_or_treat_an_old_run_as_success(self):
        case = self.case
        case.solver.return_value = {"error":"仿真未完成"}
        task = case.start()
        self.assertEqual(case.solver.call_count, 1)
        self.assertIsNone(case.request("GET", f"bo/baseline_review/{task}")["baseline_review"])
        with case.sessions() as db:
            self.assertEqual(db.get(Task, task).status, "error")


class FirstRunReverification(unittest.TestCase):
    def test_first_run_precedes_reverification_and_append_still_works(self):
        fixture = reuse.ReuseEdgeCases()
        self.addCleanup(fixture.doCleanups)
        case = fixture.with_history()
        task = case.start(expected=5)
        self.assertEqual([r["metrics_json"]["_bo"]["phase"] for r in case.rows(task)],
                         ["baseline","reuse","reuse","sensitivity","search"])
        info = case.request("GET", f"extend_optimization/{task}")
        self.assertTrue(info["extendable"], info)
        case.request("POST", f"extend_optimization/{task}", json={"extra":1})
        self.assertEqual(case.solver.call_count, 6)


if __name__ == "__main__":
    unittest.main()
