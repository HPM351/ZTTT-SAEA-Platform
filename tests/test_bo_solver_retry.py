"""BO recovery tests: fake CST, in-memory SQLite and no external services."""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, Checkpoint, Individual, Task
from engine import cst_wrapper, task_bo
from engine.bo_cold import ColdBO
from engine.evaluator import get_time_domain_metric


LICENSE = "Terminated on unknown error\r\nReported error messages:\r\nERROR: License key check failed."
START = "Simulation could not be started. Unknown error."
TARGET = {"name": "Power", "path": "signal", "mode": "maximize", "extractMethod": "time_mean"}


class SolverRetryTests(unittest.TestCase):
    def setUp(self):
        self.model = model = Mock()
        model.GetNumberOfParameters.return_value = 0
        model.is_solver_running.side_effect = [False, True, False]
        model.get_solver_run_info.return_value = {"state": "SUCCESS"}
        self.project = Mock(model3d=model)
        self.results = Mock()
        self.tree = self.results.get_3d.return_value
        self.item = self.tree.get_result_item.return_value
        self.item.get_xdata.return_value = list(range(12))
        self.item.get_ydata.return_value = [42.] * 12
        self.sdk = SimpleNamespace(ProjectFile=Mock(return_value=self.results))
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        self.sleep = ctx.enter_context(patch("engine.cst_wrapper.time.sleep"))
        ctx.enter_context(patch("engine.cst_wrapper.ErrorPackager"))
        ctx.enter_context(patch("engine.cst_wrapper._log"))
        ctx.enter_context(patch.dict(cst_wrapper.task_status_flags, {"task": "running"}))
        ctx.enter_context(patch.dict("sys.modules", {"cst": SimpleNamespace(results=self.sdk), "cst.results": self.sdk}))

    def solve(self):
        cfg = {"requireFreshResults": True, "task_id": "task", "paramSettle": 0., "rebuildSettle": 0.,
               "useStableTime": False, "resultWaitTime": 0.}
        return cst_wrapper.run_single_simulation(self.project, {}, [TARGET], cfg, "fake-only.cst")

    def test_solver_state_is_normalized_and_nonterminal_status_is_not_success(self):
        self.model.get_solver_run_info.side_effect = [{"state":" running "}, {"state":"finished"}]
        self.assertEqual(self.solve()["Power"], 42.)
        self.assertEqual(self.model.get_solver_run_info.call_count, 2)
        self.model.start_solver.assert_called_once()

    def test_saved_pic_id_conflict_or_stale_log_cannot_fall_back_to_current_run(self):
        import json
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            model = directory / "Model.log"
            overview = directory / "simulation_overview.json"
            model.write_text("PIC solver finished successfully\nCreating parametric 1D results for run id 7")
            for rid, code in ((7, 0), (8, 1), (7, 1)):
                overview.write_text(json.dumps({"solver_runs_and_tasks": {"solver_run": {
                    "return_code":code, "opt_par_run_id":rid}}}))
                if (rid, code) == (7, 1):
                    self.assertEqual(cst_wrapper._saved_baseline_id(directory, {}, final=True), 7)
                    before = {"Model.log": cst_wrapper._file_timestamp(model)}
                    with self.assertRaisesRegex(RuntimeError, "未更新"):
                        cst_wrapper._saved_baseline_id(directory, before, final=True)
                else:
                    self.assertIsNone(cst_wrapper._saved_baseline_id(directory, {}))
                    with self.assertRaises(RuntimeError):
                        cst_wrapper._saved_baseline_id(directory, {}, final=True)

    def test_late_postprocessing_read_without_restarting_solver(self):
        self.model.get_solver_run_info.side_effect = [{"state": "RUNNING"}] * 31 + [{"state": "FINISHED"}]
        result = self.solve()
        self.assertEqual(result["Power"], 42.)
        self.assertEqual([item["stage"] for item in result["_bo"]["retry_log"]], ["postprocessing"])
        self.model.start_solver.assert_called_once()
        self.model.abort_solver.assert_not_called()

    def test_postprocessing_deadline_rejects_stale_data(self):
        self.model.get_solver_run_info.return_value = {"state": "RUNNING"}
        result = self.solve()
        self.assertEqual(task_bo._failure_kind(result), "postprocessing_timeout")
        self.assertEqual(len(result["_bo"]["retry_log"]), 1)
        self.assertLessEqual(self.model.get_solver_run_info.call_count, 61)
        self.model.start_solver.assert_called_once()
        self.sdk.ProjectFile.assert_not_called()

    def test_stop_while_waiting_prevents_more_polls(self):
        self.model.get_solver_run_info.return_value = {"state": "RUNNING"}
        self.sleep.side_effect = lambda _: cst_wrapper.task_status_flags.update(task="stopping")
        with self.assertRaises(InterruptedError):
            self.solve()
        self.model.get_solver_run_info.assert_called_once()
        self.sdk.ProjectFile.assert_not_called()

    def test_solver_rejection_does_not_trigger_nested_abort_and_restart(self):
        self.model.start_solver.side_effect = RuntimeError(START)
        result = self.solve()
        self.assertTrue(result["_bo"]["start_exception"])
        self.assertEqual(result["error"], START)
        self.model.start_solver.assert_called_once()
        self.model.abort_solver.assert_not_called()

    def test_stop_before_launch_prevents_submitting_even_after_rebuild(self):
        cfg = {"requireFreshResults": True, "rebuildSettle": 1., "paramSettle": 0.,
               "task_id": "task", "cancelBeforeStart": True}
        self.sleep.side_effect = lambda _: cst_wrapper.task_status_flags.update(task="stopping")
        with self.assertRaises(InterruptedError):
            cst_wrapper.run_single_simulation(self.project, {}, [TARGET], cfg, "fake-only.cst")
        self.model.start_solver.assert_not_called()

    def test_cannot_confirm_postprocessing_never_reads_previous_run(self):
        self.model.get_solver_run_info.side_effect = [TimeoutError("timeout #1"), TimeoutError("timeout #2")]
        result = self.solve()
        self.assertEqual(task_bo._failure_kind(result), "busy")
        self.assertIn("timeout #2", result["error"])
        self.assertEqual(result["_bo"]["retry_log"][0]["error"], "timeout #1")
        self.sdk.ProjectFile.assert_not_called()

    def test_failure_after_re_read_preserves_both_errors(self):
        self.tree.get_result_item.side_effect = [PermissionError("busy-0"), PermissionError("busy-1")]
        result = self.solve()
        self.assertIsNone(result["Power"])
        retry = result["_bo"]["retry_log"][0]
        self.assertEqual((retry["error"], retry["retry_error"]), ("busy-0", "busy-1"))
        self.assertEqual(self.tree.get_result_item.call_count, 2)
        self.model.start_solver.assert_called_once()

    def test_first_saved_result_distinguishes_bad_path_from_solver_failure(self):
        self.tree.get_result_item.side_effect = ValueError("示例中找不到 signal")
        result = cst_wrapper.run_single_simulation(
            self.project, {}, [TARGET], {"requireFreshResults": True, "verifyBaseline": True,
                                         "task_id": "task", "useStableTime": False}, "fake-only.cst")
        self.assertIsNone(result["Power"])
        meta = result["_bo"]["baseline"]
        self.assertEqual(meta["run_id"], 0)
        self.assertIn("signal", meta["read_errors"]["Power"])
        self.model.start_solver.assert_called_once()

    def test_open_file_retries_keep_the_real_errors(self):
        self.sdk.ProjectFile.side_effect = [PermissionError(f"busy-{i}") for i in range(3)]
        result = self.solve()
        self.assertIn("busy-2", result["error"])
        self.assertEqual(task_bo._failure_kind(result), "result_open")
        self.assertEqual([e["error"] for e in result["_bo"]["retry_log"]], ["busy-0", "busy-1"])
        self.model.start_solver.assert_called_once()

    def test_result_tree_failure_stops_before_extracting_any_metric(self):
        self.results.get_3d.side_effect = [PermissionError("busy-0"), PermissionError("busy-1")]
        result = self.solve()
        self.assertEqual(task_bo._failure_kind(result), "result_read")
        self.assertEqual(result["error"], "busy-1")
        self.model.start_solver.assert_called_once()
        self.tree.get_result_item.assert_not_called()

    def test_license_failure_keeps_solver_diagnostic_even_if_save_fails(self):
        self.model.get_solver_run_info.return_value = {"state": "ERROR", "message": LICENSE}
        self.project.save.side_effect = RuntimeError("save failed")
        result = self.solve()
        self.assertIn(LICENSE, result["error"])
        self.assertEqual(task_bo._failure_kind(result), "license")
        self.sdk.ProjectFile.assert_not_called()

    def test_retry_temporary_curve_lock_once_and_legacy_reader_keeps_default(self):
        self.tree.get_result_item.side_effect = [PermissionError("legacy"), PermissionError("busy"), self.item]
        self.assertFalse(get_time_domain_metric(self.results, "signal", None)["valid"])
        result = self.solve()
        self.assertEqual(result["Power"], 42.)
        self.assertEqual(result["_bo"]["retry_log"], [{"stage": "result_read", "target": "Power", "error": "busy"}])
        self.sdk.ProjectFile.assert_called_once()
        self.model.start_solver.assert_called_once()

    def test_unavailable_curve_no_blind_retry(self):
        self.tree.get_result_item.side_effect = KeyError("bad path")
        result = self.solve()
        self.assertIsNone(result["Power"])
        self.assertNotIn("error", result)
        self.assertNotIn("_bo", result)
        self.tree.get_result_item.assert_called_once()

    def test_cannot_reopen_when_running_or_unknown(self):
        for running, state in [(True, "SUCCESS"), (False, "RUNNING"), (False, "UNKNOWN")]:
            with self.subTest(running=running, state=state):
                modeler = Mock()
                modeler.is_solver_running.return_value = running
                modeler.get_solver_run_info.return_value = {"state": state}
                with self.assertRaisesRegex(RuntimeError, "拒绝重开"):
                    task_bo._require_idle_for_reopen(modeler)
                modeler.abort_solver.assert_not_called()


class RetryCheckpointTests(unittest.TestCase):
    def setUp(self):
        db_engine = create_engine("sqlite://")
        self.addCleanup(db_engine.dispose)
        Base.metadata.create_all(db_engine)
        self.session = sessionmaker(bind=db_engine)
        with self.session.begin() as db:
            db.add(Task(id="task", name="test", cst_path="dummy.cst", config_json={}, status="running"))
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        ctx.enter_context(patch.object(task_bo, "SessionLocal", self.session))
        ctx.enter_context(patch.object(task_bo, "ARCHIVE_ROOT", Path(ctx.enter_context(TemporaryDirectory()))))
        self.policy = ColdBO({
            "cstPath": "dummy.cst", "env": {},
            "algo": {"type": "BO-COLD", "nGen": 2, "bo": {"objective": "Power", "confirmationCount": 0}},
            "paramsList": [{"name": "gap", "opt": True, "min": 1., "val": 2., "max": 3.}],
            "targetsList": [TARGET],
        })
        self.state = self.policy.new_state()
        self.proposal = self.policy.propose(self.state)
        self.reopen = Mock()
        self.stop = False

    def execute(self, *outcomes):
        self.evaluate = Mock(side_effect=outcomes)
        with patch.object(self.policy, "propose", side_effect=[self.proposal, None]):
            return task_bo.execute_cold_bo("task", self.policy, self.state, self.evaluate, Mock(),
                                           lambda: self.stop, reopen=self.reopen)

    def row(self):
        with self.session() as db:
            meta = db.query(Individual).one().metrics_json["_bo"]
            checkpoint = db.get(Checkpoint, "task")
            self.assertEqual(checkpoint.gen, 1)
            state = task_bo.validate_resume(self.policy, checkpoint.state_json)
            self.assertIsNone(state["pending"])
            for key in ("status", "error", "failure_kind", "retry_log", "band", "band_skipped", "progress"):
                self.assertEqual(meta.get(key), state["records"][0].get(key))
            return meta

    def test_same_point_once_on_explicit_rejection_keeps_both_diagnostics(self):
        retry = {"stage": "postprocessing", "error": "late write"}
        result = self.execute({"error": START, "_bo": {"start_exception": True}},
                              {"Power": 42., "_bo": {"retry_log": [retry]}})
        self.assertEqual(result, "completed")
        self.assertEqual(self.evaluate.call_count, 2)
        self.assertEqual(self.evaluate.call_args_list[0], self.evaluate.call_args_list[1])
        self.reopen.assert_called_once()
        meta = self.row()
        self.assertEqual(meta["status"], "feasible")
        self.assertEqual(meta["retry_log"], [{"stage": "start", "error": START}, retry])
        self.assertNotIn("failure_kind", meta)

    def test_license_even_with_start_text_stops_on_first_record(self):
        with self.assertRaisesRegex(RuntimeError, "许可异常"):
            self.execute({"error": START + LICENSE, "_bo": {"start_exception": True}})
        self.reopen.assert_not_called()
        self.assertEqual(self.row()["failure_kind"], "license")

    def test_two_ordinary_solver_failures_keep_original_guard_and_budget(self):
        proposals = [self.proposal, {**self.proposal, "x": [.7]}]
        evaluate = Mock(side_effect=[{"error": "mesh #1"}, {"error": "mesh #2"}])
        with patch.object(self.policy, "propose", side_effect=proposals), self.assertRaisesRegex(RuntimeError, "连续两次"):
            task_bo.execute_cold_bo("task", self.policy, self.state, evaluate, Mock(), lambda: False, reopen=self.reopen)
        self.reopen.assert_not_called()
        self.assertEqual(evaluate.call_count, 2)
        with self.session() as db:
            state = task_bo.validate_resume(self.policy, db.get(Checkpoint, "task").state_json)
            self.assertIsNone(state["pending"])
            self.assertEqual([row["error"] for row in state["records"]], ["mesh #1", "mesh #2"])
            self.assertEqual([row["failure_kind"] for row in state["records"]], ["solver", "solver"])
            self.assertEqual(db.query(Individual).count(), 2)

    def test_busy_stops_before_next_point(self):
        with self.assertRaisesRegex(RuntimeError, "空闲"):
            self.execute({"error": "Simulation already running.", "_bo": {"start_exception": True}})
        self.reopen.assert_not_called()
        self.assertEqual(self.row()["failure_kind"], "busy")

    def test_exhausted_start_retries_stop_and_keep_second_error(self):
        first = {"error": START, "_bo": {"start_exception": True}}
        with self.assertRaisesRegex(RuntimeError, "未正常启动"):
            self.execute(first, {**first, "error": START + "again"})
        self.reopen.assert_called_once()
        self.assertEqual(self.evaluate.call_count, 2)
        self.assertEqual(self.row()["error"], START + "again")

    def test_stop_during_reopen_does_not_resubmit(self):
        self.reopen.side_effect = lambda: setattr(self, "stop", True)
        result = self.execute({"error": START, "_bo": {"start_exception": True}})
        self.assertEqual(result, "stopped")
        self.evaluate.assert_called_once()
        meta = self.row()
        self.assertEqual(meta["status"], "interrupted")
        self.assertEqual(meta["retry_log"][0]["error"], START)

    def test_missing_measurement_is_not_a_solver_failure(self):
        self.assertEqual(self.execute({"Power": None}), "completed")
        meta = self.row()
        self.assertEqual(meta["status"], "unavailable")
        self.assertNotIn("failure_kind", meta)

    def test_failed_reopen_is_durable_and_never_submits_again(self):
        self.reopen.side_effect = RuntimeError("CST 工程锁尚未释放，拒绝重开工程")
        with self.assertRaisesRegex(RuntimeError, "工程锁"):
            self.execute({"error": START, "_bo": {"start_exception": True}})
        self.evaluate.assert_called_once()
        meta = self.row()
        self.assertEqual(meta["failure_kind"], "busy")
        self.assertEqual(meta["retry_log"][0]["error"], START)

    def test_inherited_pending_retry_does_not_evaluate_the_same_submission(self):
        self.state["pending"] = {**self.proposal, "retry_log": [{"stage": "start", "error": START}]}
        self.stop = True
        self.assertEqual(self.execute(), "stopped")
        self.evaluate.assert_not_called()
        meta = self.row()
        self.assertEqual(meta["status"], "interrupted")
        self.assertEqual(meta["retry_log"][0]["error"], START)

    def test_old_band_reservations_cleared_only_in_memory_and_only_between_attempts(self):
        for pending in (None, self.proposal):
            with self.subTest(pending=pending is not None):
                self.state.update(pending=pending, band_tried=[1, 2])
                task_bo._persist_proposal("task", self.policy, self.state)
                loaded = task_bo._load_state("task", self.policy)
                self.assertEqual(loaded.get("band_tried"), [1, 2] if pending is not None else None)
                with self.session() as db:
                    stored = db.get(Checkpoint, "task").state_json["bo_state"]
                    self.assertEqual(stored["band_tried"], [1, 2])

    def test_two_axis_and_predicted_frequency_saved_with_telemetry(self):
        band = {"kind": "pullIn", "positions": {"x": 1., "z": 2.}, "from": 1, "predicted_frequency": 4.3}
        proposal = {**self.proposal, "phase": "search", "strategy": "band", "model": "test", "band": band,
                    "band_skipped": [2, 3]}
        payload = task_bo._record_attempt("task", self.policy, self.state, proposal, {"Power": 42.}, 2.)
        self.assertIn("x 改到 1、z 改到 2，预计频率 4.3", payload["telemetry"]["进带"])
        meta = self.row()
        self.assertEqual(meta["band"], band)
        self.assertEqual(meta["band_skipped"], [2, 3])
        self.assertIn("progress", meta)
