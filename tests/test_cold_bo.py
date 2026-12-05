from contextlib import ExitStack
import copy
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
from engine.bo_cold import ColdBO, gp, log_interval_probability
from engine.cst_wrapper import run_single_simulation
from engine.evaluator import analyze_time_spectrum
from engine import task_bo
from engine.tube_describe import v_bh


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



class HybridStartTests(unittest.TestCase):
    """混合开局（initDesign=hybrid）、可行前先验与 LLM 开局建议点的校验。"""

    @staticmethod
    def variables():
        return [params("anode_cavity_r", 25.5, 29.3, 32.5), params("anode_cavity_angle", 12, 15, 22),
                params("cathode_r", 8, 11, 14), params("slot_angle", 6, 8.5, 14),
                params("slot_z2", 27, 33, 39), params("plug_angle", 13, 17, 22),
                params("Va", 390000, 450000, 610000), params("slot_z1", 15, 15, 15, False),
                params("anode_h", 48, 48, 48, False)]

    def test_hybrid_design_replaces_axial_points_with_spread_and_keeps_joint_probes(self):
        payload = config(parameters=self.variables(), search=28)
        payload["algo"]["bo"].update(initDesign="hybrid", hybridRandom=10, centeredSlot=True, parameterDecimals=2)
        policy = ColdBO(payload)
        self.assertEqual(policy.max_calls, 46)
        initial = policy.initial
        self.assertEqual(len(initial), 15)
        self.assertEqual(len([p for p in initial if "pair" in p]), 4)
        self.assertFalse(any("axis" in p for p in initial))
        self.assertEqual(len([p for p in initial if p["label"] == "铺开"]), 10)
        for p in initial:
            actual = policy.physical(p["x"])
            self.assertEqual(actual["slot_z1"] + actual["slot_z2"], 48)
            self.assertTrue(all(0 <= v <= 1 for v in p["x"]))
        self.assertEqual([p["x"] for p in initial], [p["x"] for p in ColdBO(payload).initial])
        payload["algo"]["bo"]["initDesign"] = "grid"
        with self.assertRaisesRegex(ValueError, "初始设计"):
            ColdBO(payload)

    def test_warm_points_replace_spread_points_and_ignore_duplicates(self):
        payload = config(parameters=self.variables(), search=28)
        payload["algo"]["bo"].update(initDesign="hybrid", hybridRandom=10, parameterDecimals=2)
        policy = ColdBO(payload)
        policy.warm_points = [[0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8], list(policy.anchor), [1.5, 0, 0, 0, 0, 0, 0]]
        initial = policy.initial
        offered = [p for p in initial if p["label"] == "开局建议"]
        self.assertEqual(len(offered), 2)          # 与基准点重复的那条被换成铺开点
        self.assertEqual(offered[0]["x"], [0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8])
        self.assertEqual(offered[1]["x"][0], 1.0)  # 越界的建议被夹回框内
        self.assertEqual(len([p for p in initial if p["label"] == "铺开"]), 8)

    def test_stage_a_prior_penalises_candidates_below_the_floor_only_before_a_feasible_point(self):
        payload = config(parameters=[params("Va", 390000, 450000, 610000)], search=3)
        payload["algo"]["bo"]["stageAPriors"] = [{"name": "Va", "below": 0.5, "multiplier": 0.1}]
        policy = ColdBO(payload)
        pool = np.array([[0.2], [0.6], [0.9]])
        np.testing.assert_allclose(policy._stage_a_adjustment(pool, False), [np.log(0.1), 0.0, 0.0])
        np.testing.assert_allclose(policy._stage_a_adjustment(pool, True), [0.0, 0.0, 0.0])
        picked = []
        for seed in range(1, 9):
            payload["algo"]["bo"]["seed"] = seed
            policy = ColdBO(payload)
            state = policy.new_state()
            for point in policy.initial:
                policy.observe(state, point, {"Eff": 10.0, "Freq": 5.3}, 1.0)
            self.assertFalse(any(r["feasible"] for r in state["records"]))
            picked.append(policy.propose(state)["x"][0])
        self.assertTrue(all(x >= 0.5 for x in picked))
        payload["algo"]["bo"]["stageAPriors"] = [{"name": "missing", "below": 0.5, "multiplier": 0.1}]
        with self.assertRaisesRegex(ValueError, "先验"):
            ColdBO(payload)

    def test_warm_designs_are_validated_before_use(self):
        from engine import llm_hooks
        payload = config(parameters=self.variables(), search=28)
        payload["algo"]["bo"].update(initDesign="hybrid", parameterDecimals=2)
        policy = ColdBO(payload)
        good = {name: policy.physical(policy.anchor)[name] for name in policy.names}
        answer = {"designs": [
            {"params": {**good, "anode_cavity_r": 27.0}},
            {"params": {k: v for k, v in good.items() if k != "Va"}},   # 缺变量
            {"params": {**good, "Va": 700000}},                          # 越界
            {"params": {**good, "Va": "高"}},                            # 非数值
            {"params": {**good, "anode_cavity_r": 27.0}},                # 重复
            {"params": good},                                            # 与基准点重复
        ]}
        points = llm_hooks.parse_warm_designs(policy, answer)
        self.assertEqual(len(points), 1)
        self.assertEqual(policy.physical(points[0])["anode_cavity_r"], 27.0)
        self.assertEqual(llm_hooks.parse_warm_designs(policy, None), [])


class TargetPullAndTubeTests(unittest.TestCase):
    """带内靠近偏好（targetPull）与建模历史树管型描述。"""

    @staticmethod
    def trajectory(weight, seed):
        """频率随变量线性上升（带 5.7–5.9 对应归一化坐标 0.2–0.6，中心在 0.4），主目标随变量下降：
        主目标把搜索往低频带边拉。返回搜索阶段每个选中点的 GP 预测频率。"""
        payload = config(parameters=[params("len", 1, 5, 10)], search=8, confirmations=0)
        payload["algo"]["bo"]["seed"] = seed
        if weight:
            payload["algo"]["bo"]["targetPull"] = {"weight": weight}
        policy = ColdBO(payload)
        state = policy.new_state()
        predicted = []
        while True:
            proposal = policy.propose(state)
            if proposal is None:
                return predicted
            choice = (proposal.get("selection_audit") or {}).get("selected_choice") or {}
            if choice.get("predicted_frequency") is not None:
                predicted.append(choice["predicted_frequency"])
            x = proposal["x"][0]
            policy.observe(state, proposal, {"Eff": 10.0 - 2.0 * x, "Freq": 5.6 + 0.5 * x}, 1.0)

    def test_target_pull_scores_closeness_to_the_band_center_and_stops_at_the_edge(self):
        payload = config()
        payload["algo"]["bo"]["targetPull"] = {"weight": 0.5}
        policy = ColdBO(payload)
        self.assertEqual(list(policy.target_pulls), ["Freq"])
        np.testing.assert_allclose(policy.target_pulls["Freq"], [5.8, 0.1])
        np.testing.assert_allclose(policy._target_pull("Freq", np.array([5.8, 5.85, 5.9, 5.95])),
                                   [0.0, -0.125, -0.5, -0.5])
        payload["algo"]["bo"]["targetPull"] = {"weight": 1.0, "scale": 0.5}
        np.testing.assert_allclose(ColdBO(payload)._target_pull("Freq", np.array([5.85])), [-1.0])
        self.assertEqual(ColdBO(config()).target_pulls, {})
        for bad in ({"weight": 0}, {"weight": 1.5}, {"weight": 0.5, "scale": 0}, "strong", {"scale": 1.0}):
            payload["algo"]["bo"]["targetPull"] = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "靠近偏好"):
                ColdBO(payload)

    def test_target_pull_pulls_the_search_back_toward_the_center_inside_the_band(self):
        plain = [f for seed in range(1, 9) for f in self.trajectory(None, seed)]
        pulled = [f for seed in range(1, 9) for f in self.trajectory(1.0, seed)]
        self.assertEqual((len(plain), len(pulled)), (64, 64))
        self.assertGreater(np.mean(pulled), np.mean(plain))
        self.assertLess(np.mean(np.abs(np.array(pulled) - 5.8)), np.mean(np.abs(np.array(plain) - 5.8)))

    def test_model_history_text_keeps_geometry_and_drops_noise(self):
        from engine import llm_hooks
        anode = {"caption": "define cylinder: component1:anode",
                 "code": ["With Cylinder ", '     .Name "anode" ', '     .OuterRadius "anode_out_r"', "End With"]}
        history = [{"caption": "StoreParameter", "code": ['StoreParameter("anode_out_r", "30")']},
                   {"caption": "new component: component1", "code": ['Component.New "component1"']}, anode,
                   {"caption": "define monitor: e-field", "code": ["With Monitor", "End With"]}, dict(anode),
                   {"caption": "pick edge", "code": ['Pick.PickEdgeFromId "component2:endcap", "2"']}]
        parameters = {"parameters": [{"name": "anode_out_r", "value": "33.799999999", "descr": "阳极腔半径"},
                                     {"name": "Bz", "value": "0.54", "descr": "外加磁场"},
                                     {"name": "anode_h", "value": "80", "descr": "阳极长度"}]}
        with TemporaryDirectory() as folder:
            tube = Path(folder) / "tube"                      # 工程目录与 .cst 文件同名并列
            (tube / "Model" / "3D").mkdir(parents=True)
            (tube / "Model" / "Parameters.json").write_text(json.dumps(parameters), encoding="utf-8")
            (Path(folder) / "tube.cst").write_text("", encoding="utf-8")
            self.assertEqual(llm_hooks.model_history_text(tube), "")             # 缺历史文件
            (tube / "Model" / "3D" / "ModelHistory.json").write_text(
                json.dumps({"history": history}), encoding="utf-8")
            variables = [params("anode_out_r", 30, 33.8, 40), params("Bz", 0.54, 0.54, 0.54, False)]
            policy = ColdBO(config(parameters=variables))
            text = llm_hooks.model_history_text(folder + "/tube.cst", policy)    # 配置里的 cstPath 指向文件
            self.assertEqual(text, llm_hooks.model_history_text(tube, policy))
            self.assertEqual(llm_hooks.model_history_text(folder + "/missing.cst"), "")
        self.assertIn("anode_out_r = 33.8 阳极腔半径 [优化变量 30–40]", text)
        self.assertIn("Bz = 0.54 外加磁场 [固定]", text)
        self.assertIn("anode_h = 80 阳极长度 [固定]", text)                     # 任务里没列的参数按固定处理
        self.assertEqual(text.count('.OuterRadius "anode_out_r"'), 1)          # 重复条目只留一条
        self.assertIn('Component.New "component1"', text)
        for dropped in ("StoreParameter", "Pick.", "Monitor"):
            self.assertNotIn(dropped, text)

    def test_warm_start_prompt_carries_the_tube_description_and_the_pull_note(self):
        from engine import llm_hooks
        prompt = llm_hooks.warm_start_prompt(ColdBO(config()), {"tube": "TUBE-TEXT"})
        self.assertIn("## 管型\nTUBE-TEXT", prompt)                                     # 标题不再写“建模历史树”，内容是几何级描述
        self.assertNotIn("本工程的 CST 建模历史树", prompt)
        self.assertIn("TUBE-TEXT", prompt)
        payload = config()
        payload["algo"]["bo"]["targetPull"] = {"weight": 0.5}
        prompt = llm_hooks.warm_start_prompt(ColdBO(payload), {})
        self.assertIn("- Freq: [5.7, 5.9]（带内越接近 5.8 越好）", prompt)


class HybridKitTests(unittest.TestCase):
    """三件套在引擎里的开关：归档轴向斜率回退、方向表、B-H 推导、开局提示词的拼接。"""

    def test_archived_slopes_fill_in_when_the_hybrid_layout_has_no_axial_points(self):
        payload = config(parameters=[params("len", 1, 5, 10)], search=3)
        payload["algo"]["bo"]["initDesign"] = "hybrid"
        policy = ColdBO(payload)
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"Eff": 10.0, "Freq": 5.8}, 1.0)
        self.assertEqual(policy._sensitivities(state["records"], "Eff")[1], [])       # 混合开局没有轴向点
        self.assertIsNone(policy._kernel_prior(state["records"]))
        policy.archived_slopes = {"Eff": {"len": -2.0}}                               # 物理单位：每 mm
        grad, known = policy._sensitivities(state["records"], "Eff")
        self.assertEqual(known, ["len"])
        self.assertAlmostEqual(grad[0], -2.0 * policy.width[0])                      # 换成当前的归一化坐标
        self.assertIsNotNone(policy._kernel_prior(state["records"]))
        self.assertEqual(ColdBO(payload).archived_slopes, {})                         # 默认为空

    def test_direction_table_gives_arrows_only(self):
        from engine import archived_slopes
        payload = config(parameters=[params("len", 1, 5, 10), params("Va", 400000, 500000, 600000)])
        policy = ColdBO(payload)
        slopes = {"task": "sim_x", "names": ["len", "Va"], "n_axis": 4,
                  "slopes": {"Eff": {"len": -80.0, "Va": -0.5}, "Freq": {"len": -0.4, "Va": 0.0}}}
        text = archived_slopes.direction_table_text(slopes, policy)
        self.assertIn("| len | — | ↓ | ↓ |", text)                                      # 没给实测范围时留空
        self.assertIn("| Va | — | ≈0 | ≈0 |", text)                                     # 相对最强变量不到 5% 记为 ≈0
        self.assertNotIn("80", text.replace("sim_x", ""))
        slopes["ranges"] = {"len": (1.0, 10.0), "Va": (400000.0, 600000.0)}
        text = archived_slopes.direction_table_text(slopes, policy)
        self.assertIn("| len | 1–10 | ≈0 | ↓ |", text)                                   # 实测范围随方向一起给
        self.assertIn("| Va | 4e+05–6e+05 | ↓ | ≈0 |", text)                             # 有范围时 ≈0 按步长效应判：这个假例子 Va 的效率效应按半步长算远大于 len
        self.assertEqual(archived_slopes.direction_table_text({"task": "t", "names": [], "n_axis": 0, "slopes": {}}, policy), "")

    def test_arrow_significance_uses_step_not_physical_units(self):
        """真机上的错误：Va 的功率斜率是 2e-5 GW/V（单位小），按物理斜率比被记成 ≈0；按步长效应它是最强的一个。"""
        from engine import archived_slopes
        payload = config(parameters=[params("cathode_r", 10, 11, 12), params("Va", 400000, 500000, 600000)])
        policy = ColdBO(payload)
        slopes = {"task": "sim_x", "names": ["cathode_r", "Va"], "n_axis": 4,
                  "slopes": {"Eff": {"cathode_r": -80.0, "Va": 0.0}, "Freq": {"cathode_r": -0.0625, "Va": 2.0e-5}},
                  "ranges": {"cathode_r": (10.8, 11.2), "Va": (492000.0, 508000.0)}}
        text = archived_slopes.direction_table_text(slopes, policy)
        self.assertIn("| Va | 4.92e+05–5.08e+05 | ≈0 | ↑ |", text)                      # Va ×8 kV 的效应 0.16，比 cathode ×0.2 mm 的 0.0125 大
        self.assertIn("| cathode_r | 10.8–11.2 | ↓ | ↓ |", text)

    def test_direction_table_flags_a_source_task_with_different_fixed_parameters(self):
        """真机上的情况：方向表来源任务 sim_908fb5b4e621 的 anode_h / slot_z1 / coaxial_in_r 与当前任务不同，表里要说明。"""
        from engine import archived_slopes
        fixed = [params("Bz", 0.5, 0.54, 0.6, opt=False)]
        source = ColdBO(config(parameters=[params("len", 1, 5, 10), *fixed, params("h", 48, 50, 52, opt=False)]))
        current = ColdBO(config(parameters=[params("len", 1, 5, 10), *fixed, params("h", 48, 48, 52, opt=False)]))
        self.assertEqual(archived_slopes._fixed_diff(source, current), {"h": (50.0, 48.0)})   # 只报不同的项
        slopes = {"task": "sim_x", "names": ["len"], "n_axis": 2, "slopes": {"Freq": {"len": -0.4}},
                  "fixed_diff": {"h": (50.0, 48.0)}}
        self.assertIn("来源任务的固定参数与当前任务不同——h 50（当前 48）", archived_slopes.direction_table_text(slopes, current))
        slopes["fixed_diff"] = {}
        self.assertNotIn("固定参数与当前任务不同", archived_slopes.direction_table_text(slopes, current))

    def test_measured_ranges_come_from_the_axis_records(self):
        from engine import archived_slopes
        payload = config(parameters=[params("len", 1, 5, 10), params("Va", 400000, 500000, 600000)])
        policy = ColdBO(payload)
        records = [{"x": [0.5, 0.5], "axis": None}, {"x": [0.4, 0.5], "axis": 0}, {"x": [0.7, 0.5], "axis": 0}, {"x": [0.5, 0.8], "axis": 1}]
        self.assertEqual(archived_slopes.measured_ranges(policy, records), {"len": (4.6, 7.3), "Va": (500000.0, 560000.0)})  # 含基准点

    def test_bh_threshold_matches_the_hand_calculation(self):
        from engine import tube_describe
        self.assertAlmostEqual(tube_describe.v_bh(2.45, 15.9187, 8.3691, 0.35, 3), 145.3, places=0)
        self.assertAlmostEqual(tube_describe.v_bh(5.7875, 21.0, 11.0, 0.54, 6), 475.3, places=0)
        text = tube_describe.bh_derivation_text({"r_tip": 15.9187, "cathode_r": 8.3691, "n": 6}, 2.45, 0.35)
        self.assertIn("π 模（n = 3）145 kV", text)
        self.assertIn("相邻模式（n = 2）202 kV", text)
        self.assertEqual(tube_describe.bh_derivation_text({"r_tip": 15.9, "n": 6}, 2.45, 0.35), "")

    def test_sigma_range_from_the_handbook(self):
        from engine import tube_describe
        text = tube_describe.sigma_text({"r_tip": 21.0, "cathode_r": 11.0, "n": 12})
        self.assertIn("N = 12 的实际管子在 0.50–0.58", text)
        self.assertIn("对应阴极半径 10.5–12.2 mm", text)                                 # 手册范围换算成本管的阴极半径
        self.assertIn("基准点 σ = 0.52", text)
        self.assertIn("不要把阴极推出范围", text)
        text6 = tube_describe.sigma_text({"r_tip": 15.9187, "cathode_r": 8.3691, "n": 6})
        self.assertIn("没有 N = 6", text6)                                                # 表里没有的腔数如实说明
        self.assertIn("基准点 σ = 0.53", text6)
        self.assertEqual(tube_describe.sigma_text({"r_tip": 21.0, "n": 12}), "")
        self.assertIn("阴-阳极直径比", tube_describe.bh_derivation_text({"r_tip": 21.0, "cathode_r": 11.0, "n": 12}, 5.8, 0.54))

    def test_warm_start_prompt_carries_directions_spread_rule_and_effort(self):
        from engine import llm_hooks
        policy = ColdBO(config())
        prompt = llm_hooks.warm_start_prompt(policy, {"directions": "## 灵敏度方向（测试）", "tube": "TUBE"})
        self.assertLess(prompt.index("## 管型"), prompt.index("## 灵敏度方向（测试）"))
        self.assertIn("8. 除保险设计外，其余设计要分布在至少两个明显不同的区域", prompt)
        self.assertNotIn("阴极半径或阳极内半径差别明显", prompt)                            # 这句曾让每次抽样都出一个小阴极设计
        self.assertIn("实测范围内有效", prompt)
        self.assertIn("\"expected_freq\"", prompt)
        seen = {}
        advisor = SimpleNamespace(available=True, ask=lambda *a, **k: seen.update(k) or {"text": "{}", "json": {}})
        llm_hooks.run_warm_start(policy, advisor, {"effort": "high", "maxTokens": 65536})
        self.assertEqual(seen["effort"], "high")
        self.assertEqual(seen["max_tokens"], 65536)

    def test_warm_start_defaults_are_the_validated_setting(self):
        """三根管的开局设计都是 思考开启 + high + 64k + 1500 s 跑出来的，引擎默认值必须是这一组（12-03 定档）。"""
        from engine import llm_hooks
        seen = {}
        advisor = SimpleNamespace(available=True, ask=lambda *a, **k: seen.update(k) or {"text": "{}", "json": {}})
        llm_hooks.run_warm_start(ColdBO(config()), advisor, None)
        self.assertEqual((seen["thinking"], seen["effort"], seen["max_tokens"], seen["timeout"]),
                         ("enabled", "high", 65536, 1500))


class WarmStartRobustnessTests(unittest.TestCase):
    """真实运行路径上的几处防护：单位差三个量级、续跑沿用建议点、模型留痕、基准点实测的自动查找。"""

    def test_design_with_kilovolts_is_rescaled_not_dropped(self):
        from engine import llm_hooks
        policy = ColdBO(config(parameters=[params("Va", 400000, 500000, 600000), params("r", 20, 25, 30)]))
        designs = {"designs": [{"params": {"Va": 480, "r": 22}}, {"params": {"Va": 50, "r": 22}}, {"params": {"Va": 4.8e5, "r": 22}}]}
        points = llm_hooks.parse_warm_designs(policy, designs)
        self.assertEqual(len(points), 1)                                               # 480 kV 和 4.8e5 V 是同一个点，50 不在框内
        self.assertAlmostEqual(points[0][0], (480000 - 400000) / 200000)

    def test_warm_points_survive_a_resume(self):
        payload = config()
        payload["algo"]["bo"]["initDesign"] = "hybrid"
        policy = ColdBO(payload)
        state = ColdBO.new_state()
        state["warm_points"] = [[0.8], [0.2]]
        policy.warm_points = [list(x) for x in state.get("warm_points") or []]  # task_bo 续跑时这么做
        self.assertEqual(policy.initial[1]["x"], [0.8])                                 # 不再调 LLM 也拿到同一份初始列表
        self.assertEqual(policy.initial[2]["x"], [0.2])
        self.assertEqual(policy.initial[1]["label"], "开局建议")

    def test_run_warm_start_reports_the_model_that_answered(self):
        from engine import llm_hooks
        policy = ColdBO(config())
        answer = {"text": "{}", "json": {"designs": [{"params": {"Va": 480000}, "expected_eff": 50, "reason": "r"}]},
                  "meta": {"model": "glm-5.3-flash", "fell_back": True}}
        info = {}
        advisor = SimpleNamespace(available=True, ask=lambda *a, **k: answer)
        points = llm_hooks.run_warm_start(policy, advisor, {"effort": "high"}, info)
        self.assertEqual(len(points), 1)
        self.assertEqual(info["model"], "glm-5.3-flash")
        self.assertTrue(info["fell_back"])
        self.assertEqual(info["designs"][0]["expected_eff"], 50)
        self.assertGreater(info["prompt_chars"], 100)

    def test_anchor_context_is_one_complete_point(self):
        from engine import archived_slopes, llm_hooks
        policy = ColdBO(config())
        metrics = {"Eff": 58.0, "Eff_fluc_rel": 0.158, "Freq": 5.325, "Freq_side_ratio": 0.02, "P": 2.0, "P_fluc_rel": 0.13}
        text = llm_hooks.anchor_context_text(policy, {"task": "sim_old", "metrics": metrics, "physical": {"Va": 450000.0}})
        self.assertIn("来自先前的任务 sim_old", text)
        self.assertIn("Eff 相对波动 0.158", text)
        self.assertIn("Freq 5.325（在带外，要求 5.7–5.9）", text)                      # 频率的带就是任务的约束
        self.assertIn("Freq 杂模比 0.02", text)
        self.assertIn("参数 Va 450 kV", text)
        self.assertIn("本管没有别的实测信息", text)
        self.assertIsNone(archived_slopes.find_anchor_record(policy, "no_such_project.cst"))  # 找不到就返回 None，不抛


class InrunProposalTests(unittest.TestCase):
    """优化过程中的三件套提议和影子评估的裁判记录。"""

    def _to_search(self, policy, state):
        while len(state["records"]) < len(policy.initial):
            policy.observe(state, policy.propose(state), {"Eff": 50, "Freq": 5.8, "Eff_fluc_rel": 0.1}, 1)

    def test_judge_reports_how_the_gp_saw_each_extra_candidate(self):
        import numpy as np
        policy = ColdBO(config())
        state = ColdBO.new_state()
        self._to_search(policy, state)
        judge = []
        proposal = policy.propose(state, [np.array([0.3]), state["records"][0]["x"]], judge)   # 第二个与已评估点撞车
        self.assertEqual(proposal["phase"], "search")
        self.assertEqual(len(judge), 2)
        self.assertTrue(judge[1]["duplicate"])
        for key in ("log_score", "log_feasible", "feasible_prob", "predicted_frequency", "frequency_sd",
                    "predicted_objective", "ei", "rank", "pool", "strategy", "selected_label", "llm_selected", "best_objective"):
            self.assertIn(key, judge[0])
        self.assertLessEqual(judge[0]["rank"], judge[0]["pool"])

    def test_working_ratio_uses_pi_mode_and_measured_frequency(self):
        from engine import llm_hooks, tube_describe
        policy = ColdBO(config(parameters=[params("Va", 400000, 500000, 600000), params("cathode_r", 10, 11, 12)]))
        bh = {"r_a": 21.0, "n": 12, "b": 0.54, "eff": "Eff"}                      # n 是腔数，π 模用 N/2
        ratio, alive = llm_hooks.working_ratio(policy, {"x": [(475000 - 400000) / 200000, 0.5], "metrics": {"Eff": 52.0, "Freq": 5.7875}}, bh)
        self.assertTrue(alive)
        self.assertAlmostEqual(ratio, 475.0 / 475.3, places=2)                     # 基准几何下 π 模阈值 475 kV
        ratio, alive = llm_hooks.working_ratio(policy, {"x": [0.5, 0.5], "metrics": {"Eff": 0.5, "Freq": 6.0}}, bh)
        self.assertFalse(alive)                                                    # 没起振的按目标中心频率算
        self.assertAlmostEqual(ratio, 500.0 / tube_describe.v_bh(5.8, 21, 11, 0.54, 6), places=4)
        self.assertEqual(llm_hooks.working_ratio(policy, {"x": [0.5, 0.5], "metrics": {}}, {}), (None, False))

    def test_working_ratio_uses_the_points_own_bz_and_anode_radius_when_they_are_variables(self):
        """C_260515（10 腔）的 Bz 和 anode_in_r 都是优化变量：固定参数里没有 Bz，原来阈值按 B = 0 算。"""
        from engine import llm_hooks, tube_describe
        policy = ColdBO(config(parameters=[params("Va", 350000, 450000, 500000), params("anode_in_r", 20, 22.5, 25), params("Bz", 0.28, 0.32, 0.38)]))
        bh = {"r_a": 22.5, "r_a_var": "anode_in_r", "n": 10, "b": 0.32, "eff": "Eff", "r_c": 9.5}
        x = [0.5, (21.0 - 20) / 5, (0.36 - 0.28) / 0.1]                                      # 425 kV、r_a 21、Bz 0.36
        record = {"x": x, "metrics": {"Eff": 50.0, "Freq": 5.8}}
        ratio, alive = llm_hooks.working_ratio(policy, record, bh)
        self.assertTrue(alive)
        self.assertAlmostEqual(ratio, 425.0 / tube_describe.v_bh(5.8, 21.0, 9.5, 0.36, 5), places=4)    # 用该点自己的 r_a 和 Bz
        ratio_fixed, _ = llm_hooks.working_ratio(policy, record, {"r_a": 22.5, "n": 10, "b": 0.32, "eff": "Eff", "r_c": 9.5})
        self.assertAlmostEqual(ratio_fixed, 425.0 / tube_describe.v_bh(5.8, 22.5, 9.5, 0.36, 5), places=4)   # 没给 r_a_var 时 r_a 用 bh 的值，Bz 仍是该点自己的
        self.assertEqual(llm_hooks.working_ratio(policy, record, {"r_a": 22.5, "n": 10, "b": 0.32, "eff": "Eff"}), (None, False))   # 阴极固定又没给 r_c：算不了

    def test_tube_description_survives_solids_without_parsed_geometry(self):
        """C_260515 的 solid5 轮廓点求不出来，原来在列“其余部件”时抛 ValueError。"""
        from engine import tube_describe
        empty = tube_describe.Solid("component1:solid5", "component1", "PEC", [tube_describe.Cell("sector", poly=[], a0=0.0, a1=1.0)])
        self.assertIsNone(empty.extent())
        self.assertIn("无法从建模历史算出尺寸", tube_describe.describe_shape(empty))
        whole = tube_describe.Solid("component1:anode", "component1", "PEC", [tube_describe.Cell("cyl", ri=20.0, ro=30.0, z0=0.0, z1=40.0)])
        model = tube_describe.Model({"a": whole, "b": empty})
        self.assertEqual((model.rmax, model.zmin, model.zmax), (30.0, 0.0, 40.0))
        info = {"r_tip": 21.57, "r_tip_expr": "anode_in_r", "r_tip_variable": True, "n": 10, "cathode_r": 9.5}
        text = tube_describe.bh_derivation_text(info, 5.9, 0.32, variable_b=True)
        self.assertIn("Bz 是优化变量", text)
        self.assertIn("参数 anode_in_r 的基准值", text)
        self.assertIn("随 r_a、r_c、Bz 变化", text)
        self.assertNotIn("Bz 是优化变量", tube_describe.bh_derivation_text(info, 5.9, 0.32))
        fixed = dict(info, cathode_variable=False)                                                 # 阴极固定（C_260515）：σ 一段不要让 LLM 去凑手册范围
        self.assertIn("阴极在本任务里是固定的", tube_describe.sigma_text(fixed))
        self.assertIn("不要把阴极推出范围", tube_describe.sigma_text(dict(info, cathode_variable=True)))

    def test_direction_table_labels_regression_tables_differently(self):
        """没有轴向实验的管子（C_260515）：方向来自归档点的局部回归，表头不能写成轴向扰动记录。"""
        from engine import archived_slopes
        policy = ColdBO(config(parameters=[params("len", 1, 5, 10)]))
        slopes = {"task": "归档局部回归", "method": "regression", "names": ["len"], "n_axis": 76,
                  "slopes": {"Freq": {"len": -0.4}}, "ranges": {"len": (2.0, 8.0)}}
        text = archived_slopes.direction_table_text(slopes, policy)
        self.assertIn("76 个点的加权局部回归", text)
        self.assertNotIn("轴向扰动记录", text)

    def test_inrun_prompt_carries_table_tube_directions_and_three_roles(self):
        from engine import llm_hooks
        policy = ColdBO(config(parameters=[params("Va", 400000, 500000, 600000), params("cathode_r", 10, 11, 12)]))
        state = ColdBO.new_state()
        state["records"] = [{"x": [(475000 - 400000) / 200000, 0.5], "index": 1, "status": "feasible", "objective": 1.4, "feasible": True,
                             "constraints": {"Eff_fluc_rel": 0.1, "Freq": 5.7875, "Eff_fluc_abs": 3.0},
                             "metrics": {"Eff": 52.0, "Freq": 5.7875, "Eff_fluc_rel": 0.1, "Eff_fluc_abs": 3.0}}]
        prompt = llm_hooks.inrun_prompt(policy, state, {"tube": "TUBE", "directions": "DIRECTIONS", "bh": {"r_a": 21.0, "n": 12, "b": 0.54, "eff": "Eff"}})
        self.assertIn("## 管型\nTUBE", prompt)
        self.assertIn("DIRECTIONS", prompt)
        self.assertIn("#1 [feasible] 主目标 1.4；", prompt)
        self.assertIn("工作比 1.00；", prompt)
        self.assertNotIn("波动 3.0", prompt)                                       # 绝对波动不进表，只给相对波动
        self.assertIn("improve|unblock|repair|explore", prompt)       # 角色枚举（拉进带只在开着挑战者、搜索停滞时才会被执行）
        self.assertIn("\"expected_freq\"", prompt)
        self.assertIn("当前最优可行点: #1", prompt)

    def test_parse_inrun_candidates_keeps_raw_items(self):
        from engine import llm_hooks
        policy = ColdBO(config())
        out = llm_hooks.parse_inrun_candidates(policy, {"candidates": [
            {"role": "improve", "params": {"Va": 480000}, "expected_eff": 50},
            {"role": "repair", "params": {"Va": 480000}, "expected_eff": 51},      # 落点重复
            {"role": "explore", "params": {"Va": 50}, "expected_eff": 51}]})       # 越界
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][1]["role"], "improve")
        self.assertAlmostEqual(out[0][0][0], 0.4)


class TubeArchiveTests(unittest.TestCase):
    """本管归档给三件套的两样东西：工作比窗口文本、归档回归方向表（12-03 定稿，不依赖轴向实验）。"""

    def _policy(self):
        return ColdBO(config(parameters=[params("Va", 350000, 450000, 500000), params("anode_in_r", 20, 22.5, 25),
                                        params("Bz", 0.28, 0.32, 0.38), params("anode_h", 35, 41, 47)]))

    def test_working_ratio_uses_each_design_own_field_and_anode_radius(self):
        from engine import tube_archive, tube_describe
        policy, info = self._policy(), {"r_tip": 22.5, "r_tip_expr": "anode_in_r", "n": 10, "cathode_r": 9.5, "cathode_variable": False}
        full = {"Va": 450000.0, "anode_in_r": 21.0, "Bz": 0.36, "cathode_r": 9.5}
        self.assertAlmostEqual(tube_archive.wr_of(full, 5.8, info, policy), 450.0 / tube_describe.v_bh(5.8, 21.0, 9.5, 0.36, 5), places=4)
        self.assertAlmostEqual(tube_archive.wr_of(full, None, info, policy), 450.0 / tube_describe.v_bh(5.8, 21.0, 9.5, 0.36, 5), places=4)   # 死点按设计自己的 r_a、目标频率
        fixed = {"r_tip": 21.0, "r_tip_expr": "anode_inner_r", "n": 12, "cathode_r": 11.0, "cathode_variable": True}
        self.assertAlmostEqual(tube_archive.wr_of({"Va": 475000.0, "cathode_r": 11.0, "Bz": 0.54}, 5.7875, fixed, policy), 475.0 / tube_describe.v_bh(5.7875, 21.0, 11.0, 0.54, 6), places=4)
        self.assertIsNone(tube_archive.wr_of({"Va": 450000.0}, 5.8, {}, policy))

    def test_units_are_normalised_per_task_and_rubbish_dropped(self):
        from engine import tube_archive
        rows = tube_archive._normalise([{"eff": 0.45, "pw": 891.0}, {"eff": 0.02, "pw": 30.0}, {"eff": 0.0, "pw": 0.0}])
        self.assertEqual([r["eff"] for r in rows], [45.0, 2.0, 0.0])                    # 小数 → 百分数
        self.assertAlmostEqual(rows[0]["pw"], 0.891)                                        # MW → GW（起振者功率中位 > 50）
        rows = tube_archive._normalise([{"eff": 52.0, "pw": 1.43}, {"eff": 0.3, "pw": 0.01}])
        self.assertEqual((rows[0]["eff"], rows[0]["pw"]), (52.0, 1.43))                   # 已经是百分数、GW 的不动

    def test_window_text_highlights_the_peak_bin_and_falls_back_to_cross_tube(self):
        from engine import tube_archive
        pts = []
        for wr, eff in ((0.8, 0.0), (0.95, 30.0), (0.95, 40.0), (1.05, 50.0), (1.05, 55.0), (1.15, 20.0), (1.4, 0.0)):
            pts.append({"wr": wr, "eff": eff, "pw": 0.5 if eff >= 5 else None, "alive": eff >= 5, "stable": eff >= 5, "f": 5.8})
        text = tube_archive.window_text(tube_archive._bin_stats(pts, (5.6, 6.0)), "本管归档 7 个点")
        self.assertIn("效率峰值在 1–1.1（52%）", text)
        self.assertIn("1–1.1：2 个点里起振 100%", text)
        self.assertIn("来自别的管子", tube_archive.CROSS_TUBE_TEXT)                       # 没有归档时的跨管统计也在
        self.assertIn("12 腔 C 波段（500 点）", tube_archive.CROSS_TUBE_TEXT)
        policy = self._policy()
        self.assertEqual(tube_archive.working_ratio_window_text(policy, "Z:/nope/none.cst", {"n": 10, "cathode_r": 9.5, "r_tip": 22.5}),
                         tube_archive.CROSS_TUBE_TEXT)                                      # 读不到本管归档 → 跨管统计，不抛异常

    def test_regression_table_comes_from_the_archive_near_the_baseline(self):
        from engine import tube_archive, archived_slopes
        policy = self._policy()
        x0 = policy.anchor
        rng = np.random.default_rng(1)
        pts = []
        for _ in range(120):                                    # 基线附近的点：频率随 anode_in_r 线性下降，效率随 Bz 上升
            x = np.clip(x0 + rng.normal(0, 0.08, size=4), 0, 1)
            full = policy.physical(x)
            pts.append({"p": full, "x": x.tolist(), "eff": 30 + 100 * (full["Bz"] - 0.32), "pw": 0.5, "f": 6.5 - 0.2 * full["anode_in_r"],
                        "fluc": 0.01, "alive": True, "stable": True, "wr": 1.05})
        far = [{"p": policy.physical([0.1, 0.1, 0.1, 0.1]), "x": [0.1] * 4, "eff": 0.0, "pw": None, "f": 9.0, "alive": False, "stable": False, "wr": 0.5}
               for _ in range(80)]                               # 远处的死点不该把方向带偏
        original = tube_archive.load_points
        original_tasks = archived_slopes.matching_tasks
        tube_archive.load_points = lambda *a, **k: pts + far
        archived_slopes.matching_tasks = lambda *a, **k: []
        try:
            slopes = tube_archive.regression_slopes(policy, "X.cst", {"n": 10, "cathode_r": 9.5, "r_tip": 22.5})
        finally:
            tube_archive.load_points = original
            archived_slopes.matching_tasks = original_tasks
        self.assertEqual(slopes["method"], "regression")
        self.assertLess(slopes["slopes"]["Freq"]["anode_in_r"], 0)                         # 阳极内半径加大 → 频率下降
        self.assertGreater(slopes["slopes"]["Eff"]["Bz"], 0)                               # 磁场加大 → 效率上升
        text = archived_slopes.direction_table_text(slopes, policy, "本管归档点")
        self.assertIn("加权局部回归", text)
        self.assertIn("| anode_in_r |", text)

    def test_start_failure_is_told_apart_from_solver_failure(self):
        from engine.task_bo import _start_failure
        self.assertTrue(_start_failure("An error occurred while trying to execute start_solver:\nSimulation could not be started. Unknown error."))
        self.assertTrue(_start_failure("Simulation already running."))
        self.assertTrue(_start_failure("CST 求解器仍在运行且 120s 内未退出, 拒绝写入参数(防竞态)"))
        self.assertFalse(_start_failure("Terminated on unknown error"))
        self.assertFalse(_start_failure(None))


class FirewallTests(unittest.TestCase):
    """先验来源 = 无的试验（12-03 三臂）：规律由配置给、工作比窗口只取别的管子、不碰本管归档、基准点先仿真再问 LLM。"""

    def _policy(self):
        variables = [params("anode_cavity_r", 25.5, 29.3, 32.5), params("cathode_r", 8, 11, 14),
                     params("Va", 390000, 450000, 610000)]
        cfg = config(parameters=variables, search=6)
        cfg["algo"]["bo"].update(initDesign="hybrid", hybridRandom=4, seed=21)
        return ColdBO(cfg)

    def test_explicit_laws_replace_the_library(self):
        from engine import llm_hooks, lawlib
        policy = self._policy()
        laws = [["H1", "手册陈述甲"], ["H2", "手册陈述乙"]]
        with patch.object(lawlib, "load_laws", side_effect=AssertionError("不该读规律库")):
            text, ids = llm_hooks._coupling_context(policy, [], laws=laws)
            prompt = llm_hooks.warm_start_prompt(policy, {"laws": laws, "tube": "TUBE"})
        self.assertEqual(ids, ["H1", "H2"])
        self.assertIn("[H1] 手册陈述甲", prompt)
        self.assertIn("[H2] 手册陈述乙", prompt)
        self.assertNotIn("已验证物理规律库", prompt)
        self.assertLess(prompt.index("[H1]"), prompt.index("## 管型"))
        self.assertIsNone(llm_hooks._coupling_context(policy, [], laws=[["H1", ""]])[0])   # 空陈述 → 不出这一节

    def test_cross_tube_window_can_leave_out_a_tube_without_touching_the_archive(self):
        from engine import tube_archive, archived_slopes
        text = tube_archive.cross_tube_window_text(["c10", "aco_fr"])
        self.assertIn("10 腔 C 波段", text)
        self.assertIn("ACO FR", text)
        self.assertNotIn("12 腔", text)
        self.assertIn("12 腔 C 波段（500 点）", tube_archive.CROSS_TUBE_TEXT)
        self.assertEqual(tube_archive.cross_tube_window_text(["nope"]), "")
        policy = self._policy()
        with patch.object(archived_slopes, "matching_tasks", side_effect=AssertionError("不该碰归档")):
            out = tube_archive.working_ratio_window_text(policy, "X.cst", {}, tubes=["aco_fr"])
        self.assertIn("ACO FR", out)
        self.assertNotIn("10 腔", out)

    def test_anode_radius_is_called_a_variable_only_when_it_is_one(self):
        from engine import tube_describe
        info = {"r_tip": 21.0, "r_tip_expr": "anode_inner_r", "r_tip_variable": False, "cathode_r": 11.0, "n": 12}
        self.assertNotIn("它是优化变量", tube_describe.bh_derivation_text(info, 5.8, 0.54))
        self.assertIn("它是优化变量", tube_describe.bh_derivation_text({**info, "r_tip_variable": True}, 5.8, 0.54))

    def test_prepare_warm_start_with_archive_off_never_reads_the_archive(self):
        from engine import task_bo, tube_describe, tube_archive, archived_slopes
        policy = self._policy()

        def boom(*args, **kwargs):
            raise AssertionError("不该碰本管归档")

        for warm_cfg, expect_window in (({"structure": "geometry", "archive": False, "windowTubes": ["c10", "aco_fr"],
                                          "afterBaseline": True}, True),
                                        ({"structure": "geometry", "archive": False}, False)):
            with ExitStack() as stack:
                stack.enter_context(patch.object(tube_describe, "tube_section", lambda work, p: "TUBE"))
                stack.enter_context(patch.object(tube_describe, "describe", lambda work, p: ("", None, {})))
                for name in ("regression_slopes", "load_points"):
                    stack.enter_context(patch.object(tube_archive, name, boom))
                for name in ("find_anchor_record", "matching_tasks", "load_archived_slopes"):
                    stack.enter_context(patch.object(archived_slopes, name, boom))
                task_bo.prepare_warm_start(policy, "X.cst", warm_cfg, "t")
            self.assertTrue(warm_cfg["tube"].startswith("TUBE"))
            self.assertEqual("工作比窗口（来自别的管子" in warm_cfg["tube"], expect_window)
            if expect_window:
                self.assertIn("10 腔 C 波段", warm_cfg["tube"])
                self.assertNotIn("12 腔", warm_cfg["tube"])
            self.assertNotIn("directions", warm_cfg)
            self.assertNotIn("context", warm_cfg)

    def test_after_baseline_rebuilds_the_initial_design_with_llm_points(self):
        from engine import task_bo
        policy = self._policy()
        state = policy.new_state()
        state["records"].append({**policy.initial[0], "index": 1, "objective": 40.0, "constraints": {"Freq": 5.3},
                                 "metrics": {"Eff": 40.0, "Freq": 5.3, "Eff_fluc_rel": 0.01}, "feasible": False})
        before = len(policy.initial)
        seen = {}

        def ask(system, prompt, **kwargs):
            seen["prompt"] = prompt
            return {"text": "{}", "json": {"designs": [
                {"params": {"anode_cavity_r": 27.0, "cathode_r": 11.5, "Va": 470000}},
                {"params": {"anode_cavity_r": 26.0, "cathode_r": 12.0, "Va": 480000}}]}}
        with patch.object(task_bo, "_persist_proposal", lambda *a, **k: None):
            task_bo.run_deferred_warm_start(policy, state, SimpleNamespace(ask=ask), {"count": 2}, "t", lambda payload: None)
        self.assertEqual(len(policy.initial), before)                                     # 重建后点数不变
        self.assertEqual([p["label"] for p in policy.initial[:3]], ["基准", "开局建议", "开局建议"])
        self.assertEqual(len(state["warm_points"]), 2)
        self.assertTrue(state["warm_done"])
        self.assertIn("本次优化的第 1 次仿真", seen["prompt"])                                # 实测来自本次运行的基准点
        self.assertIn("Eff 40", seen["prompt"])
        self.assertIn("5.3（在带外", seen["prompt"])

    def test_execute_cold_bo_runs_the_deferred_warm_start_once_after_the_first_record(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine)
        with session.begin() as db:
            db.add(Task(id="t", name="Cold BO", cst_path="dummy.cst", config_json="{}", status="running"))
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        policy = self._policy()
        state = policy.new_state()
        calls = []

        def deferred():
            calls.append(len(state["records"]))
            state["warm_done"] = True
        with patch.object(task_bo, "SessionLocal", session), patch.object(task_bo, "ARCHIVE_ROOT", Path(temp.name)):
            status = task_bo.execute_cold_bo("t", policy, state, lambda physical: {"Eff": 10.0, "Freq": 5.0},
                                             lambda payload: None, lambda: False, deferred_warm=deferred)
        self.assertEqual(calls, [1])                                                     # 第 1 个记录落地后、第 2 个点之前，只一次
        self.assertEqual(len(state["records"]), len(policy.initial) + policy.search_calls)  # 没有可行点 → 没有复核点


PHYSICS = {"workingRatio": {"rA": 21.0, "b": 0.54, "n": 12, "low": 0.9, "high": 1.3, "multiplier": 0.1, "throughout": True},
           "cathodeBelow": 10.5, "initPoints": 4, "quota": {"count": 5, "every": 5, "proposer": "physics"}}


class PhysicsAndQuotaTests(unittest.TestCase):
    """无 LLM 的混合策略（B′ 臂）：按候选阴极算的工作比窗口、物理开局点、搜索阶段的名额（物理 / LLM 提议者）和成绩单。"""

    @staticmethod
    def variables():
        return [params("anode_cavity_r", 25.5, 29.3, 32.5), params("anode_cavity_angle", 12, 15, 22),
                params("cathode_r", 8, 11, 14), params("slot_angle", 6, 8.5, 14),
                params("slot_z2", 27, 33, 39), params("plug_angle", 13, 17, 22),
                params("Va", 390000, 450000, 610000), params("slot_z1", 15, 15, 15, False),
                params("anode_h", 48, 48, 48, False)]

    def _policy(self, **overrides):
        """overrides 合并进 PHYSICS；要完全不带物理先验时传 physics=None。"""
        cfg = config(parameters=self.variables(), search=28)
        cfg["algo"]["bo"].update(initDesign="hybrid", hybridRandom=10, centeredSlot=True, parameterDecimals=2, seed=21)
        physics = overrides.pop("physics", PHYSICS)
        if physics is not None:
            cfg["algo"]["bo"]["physics"] = {**physics, **overrides}
        return ColdBO(cfg)

    def _state(self, policy, search_done=4):
        """评估完全部开局点和 search_done 个搜索点（都可行）；下一个搜索步是第 search_done + 1 步。"""
        state = policy.new_state()
        while len(state["records"]) < len(policy.initial) + search_done:
            policy.observe(state, policy.propose(state), {"Eff": 50.0, "Freq": 5.8, "Eff_fluc_rel": 0.1}, 1.0)
        return state

    def test_working_ratio_window_is_evaluated_with_each_candidate_own_cathode(self):
        policy = self._policy()

        def point(cathode_mm, va_v):
            full = np.array([0.3] * 7)
            full[2], full[6] = (cathode_mm - 8) / 6, (va_v - 390000) / 220000
            return policy._snap(full)

        pool = np.array([point(13.0, 410000), point(10.6, 410000), point(12.0, 600000)])
        self.assertTrue(0.9 <= policy.working_ratio_at(pool[0]) <= 1.3)                         # 大阴极配低电压仍在窗口内
        self.assertLess(policy.working_ratio_at(pool[1]), 0.9)                                 # 同样电压、小阴极就在窗口外
        self.assertGreater(policy.working_ratio_at(pool[2]), 1.3)                              # 上界也管
        np.testing.assert_allclose(policy._stage_a_adjustment(pool, False), [0.0, np.log(0.1), np.log(0.1)])
        np.testing.assert_allclose(policy._stage_a_adjustment(pool, True), [0.0, np.log(0.1), np.log(0.1)])   # throughout：有可行点也生效
        floor = np.array([point(9.0, 500000)])
        np.testing.assert_allclose(policy._stage_a_adjustment(floor, False), [np.log(0.1)])       # 阴极低于下限
        np.testing.assert_allclose(policy._stage_a_adjustment(floor, True), [0.0])                # 阴极下限只在可行前
        policy = self._policy(workingRatio={**PHYSICS["workingRatio"], "throughout": False})
        np.testing.assert_allclose(policy._stage_a_adjustment(pool, True), [0.0, 0.0, 0.0])
        self.assertEqual(ColdBO(config()).physics, {})
        with self.assertRaisesRegex(ValueError, "proposer"):
            self._policy(quota={"proposer": "llm", "every": 0})
        with self.assertRaisesRegex(ValueError, "混合开局"):
            ColdBO({**config(), "algo": {**config()["algo"], "bo": {"physics": {"initPoints": 2}}}})
        with self.assertRaisesRegex(ValueError, "cathode_r"):                   # 单变量管子算不了工作比
            ColdBO({**config(), "algo": {**config()["algo"], "bo": {"physics": {"workingRatio": {
                "rA": 21, "b": 0.54, "n": 12, "low": 0.9, "high": 1.3, "multiplier": 0.1}}}}})

    def test_physics_opening_points_fill_four_spread_slots_and_keep_the_other_design(self):
        policy, plain = self._policy(), self._policy(physics=None)
        initial, reference = policy.initial, plain.initial
        self.assertEqual(len(initial), 15)
        physics = [p for p in initial if p["label"] == "物理开局"]
        self.assertEqual(len(physics), 4)
        self.assertEqual([p["label"] for p in initial[:5]], ["基准", "物理开局", "物理开局", "物理开局", "物理开局"])
        for p in physics:
            self.assertTrue(policy.in_physics_region(p["x"]))
            self.assertEqual(sum(policy.physical(p["x"])[k] for k in ("slot_z1", "slot_z2")), 48)
        # 其余 6 个铺开点和不带物理先验时共用同一批拉丁超立方的后 6 个
        self.assertEqual([p["x"] for p in initial if p["label"] == "铺开"], [p["x"] for p in reference if p["label"] == "铺开"][4:])
        self.assertEqual([p["x"] for p in initial], [p["x"] for p in self._policy().initial])
        with patch.object(policy, "in_physics_region", lambda x: False):
            self.assertEqual(policy._physics_points(4, set()), [])
        self.assertEqual([x.tolist() for x in policy._physics_points(4, set())], [p["x"] for p in physics])   # 只由种子决定

    def test_quota_steps_and_physics_point_bypass_the_acquisition_and_the_trust_region(self):
        policy = self._policy()
        state = self._state(policy)
        self.assertEqual(policy.quota_step(state), 1)                     # 第 5 个搜索步
        before = (state["radius"], state["successes"], state["failures"])
        x = policy.physics_quota_point(state)
        self.assertIsNotNone(x)
        self.assertTrue(policy.in_physics_region(x))
        self.assertNotIn(policy._point_key(x), {policy._point_key(r["x"]) for r in state["records"]})
        point = policy.propose(state, forced=(x, "名额·物理", {"ordinal": 1, "proposer": "physics"}))
        self.assertEqual((point["phase"], point["strategy"], point["label"]), ("search", "名额", "名额·物理"))
        judge = point["selection_audit"]["gp_judge"]
        self.assertTrue(1 <= judge["rank"] <= judge["pool"])              # GP 当时的看法留在裁判记录里
        self.assertEqual(point["selection_audit"]["selected_source"], "名额·物理")
        policy.observe(state, point, {"Eff": 1.0, "Freq": 4.4, "Eff_fluc_rel": 0.5}, 1.0)
        self.assertEqual((state["radius"], state["successes"], state["failures"]), before)
        self.assertEqual(state["records"][-1]["quota"]["proposer"], "physics")
        self.assertEqual(policy.quota_step(state), None)                  # 第 6 步不是名额步
        self.assertEqual(policy.quota_step(self._state(policy, search_done=24)), 5)      # 第 25 步是最后一个名额
        self.assertIsNone(policy.quota_step(self._state(policy, search_done=25)))       # 第 26 步：名额用完
        policy = self._policy(quota={"count": 2, "every": 5, "proposer": "physics"})
        self.assertEqual(policy.quota_step(self._state(policy, search_done=9)), 2)      # 名额 2 个：第 5、10 步
        self.assertIsNone(policy.quota_step(self._state(policy, search_done=14)))       # 第 15 步：名额用完
        with patch.object(policy, "in_physics_region", lambda x: False):
            self.assertIsNone(policy.physics_quota_point(self._state(policy)))

    def test_quota_falls_back_to_the_acquisition_when_the_proposer_has_nothing(self):
        policy = self._policy()
        state = self._state(policy)
        with patch.object(policy, "physics_quota_point", lambda s: None):
            forced, entry = task_bo.quota_proposal(policy, state, None, None)
        self.assertIsNone(forced)
        self.assertIn("退回采集函数", entry["fallback"])
        picked = policy.propose(state, forced=forced)
        self.assertEqual(picked["strategy"], "cEI")                       # 名额点缺位时这一步仍是普通选点

    def _llm(self, roles=("improve", "repair", "explore"), same=False):
        """假的 LLM：按 roles 给候选，腔半径各不相同；same 为 True 时三个候选都等于基准点（用来造重复点）。"""
        seen = {}
        template = self._policy().physical(self._policy().anchor)

        def ask(system, prompt, **kwargs):
            seen["prompt"], seen["kwargs"] = prompt, kwargs
            return {"json": {"diagnosis": "D", "candidates": [
                {"role": role, "params": dict(template) if same else {**template, "anode_cavity_r": 27.0 + 0.5 * k},
                 "expected_freq": 5.75 + 0.02 * k, "expected_eff": 40, "expected_power": 1.2, "reason": "r"}
                for k, role in enumerate(roles)]}}
        return SimpleNamespace(available=True, ask=ask), seen

    def test_llm_quota_takes_the_role_the_rule_calls_for_and_logs_the_rest(self):
        policy = self._policy(quota={"proposer": "llm"})
        advisor, seen = self._llm()
        state = self._state(policy)                                        # 有可行点，第 1 个名额 → 改进
        forced, entry = task_bo.quota_proposal(policy, state, advisor, {"tube": "TUBE"})
        self.assertEqual(forced[1], "名额·LLM·改进")
        self.assertEqual(entry["role"], "improve")
        self.assertEqual(len(entry["candidates"]), 3)                     # 三个候选都留痕
        self.assertIn("执行的是“改进”那个候选", seen["prompt"])
        self.assertIn("## 管型\nTUBE", seen["prompt"])
        self.assertEqual(seen["kwargs"]["effort"], "high")
        self.assertEqual(seen["kwargs"]["max_tokens"], 65536)
        # 偶数序号的名额 → 探索
        forced, _ = task_bo.quota_proposal(policy, self._state(policy, search_done=9), *self._llm())
        self.assertEqual(forced[1], "名额·LLM·探索")
        # 没有可行点 → 修正
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"Eff": 1.0, "Freq": 4.4}, 1.0)
        for _ in range(4):
            policy.observe(state, policy.propose(state), {"Eff": 1.0, "Freq": 4.4}, 1.0)
        self.assertTrue(all(not r["feasible"] for r in state["records"]))
        forced, _ = task_bo.quota_proposal(policy, state, *self._llm())
        self.assertEqual(forced[1], "名额·LLM·修正")
        # 规则要的角色缺失时按 改进 → 修正 → 探索 取第一个有的
        forced, _ = task_bo.quota_proposal(policy, self._state(policy), *self._llm(roles=("repair", "explore")))
        self.assertEqual(forced[1], "名额·LLM·修正")

    def test_llm_quota_falls_back_on_duplicates_failures_and_unavailable_advisors(self):
        policy = self._policy(quota={"proposer": "llm"})
        advisor, _ = self._llm()
        forced, entry = task_bo.quota_proposal(policy, self._state(policy), *self._llm(same=True))   # 全部与基准点重复
        self.assertIsNone(forced)
        self.assertIn("重复", entry["fallback"])

        def boom(*a, **k):
            raise RuntimeError("429")
        forced, entry = task_bo.quota_proposal(policy, self._state(policy), SimpleNamespace(available=True, ask=boom), {})
        self.assertIsNone(forced)
        self.assertIn("没有给出可用的候选", entry["fallback"])
        forced, entry = task_bo.quota_proposal(policy, self._state(policy), SimpleNamespace(available=False), {})
        self.assertIsNone(forced)
        self.assertIn("LLM 不可用", entry["fallback"])
        self.assertEqual(task_bo.quota_proposal(self._policy(physics=None), self._state(self._policy(physics=None)), advisor, {}),
                         (None, None))                                # 没配名额的任务：不是名额步

    def test_transcript_pairs_expectations_with_measurements_and_summarises_the_bias(self):
        from engine import llm_hooks
        policy = self._policy(quota={"proposer": "llm"})
        state = self._state(policy, search_done=0)
        opening = policy.physical(state["records"][1]["x"])               # 第 2 个点是开局建议
        state["records"][1].update(label="开局建议", metrics={"Eff": 30.0, "Freq": 5.72, "Eff_fluc_rel": 0.1}, feasible=True, status="feasible")
        state["warm_start"] = {"designs": [{"params": opening, "expected_freq": 5.80, "expected_eff": 45, "expected_power": 2.0}]}
        item = {"role": "explore", "params": {}, "expected_freq": 5.95, "expected_eff": 50}
        state["records"][2].update(quota={"proposer": "llm", "role": "explore", "item": item},
                                   metrics={"Eff": 0.5, "Freq": 6.7}, feasible=False)
        text = llm_hooks.quota_transcript_text(policy, state)
        self.assertIn("#2 开局设计：预期 5.8 / 45 / 2 → 实测 5.72 / 30 / —（可行），频率差 -0.080 GHz，效率差 -15.0 点", text)
        self.assertIn("#3 名额·探索：预期 5.95 / 50 / — → 没起振", text)
        self.assertIn("频率偏差（实测 − 预期）：1 个起振的点平均 -0.080 GHz（-0.080 到 -0.080）", text)   # 没起振的频率不进统计
        prompt = llm_hooks.inrun_prompt(policy, state, {"quota": {"ordinal": 2, "count": 5, "role": "explore"}})
        self.assertIn("## 你之前的提议：预期对实测（成绩单）", prompt)
        self.assertIn("（你的开局设计）", prompt)
        self.assertIn("（你的名额·探索）", prompt)
        self.assertIn("执行的是“探索”那个候选", prompt)
        self.assertEqual(llm_hooks.quota_transcript_text(policy, policy.new_state()), "")
        self.assertEqual(llm_hooks.proposal_mark({"label": "铺开"}), "")

    def test_execute_cold_bo_uses_the_quota_on_the_right_steps_and_keeps_a_log(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine)
        with session.begin() as db:
            db.add(Task(id="t", name="Cold BO", cst_path="dummy.cst", config_json="{}", status="running"))
        policy = self._policy()
        state = policy.new_state()
        payloads = []
        with patch.object(task_bo, "SessionLocal", session):
            status = task_bo.execute_cold_bo("t", policy, state, lambda physical: {"Eff": 50.0, "Freq": 5.8, "Eff_fluc_rel": 0.1},
                                             payloads.append, lambda: False)
        self.assertEqual(status, "completed")
        quota = [r for r in state["records"] if r.get("quota")]
        self.assertEqual([r["index"] for r in quota], [20, 25, 30, 35, 40])   # 第 5、10、15、20、25 个搜索步
        self.assertTrue(all(r["label"] == "名额·物理" and policy.in_physics_region(r["x"]) for r in quota))
        self.assertEqual(len(state["quota_log"]), 5)
        self.assertNotIn("fallback", state["quota_log"][0])
        telemetry = next(p["telemetry"] for p in payloads if p.get("telemetry", {}).get("名额"))
        self.assertEqual(telemetry["名额"], "第 1 个 · physics")
        self.assertIn("GP 本来会选", telemetry)


class TrustCenterTests(unittest.TestCase):
    """信赖域中心的两条修法（12-04）：死点不当中心；被挡住的高价值点当挑战者；LLM 名额的“拉进带”角色。"""

    @staticmethod
    def variables():
        return [params("anode_cavity_r", 25.5, 29.3, 32.5), params("cathode_r", 8, 11, 14),
                params("slot_angle", 6, 8.5, 14), params("Va", 390000, 450000, 610000)]

    def _config(self, **bo):
        cfg = config(parameters=self.variables(), search=12)
        # 三条约束：频率带、效率相对波动 ≤ 20%、频率杂模比 ≤ 80%
        cfg["targetsList"][0]["constraints"] = {"enable": True, "max_fluc": 20}
        cfg["targetsList"][1]["constraints"] = {"enable": True, "max_side_ratio": 80}
        cfg["algo"]["bo"].update(initDesign="hybrid", hybridRandom=4, parameterDecimals=2, seed=21, **bo)
        return cfg

    def _policy(self, **trust):
        return ColdBO(self._config(trust=trust) if trust else self._config())

    def _record(self, policy, index, x, power, freq, feasible=False, eff_fluc=0.05, side=0.2, **extra):
        metrics = {"Eff": max(power * 40.0, 0.0), "Freq": freq, "Eff_fluc_rel": eff_fluc, "Freq_side_ratio": side}
        return {**policy._point(x, "search", "t"), "index": index, "status": "feasible" if feasible else "infeasible",
                "objective": metrics["Eff"] if eff_fluc <= 0.2 else None, "feasible": feasible,
                "constraints": {"Eff_fluc_rel": eff_fluc, "Freq": freq, "Freq_side_ratio": side},
                "metrics": metrics, **extra}

    def _pad(self, policy, state):
        """用不起眼的点把记录数补到搜索阶段（开局点数够多时 propose 才会选点）。"""
        while len(state["records"]) < len(policy.initial):
            k = len(state["records"])
            state["records"].append(self._record(policy, 100 + k, list(policy._snap(np.array([0.05 * (k % 6) + 0.02] * 4))), 0.3, 5.1))

    def test_dead_points_are_never_the_center_when_the_flag_is_on(self):
        policy = self._policy(deadCenters=True)
        x = lambda *v: list(policy._snap(np.array(v)))
        dead_in_band = self._record(policy, 1, x(0.9, 0.3, 0.8, 0.9), 0.001, 5.80)       # 死点，噪声频率恰好落在带内
        alive_off_band = self._record(policy, 2, x(0.5, 0.5, 0.3, 0.3), 1.6, 5.32)       # 活点，偏带 0.4 GHz
        alive_near = self._record(policy, 3, x(0.5, 0.45, 0.3, 0.27), 0.2, 5.58)
        plain = self._policy()
        self.assertIs(plain._nearest_constraints([dead_in_band, alive_off_band, alive_near]), dead_in_band)      # B′ 的陷阱
        self.assertIs(policy._nearest_constraints([dead_in_band, alive_off_band, alive_near]), alive_near)
        self.assertEqual([r["index"] for r in policy._alive([dead_in_band, alive_off_band, alive_near])], [2, 3])
        with self.assertRaisesRegex(ValueError, "deadCenters"):
            self._policy(challengers=True, other=True)

    def test_challenger_session_moves_the_center_to_a_blocked_high_value_point(self):
        policy = self._policy(challengers=True)
        x = lambda *v: list(policy._snap(np.array(v)))
        state = policy.new_state()
        state["records"] = [self._record(policy, 1, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.80, feasible=True),
                            self._record(policy, 2, x(0.8, 0.8, 0.6, 0.6), 2.0, 5.50),       # 读数高一倍，只被频率挡住
                            self._record(policy, 3, x(0.9, 0.9, 0.9, 0.9), 1.3, 5.60),       # 高 30%，被频率挡住
                            self._record(policy, 5, x(0.2, 0.2, 0.2, 0.2), 0.5, 5.60),
                            self._record(policy, 6, x(0.3, 0.1, 0.4, 0.1), 0.4, 5.30),
                            self._record(policy, 7, x(0.1, 0.3, 0.1, 0.3), 0.3, 6.2)]        # 开局点数够了才进搜索阶段
        self._pad(policy, state)
        state["radius"] = 0.35
        self.assertEqual([r["index"] for r, _ in policy.blocked_high_value(state["records"])], [2, 3])
        state["records"].append(self._record(policy, 4, x(0.85, 0.85, 0.85, 0.85), 1.2, 6.0, eff_fluc=0.5, side=0.9))  # 三条约束挡住 → 不算
        self.assertEqual([r["index"] for r, _ in policy.blocked_high_value(state["records"])], [2, 3])
        self.assertEqual(policy._challenger(state), None)                                      # 半径还没缩，不开会话
        state["radius"] = 0.175
        point = policy.propose(state)
        session = state["challenger"]
        self.assertEqual((session["index"], session["left"]), (2, 3))
        self.assertLessEqual(float(np.max(np.abs(np.array(point["x"]) - state["records"][1]["x"]))), policy.CHALLENGER["radius"] + 1e-9)
        self.assertEqual(point["challenger"]["index"], 2)
        self.assertEqual(point["radius"], policy.CHALLENGER["radius"])
        for k in range(3):                                                                      # 会话里的点不动成败计数
            policy.observe(state, {**point, "x": x(0.75 + 0.01 * k, 0.75, 0.75, 0.75)}, {"Eff": 30.0, "Freq": 5.4, "Eff_fluc_rel": 0.1}, 1.0)
        self.assertNotIn("challenger", state)                                                   # 3 步用完，会话结束
        self.assertEqual((state["radius"], state["challenger_cooldown"]), (0.175, 2))            # 没刷出更好的点：半径照旧
        self.assertIsNone(policy._challenger(state))                                            # 冷却期里不开下一个
        state["challenger_cooldown"] = 0
        self.assertEqual(policy._challenger(state)["index"], 3)                                # 下一个被挡点
        state.pop("challenger")
        improved = self._record(policy, 9, x(0.8, 0.8, 0.6, 0.6), 2.0, 5.80, feasible=True)
        state["records"].append(improved)
        policy._close_challenger(state, {"best_before": 1.0, "radius_before": 0.087, "successes_before": 0, "failures_before": 3})
        self.assertEqual((state["radius"], state["successes"], state["failures"]), (0.35, 0, 0))  # 刷新了最佳：从头开始
        # 开关关着：一切照旧
        plain = self._policy()
        plain_state = {**plain.new_state(), "records": list(state["records"]), "radius": 0.175}
        self.assertNotIn("challenger", plain.propose(plain_state))

    def test_llm_quota_switches_to_unblock_when_stalled_with_blocked_points(self):
        from engine import llm_hooks
        policy = ColdBO(self._config(trust={"challengers": True, "llmUnblock": True}, physics={"quota": {"proposer": "llm"}}))
        x = lambda *v: list(policy._snap(np.array(v)))
        state = policy.new_state()
        state["records"] = [self._record(policy, 1, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.80, feasible=True),
                            self._record(policy, 2, x(0.8, 0.8, 0.6, 0.6), 2.0, 5.50)]
        self._pad(policy, state)
        for k in range(4):                                                                       # 走到第 5 个搜索步（名额步）
            state["records"].append(self._record(policy, 200 + k, x(0.1 + 0.1 * k, 0.15, 0.85, 0.2), 0.3, 5.1))
        self.assertEqual(policy.quota_step(state), 1)
        state["radius"] = 0.175
        self.assertEqual(llm_hooks.quota_target_role(policy, state, 1), "unblock")
        state["radius"] = 0.35
        self.assertEqual(llm_hooks.quota_target_role(policy, state, 1), "improve")               # 没停滞：照旧
        # 只开引擎的挑战者、不开 llmUnblock（默认）：名额照旧轮换，不被强制成拉进带
        plain = ColdBO(self._config(trust={"challengers": True}, physics={"quota": {"proposer": "llm"}}))
        state["radius"] = 0.175
        self.assertEqual(llm_hooks.quota_target_role(plain, state, 1), "improve")
        text = llm_hooks.blocked_points_text(policy, state["records"])
        self.assertIn("#2 主目标读数 80；", text)                                                 # 主目标是效率：读数 80 对最佳可行点的 40
        self.assertIn("卡在：Freq 5.5（要求 5.7–5.9，差 0.2）", text)
        prompt = llm_hooks.inrun_prompt(policy, state, {"quota": {"ordinal": 1, "count": 5, "role": "unblock"}})
        self.assertIn("## 被挡住的高功率点", prompt)
        self.assertIn("执行的是“拉进带”那个候选", prompt)
        self.assertIn("8. 进带优先", prompt)
        self.assertNotIn("一次只改一两个变量", prompt)                                           # 旧的第 8 条把它带偏了
        self.assertIn("拉进带的候选不用自己做差分", prompt)
        self.assertIn("频率怎么动", prompt)
        self.assertIn("improve|unblock|repair|explore", prompt)

        def ask(system, prompt, **kwargs):
            return {"json": {"candidates": [
                {"role": "explore", "params": policy.physical(policy.anchor)},
                {"role": "unblock", "params": policy.physical(x(0.7, 0.7, 0.5, 0.5)), "expected_freq": 5.8}]}}

        state["radius"] = 0.175
        forced, entry = task_bo.quota_proposal(policy, state, SimpleNamespace(available=True, ask=ask), {})
        self.assertEqual(forced[1], "名额·LLM·拉进带")                                            # 不看奇偶，执行拉进带
        self.assertEqual(llm_hooks.proposal_mark({"quota": {"proposer": "llm", "role": "unblock"}}), "（你的名额·拉进带）")

    def test_frequency_moves_follow_a_linear_frequency(self):
        """把数直接给 LLM：斜率（物理单位）、方向稳定度、单独动一个变量改到哪里进带，都由引擎的频率 GP 重采样后取中位数算，
        只用传进去的记录。"""
        from engine import llm_hooks
        policy = self._policy()
        rng = np.random.default_rng(3)
        records = []
        for k in range(16):
            x = list(policy._snap(rng.random(4)))
            records.append(self._record(policy, k + 1, x, 0.5, 5.6 + 0.6 * x[0] - 0.3 * x[2]))
        x = lambda *v: list(policy._snap(np.array(v)))
        below = self._record(policy, 90, x(0.1, 0.5, 0.9, 0.5), 1.6, 5.39)            # 带下缘之外，要抬频
        records.append(below)
        at = below["constraints"]["Freq"]
        info = policy.frequency_moves(records, below["x"], at=at)
        self.assertEqual((info["points"], policy.archived_slopes, info["predicted"]), (17, {}, at))
        self.assertAlmostEqual(info["slopes"]["anode_cavity_r"], 0.6 / 7, delta=0.015)     # 每 mm 多少 GHz（真值 0.0857）
        self.assertAlmostEqual(info["slopes"]["slot_angle"], -0.3 / 8, delta=0.008)      # 每 ° 多少 GHz（真值 −0.0375）
        self.assertLess(info["effect"]["cathode_r"], policy.DISCERNIBLE)
        self.assertLess(info["effect"]["Va"], policy.DISCERNIBLE)
        self.assertEqual(sorted(info["moves"]), ["anode_cavity_r", "slot_angle"])
        cavity = info["moves"]["anode_cavity_r"]
        self.assertTrue(cavity["up"])
        self.assertEqual([round(level, 6) for _, level in cavity["reach"]], [5.7, 5.8, 5.9])
        for (position, _), target, delta in zip(cavity["reach"], (29.82, 30.98, 32.15), (0.05, 0.12, 0.35)):   # 单独改腔半径：带下缘 / 中心 / 上缘
            self.assertAlmostEqual(position, target, delta=delta)                        # 越靠近框边数据越少，量级参考
        slot = info["moves"]["slot_angle"]
        self.assertFalse(slot["up"])
        self.assertEqual(slot["reach"], [])                                             # 缝角降到头（6°）也只到 5.64
        self.assertAlmostEqual(slot["edge"][1], 5.65, delta=0.03)
        self.assertEqual((info["stability"]["anode_cavity_r"], info["stability"]["slot_angle"]), (1.0, 1.0))
        above = self._record(policy, 91, x(0.95, 0.5, 0.05, 0.5), 1.6, 6.155)          # 带上缘之外，要降频
        info = policy.frequency_moves(records + [above], above["x"], at=above["constraints"]["Freq"])
        self.assertFalse(info["moves"]["anode_cavity_r"]["up"])
        self.assertTrue(info["moves"]["slot_angle"]["up"])
        self.assertEqual([round(level, 6) for _, level in info["moves"]["anode_cavity_r"]["reach"]], [5.9, 5.8, 5.7])
        inside = self._record(policy, 92, x(0.3, 0.5, 0.3, 0.5), 1.6, 5.75)
        self.assertEqual(policy.frequency_moves(records + [inside], inside["x"], at=5.75)["moves"], {})    # 在带内：不给位移

        text = "\n".join(llm_hooks.frequency_moves_text(policy, records, below))        # 文本：被挡点在带下缘之外
        self.assertIn("用本次运行 17 个有频率读数的点拟合，对已评估点重采样 24 次取中位数", text)
        self.assertIn("位移只是量级参考", text)
        self.assertIn("anode_cavity_r 现在 26.2 mm，局部斜率 +0.0754 GHz/mm，方向稳定（24 次里 24 次同号）", text)
        self.assertIn("单独改它：" + "，".join(f"升到 {llm_hooks._fmt_move('anode_cavity_r', v)} 频率到 {round(level, 6):g}"
                                            for v, level in cavity["reach"]), text)
        self.assertIn("slot_angle 现在 13.2 °，局部斜率 -0.0326 GHz/°", text)
        self.assertIn("在参数范围内到不了带（降到 6 时预测 5.64）", text)
        faint = next(line for line in text.splitlines() if "对频率没有可辨的影响" in line)
        self.assertIn("cathode_r", faint)
        self.assertIn("Va", faint)
        inband = [r for r in records if 5.7 <= r["constraints"]["Freq"] <= 5.9]
        self.assertEqual(llm_hooks.inband_spectrum_note(policy, records),
                         f"本次运行带内的已评估点 {len(inband)} 个，其中杂模比达标的 {len(inband)} 个。")
        fouled = [dict(r, constraints={**r["constraints"], "Freq_side_ratio": 1.0}) if r in inband else r for r in records]
        self.assertIn(f"带内的已评估点 {len(inband)} 个，其中杂模比达标的 0 个", llm_hooks.inband_spectrum_note(policy, fouled))


class BandModuleTests(unittest.TestCase):
    """12-04 用户定的两个模块和两个构想，各是一个默认关的独立开关：进带（拉进带 + 救活）、锚定预测、锁频投影、温和倾斜。
    测试里的频率规律是 f = 5.6 + 0.6·腔半径 − 0.3·缝角（归一化坐标），带 5.7–5.9；阴极和电压对频率没有影响。"""

    @staticmethod
    def variables(drop=()):
        return [p for p in [params("anode_cavity_r", 25.5, 29.3, 32.5), params("cathode_r", 8, 11, 14),
                            params("slot_angle", 6, 8.5, 14), params("Va", 390000, 450000, 610000),
                            params("anode_inner_r", 22, 22, 22, False), params("Bz", 0.5, 0.5, 0.5, False)]
                if p["name"] not in drop]

    def _config(self, variables=None, search=12, **bo):
        cfg = config(parameters=variables or self.variables(), search=search)
        # 三条约束：频率带、效率相对波动 ≤ 20%、频率杂模比 ≤ 80%
        cfg["targetsList"][0]["constraints"] = {"enable": True, "max_fluc": 20}
        cfg["targetsList"][1]["constraints"] = {"enable": True, "max_side_ratio": 80}
        cfg["algo"]["bo"].update(initDesign="hybrid", hybridRandom=4, parameterDecimals=2, seed=21, **bo)
        return cfg

    def _record(self, policy, index, x, power, freq, feasible=False, eff_fluc=0.05, side=0.2):
        metrics = {"Eff": max(power * 40.0, 0.0), "Freq": freq, "Eff_fluc_rel": eff_fluc, "Freq_side_ratio": side}
        return {**policy._point(x, "search", "t"), "index": index, "status": "feasible" if feasible else "infeasible",
                "objective": metrics["Eff"] if eff_fluc <= 0.2 else None, "feasible": feasible,
                "constraints": {"Eff_fluc_rel": eff_fluc, "Freq": freq, "Freq_side_ratio": side}, "metrics": metrics}

    @staticmethod
    def _law(x):
        return 5.6 + 0.6 * x[0] - 0.3 * x[2]

    def _law_records(self, policy, count=16, seed=3, power=0.5, off_band=False, **extra):
        """频率服从规律的记录；off_band 时只留带外的点。"""
        rng = np.random.default_rng(seed)
        rows = []
        while len(rows) < count:
            x = list(policy._snap(rng.random(4)))
            if off_band and 5.7 <= self._law(x) <= 5.9:
                continue
            rows.append(self._record(policy, len(rows) + 1, x, power, self._law(x), **extra))
        return rows

    def _pad(self, policy, state):
        """用离带很远的点把记录数补到搜索阶段（开局点数够多时 propose 才会选点）。"""
        while len(state["records"]) < len(policy.initial):
            k = len(state["records"])
            state["records"].append(self._record(policy, 100 + k, list(policy._snap(np.array([0.05 * (k % 6) + 0.02] * 4))), 0.3, 5.1))

    def test_switches_are_independent_default_off_and_validated(self):
        plain = ColdBO(self._config())
        self.assertEqual((plain.band, plain.anchor_radius, plain.lock_margin, plain.tilt_wrong),
                         ({"pullIn": False, "rescue": False, "reach": 0.15, "cavities": None, "ratio": 1.05}, None, None, None))
        on = ColdBO(self._config(band={"pullIn": True, "rescue": True, "reach": 0.1, "cavities": 12, "ratio": 1.1},
                                  anchor={"radius": 0.25}, lock={"margin": 0.02}, tilt={"wrongShare": 0.3}))
        self.assertEqual(on.band, {"pullIn": True, "rescue": True, "reach": 0.1, "cavities": 12, "ratio": 1.1})
        self.assertEqual((on.anchor_radius, on.lock_margin, on.tilt_wrong), (0.25, 0.02, 0.3))
        no_frequency = self._config()
        no_frequency["targetsList"][1] = {"name": "Freq", "path": "sig", "mode": "maximize"}     # 没有频率带约束
        for bo, message in [({"band": {"other": 1}}, "只能是 pullIn"),
                            ({"band": {"reach": 0}}, "离带距离"),
                            ({"band": {"ratio": 0}}, "电压倍数"),
                            ({"band": {"rescue": True}}, "偶数腔数"),
                            ({"band": {"rescue": True, "cavities": 11}}, "偶数腔数"),
                            ({"anchor": {"radius": 0}}, "锚定半径须为正"),
                            ({"anchor": {"r": 0.2}}, "只能是 radius"),
                            ({"lock": {"margin": -0.1}}, "锁频余量不能为负"),
                            ({"lock": {"m": 0.1}}, "只能是 margin"),
                            ({"tilt": {"wrongShare": 0.6}}, "反方向一侧的比例须在"),
                            ({"tilt": {"wrongShare": 0}}, "反方向一侧的比例须在"),
                            ({"tilt": {"share": 0.3}}, "只能是 wrongShare")]:
            with self.assertRaisesRegex(ValueError, message):
                ColdBO(self._config(**bo))
        with self.assertRaisesRegex(ValueError, "救活死点缺少参数：Bz"):
            ColdBO(self._config(variables=self.variables(drop=("Bz",)), band={"rescue": True, "cavities": 12}))
        for bo, message in [({"band": {"pullIn": True}}, "进带模块需要频率带约束"),
                            ({"anchor": {"radius": 0.2}}, "锚定预测和锁频投影需要频率带约束"),
                            ({"lock": {"margin": 0.02}}, "锚定预测和锁频投影需要频率带约束")]:
            with self.assertRaisesRegex(ValueError, message):
                ColdBO({**no_frequency, "algo": {**no_frequency["algo"], "bo": {**no_frequency["algo"]["bo"], **bo}}})

    def test_pull_in_moves_one_frequency_knob_of_the_nearest_alive_point_to_the_band_center(self):
        policy = ColdBO(self._config(band={"pullIn": True}))
        x = lambda *v: list(policy._snap(np.array(v)))
        below = self._record(policy, 90, x(0.4, 0.5, 0.9, 0.5), 1.6, 5.57)                # 活着，带下缘之外 0.13
        farther = self._record(policy, 91, x(0.3, 0.5, 0.9, 0.5), 1.6, 5.51)              # 活着，偏 0.19：超出 reach
        state = {**policy.new_state(), "records": self._law_records(policy, power=0.02) + [farther, below]}   # 规律点都是死的
        self._pad(policy, state)
        self.assertEqual(sorted(r["index"] for r in policy._living(state["records"]))[:2], [90, 91])
        self.assertEqual(policy._band_target(state), ("pullIn", below))
        step = policy.propose(state)
        self.assertEqual((step["phase"], step["label"], step["strategy"], step["band"]["kind"], step["band"]["from"]),
                         ("search", "拉进带", "进带", "pullIn", 90))
        self.assertEqual(step["band"]["variable"], "anode_cavity_r")                      # 两个旋钮都够得着带中心：取影响大的
        self.assertAlmostEqual(step["band"]["position"], 30.98, delta=0.12)               # 5.57 + 0.6·Δx = 5.8 → 腔半径 30.98 mm
        self.assertAlmostEqual(self._law(step["x"]), 5.8, delta=0.012)
        for i in (1, 2, 3):                                                               # 只动了腔半径：阴极、缝角、电压照旧
            self.assertAlmostEqual(step["x"][i], below["x"][i])
        self.assertEqual(state["band_tried"], [90])
        self.assertIsNone(policy._band_step(state))                                      # 同一个出发点不拉第二次；另一个活点太远
        plain = ColdBO(self._config())
        self.assertNotIn("band", plain.propose(copy.deepcopy(state)))                     # 开关关着：照常选点
        narrow = ColdBO(self._config(band={"pullIn": True, "reach": 0.1}))
        self.assertIsNone(narrow._band_step(copy.deepcopy(state)))                        # 离带 0.13 超出 reach 0.1：不拉
        # 离带不远、但每个旋钮单独改到头也到不了带边：不拉，照常选点（B′ 的窗口上遇到过）
        weak = lambda x: 5.5 + 0.1 * x[0] + 0.1 * x[2]
        far = ColdBO(self._config(band={"pullIn": True, "reach": 0.2}))
        rng = np.random.default_rng(5)
        rows = []
        for k in range(18):
            p = list(far._snap(rng.random(4)))
            rows.append(self._record(far, k + 1, p, 0.02, weak(p)))
        stuck = {**far.new_state(), "records": rows + [self._record(far, 90, list(far._snap(np.array([0.1, 0.5, 0.1, 0.5]))), 1.6, 5.52)]}
        self.assertEqual(far._band_target(stuck)[0], "pullIn")                            # 离带 0.18，在 reach 之内
        self.assertEqual(far._pull_in(stuck["records"], stuck["records"][-1], next(b for b in far.limits if b.metric == "Freq")), (None, {}))
        self.assertIsNone(far._band_step(stuck))
        self.assertEqual((stuck["band_tried"], far._band_target(stuck)), ([90], (None, None)))

    def test_rescue_only_touches_cathode_and_voltage_of_a_dead_point_near_the_band(self):
        policy = ColdBO(self._config(band={"rescue": True, "cavities": 12, "ratio": 1.05}))
        x = lambda *v: list(policy._snap(np.array(v)))
        dead = self._record(policy, 91, x(0.6, 0.2, 0.4, 0.6), 0.001, 5.80)               # 死在带内
        state = {**policy.new_state(), "records": self._law_records(policy, off_band=True) + [dead]}
        step = policy._band_step(state)
        self.assertEqual((step["label"], step["band"]["kind"], step["band"]["from"]), ("救活", "rescue", 91))
        physical = policy.physical(step["x"])
        handbook = (0.85 - 3.83 / 12) * 22                                                 # 手册 σ = 0.85 − 3.83/N，N = 12
        self.assertAlmostEqual(physical["cathode_r"], handbook, delta=0.005)
        self.assertAlmostEqual(physical["Va"] / 1e3, 1.05 * v_bh(5.8, 22, handbook, 0.5, 6), delta=0.01)   # π 模门槛的 1.05 倍
        for name in ("anode_cavity_r", "slot_angle"):                                      # 几何不动
            self.assertEqual(physical[name], policy.physical(dead["x"])[name])
        self.assertEqual(state["band_tried"], [91])
        self.assertIsNone(policy._band_target(state)[1])                                   # 没有别的死点在带边：不救第二次
        both = ColdBO(self._config(band={"pullIn": True, "rescue": True, "cavities": 12}))
        alive = self._record(both, 92, x(0.4, 0.5, 0.9, 0.5), 1.6, 5.57)
        chained = {**both.new_state(), "records": self._law_records(both, power=0.02, off_band=True) + [dead, alive]}
        step = both._band_step(chained)
        self.assertEqual((step["band"]["kind"], step["band"]["from"]), ("pullIn", 92))    # 有活点先拉活点，不死点
        for k in range(both.BAND_RUN):                                                    # 连走 3 步后让常规搜索走一步
            chained["records"].append({**alive, "index": 200 + k, "band": {"kind": "pullIn", "from": 92 + k}})
        self.assertIsNone(both._band_step(chained))
        chained["records"].append({**alive, "index": 300})                                 # 常规步落地后又能走
        self.assertEqual(both._band_step(chained)["band"]["from"], 200)

    def test_band_steps_leave_the_trust_region_alone(self):
        policy = ColdBO(self._config())
        state = policy.new_state()
        state["records"] = self._law_records(policy, power=0.02)[:1]
        state.update(failures=2, restart=True)
        quiet = {"Eff": 0.0, "Freq": 5.8, "Eff_fluc_rel": 0.0, "Freq_side_ratio": 0.2}
        proposal = {**policy._point([0.5] * 4, "search", "救活", strategy="进带", model="—"), "band": {"kind": "rescue", "from": 1}}
        observation = policy.observe(state, proposal, quiet, 1.0)
        self.assertEqual((observation["band"]["from"], state["radius"], state["failures"], state["successes"], state["restart"]),
                         (1, 0.35, 2, 0, True))
        policy.observe(state, policy._point([0.6] * 4, "search", "覆盖", strategy="寻找可行点", model="GP"),
                       {**quiet, "Freq": 5.0}, 1.0)                                        # 普通步：计一次失败、取消排队的重启
        self.assertEqual((state["radius"], state["failures"], state["restart"]), (0.35, 3, False))

    def test_anchored_frequency_borrows_the_measurement_of_a_nearby_clean_alive_point(self):
        policy = ColdBO(self._config(anchor={"radius": 0.2}))
        x = lambda *v: list(policy._snap(np.array(v)))
        rows = self._law_records(policy, side=0.9)                                          # 谱不干净：能进 GP，当不了锚
        anchor = self._record(policy, 80, x(0.5, 0.5, 0.5, 0.5), 1.0, 5.80)                # 实测比规律（5.75）高 0.05
        models = policy._resampled_frequency_models(rows, policy._kernel_prior(rows), policy._fit_physics_prior(rows)[1])
        self.assertEqual((len(models), policy._resampled_frequency_models(rows[:5], None, None)), (policy.BOOTSTRAP, []))
        points = np.array([x(0.55, 0.5, 0.5, 0.5), x(0.05, 0.5, 0.5, 0.5)])               # 离锚点 0.05 和 0.45
        fallback = np.asarray(models[0].predict(points))
        anchored = policy._anchored_frequency(rows + [anchor], points, fallback, models)
        self.assertAlmostEqual(fallback[0], 5.78, delta=0.05)                               # GP 只知道规律
        self.assertAlmostEqual(anchored[0], 5.83, delta=0.015)                              # 锚点实测 5.80 + 规律上的差 0.03
        self.assertEqual(anchored[1], fallback[1])                                         # 离锚点 0.45：照旧
        fouled = {**anchor, "constraints": {**anchor["constraints"], "Freq_side_ratio": 1.0}}
        self.assertIs(policy._anchored_frequency(rows + [fouled], points, fallback, models), fallback)      # 杂模比超限的不当锚
        lifeless = {**anchor, "metrics": {**anchor["metrics"], "Eff": 0.0}}
        self.assertIs(policy._anchored_frequency(rows + [lifeless], points, fallback, models), fallback)    # 死点不当锚
        # 接进选点：只换频率均值，别的照常
        good = self._record(policy, 70, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.81, feasible=True)
        state = {**policy.new_state(), "records": rows + [anchor, good]}
        self._pad(policy, state)
        point = policy.propose(copy.deepcopy(state))
        self.assertEqual((point["strategy"], np.isfinite(point["selection_audit"]["selected_choice"]["predicted_frequency"])), ("cEI", True))
        audit = point["selection_audit"]
        self.assertGreater(audit["anchored_candidates"], 0)                                # 审计里看得出这一步用了锚定预测
        self.assertIsInstance(audit["selected_choice"]["anchored"], bool)
        self.assertNotIn("anchored_candidates", ColdBO(self._config()).propose(copy.deepcopy(state))["selection_audit"])

    def test_lock_projection_keeps_in_band_candidates_and_projects_the_rest_back(self):
        policy = ColdBO(self._config())
        x = lambda *v: list(policy._snap(np.array(v)))
        good = self._record(policy, 70, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.81, feasible=True)
        state = {**policy.new_state(), "records": self._law_records(policy) + [good]}
        pool, labels, seen = policy._candidate_pool(copy.deepcopy(state))
        on = ColdBO(self._config(lock={"margin": 0.02}))
        records = state["records"]
        priors = (on._kernel_prior(records), on._fit_physics_prior(records)[1])
        model = gp([r["x"] for r in records], [r["constraints"]["Freq"] for r in records],
                   length_scale_prior=priors[0], physics_prior=priors[1])
        self.assertTrue(0 < (np.abs(model.predict(np.array(pool)) - 5.8) > 0.08).sum() < len(pool))   # 原池里有带外的，也有带内的
        locked, locked_labels, resampled = on._lock_pool(state, list(pool), list(labels), *priors, seen, [])
        self.assertEqual(len(resampled), on.BOOTSTRAP)
        self.assertGreater(locked_labels.count("锁频投影"), 0)
        self.assertLessEqual(len(locked), len(pool))
        self.assertTrue(np.all(np.abs(model.predict(np.array(locked)) - 5.8) <= 0.08 + 1e-6))   # 留下的、投影回来的，预测都在 5.72–5.88
        untouched = {(round(float(p[1]), 9), round(float(p[3]), 9)) for p in pool}
        for p, label in zip(locked, locked_labels):
            if label == "锁频投影":                                                        # 只动相关变量（腔半径、缝角）
                self.assertIn((round(float(p[1]), 9), round(float(p[3]), 9)), untouched)
        chosen = on._search(copy.deepcopy(state))
        self.assertTrue(5.72 - 1e-9 <= chosen["selection_audit"]["selected_choice"]["predicted_frequency"] <= 5.88 + 1e-9)
        early = {**policy.new_state(), "records": self._law_records(policy)}               # 没有可行点：不生效
        self.assertEqual(on._search(copy.deepcopy(early))["x"], policy._search(copy.deepcopy(early))["x"])
        judge = []
        on._search(copy.deepcopy(state), [np.array(x(0.05, 0.5, 0.95, 0.5))], judge, extra_labels=["t"])
        self.assertEqual(("duplicate" in judge[0], judge[0]["predicted_frequency"] < 5.72), (False, True))   # 外部候选不投影

    def test_tilt_mirrors_part_of_the_wrong_side_in_relevant_coordinates_only(self):
        policy = ColdBO(self._config())
        x = lambda *v: list(policy._snap(np.array(v)))
        center = self._record(policy, 80, x(0.4, 0.5, 0.6, 0.5), 1.6, 5.66)                # 中心：活着，带下缘之外 0.04，要抬频
        rows = self._law_records(policy, eff_fluc=0.5)                                     # 别的点波动超限：离可行更远
        state = {**policy.new_state(), "records": rows + [center]}
        self.assertTrue(np.allclose(policy._center(state["records"]), center["x"]))
        pool, labels, _ = policy._candidate_pool(copy.deepcopy(state))
        on = ColdBO(self._config(tilt={"wrongShare": 0.3}))
        tilted, tilted_labels, _ = on._candidate_pool(copy.deepcopy(state))
        c, slope = np.array(center["x"]), np.array([0.6, 0.0, -0.3, 0.0])
        wrong = lambda pts: float(np.mean(((np.array(pts) - c) @ slope) < 0))
        before = [p for p, label in zip(pool, labels) if label == "覆盖"]
        after = [p for p, label in zip(tilted, tilted_labels) if label == "覆盖"]
        self.assertEqual(len(after), len(before))
        self.assertAlmostEqual(wrong(before), 0.5, delta=0.1)
        self.assertAlmostEqual(wrong(after), 0.3, delta=0.06)                              # 反方向一侧从对半降到三七开
        tilt = on.propose(copy.deepcopy(state))["selection_audit"]["tilt"]                # 审计里看得出这一步倾斜了多少
        self.assertEqual((tilt["flipped"] > 0, tilt["wrong_after"] < tilt["wrong_before"], tilt["relevant"], tilt["side"]),
                         (True, True, ["anode_cavity_r", "slot_angle"], "抬频"))
        self.assertNotIn("tilt", policy.propose(copy.deepcopy(state))["selection_audit"])
        originals = {(round(float(p[1]), 9), round(float(p[3]), 9)): np.array(p) for p in before}
        mirrored = lambda p, original: all(
            abs(policy.physical(p)[name] - (2 * policy.physical(c)[name] - policy.physical(original)[name])) < 0.015
            for name in ("anode_cavity_r", "slot_angle"))
        for p in after:                                                                   # 阴极、电压不动；腔半径、缝角照旧或照中心镜像
            original = originals[(round(float(p[1]), 9), round(float(p[3]), 9))]
            self.assertTrue(np.allclose(p[1], original[1]) and np.allclose(p[3], original[3]))
            self.assertTrue((np.allclose(p[0], original[0]) and np.allclose(p[2], original[2])) or mirrored(p, original))
        quiet = [{"restart": True},                                                       # 重启的全域覆盖不倾斜
                 {"records": [self._record(policy, 81, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.81, feasible=True), *copy.deepcopy(rows), center]},
                 {"records": [*(r for r in state["records"] if r is not center),           # 中心是死点：不知道往哪边抬频
                              {**center, "metrics": {**center["metrics"], "Eff": 0.0}}]}]
        for changed in quiet:
            changed = {**copy.deepcopy(state), **changed}
            self.assertTrue(np.allclose(np.array(on._candidate_pool(changed)[0]), np.array(policy._candidate_pool(changed)[0])))

    def test_run_survives_a_dead_opening_with_the_rescue_step(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine)
        with session.begin() as db:
            db.add(Task(id="t", name="Cold BO", cst_path="dummy.cst", config_json="{}", status="running"))
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        policy = ColdBO(self._config(band={"rescue": True, "cavities": 12}, search=2))
        state = policy.new_state()
        cathode = (0.85 - 3.83 / 12) * 22
        voltage = 1.05 * v_bh(5.8, 22, cathode, 0.5, 6) * 1e3

        def evaluate(physical):                        # 开局全死（带内的峰是噪声）；阴极、电压落在救活值上的才起振
            if abs(physical["cathode_r"] - cathode) < 0.02 and abs(physical["Va"] - voltage) < 2:
                return {"Eff": 30.0, "Freq": 5.8, "Eff_fluc_rel": 0.1, "Freq_side_ratio": 0.2}
            return {"Eff": 0.0, "Freq": 5.8, "Eff_fluc_rel": 0.5, "Freq_side_ratio": 0.2}   # 死点：波动超限，不可行
        payloads = []
        with patch.object(task_bo, "SessionLocal", session), patch.object(task_bo, "ARCHIVE_ROOT", Path(temp.name)):
            status = task_bo.execute_cold_bo("t", policy, state, evaluate, payloads.append, lambda: False)
        self.assertEqual(status, "completed")
        steps = [r for r in state["records"] if r.get("band")]
        self.assertEqual([(r["index"], r["label"], r["band"]["kind"], r["band"]["from"], r["feasible"]) for r in steps],
                         [(len(policy.initial) + 1, "救活", "rescue", 1, True)])           # 第一个搜索步救活基准点，起振且可行
        telemetry = next(p["telemetry"] for p in payloads if p.get("telemetry", {}).get("进带"))
        self.assertEqual((telemetry["选点策略"], telemetry["估计可行概率"]),
                         ("进带", None))
        self.assertEqual(telemetry["进带"], f"从 #1 出发，阴极 {cathode:g} mm、电压 {voltage / 1e3:g} kV")
        with session() as db:
            saved = db.query(Individual).filter(Individual.gen_index == steps[0]["index"]).one()
        self.assertEqual(saved.metrics_json["_bo"]["band"], {"kind": "rescue", "from": 1, "cathode_r": cathode, "Va": voltage})


if __name__ == "__main__":
    unittest.main()
