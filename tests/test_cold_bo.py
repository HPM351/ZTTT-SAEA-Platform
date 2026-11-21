from contextlib import ExitStack
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from database import Base, Checkpoint, Individual, Task, Waveform
from engine.bo_cold import ColdBO, log_interval_probability
from engine.cst_wrapper import run_single_simulation
from engine.evaluator import analyze_time_spectrum
from engine import task_bo


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(kind="BO-COLD", parameters=None, search=2, confirmations=3):
    return {
        "cstPath": "dummy.cst", "taskName": "Cold BO", "env": {"stableTime": 20},
        "paramsList": parameters or [params("Va", 400000, 500000, 600000)],
        "targetsList": [
            {"name": "Eff", "path": "eff", "mode": "maximize"},
            {"name": "Freq", "path": "sig", "mode": "target", "extractMethod": "time_fft",
             "target_val": 5.8, "tolerance": 0.1},
        ],
        "algo": {"type": kind, "nPop": 1, "nGen": search, "bo": {"confirmationCount": confirmations}},
    }


class ColdBOPolicyTests(unittest.TestCase):
    def test_full_initial_design_keeps_slot_center(self):
        variables = [params("anode_cavity_r", 27, 28.6, 30), params("anode_cavity_angle", 14, 16, 18),
                     params("cathode_r", 10, 11, 12), params("slot_angle", 8, 10, 12),
                     params("slot_z2", 31, 33, 35), params("plug_angle", 16, 18, 20),
                     params("Va", 480000, 500000, 520000), params("slot_z1", 17, 17, 17, False),
                     params("anode_h", 50, 50, 50, False), params("Bz", 0.54, 0.54, 0.54, False)]
        payload = config(parameters=variables, search=24)
        payload["algo"]["bo"].update(centeredSlot=True, parameterDecimals=2)
        policy = ColdBO(payload)
        self.assertEqual(policy.max_calls, 46)
        self.assertEqual(len([p for p in policy.initial if "pair" in p]), 4)
        for p in policy.initial:
            actual = policy.physical(p["x"])
            self.assertEqual(actual["slot_z1"] + actual["slot_z2"], 50)
            self.assertEqual(actual["Bz"], 0.54)
            for name in [*policy.names, "slot_z1"]:
                self.assertEqual(actual[name], round(actual[name], 2))
        variables[4]["min"] = 25
        with self.assertRaisesRegex(ValueError, "缝长"):
            ColdBO(payload)

    def test_quantized_candidates_are_in_bounds_and_deduplicated_before_solving(self):
        payload = config(parameters=[params("length", 0.004, 0.023, 0.054)], search=4, confirmations=0)
        payload["algo"]["bo"]["parameterDecimals"] = 2
        policy = ColdBO(payload)
        state = policy.new_state()
        submitted = []
        for _ in range(5):
            proposal = policy.propose(state)
            value = policy.physical(proposal["x"])["length"]
            submitted.append(value)
            policy.observe(state, proposal, {"Eff": 10 + value, "Freq": 5.8}, 1)
        self.assertEqual(submitted[0], 0.02)
        self.assertEqual(sorted(submitted), [0.01, 0.02, 0.03, 0.04, 0.05])
        self.assertIsNone(policy.propose(state))

    def test_precise_cst_write_uses_a_short_decimal_expression(self):
        modeler = Mock()
        modeler.is_solver_running.return_value = False
        modeler.GetNumberOfParameters.return_value = 1
        modeler.GetParameterName.return_value = "plug_angle"
        modeler.GetParameterSValue.return_value = "17.699999999999999"
        modeler.start_solver.side_effect = InterruptedError("stop before solver")
        project = SimpleNamespace(model3d=modeler)
        with self.assertRaises(InterruptedError):
            run_single_simulation(project, {"plug_angle": 17.7}, [], {
                "requireFreshResults": True, "paramSettle": 0, "parameterPrecision": {"plug_angle": 2},
            }, "dummy.cst")
        modeler.StoreParameter.assert_called_once_with("plug_angle", "17.7")
        modeler.StoreDoubleParameter.assert_not_called()
        modeler.RebuildOnParametricChange.assert_called_once_with(False, False)
        modeler.DeleteResults.assert_not_called()

    def test_cst_postprocessing_error_is_saved_for_review_but_rejected(self):
        modeler = Mock()
        modeler.GetNumberOfParameters.return_value = 0
        modeler.is_solver_running.side_effect = [False, True, True, False]
        modeler.get_solver_run_info.side_effect = [
            {"state": "RUNNING"}, {"state": "ERROR", "message": "No valid mesh available"},
        ]
        project = Mock(model3d=modeler)
        with patch("engine.cst_wrapper.time.sleep"), patch("engine.cst_wrapper.ErrorPackager"):
            result = run_single_simulation(project, {}, [], {
                "requireFreshResults": True, "paramSettle": 0, "pollInterval": 1,
            }, "dummy.cst")
        self.assertEqual(result, {"error": "No valid mesh available"})
        project.save.assert_called_once()
        modeler.add_to_history.assert_not_called()
        modeler.DeleteResults.assert_not_called()

    def test_generic_pic_api_error_requires_fresh_completed_results(self):
        path = r"Tables\\1D Results\\Power"
        target = {"name": "Power", "path": path, "multiplier": 1e-9}
        generic_error = "Terminated on unknown error"
        cases = {
            "complete": None,
            "multiple_runs": None,
            "stale": generic_error,
            "missing_template_log": generic_error,
            "real_error": generic_error,
            "missing_run_result": "缺少本轮结果路径",
            "wrong_parameters": "Run ID 1 的参数与本次提交不一致",
        }
        for case, expected_error in cases.items():
            with self.subTest(case=case), TemporaryDirectory() as folder:
                project_path = Path(folder) / "point.cst"
                run_id = 2 if case == "multiple_runs" else 1
                result_dir = project_path.with_suffix("") / "Result"
                result_dir.mkdir(parents=True)
                modeler = Mock()
                modeler.is_solver_running.side_effect = [False, True, True, False]
                modeler.GetNumberOfParameters.return_value = 1
                modeler.GetParameterName.return_value = "Va"
                modeler.GetParameterNValue.return_value = 500000
                modeler.get_active_solver_name.return_value = "PT PIC"
                modeler.get_solver_run_info.return_value = {"state": "ERROR", "message": generic_error}
                project = Mock(model3d=modeler)
                project.get_messages.return_value = [
                    {"type": "INFO", "text": "Successfully finished Secondary Quantity Evaluation."},
                ]
                if case == "real_error":
                    project.get_messages.return_value.append(
                        {"type": "ERROR", "text": "No valid mesh available. Please check."},
                    )

                def write_native_results():
                    (result_dir / "Model.log").write_text("PIC solver finished successfully", encoding="utf-8")
                    overviews = [
                        {"solver_runs_and_tasks": {"solver_run": {"opt_par_run_id": i, "return_code": 1}}}
                        for i in range(1, run_id + 1)
                    ]
                    (result_dir / "simulation_overview.json").write_text(
                        "\n".join(json.dumps(overview) for overview in overviews), encoding="utf-8",
                    )
                    if case != "missing_template_log":
                        (result_dir / "Postprocessing.log").write_text(
                            "Template based post-processing finished at: 19:25:32", encoding="utf-8",
                        )

                if case == "stale":
                    write_native_results()
                else:
                    modeler.start_solver.side_effect = write_native_results

                cst_results = SimpleNamespace(ProjectFile=Mock())
                tree = cst_results.ProjectFile.return_value.get_3d.return_value
                tree.get_parameter_combination.side_effect = [
                    {"Va": 500000}, {"Va": 480000 if case == "wrong_parameters" else 500000},
                ]
                tree.get_run_ids.return_value = [0] if case == "missing_run_result" else list(range(run_id + 1))
                curve = tree.get_result_item.return_value
                curve.get_xdata.return_value = np.arange(61)
                curve.get_ydata.return_value = np.full(61, 1.4e9)

                with patch("engine.cst_wrapper.time.sleep"), patch("engine.cst_wrapper.ErrorPackager"), patch.dict(
                    "sys.modules", {"cst": SimpleNamespace(results=cst_results), "cst.results": cst_results},
                ):
                    result = run_single_simulation(project, {"Va": 500000}, [target], {
                        "requireFreshResults": True, "stableTime": 30, "paramSettle": 0, "pollInterval": 1,
                    }, str(project_path))
                if expected_error is None:
                    self.assertAlmostEqual(result["Power"], 1.4)
                    tree.get_run_ids.assert_called_once_with(path)
                    self.assertEqual([call.args[0] for call in tree.get_parameter_combination.call_args_list], [0, run_id])
                else:
                    self.assertIn(expected_error, result["error"])
                    tree.get_result_item.assert_not_called()

    def test_cst_historical_run_cannot_supply_current_parameters(self):
        for saved_voltage in (498000, 500000):
            with self.subTest(saved_voltage=saved_voltage):
                modeler = Mock()
                modeler.is_solver_running.side_effect = [False, True, True, False]
                modeler.GetNumberOfParameters.return_value = 1
                modeler.GetParameterName.return_value = "Va"
                modeler.GetParameterNValue.return_value = 500000
                modeler.get_solver_run_info.return_value = {"state": "SUCCESS"}
                project = Mock(model3d=modeler)
                cst_results = SimpleNamespace(ProjectFile=Mock())
                tree = cst_results.ProjectFile.return_value.get_3d.return_value
                tree.get_parameter_combination.return_value = {"Va": saved_voltage}
                with patch("engine.cst_wrapper.time.sleep"), patch("engine.cst_wrapper.ErrorPackager"), patch.dict(
                    "sys.modules", {"cst": SimpleNamespace(results=cst_results), "cst.results": cst_results},
                ):
                    result = run_single_simulation(project, {"Va": 500000}, [], {
                        "requireFreshResults": True, "paramSettle": 0, "pollInterval": 1,
                    }, "dummy.cst")
                tree.get_parameter_combination.assert_called_once_with(0)
                if saved_voltage == 500000:
                    self.assertEqual(result, {})
                else:
                    self.assertIn("当前 Run 的参数", result["error"])

    def test_sensitivity_uses_each_measured_response_independently_of_bo_constraints(self):
        payload = config(confirmations=0)
        payload["targetsList"][0]["constraints"] = {"enable": True, "max_fluc": 10}
        policy = ColdBO(payload)
        state = policy.new_state()
        for fluc, eff, freq in ((0.2, 25, 5.8), (0.05, 22, -1), (0.4, 35, 6.9)):
            policy.observe(state, policy.propose(state), {"Eff": eff, "Freq": freq, "Eff_fluc_rel": fluc}, 1)
        records = state["records"]
        self.assertTrue(all(record["objective"] is None for record in records))
        self.assertIsNone(policy.best(records))
        report = policy.sensitivity_report(records)
        self.assertAlmostEqual(report["Eff"]["Va"], 65)
        self.assertAlmostEqual(report["Freq"]["Va"], 11)

    def test_missing_and_out_of_band_points_never_rank_as_feasible(self):
        policy = ColdBO(config(confirmations=0))
        state = policy.new_state()
        for outcome in ({"Eff": 99, "Freq": -1}, {"Eff": 97, "Freq": 6.9}, {"error": "solver"}):
            policy.observe(state, policy.propose(state), outcome, 1)
        self.assertEqual([r["status"] for r in state["records"]], ["unavailable", "infeasible", "solve_error"])
        self.assertIsNone(state["records"][0]["objective"])
        self.assertNotIn("Freq", state["records"][0]["metrics"])
        self.assertEqual(state["records"][1]["objective"], 97)
        self.assertIsNone(policy.best(state["records"]))
        p = policy.propose(state)
        self.assertEqual(p["strategy"], "寻找可行点")
        policy.observe(state, p, {"Eff": 45, "Freq": 5.79}, 1)
        next_point = policy.propose(state)
        self.assertEqual(next_point["strategy"], "cEI")
        self.assertNotIn(next_point["x"], [r["x"] for r in state["records"]])
        self.assertEqual(policy.best(state["records"])["objective"], 45)

    def test_search_audit_compares_the_same_model_and_coverage_pool(self):
        payload = config(confirmations=0)
        payload["targetsList"][1]["constraints"] = {"enable": True, "max_side_ratio": 80}
        policy = ColdBO(payload)
        state = policy.new_state()
        for freq in (5.5, 5.4, 5.6):
            policy.observe(state, policy.propose(state), {"Eff": 50, "Freq": freq, "Freq_side_ratio": 1.0}, 1)
        sampler = Mock()
        sampler.random_base2.return_value = np.array([[0.01], [0.08], [0.12]])
        with patch("engine.bo_cold.qmc.Sobol", return_value=sampler):
            selected = policy.propose(state)
            with patch.object(policy, "_directions", return_value=[]):
                coverage = policy.propose(state)
        audit = selected["selection_audit"]
        self.assertEqual(selected["strategy"], "寻找可行点")
        self.assertNotIn("Freq_side_ratio", audit["scoring_constraints"])
        self.assertEqual(audit["coverage_choice"], coverage["selection_audit"]["selected_choice"])
        self.assertTrue(audit["changed_choice"])
        self.assertGreater(audit["selected_choice"]["log_score"], audit["coverage_choice"]["log_score"])
        policy.observe(state, selected, {"Eff": 52, "Freq": 5.8, "Freq_side_ratio": 0.5}, 1)
        next_point = policy.propose(state)
        self.assertEqual(next_point["strategy"], "cEI")
        self.assertIn("Freq_side_ratio", next_point["selection_audit"]["scoring_constraints"])

    def test_explicit_mode_and_stability_are_required_for_objective(self):
        payload = config()
        payload["targetsList"][0]["constraints"] = {"enable": True, "max_fluc": 10}
        payload["targetsList"].append({"name": "Mode", "path": "mode", "extractMethod": "0d_scalar"})
        payload["algo"]["bo"]["modeMetric"] = "Mode"
        policy = ColdBO(payload)
        observation = {"Eff": 50, "Freq": 5.8, "Eff_fluc_rel": 0.08}
        self.assertEqual(policy.assess(observation)["status"], "unavailable")
        self.assertEqual(policy.assess({**observation, "Mode": 0})["status"], "infeasible")
        self.assertIsNone(policy.assess({**observation, "Mode": 1, "Eff_fluc_rel": 0.11})["objective"])
        self.assertTrue(policy.assess({**observation, "Mode": 1})["feasible"])

    def test_online_uses_only_new_labels_and_validation_gates_its_use(self):
        policy = ColdBO(config(kind="BO-ONLINE", search=20))
        state = policy.new_state()
        for x in np.linspace(0, 0.85, 20):
            policy.observe(state, policy._point([x], "sensitivity", "synthetic"), {"Eff": 30 + 40 * x, "Freq": 5.8}, 1)
            if len(state["records"]) < 16:
                self.assertIsNone(policy.train_online(state))
        report = policy.train_online(state)
        self.assertEqual(report["samples"], 20)
        self.assertTrue(report["accepted"], report)
        self.assertEqual(policy.propose(state)["model"], "ANN+GP")
        self.assertIsNone(policy.train_online(state))
        for x, y in zip(np.linspace(0.88, 1, 4), (2, 90, 2, 90)):
            policy.observe(state, policy._point([x], "search", "synthetic"), {"Eff": y, "Freq": 5.8}, 1)
        report = policy.train_online(state)
        self.assertFalse(report["accepted"], report)

    def test_band_probability_preserves_order_far_from_band(self):
        probability = log_interval_probability(np.array([10.0, 11.0]), 0.1, 5.7, 5.9)
        self.assertTrue(np.isfinite(probability).all())
        self.assertGreater(probability[0], probability[1])

    def test_steady_time_fft_ignores_startup_and_measures_competing_peak(self):
        time = np.arange(0, 60, 0.005)
        wave = (np.sin(2 * np.pi * 5.8 * time) + 0.3 * np.sin(2 * np.pi * 6.9 * time)
                + 20 * np.sin(2 * np.pi * 7.7 * time) * (time < 20))
        result = Mock()
        item = result.get_3d().get_result_item.return_value
        item.get_xdata.return_value, item.get_ydata.return_value = time, wave
        frequency, ratio, curve = analyze_time_spectrum(result, "signal", 20, 5.8, 0.1)
        self.assertAlmostEqual(frequency, 5.8, places=3)
        self.assertAlmostEqual(ratio, 0.3, places=2)
        self.assertEqual(len(curve["x"]), len(curve["y"]))


class ColdBOApiTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / "original.cst"
        self.source.write_bytes(b"archive")
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(main, "SessionLocal", self.session))
        stack.enter_context(patch.object(task_bo, "SessionLocal", self.session))
        stack.enter_context(patch("engine.checkpoint_manager.SessionLocal", self.session))
        stack.enter_context(patch.object(task_bo, "ARCHIVE_ROOT", self.folder / "runs"))
        stack.enter_context(patch.dict(main.task_status_flags, clear=True))
        self.cst = Mock()
        stack.enter_context(patch.dict("sys.modules", {"cst.interface": SimpleNamespace(DesignEnvironment=self.cst)}))
        self.run = stack.enter_context(patch.object(task_bo, "run_single_simulation"))

    def launch(self, kind, precision=None):
        payload = config(kind=kind, search=1, confirmations=0)
        payload["algo"]["bo"]["parameterDecimals"] = precision
        payload["cstPath"] = str(self.source)
        response = self.client.post("/api/start_optimization", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["total_gen"], 4)
        return response.json()["task_id"]

    def test_both_api_modes_save_new_samples_and_use_private_copy(self):
        for kind in ("BO-COLD", "BO-ONLINE"):
            with self.subTest(kind=kind):
                self.run.reset_mock()
                self.run.side_effect = [{"Eff": 80, "Freq": 6.9}, {"Eff": 51, "Freq": 5.79,
                                        "Eff_curve": {"x": [20, 21], "y": [50, 52]}},
                                        {"Eff": 52, "Freq": 5.8}, {"Eff": 53, "Freq": 5.81}]
                precision = 2 if kind == "BO-ONLINE" else None
                task_id = self.launch(kind, precision)
                with self.session() as db:
                    rows = db.query(Individual).filter_by(task_id=task_id).order_by(Individual.gen_index).all()
                    self.assertEqual([r.score for r in rows], [None, 51, 52, 53])
                    self.assertEqual(db.query(Waveform).filter_by(task_id=task_id).count(), 1)
                    self.assertEqual(db.get(Task, task_id).status, "completed")
                    self.assertIsNone(db.get(Checkpoint, task_id))
                args = self.run.call_args.args
                self.assertTrue(args[3]["requireFreshResults"])
                self.assertEqual(args[3].get("parameterPrecision"), {"Va": 2} if precision else None)
                self.assertNotEqual(Path(args[4]), self.source)
                self.assertEqual(self.source.read_bytes(), b"archive")
                history = self.client.get(f"/api/get_task_data/{task_id}?include_waveforms=false").json()
                self.assertEqual(history["trend_data"]["Eff"], [None, 51, 52, 53])
                self.assertTrue((self.folder / "runs" / task_id / "summary.json").is_file())

    def test_sensitivity_pause_resumes_at_first_search_point(self):
        payload = config(kind="BO-ONLINE", search=1, confirmations=0)
        payload["cstPath"] = str(self.source)
        payload["algo"]["bo"]["pauseAfterSensitivity"] = True
        self.run.side_effect = [{"Eff": efficiency, "Freq": 5.8} for efficiency in (50, 49, 51, 52)]

        started = self.client.post("/api/start_optimization", json=payload)
        self.assertEqual(started.status_code, 200, started.text)
        task_id = started.json()["task_id"]
        self.assertEqual(self.run.call_count, 3)
        with self.session() as db:
            self.assertEqual(db.get(Task, task_id).status, "stopped")
            state = db.get(Checkpoint, task_id).state_json["bo_state"]
            self.assertIsNone(state["pending"])
            self.assertEqual([r["phase"] for r in state["records"]], ["baseline", "sensitivity", "sensitivity"])
        summary = self.folder / "runs" / task_id / "summary.json"
        first_report = json.loads(summary.read_text(encoding="utf-8"))
        self.assertIn("Va", first_report["sensitivity_per_normalized_range"]["Eff"])

        resumed = self.client.post(f"/api/resume_optimization/{task_id}")
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertEqual(resumed.json()["resume_gen"], 4)
        self.assertEqual(self.run.call_count, 4)
        report = json.loads(summary.read_text(encoding="utf-8"))
        self.assertEqual(report["records"][:3], first_report["records"])
        self.assertEqual(report["records"][3]["phase"], "search")
        audit = report["records"][3]["selection_audit"]
        self.assertIsNotNone(audit["coverage_choice"])
        with self.session() as db:
            individual = db.query(Individual).filter_by(task_id=task_id, gen_index=4).one()
            self.assertEqual(individual.metrics_json["_bo"]["selection_audit"], audit)
        self.assertEqual(report["status"], "completed")

    def test_resume_does_not_repeat_interrupted_attempt_or_lose_its_status(self):
        self.run.side_effect = [InterruptedError("stop"), *[{"Eff": 51, "Freq": 5.8}] * 3]
        task_id = self.launch("BO-ONLINE")
        with self.session() as db:
            self.assertEqual(db.get(Task, task_id).status, "stopped")
            self.assertEqual(db.get(Checkpoint, task_id).gen, 1)
        response = self.client.post(f"/api/resume_optimization/{task_id}")
        self.assertEqual(response.status_code, 200, response.text)
        with self.session() as db:
            rows = db.query(Individual).filter_by(task_id=task_id).order_by(Individual.gen_index).all()
            self.assertEqual([r.gen_index for r in rows], [1, 2, 3, 4])
            self.assertEqual(rows[0].metrics_json["_bo"]["status"], "interrupted")
            self.assertEqual(db.get(Task, task_id).status, "completed")
        self.assertEqual(self.run.call_count, 4)
        submitted = [call.args[1]["Va"] for call in self.run.call_args_list]
        self.assertEqual(len(set(submitted)), 4)


if __name__ == "__main__":
    unittest.main()
