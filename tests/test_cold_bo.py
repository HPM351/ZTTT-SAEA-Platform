from contextlib import ExitStack
import copy
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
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
from engine.cst_wrapper import _file_timestamp, _run_completed, _verified_pic_run_id, run_single_simulation
from engine.evaluator import analyze_time_spectrum
from engine import task_bo
from engine.tube_describe import v_bh


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(kind="BO-COLD", parameters=None, search=2, confirmations=3, **switches):
    """基础配置里模块 1、锁频、挑战者显式关着（12-05 清洗后这三项引擎默认是开的）：老用例的假设不变，
    验证它们的用例自己传进来。"""
    bo = {"confirmationCount": confirmations, "band": {"enabled": False}, "lock": {"enabled": False},
          "trust": {"challengers": False}}
    return {
        "cstPath": "dummy.cst", "taskName": "Cold BO", "env": {"stableTime": 20},
        "paramsList": parameters or [params("Va", 400000, 500000, 600000)],
        "targetsList": [
            {"name": "Eff", "path": "eff", "mode": "maximize"},
            {"name": "Freq", "path": "sig", "mode": "target", "extractMethod": "time_fft",
             "target_val": 5.8, "tolerance": 0.1},
        ],
        "algo": {"type": kind, "nPop": 1, "nGen": search, "bo": {**bo, **switches}},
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
        self.assertEqual(policy.max_calls, 42)                                  # 1 个基准 + 10 个铺开 + 4 个联合扰动 + 24 + 3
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
        payload = config(parameters=[params("length", 0.004, 0.023, 0.054)], search=2, confirmations=0, hybridRandom=2)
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

    def test_pic_missing_notice_requires_all_requested_templates_in_last_run(self):
        project = Mock()
        project.get_messages.return_value = [{"type": "WARNING", "text": "2 warnings occurred."}]
        targets = [r"Tables\1D Results\Eff", r"Tables\1D Results\FFT"]
        start = "Template based post-processing started at: 16:27:26\n"
        end = "Template based post-processing finished at: 16:27:28\n"
        eff = "  Evaluating 'Eff': 0.19 s\n"
        fft = "  Evaluating 'FFT': 0.059 s\n"
        with TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "Model.log").write_text(
                "solver finished successfully. More...\nCreating parametric 1D results for Run ID 2\n",
                encoding="utf-8")
            (d / "simulation_overview.json").write_text("".join(
                json.dumps({"solver_runs_and_tasks": {"solver_run": {
                    "return_code": 1, "solver_used": "PD Particle in Cell", "opt_par_run_id": n}}})
                for n in (1, 2)), encoding="utf-8")
            before = dict.fromkeys(("Model.log", "Postprocessing.log", "simulation_overview.json"))
            old = start + eff + fft + end
            for latest, expected in [
                (start + eff + fft + end, 2),
                (start + fft + end, None),
                (start + eff + fft, None),
                (start + eff + "  Evaluating 'FFT': failed\n" + end, None),
                (start + eff + fft + "16:27:27 *** Error *** missing result\n" + end, None),
            ]:
                with self.subTest(latest=latest):
                    (d / "Postprocessing.log").write_text(old + latest, encoding="utf-8")
                    self.assertEqual(_verified_pic_run_id(project, d, before, targets), expected)

    def test_generic_pic_api_error_requires_fresh_completed_results(self):
        path = r"Tables\\1D Results\\Power"
        target = {"name": "Power", "path": path, "multiplier": 1e-9}
        generic_error = "Terminated on unknown error"
        cases = {
            "complete": None,
            "multiple_runs": None,
            "pic_completed_without_notice": None,
            "no_notice_no_id": generic_error,
            "no_notice_wrong_id": generic_error,
            "no_notice_wrong_solver": generic_error,
            "no_notice_error": generic_error,
            "no_notice_pp_error": generic_error,
            "no_notice_incomplete": generic_error,
            "no_notice_bad_code": generic_error,
            "no_notice_missing_path": "缺少本轮结果路径",
            "no_notice_wrong_parameters": "Run ID 1 的参数与本次提交不一致",
            "no_notice_wrong_curve": "结果路径或运行编号不一致",
            "no_notice_wrong_curve_parameters": "结果的参数与本次运行不一致",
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
                no_notice = case.startswith("no_notice_") or case == "pic_completed_without_notice"
                if no_notice:
                    project.get_messages.return_value = [
                        {"type": "INFO", "text": "Maximum excitation signal time simulated, solver finished successfully. More..."},
                        {"type": "WARNING", "text": "2 warnings occurred."},
                    ]
                if case in {"real_error", "no_notice_error"}:
                    project.get_messages.return_value.append(
                        {"type": "ERROR", "text": "No valid mesh available. Please check."},
                    )

                def write_native_results():
                    log = "PIC solver finished successfully"
                    if no_notice and case != "no_notice_no_id":
                        log += "\nCreating parametric 1D results for Run ID " + ("11" if case == "no_notice_wrong_id" else str(run_id))
                    (result_dir / "Model.log").write_text(log, encoding="utf-8")
                    overviews = [
                        {"solver_runs_and_tasks": {"solver_run": {"opt_par_run_id": i, "return_code": 1}}}
                        for i in range(1, run_id + 1)
                    ]
                    if no_notice:
                        run = overviews[-1]["solver_runs_and_tasks"]["solver_run"]
                        run["solver_used"] = "Other" if case == "no_notice_wrong_solver" else "PD Particle in Cell"
                        if case == "no_notice_bad_code":
                            run["return_code"] = 0
                    (result_dir / "simulation_overview.json").write_text(
                        "\n".join(json.dumps(overview) for overview in overviews), encoding="utf-8",
                    )
                    if case != "missing_template_log":
                        pp = "  Evaluating 'Power': 0.19 s\n" if no_notice else ""
                        if case == "no_notice_pp_error":
                            pp += "*** ERROR *** invalid template\n"
                        if case != "no_notice_incomplete":
                            pp += "Template based post-processing finished at: 19:25:32"
                        (result_dir / "Postprocessing.log").write_text(pp, encoding="utf-8")

                if case == "stale":
                    write_native_results()
                else:
                    modeler.start_solver.side_effect = write_native_results

                cst_results = SimpleNamespace(ProjectFile=Mock())
                tree = cst_results.ProjectFile.return_value.get_3d.return_value
                tree.get_parameter_combination.side_effect = [
                    {"Va": 500000}, {"Va": 480000 if case.endswith("wrong_parameters") else 500000},
                ]
                tree.get_run_ids.return_value = ([0] if case in {"missing_run_result", "no_notice_missing_path"}
                                                else list(range(run_id + 1)))
                curve = tree.get_result_item.return_value
                curve.run_id = 0 if case == "no_notice_wrong_curve" else run_id
                curve.treepath = path
                curve.get_parameter_combination.return_value = {
                    "Va": 490000 if case == "no_notice_wrong_curve_parameters" else 500000}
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
                    tree.get_result_item.assert_called_once_with(path, run_id)
                    self.assertEqual([call.args[0] for call in tree.get_parameter_combination.call_args_list], [0, run_id])
                else:
                    self.assertIn(expected_error, result["error"])
                    if not case.startswith("no_notice_wrong_curve"):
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
        """读归档的轴向实验时用：每个指标按它自己的读数算斜率，不看这个点在 BO 里可不可行。"""
        policy = ColdBO(config(confirmations=0))

        def axis_point(x, metrics):
            return {**policy._point([x], "sensitivity", "t", axis=0), "metrics": metrics}
        records = [axis_point(0.5, {"Eff": 25, "Freq": 5.8}),                     # 基准
                   axis_point(0.4, {"Eff": 22, "Freq": -1}),                      # 波动超限、没检出载频的点照样算进去
                   axis_point(0.6, {"Eff": 35, "Freq": 6.9})]
        report = policy.sensitivity_report(records)
        self.assertAlmostEqual(report["Eff"]["Va"], 65)                           # (35 − 22) ÷ 0.2
        self.assertAlmostEqual(report["Freq"]["Va"], 11)                          # (6.9 − (−1)) ÷ 0.2
        self.assertEqual(ColdBO(config()).sensitivity_report([]), {"Eff": {}, "Freq": {}})   # 没有轴向记录也没有归档斜率

    def test_missing_and_out_of_band_points_never_rank_as_feasible(self):
        policy = ColdBO(config(confirmations=0, hybridRandom=2))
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
        payload = config(confirmations=0, hybridRandom=2)
        payload["targetsList"][1]["constraints"] = {"enable": True, "max_side_ratio": 80}
        policy = ColdBO(payload)
        policy.archived_slopes = {"Eff": {"Va": 1e-4}, "Freq": {"Va": 1e-5}}   # 混合开局没有轴向点：方向来自归档斜率
        policy._initial = [policy._point([0.5], "baseline", "基准"), policy._point([0.4], "sensitivity", "t"),
                           policy._point([0.6], "sensitivity", "t")]         # 三个开局点排在一条线上：频率随 Va 上升
        policy._max_calls = None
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

    def test_stability_is_required_for_objective(self):
        payload = config()
        payload["targetsList"][0]["constraints"] = {"enable": True, "max_fluc": 10}
        # 「目标模式判据」12-12 删掉了：旧存档里还带着这个键，也不该再生效
        payload["targetsList"].append({"name": "Mode", "path": "mode", "extractMethod": "0d_scalar"})
        payload["algo"]["bo"]["modeMetric"] = "Mode"
        policy = ColdBO(payload)
        self.assertNotIn("Mode", [bound.metric for bound in policy.limits])
        observation = {"Eff": 50, "Freq": 5.8, "Eff_fluc_rel": 0.08}
        self.assertEqual(policy.assess({"Eff": 50, "Freq": 5.8})["status"], "unavailable")
        self.assertIsNone(policy.assess({**observation, "Eff_fluc_rel": 0.11})["objective"])
        self.assertTrue(policy.assess({**observation, "Mode": 0})["feasible"])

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


class SolverStopTests(unittest.TestCase):
    """点了终止之后（12-11）：中止发出后等求解器真的停下，不立刻往上走去关工程。
    没理会中止、照常算完的这一点照常读结果；被中止的、或者看不出算完的，才算中断。"""

    @staticmethod
    def stop_after_start(modeler):
        # 在确认发起求解后模拟按下停止。提交前停止另测，不能触发真实启动。
        from engine.cst_wrapper import task_status_flags
        effect = modeler.start_solver.side_effect
        def started():
            if effect:
                effect()
            task_status_flags["t1"] = "stopping"
        modeler.start_solver.side_effect = started
        return patch.dict(task_status_flags, {"t1": "running"})

    def pic_run(self, folder, running, states, finished=True, return_code=1):
        """一个 PIC 运行的现场：假的结果接口，加上求解器启动后 CST 自己写的记录（Model.log、simulation_overview.json）。"""
        project_path = Path(folder) / "point.cst"
        result_dir = project_path.with_suffix("") / "Result"
        result_dir.mkdir(parents=True)
        modeler = Mock()
        modeler.is_solver_running.side_effect = running              # 按调用次序依次返回
        modeler.GetNumberOfParameters.return_value = 1
        modeler.GetParameterName.return_value = "Va"
        modeler.GetParameterNValue.return_value = 500000
        modeler.get_active_solver_name.return_value = "PT PIC"
        modeler.get_solver_run_info.side_effect = states
        project = Mock(model3d=modeler)

        def write_native_results():
            (result_dir / "Model.log").write_text(
                "PIC solver finished successfully" if finished else "Solver aborted by user", encoding="utf-8")
            (result_dir / "simulation_overview.json").write_text(json.dumps(
                {"solver_runs_and_tasks": {"solver_run": {"opt_par_run_id": 1, "return_code": return_code}}}),
                encoding="utf-8")
        modeler.start_solver.side_effect = write_native_results
        cst_results = SimpleNamespace(ProjectFile=Mock())
        tree = cst_results.ProjectFile.return_value.get_3d.return_value
        tree.get_parameter_combination.return_value = {"Va": 500000}
        curve = tree.get_result_item.return_value
        curve.get_xdata.return_value = np.arange(61)
        curve.get_ydata.return_value = np.full(61, 1.4e9)
        target = {"name": "Power", "path": r"Tables\\1D Results\\Power", "multiplier": 1e-9}
        return project, str(project_path), target, cst_results, modeler

    def solve(self, project, path, target, cst_results, cfg):
        cfg = {"requireFreshResults": True, "stableTime": 30, "paramSettle": 0, "pollInterval": 1, "task_id": "t1", **cfg}
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("engine.cst_wrapper.time.sleep"))
        stack.enter_context(patch("engine.cst_wrapper.ErrorPackager"))
        stack.enter_context(patch.dict("sys.modules", {"cst": SimpleNamespace(results=cst_results), "cst.results": cst_results}))
        tree = cst_results.ProjectFile.return_value.get_3d.return_value
        tree.get_run_ids.return_value = [0]
        item = tree.get_result_item.return_value
        item.run_id, item.treepath = 0, target["path"]
        item.get_parameter_combination.return_value = {"Va": 500000}
        stack.enter_context(self.stop_after_start(project.model3d))
        return run_single_simulation(project, {"Va": 500000}, [target], cfg, path)

    def test_a_run_that_ignores_the_abort_and_finishes_keeps_its_result(self):
        with TemporaryDirectory() as folder:
            # 写参数前空闲；启动确认；停止指令到了还在跑；再过一轮算完了
            project, path, target, cst_results, modeler = self.pic_run(
                folder, [False, True, True, False], [{"state": "FINISHED", "message": "ok"}])
            result = self.solve(project, path, target, cst_results, {})
        modeler.abort_solver.assert_called_once_with()
        project.save.assert_called_once()
        self.assertAlmostEqual(result["Power"], 1.4)                # 结果照常读出来，没有当成中断
        self.assertNotIn("error", result)

    def test_an_aborted_run_is_an_interruption(self):
        for states, finished, code in (([{"state": "ABORTED", "message": "Solver aborted"}], True, 1),        # 接口报的是中止
                                       ([{"state": "FINISHED", "message": "ok"}], False, 0),                   # 接口没报，记录里没有算完的痕迹
                                       ([{"state": "FINISHED", "message": "ok"}], True, 0)):                  # 有完成的那句话，退出码却不对
            with self.subTest(states=states, finished=finished, code=code), TemporaryDirectory() as folder:
                project, path, target, cst_results, modeler = self.pic_run(
                    folder, [False, True, True, False], states, finished=finished, return_code=code)
                with patch("engine.cst_wrapper.ErrorPackager") as packager, self.assertRaises(InterruptedError):
                    self.solve(project, path, target, cst_results, {})
                packager.assert_not_called()                       # 停止不是求解失败：不打包报错
                project.save.assert_called_once()                   # 工程照常保存，之前的点不受影响

    def test_an_abort_is_waited_for_before_anything_else_happens(self):
        modeler = Mock()
        modeler.GetNumberOfParameters.return_value = 0
        modeler.is_solver_running.side_effect = [False, True, True, True, False]
        modeler.get_solver_run_info.return_value = {"state": "ABORTED", "message": "Solver aborted"}
        with patch("engine.cst_wrapper.time.sleep"), patch("engine.cst_wrapper.ErrorPackager"), \
                self.stop_after_start(modeler), self.assertRaises(InterruptedError):
            run_single_simulation(Mock(model3d=modeler), {}, [], {
                "requireFreshResults": True, "paramSettle": 0, "pollInterval": 1, "task_id": "t1"}, "dummy.cst")
        modeler.abort_solver.assert_called_once_with()
        self.assertEqual(modeler.is_solver_running.call_count, 5)  # 以前中止一发出就出循环；现在等它真的停下

    def test_without_native_records_the_interface_state_decides(self):
        # 不是 PIC（没有 CST 自己写的完成记录可查）：接口说算完就算完，说中止就中断
        for state, outcome in (("FINISHED", "kept"), ("ABORTED", "interrupted"), ("CANCELLED", "interrupted")):
            with self.subTest(state=state):
                modeler = Mock()
                modeler.GetNumberOfParameters.return_value = 0
                modeler.is_solver_running.side_effect = [False, True, True, False]
                modeler.get_solver_run_info.return_value = {"state": state, "message": "m"}
                project = Mock(model3d=modeler)
                cst_results = SimpleNamespace(ProjectFile=Mock())
                with patch("engine.cst_wrapper.time.sleep"), patch("engine.cst_wrapper.ErrorPackager") as packager, \
                        patch.dict("sys.modules", {"cst": SimpleNamespace(results=cst_results),
                                                   "cst.results": cst_results}), \
                        self.stop_after_start(modeler):
                    if outcome == "kept":                          # 没有被当成中断：照常往下走去读结果
                        self.assertEqual(run_single_simulation(project, {}, [], {
                            "requireFreshResults": True, "paramSettle": 0, "pollInterval": 1, "task_id": "t1"},
                            "dummy.cst"), {})
                    else:
                        with self.assertRaises(InterruptedError):
                            run_single_simulation(project, {}, [], {
                                "requireFreshResults": True, "paramSettle": 0, "pollInterval": 1, "task_id": "t1"},
                                "dummy.cst")
                project.save.assert_called_once()
                packager.assert_not_called()

    def test_watchdog_timeout_while_stopping_is_an_interruption(self):
        modeler = Mock()
        modeler.GetNumberOfParameters.return_value = 0
        modeler.is_solver_running.side_effect = [False] + [True] * 20
        with patch("engine.cst_wrapper.time.sleep"), patch("engine.cst_wrapper.ErrorPackager") as packager, \
                self.stop_after_start(modeler), self.assertRaises(InterruptedError):
            run_single_simulation(Mock(model3d=modeler), {}, [], {
                "requireFreshResults": True, "paramSettle": 0, "pollInterval": 1, "solverTimeout": 2, "task_id": "t1"},
                "dummy.cst")
        packager.assert_not_called()

    def test_older_optimizers_are_interrupted_once_the_solver_stops(self):
        modeler = Mock()
        modeler.GetNumberOfParameters.return_value = 1
        modeler.GetParameterName.return_value = "Va"
        modeler.GetParameterSValue.return_value = "1"
        modeler.GetParameterNValue.return_value = 1
        modeler.is_solver_running.side_effect = [False, True, True, False]
        with patch("engine.cst_wrapper.time.sleep"), patch("engine.cst_wrapper.ErrorPackager"), \
                self.stop_after_start(modeler), self.assertRaises(InterruptedError):
            run_single_simulation(Mock(model3d=modeler), {"Va": 1}, [], {"pollInterval": 1, "task_id": "t1", "requireFreshResults": False}, "dummy.cst")
        modeler.abort_solver.assert_called_once_with()
        self.assertEqual(modeler.is_solver_running.call_count, 4)

    def test_stop_flag_that_never_comes_changes_nothing(self):
        modeler = Mock()
        modeler.GetNumberOfParameters.return_value = 0
        modeler.is_solver_running.side_effect = [False, True, True, False]
        modeler.get_solver_run_info.return_value = {"state": "ERROR", "message": "No valid mesh available"}
        project = Mock(model3d=modeler)
        with patch("engine.cst_wrapper.time.sleep"), patch("engine.cst_wrapper.ErrorPackager"), \
                patch.dict("engine.cst_wrapper.task_status_flags", {"t1": "running"}, clear=True):
            result = run_single_simulation(project, {}, [], {
                "requireFreshResults": True, "paramSettle": 0, "pollInterval": 1, "task_id": "t1"}, "dummy.cst")
        self.assertEqual(result, {"error": "No valid mesh available"})
        modeler.abort_solver.assert_not_called()


class RunCompletedTests(unittest.TestCase):
    """CST 自己写的记录里，这一轮 PIC 是不是正常算完的（停止指令发出后才查）。"""

    def write(self, folder, log, return_code, with_overview=True):
        result = Path(folder) / "Result"
        result.mkdir()
        (result / "Model.log").write_text(log, encoding="utf-8")
        if with_overview:
            (result / "simulation_overview.json").write_text("\n".join(json.dumps(
                {"solver_runs_and_tasks": {"solver_run": {"opt_par_run_id": i, "return_code": code}}})
                for i, code in enumerate([1, return_code], start=1)), encoding="utf-8")     # 追加的：最后一段是这一轮
        return result

    def test_the_incident_of_12_11_counts_as_finished(self):
        with TemporaryDirectory() as folder:
            result = self.write(folder, "2026-12-11 19:37:23   Maximum excitation signal time simulated, solver finished "
                                        "successfully. More...\n2026-12-11 19:37:23   Solver finished at: 2026-12-11 19:37:23\n", 1)
            before = _file_timestamp(result / "Model.log") - 10
            self.assertIs(_run_completed(result, {"Model.log": before}), True)      # 这一轮重写过 Model.log

    def test_unfinished_or_failed_runs_do_not_count(self):
        cases = {
            "aborted": ("Solver aborted by user\n", 1, True),
            "error": ("solver finished successfully\n*** error *** something broke\n", 1, True),
            "bad_return_code": ("solver finished successfully\n", 0, True),
        }
        for case, (log, code, overview) in cases.items():
            with self.subTest(case=case), TemporaryDirectory() as folder:
                result = self.write(folder, log, code, overview)
                self.assertIs(_run_completed(result, {}), False)

    def test_a_log_older_than_the_run_does_not_count_and_missing_files_are_inconclusive(self):
        with TemporaryDirectory() as folder:
            result = self.write(folder, "solver finished successfully\n", 1)
            after = _file_timestamp(result / "Model.log")
            self.assertIs(_run_completed(result, {"Model.log": after}), False)      # 这一轮没有重写 Model.log
        with TemporaryDirectory() as folder:
            self.assertIs(_run_completed(Path(folder) / "Result", {}), False)       # 连 Model.log 都没有：这一轮没有算完
        with TemporaryDirectory() as folder:
            result = self.write(folder, "solver finished successfully\n", 1)
            (result / "simulation_overview.json").write_text("{not json", encoding="utf-8")
            self.assertIs(_run_completed(result, {}), None)                          # 记录读不出来：不下结论


class CstCloseTests(unittest.TestCase):
    """关工程带着超时（12-11）：卡住就结束这个任务自己起的 CST 进程，任务照常收尾。"""

    def test_closing_normally(self):
        resource = Mock()
        with patch.object(task_bo, "_kill_cst") as kill:
            self.assertEqual(task_bo._close_cst(resource, "t", "工程", 4242), "closed")
        resource.close.assert_called_once_with()
        kill.assert_not_called()

    def test_a_hanging_close_ends_with_the_cst_process_killed(self):
        release = Event()

        def close():                          # 求解器还在跑或者前端卡着：close() 不返回，进程被结束后才报错回来
            release.wait(5)
            raise RuntimeError("RPC server unavailable")
        resource = Mock()
        resource.close.side_effect = close
        killed = []

        def kill(pid, task_id):
            killed.append((pid, task_id))
            release.set()
            return True
        with patch.object(task_bo, "CST_CLOSE_TIMEOUT", 0.2), patch.object(task_bo, "_kill_cst", side_effect=kill):
            self.assertEqual(task_bo._close_cst(resource, "t", "工程", 4242), "killed")
        self.assertEqual(killed, [(4242, "t")])

    def test_without_a_process_number_a_hanging_close_just_waits(self):
        resource = Mock()
        resource.close.side_effect = lambda: time.sleep(0.4)
        with patch.object(task_bo, "CST_CLOSE_TIMEOUT", 0.1), patch.object(task_bo, "_kill_cst") as kill:
            self.assertEqual(task_bo._close_cst(resource, "t", "工程"), "hung")
        kill.assert_not_called()

    def test_kill_only_touches_cst_processes(self):
        with patch.object(task_bo.subprocess, "run") as run:
            with patch.object(task_bo, "_cst_image", return_value="notepad.exe"):
                self.assertFalse(task_bo._kill_cst(4242, "t"))       # 进程号被别的程序占了：不动
            with patch.object(task_bo, "_cst_image", return_value=None):
                self.assertFalse(task_bo._kill_cst(4242, "t"))       # 查不清是什么程序：也不动
            with patch.object(task_bo, "_cst_image", return_value=""):
                self.assertTrue(task_bo._kill_cst(4242, "t"))        # 已经退出
        run.assert_not_called()
        self.assertFalse(task_bo._kill_cst(None, "t"))
        self.assertFalse(task_bo._kill_cst("not a pid", "t"))

    def test_kill_ends_the_process_tree_and_waits_for_it_to_go(self):
        names = ["cst design environment.exe", ""]
        with patch.object(task_bo, "_cst_image", side_effect=lambda pid: names.pop(0)), \
                patch.object(task_bo.subprocess, "run") as run:
            self.assertTrue(task_bo._kill_cst(4242, "t"))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][1:], ["/PID", "4242", "/T", "/F"])

    def test_image_name_is_read_from_tasklist(self):
        reply = Mock(stdout='"CST DESIGN ENVIRONMENT.exe","4242","Console","1","123,456 K"\n')
        with patch.object(task_bo.subprocess, "run", return_value=reply) as run:
            self.assertEqual(task_bo._cst_image(4242), "cst design environment.exe")
        self.assertEqual(run.call_args.args[0][1:], ["/FI", "PID eq 4242", "/FO", "CSV", "/NH"])
        # 没有这个进程号：tasklist 答一句随系统语言变的话，没有带引号的那一行；这和“查不了”要分开
        with patch.object(task_bo.subprocess, "run", return_value=Mock(stdout="信息: 没有运行的任务匹配指定标准。\r\n")):
            self.assertEqual(task_bo._cst_image(4242), "")
        with patch.object(task_bo.subprocess, "run", return_value=Mock(stdout="INFO: No tasks are running which match the specified criteria.\r\n")):
            self.assertEqual(task_bo._cst_image(4242), "")
        with patch.object(task_bo.subprocess, "run", return_value=Mock(stdout="")):
            self.assertIsNone(task_bo._cst_image(4242))
        with patch.object(task_bo.subprocess, "run", side_effect=OSError("no tasklist")):
            self.assertIsNone(task_bo._cst_image(4242))

    def test_the_stale_lock_is_removed_only_inside_the_task_archive(self):
        with TemporaryDirectory() as name:
            runs = Path(name) / "runs"
            (runs / "t" / "original").mkdir(parents=True)
            lock = runs / "t" / "original" / "Model.lok"
            lock.write_text("locked")
            elsewhere = Path(name) / "somewhere else"
            elsewhere.mkdir()
            other = elsewhere / "Model.lok"
            other.write_text("keep")
            with patch.object(task_bo, "ARCHIVE_ROOT", runs):
                task_bo._drop_stale_lock(runs / "t" / "original.cst", "t")
                task_bo._drop_stale_lock(elsewhere / "original.cst", "t")
            self.assertFalse(lock.exists())
            self.assertTrue(other.exists())


class ColdBOApiTests(unittest.TestCase):
    def setUp(self):
        # 临时文件库，每个会话各用各的连接，和正式环境一样。不用内存库：那种建法所有线程共用一个连接，
        # 测试线程轮询读库和引擎线程写点会撞在同一个连接上（事务被对方回滚），时过时不过
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)            # 最后执行：连接池关掉以后才轮到删文件
        self.folder = Path(temp.name)
        engine = create_engine(f"sqlite:///{(self.folder / 'test.db').as_posix()}",
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)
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
        self.worker = None
        self.go_on = None
        # 最先执行的清理：断言半路失败时先把引擎放行、发终止、等它退出，再轮到撤替身
        self.addCleanup(self.quiesce)

    def quiesce(self):
        """反过来的话（先撤替身），还活着的引擎线程会拿着真的仿真入口和真库接着往下跑：
        对着假工程等满 120 秒，再把错误包和检查点写进项目里。"""
        if self.go_on is not None:
            self.go_on.set()
        worker = self.worker
        if worker is None or not worker.is_alive():
            return
        deadline = time.monotonic() + 20
        while worker.is_alive() and time.monotonic() < deadline:
            running = self.client.get("/api/get_running_task").json()
            if running.get("task_id"):
                self.client.post(f"/api/stop_optimization/{running['task_id']}")
            worker.join(0.5)

    def launch(self, kind, precision=None):
        payload = config(kind=kind, search=1, confirmations=0, hybridRandom=2)      # 3 个开局点 + 1 个搜索步
        payload["algo"]["bo"]["parameterDecimals"] = precision
        payload["cstPath"] = str(self.source)
        response = self.client.post("/api/start_optimization", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["total_gen"], 4)
        return response.json()["task_id"]

    def test_api_saves_new_samples_and_uses_private_copy(self):
        for precision in (None, 2):                       # 普通精度和两位小数的网格各走一遍
            with self.subTest(precision=precision):
                self.run.reset_mock()
                self.run.side_effect = [{"Eff": 80, "Freq": 6.9}, {"Eff": 51, "Freq": 5.79,
                                        "Eff_curve": {"x": [20, 21], "y": [50, 52]}},
                                        {"Eff": 52, "Freq": 5.8}, {"Eff": 53, "Freq": 5.81}]
                task_id = self.launch("BO-COLD", precision)
                with self.session() as db:
                    rows = db.query(Individual).filter_by(task_id=task_id).order_by(Individual.gen_index).all()
                    self.assertEqual([r.score for r in rows], [None, 51, 52, 53])
                    self.assertEqual(db.query(Waveform).filter_by(task_id=task_id).count(), 1)
                    self.assertEqual(db.get(Task, task_id).status, "completed")
                    snapshot = db.get(Checkpoint, task_id)   # 跑完不删：留下的是完成快照，不再是断点
                    self.assertEqual((snapshot.gen, bool(snapshot.finished)), (4, True))
                args = self.run.call_args.args
                self.assertTrue(args[3]["requireFreshResults"])
                self.assertEqual(args[3].get("parameterPrecision"), {"Va": 2} if precision else None)
                self.assertNotEqual(Path(args[4]), self.source)
                self.assertEqual(self.source.read_bytes(), b"archive")
                history = self.client.get(f"/api/get_task_data/{task_id}?include_waveforms=false").json()
                self.assertEqual(history["trend_data"]["Eff"], [None, 51, 52, 53])
                self.assertTrue((self.folder / "runs" / task_id / "summary.json").is_file())

    def test_resume_keeps_interrupted_attempt_and_verifies_baseline_before_search(self):
        self.run.side_effect = [InterruptedError("stop"), *[{"Eff": 51, "Freq": 5.8}] * 3]
        task_id = self.launch("BO-COLD")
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
        self.assertEqual(submitted[0], submitted[1])
        self.assertTrue(self.run.call_args_list[1].args[3]["verifyBaseline"])
        self.assertEqual(len(set(submitted)), 3)

    def test_a_hanging_close_ends_with_the_cst_process_killed_and_the_task_finished(self):
        # 12-11：点了终止，关工程时求解器还在跑，close() 一直不返回，后端一直停在 stopping
        self.run.side_effect = [{"Eff": 51, "Freq": 5.8}] * 4
        self.cst.new.return_value.pid.return_value = 4242
        release, locks = Event(), []

        def close():
            # 关工程卡住；这时工作副本里还留着 CST 的锁文件
            lock = next((self.folder / "runs").glob("*/original.cst")).with_suffix("") / "Model.lok"
            lock.parent.mkdir(exist_ok=True)
            lock.write_text("locked")
            locks.append(lock)
            release.wait(10)
        project = self.cst.new.return_value.open_project.return_value
        project.close.side_effect = close
        killed = []

        def kill(pid, task_id):
            killed.append((pid, task_id))
            release.set()
            return True
        with patch.object(task_bo, "CST_CLOSE_TIMEOUT", 0.2), patch.object(task_bo, "_kill_cst", side_effect=kill):
            task_id = self.launch("BO-COLD")
        self.assertEqual(killed, [(4242, task_id)])
        self.assertEqual(len(locks), 1)
        self.assertFalse(locks[0].exists())                    # 锁文件清掉了，下次打开工程不会被占着
        self.cst.new.return_value.close.assert_not_called()    # 进程被结束后不再去断开环境
        with self.session() as db:
            self.assertEqual(db.get(Task, task_id).status, "completed")     # 任务照常收尾
        self.assertTrue((self.folder / "runs" / task_id / "summary.json").is_file())

    def test_llm_records_endpoint_serves_the_call_log_and_the_review_file(self):
        task_id = self.launch("BO-COLD")
        llm = self.folder / "runs" / task_id / "llm"
        llm.mkdir(parents=True)
        (llm / "llm_log.jsonl").write_text("\n".join([
            json.dumps({"ts": 1700000000, "tag": "precheck", "model": "m", "latency_s": 3.5, "usage": {"total_tokens": 99},
                        "prompt": "p", "response": '```json\n{"risk_level": "medium"}\n```'}),
            "{not finished yet",                                     # 任务还在跑：最后一行没写完
            json.dumps({"ts": 1700000100, "tag": "quota", "model": "m", "reasoning": "thinking", "response": "{}"}),
        ]), encoding="utf-8")
        (llm / "review.json").write_text(
            json.dumps({"agent_reply": "done", "tool_calls": [{"tool": "task_status"}, "junk"]}), encoding="utf-8")
        with patch.object(main, "ARCHIVE_ROOT", self.folder / "runs"):
            listing = self.client.get(f"/api/llm/records/{task_id}").json()
            first = self.client.get(f"/api/llm/records/{task_id}/log-0").json()
            second = self.client.get(f"/api/llm/records/{task_id}/log-2").json()
            review = self.client.get(f"/api/llm/records/{task_id}/review").json()
            self.assertEqual(self.client.get(f"/api/llm/records/{task_id}/log-9").status_code, 404)
            self.assertEqual(self.client.get("/api/llm/records/no%20such").json()["status"], "error")   # 编号里不能带别的东西
            self.assertEqual(self.client.get("/api/llm/records/no_such_task").json()["records"], [])
        self.assertEqual([r["id"] for r in listing["records"]], ["log-0", "log-2", "review"])
        self.assertEqual([(r["tag"], r["tokens"], r["has_reasoning"]) for r in listing["records"]],
                         [("precheck", 99, False), ("quota", None, True), ("review_file", None, False)])
        self.assertIn("medium", listing["records"][0]["preview"])
        self.assertEqual((first["prompt"], first["reasoning"], "risk_level" in first["response"]), ("p", "", True))
        self.assertEqual(second["reasoning"], "thinking")
        self.assertEqual(json.loads(review["response"]), {"复盘报告": "done", "用过的工具": ["task_status"]})

    def test_llm_options_endpoint_names_the_models_without_the_key(self):
        """名额的模型、思考强度下拉框用的只读接口：只给模型名字，不给密钥。"""
        from engine import tube_archive
        config = {"base_url": "https://example.invalid/v4", "api_key": "secret-key", "model": "m1", "fallback_models": ["m2"]}
        with patch("engine.llm_advisor.read_llm_config", return_value=config):
            body = self.client.get("/api/llm/options")
        payload = body.json()
        choices = payload.pop("windowTubes")
        self.assertEqual(payload, {"available": True, "model": "m1", "fallback": ["m2"], "efforts": ["low", "high", "max"]})
        self.assertEqual([o["value"] for o in choices], list(tube_archive.CROSS_TUBE_STATS))
        for option in choices:
            self.assertIn("GHz", option["label"])
            self.assertIn(option["label"], tube_archive.cross_tube_window_text([option["value"]]))
        self.assertNotIn("secret-key", body.text)
        with patch("engine.llm_advisor.read_llm_config", return_value=None):
            self.assertEqual(self.client.get("/api/llm/options").json()["available"], False)   # 没配置大模型：下拉框只有“默认”

    def test_pause_is_reported_while_running_and_dropped_when_the_task_ends(self):
        runs = self.folder / "runs"
        calls = []
        reached, go_on = Event(), Event()
        self.go_on = go_on

        def simulated(*args, **kwargs):
            calls.append(1)
            task_folder = next(p for p in runs.iterdir() if p.is_dir())
            if len(calls) == 2:                        # 第二个点算到一半来了暂停请求，等外面说“继续”才放行
                (task_folder / "pause_requested").write_text("paused", encoding="utf-8")
                reached.set()
                go_on.wait(10)
            if len(calls) == 4:                        # 最后一个点算到一半又来一个：算完这一点引擎会停在点间隙
                (task_folder / "pause_requested").write_text("paused", encoding="utf-8")
            return {"Eff": 51, "Freq": 5.8}
        self.run.side_effect = simulated
        launched = {}
        with patch.object(main, "ARCHIVE_ROOT", runs), patch("time.sleep", lambda seconds: None):   # 点间隙的等待改成空转
            worker = Thread(target=lambda: launched.update(id=self.launch("BO-COLD")))
            self.worker = worker
            worker.start()
            self.assertTrue(reached.wait(10))
            running = self.client.get("/api/get_running_task").json()
            self.assertEqual((running["status"], running["pause_requested"], running["paused"]), ("success", True, False))
            self.assertEqual(self.client.post(f"/api/resume_pause/{running['task_id']}").json()["message"], "已撤销暂停请求")
            self.assertFalse(self.client.get("/api/get_running_task").json()["paused"])
            go_on.set()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not self.client.get("/api/get_running_task").json()["paused"]:
                Event().wait(0.02)                     # 等最后一个点算完、引擎停在点间隙
            paused = self.client.get("/api/get_running_task").json()
            self.assertEqual((paused["pause_state"], paused["paused"]), ("paused", True))
            # 停着的时候强制终止：任务结束后那个没解除的暂停请求要清掉，不然下次续跑一上来就停
            self.assertEqual(self.client.post(f"/api/stop_optimization/{running['task_id']}").json()["status"], "success")
            worker.join(15)
            self.assertFalse(worker.is_alive())
            self.assertFalse((runs / launched["id"] / "pause_requested").exists())
            self.assertEqual(self.client.get("/api/get_running_task").json()["status"], "none")
        with self.session() as db:
            self.assertEqual(db.get(Task, launched["id"]).status, "stopped")
            rows = db.query(Individual).filter_by(task_id=launched["id"]).order_by(Individual.gen_index).all()
        marks = [r.metrics_json["_bo"] for r in rows]
        self.assertEqual([m["restart"] for m in marks], [False] * 4)                   # 这四个点都不是重启步
        self.assertEqual([m["radius"] is None for m in marks], [True, True, True, False])   # 开局点没有信赖域，搜索步有
        self.assertEqual(task_bo.PHASES["sensitivity"], "开局设计")


class HybridStartTests(unittest.TestCase):
    """混合开局（铺开点 + 基准点附近的联合扰动）和 LLM 开局建议点的校验。"""

    @staticmethod
    def variables():
        return [params("anode_cavity_r", 25.5, 29.3, 32.5), params("anode_cavity_angle", 12, 15, 22),
                params("cathode_r", 8, 11, 14), params("slot_angle", 6, 8.5, 14),
                params("slot_z2", 27, 33, 39), params("plug_angle", 13, 17, 22),
                params("Va", 390000, 450000, 610000), params("slot_z1", 15, 15, 15, False),
                params("anode_h", 48, 48, 48, False)]

    def test_hybrid_design_is_spread_points_plus_joint_probes(self):
        payload = config(parameters=self.variables(), search=28)
        payload["algo"]["bo"].update(hybridRandom=10, centeredSlot=True, parameterDecimals=2)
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

    def test_spread_only_opening_when_joint_probes_are_switched_off(self):
        """纯铺开（对照试验里普通 BO 的开局）：关了联合扰动，开局只剩基准点和铺开点，预算跟着少。"""
        payload = config(parameters=self.variables(), search=28)
        payload["algo"]["bo"].update(hybridRandom=10, jointPerturbation=False)
        policy = ColdBO(payload)
        self.assertEqual(len(policy.initial), 11)
        self.assertEqual([p["label"] for p in policy.initial], ["基准"] + ["铺开"] * 10)
        self.assertEqual(policy.max_calls, 42)
        # 铺开的点和带着联合扰动时一样，只是少了那 4 个
        payload["algo"]["bo"].pop("jointPerturbation")
        self.assertEqual([p["x"] for p in policy.initial], [p["x"] for p in ColdBO(payload).initial][:11])
        # 开局建议点照样顶替铺开点
        policy.warm_points = [[0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]]
        policy.rebuild_initial()
        self.assertEqual(len(policy.initial), 11)
        self.assertEqual(policy.initial[1]["label"], "开局建议")
        payload["algo"]["bo"]["jointPerturbation"] = "no"
        with self.assertRaisesRegex(ValueError, "联合扰动开关"):
            ColdBO(payload)

    def test_warm_points_replace_spread_points_and_ignore_duplicates(self):
        payload = config(parameters=self.variables(), search=28)
        payload["algo"]["bo"].update(hybridRandom=10, parameterDecimals=2)
        policy = ColdBO(payload)
        policy.warm_points = [[0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8], list(policy.anchor), [1.5, 0, 0, 0, 0, 0, 0]]
        initial = policy.initial
        offered = [p for p in initial if p["label"] == "开局建议"]
        self.assertEqual(len(offered), 2)          # 与基准点重复的那条被换成铺开点
        self.assertEqual(offered[0]["x"], [0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8])
        self.assertEqual(offered[1]["x"][0], 1.0)  # 越界的建议被夹回框内
        self.assertEqual(len([p for p in initial if p["label"] == "铺开"]), 8)

    def test_warm_designs_are_validated_before_use(self):
        from engine import llm_hooks
        payload = config(parameters=self.variables(), search=28)
        payload["algo"]["bo"].update(parameterDecimals=2)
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


class TubePromptTests(unittest.TestCase):
    def test_warm_start_prompt_carries_the_tube_description(self):
        from engine import llm_hooks
        prompt = llm_hooks.warm_start_prompt(ColdBO(config()), {"tube": "TUBE-TEXT"})
        self.assertIn("## 管型\nTUBE-TEXT", prompt)                                     # 标题不再写“建模历史树”，内容是几何级描述
        self.assertNotIn("本工程的 CST 建模历史树", prompt)
        self.assertIn("TUBE-TEXT", prompt)
        self.assertIn("- Freq: [5.7, 5.9]", prompt)                                      # 带内靠近偏好已删：约束表里不带“越接近越好”
        self.assertNotIn("越接近", prompt)


class HybridKitTests(unittest.TestCase):
    """三件套在引擎里的开关：归档轴向斜率回退、方向表、B-H 推导、开局提示词的拼接。"""

    def test_archived_slopes_fill_in_when_the_hybrid_layout_has_no_axial_points(self):
        payload = config(parameters=[params("len", 1, 5, 10)], search=3)
        policy = ColdBO(payload)
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"Eff": 10.0, "Freq": 5.8}, 1.0)
        self.assertEqual(policy._sensitivities(state["records"], "Eff")[1], [])       # 混合开局没有轴向点
        policy.archived_slopes = {"Eff": {"len": -2.0}}                               # 物理单位：每 mm
        grad, known = policy._sensitivities(state["records"], "Eff")
        self.assertEqual(known, ["len"])
        self.assertAlmostEqual(grad[0], -2.0 * policy.width[0])                      # 换成当前的归一化坐标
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
        """真机上的情况：方向表来源任务 C12-B 的 anode_h / slot_z1 / coaxial_in_r 与当前任务不同，表里要说明。"""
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
        self.assertIn("缺少邻模自身频率", text)
        self.assertNotIn("202 kV", text)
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
        self.assertIn("灵敏度方向在仿真采样范围内也可能改变，超出仿真采样范围属于外推", prompt)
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
    """真实运行路径上的几处防护：单位差三个量级、续跑沿用建议点、模型留痕、基准点实测取本次运行的第 1 个点。"""

    def test_design_with_kilovolts_is_rescaled_not_dropped(self):
        from engine import llm_hooks
        policy = ColdBO(config(parameters=[params("Va", 400000, 500000, 600000), params("r", 20, 25, 30)]))
        designs = {"designs": [{"params": {"Va": 480, "r": 22}}, {"params": {"Va": 50, "r": 22}}, {"params": {"Va": 4.8e5, "r": 22}}]}
        points = llm_hooks.parse_warm_designs(policy, designs)
        self.assertEqual(len(points), 1)                                               # 480 kV 和 4.8e5 V 是同一个点，50 不在框内
        self.assertAlmostEqual(points[0][0], (480000 - 400000) / 200000)

    def test_warm_points_survive_a_resume(self):
        payload = config()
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

    def test_baseline_context_is_one_complete_point(self):
        from engine import llm_hooks
        policy = ColdBO(config())
        metrics = {"Eff": 58.0, "Eff_fluc_rel": 0.158, "Freq": 5.325, "Freq_side_ratio": 0.02, "P": 2.0, "P_fluc_rel": 0.13}
        text = llm_hooks.baseline_context_text(policy, {"x": policy.anchor, "metrics": metrics})
        self.assertIn("基准点仿真读数（本次优化的第 1 次仿真", text)
        self.assertIn("Eff 相对波动 0.158", text)
        self.assertIn("Freq 5.325（在带外，要求 5.7–5.9）", text)                      # 频率的带就是任务的约束
        self.assertIn("Freq 杂模比 0.02", text)
        self.assertIn("参数 Va 500 kV", text)
        self.assertIn("本轮目前只有这一条仿真记录", text)
        self.assertIsNone(llm_hooks.baseline_context_text(policy, {"x": policy.anchor, "metrics": {}}))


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
        proposal = policy._search(copy.deepcopy(state), [np.array([0.3]), state["records"][0]["x"]], judge)   # 第二个与已评估点撞车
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
        bh = {"r_a": 21.0, "n": 12, "b": 0.54}                                  # n 是腔数，π 模用 N/2
        alive = {"x": [(475000 - 400000) / 200000, 0.5], "objective": 52.0, "metrics": {"Eff": 52.0, "Freq": 5.7875}}
        ratio, living = llm_hooks.working_ratio(policy, alive, bh, [alive])
        self.assertTrue(living)
        self.assertAlmostEqual(ratio, 475.0 / 475.3, places=2)                   # 基准几何下 π 模阈值 475 kV
        dead = {"x": [0.5, 0.5], "objective": 0.5, "metrics": {"Eff": 0.5, "Freq": 6.0}}
        ratio, living = llm_hooks.working_ratio(policy, dead, bh, [alive, dead])
        self.assertFalse(living)                                                # 读数不到最大值的 5%：死点，按目标中心频率算
        self.assertAlmostEqual(ratio, 500.0 / tube_describe.v_bh(5.8, 21, 11, 0.54, 6), places=4)
        self.assertEqual(llm_hooks.working_ratio(policy, {"x": [0.5, 0.5], "metrics": {}}, {}, []), (None, False))
        # 电压不参与优化（固定参数）时同样能算工作比
        fixed_va = ColdBO(config(parameters=[params("Va", 400000, 500000, 600000, False), params("cathode_r", 10, 11, 12)]))
        fixed_rec = {"x": [0.5], "objective": 52.0, "metrics": {"Eff": 52.0, "Freq": 5.8}}
        ratio, living = llm_hooks.working_ratio(fixed_va, fixed_rec, bh, [fixed_rec])
        self.assertTrue(living)
        self.assertAlmostEqual(ratio, 500.0 / tube_describe.v_bh(5.8, 21, 11, 0.54, 6), places=4)

    def test_working_ratio_uses_the_points_own_bz_and_anode_radius_when_they_are_variables(self):
        """C_260515（10 腔）的 Bz 和 anode_in_r 都是优化变量、阴极固定：固定参数里没有 Bz，原来阈值按 B = 0 算。"""
        from engine import llm_hooks, tube_describe
        policy = ColdBO(config(parameters=[params("Va", 350000, 450000, 500000), params("anode_in_r", 20, 22.5, 25), params("Bz", 0.28, 0.32, 0.38)]))
        bh = {"r_a": 22.5, "r_a_var": "anode_in_r", "n": 10, "b": 0.32, "r_c": 9.5}
        x = [0.5, (21.0 - 20) / 5, (0.36 - 0.28) / 0.1]                          # 425 kV、r_a 21、Bz 0.36
        record = {"x": x, "objective": 50.0, "metrics": {"Eff": 50.0, "Freq": 5.8}}
        ratio, living = llm_hooks.working_ratio(policy, record, bh, [record])
        self.assertTrue(living)
        self.assertAlmostEqual(ratio, 425.0 / tube_describe.v_bh(5.8, 21.0, 9.5, 0.36, 5), places=4)    # 用该点自己的 r_a 和 Bz
        ratio_fixed, _ = llm_hooks.working_ratio(policy, record, {"r_a": 22.5, "n": 10, "b": 0.32, "r_c": 9.5}, [record])
        self.assertAlmostEqual(ratio_fixed, 425.0 / tube_describe.v_bh(5.8, 22.5, 9.5, 0.36, 5), places=4)   # 没给 r_a_var 时 r_a 用 bh 的值，Bz 仍是该点自己的
        self.assertEqual(llm_hooks.working_ratio(policy, record, {"r_a": 22.5, "n": 10, "b": 0.32}, [record]), (None, False))   # 阴极不在任务参数里、又没给 r_c：算不了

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
        self.assertIn("轴向磁场 是优化变量", text)
        self.assertIn("参数 anode_in_r 的基准值", text)
        self.assertIn("随 r_a、r_c、轴向磁场 变化", text)
        self.assertIn("B_ext 是优化变量", tube_describe.bh_derivation_text(
            dict(info, b_expr="B_ext"), 5.9, 0.32, variable_b=True))
        self.assertNotIn("轴向磁场 是优化变量", tube_describe.bh_derivation_text(info, 5.9, 0.32))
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
        policy.set_tube_parameters(cavities=12, anode_inner_radius=21.0, magnetic_field=0.54)   # 工作比列的输入来自管型描述
        state = ColdBO.new_state()
        state["records"] = [{"x": [(475000 - 400000) / 200000, 0.5], "index": 1, "status": "feasible", "objective": 1.4, "feasible": True,
                             "constraints": {"Eff_fluc_rel": 0.1, "Freq": 5.7875, "Eff_fluc_abs": 3.0},
                             "metrics": {"Eff": 52.0, "Freq": 5.7875, "Eff_fluc_rel": 0.1, "Eff_fluc_abs": 3.0}}]
        prompt = llm_hooks.inrun_prompt(policy, state, {"tube": "TUBE", "directions": "DIRECTIONS"})
        self.assertIn("## 管型\nTUBE", prompt)
        self.assertIn("DIRECTIONS", prompt)
        self.assertIn("#1 [feasible] 主目标 1.4；", prompt)
        self.assertIn("工作比 1.00；", prompt)
        self.assertNotIn("波动 3.0", prompt)                                       # 绝对波动不进表，只给相对波动
        self.assertIn("improve|repair|explore", prompt)                            # 角色只有这三个（拉进带角色已删）
        self.assertNotIn("unblock", prompt)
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

    def test_archive_scales_follow_declared_units_not_magnitude(self):
        from engine import tube_archive
        policy = self._policy()
        policy.targets = {"效率 (%)": {}, "功率 (MW)": {}}
        self.assertEqual(tube_archive.metric_definition(policy, "eff"), ("效率 (%)", 1.0))
        self.assertEqual(tube_archive.metric_definition(policy, "pw"), ("功率 (MW)", 0.001))
        policy.targets = {"功率 (GW)": {}, "效率": {"multiplier": 100}}
        self.assertEqual(tube_archive.metric_definition(policy, "pw"), ("功率 (GW)", 1.0))
        self.assertEqual(tube_archive.metric_definition(policy, "eff"), ("效率", 1.0))
        policy.targets = {"功率": {}, "效率损失": {}}
        self.assertIsNone(tube_archive.metric_definition(policy, "pw")[1])
        self.assertIsNone(tube_archive.metric_definition(policy, "eff")[0])

    def test_window_text_reports_conditional_bin_medians_without_implicit_cross_tube_fallback(self):
        from engine import tube_archive
        pts = []
        for wr, eff in ((0.8, 0.0), (0.95, 30.0), (0.95, 40.0), (1.05, 50.0), (1.05, 55.0), (1.15, 20.0), (1.4, 0.0)):
            pts.append({"wr": wr, "eff": eff, "pw": 0.5 if eff >= 5 else None, "alive": eff >= 5, "stable": eff >= 5, "f": 5.8})
        text = tube_archive.window_text(tube_archive._bin_stats(pts, (5.6, 6.0)), "本管归档 7 个点")
        self.assertIn("[1, 1.1)：效率过筛 2/2，过筛者效率中位数 52.5%", text)
        self.assertIn("过筛且频率带内 2/2", text)
        self.assertNotIn("效率峰值在", text)
        self.assertNotIn("起振 100%", text)
        self.assertIn("来自别的管子", tube_archive.CROSS_TUBE_TEXT)                       # 没有归档时的跨管统计也在
        self.assertIn("12 腔 C 波段（179 点，C12-179，5.8 GHz）", tube_archive.CROSS_TUBE_TEXT)
        policy = self._policy()
        self.assertEqual(tube_archive.working_ratio_window_text(policy, "Z:/nope/none.cst", {"n": 10, "cathode_r": 9.5, "r_tip": 22.5}),
                         "")  # 读不到本管归档时不引入别的管子的经验窗口。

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
        cfg["algo"]["bo"].update(hybridRandom=4, seed=21)
        return ColdBO(cfg)

    def test_explicit_laws_replace_the_library(self):
        from engine import llm_hooks, lawlib
        policy = self._policy()
        laws = [["H1", "手册陈述甲"], ["H2", "手册陈述乙"]]
        with patch.object(lawlib, "load_laws", side_effect=AssertionError("不该读规律库")):
            text = llm_hooks._coupling_context(policy, laws=laws)
            prompt = llm_hooks.warm_start_prompt(policy, {"laws": laws, "tube": "TUBE"})
        self.assertIn("[H1] 手册陈述甲", text)
        self.assertIn("[H1] 手册陈述甲", prompt)
        self.assertIn("[H2] 手册陈述乙", prompt)
        self.assertNotIn("已验证物理规律库", prompt)
        self.assertLess(prompt.index("[H1]"), prompt.index("## 管型"))
        self.assertIsNone(llm_hooks._coupling_context(policy, laws=[["H1", ""]]))   # 空陈述 → 不出这一节

    def test_cross_tube_window_can_leave_out_a_tube_without_touching_the_archive(self):
        from engine import tube_archive, archived_slopes
        text = tube_archive.cross_tube_window_text(["c10", "aco_fr"])
        self.assertIn("C 波段（按 10 腔假设，903 点，sim_140576，5.8 GHz）", text)
        self.assertIn("ACO FR", text)
        self.assertNotIn("12 腔", text)
        self.assertIn("12 腔 C 波段（179 点，C12-179，5.8 GHz）", tube_archive.CROSS_TUBE_TEXT)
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
                                         }, True),
                                        ({"structure": "geometry", "archive": False}, False)):
            with ExitStack() as stack:
                stack.enter_context(patch.object(tube_describe, "tube_section", lambda work, p, **kw: "TUBE"))
                stack.enter_context(patch.object(tube_describe, "describe", lambda work, p: ("", None, {})))
                for name in ("regression_slopes", "load_points"):
                    stack.enter_context(patch.object(tube_archive, name, boom))
                for name in ("matching_tasks", "load_archived_slopes"):
                    stack.enter_context(patch.object(archived_slopes, name, boom))
                task_bo.prepare_warm_start(policy, "X.cst", warm_cfg, "t")
            self.assertTrue(warm_cfg["tube"].startswith("TUBE"))
            self.assertEqual("工作比窗口（来自别的管子" in warm_cfg["tube"], expect_window)
            if expect_window:
                self.assertIn("C 波段（按 10 腔假设，903 点，sim_140576，5.8 GHz）", warm_cfg["tube"])
                self.assertNotIn("12 腔", warm_cfg["tube"])
            self.assertNotIn("directions", warm_cfg)
            self.assertNotIn("context", warm_cfg)

    def test_prepare_warm_start_hands_the_tube_parameters_to_the_engine(self):
        """管型描述读到的腔数、阳极内半径、磁场、阴极半径交给策略对象：救活和工作比约束默认就等着它们。"""
        from engine import task_bo, tube_describe
        variables = [params("anode_cavity_r", 25.5, 29.3, 32.5), params("cathode_r", 8, 11, 14),
                     params("Va", 390000, 450000, 610000), params("Bz", 0.5, 0.5, 0.5, False)]
        cfg = config(parameters=variables, search=6)
        cfg["algo"]["bo"].update(hybridRandom=4, seed=21)
        cfg["algo"]["bo"].pop("band")                     # 用引擎默认：模块 1 开着
        policy = ColdBO(cfg)
        self.assertTrue(policy.needs_tube_parameters())
        info = {"n": 12, "r_tip": 22.0, "r_tip_expr": "anode_inner_r", "cathode_r": 11.0}
        calls = {"describe": 0, "section": 0}
        with ExitStack() as stack:
            def fake_describe(work, p):
                calls["describe"] += 1
                return "", None, dict(info)

            def fake_section(work, p, **kw):
                calls["section"] += 1
                self.assertIsNotNone(kw.get("described"))
                return "TUBE"

            stack.enter_context(patch.object(tube_describe, "tube_section", fake_section))
            stack.enter_context(patch.object(tube_describe, "describe", fake_describe))
            warm_cfg = {"structure": "geometry", "archive": False}
            task_bo.prepare_warm_start(policy, "X.cst", warm_cfg, "t")
        self.assertEqual(calls, {"describe": 1, "section": 1})
        self.assertEqual(policy.band["cavities"], 12)
        self.assertFalse(policy.needs_tube_parameters())
        self.assertEqual(policy.bh_inputs(), {"r_a": 22.0, "r_a_var": None, "r_c": 11.0, "n": 12, "b": 0.5})
        # 不带 LLM（没有 structure=geometry）时只调一次 describe，不调 tube_section
        plain = ColdBO(cfg)
        calls = {"describe": 0, "section": 0}
        with ExitStack() as stack:
            stack.enter_context(patch.object(tube_describe, "tube_section", fake_section))
            stack.enter_context(patch.object(tube_describe, "describe", fake_describe))
            task_bo.prepare_warm_start(plain, "X.cst", {}, "t")
        self.assertEqual(calls, {"describe": 1, "section": 0})
        self.assertEqual(plain.band["cavities"], 12)

    def test_prepare_warm_start_without_a_readable_structure_uses_roles_and_the_cavity_count(self):
        """12-21：工程结构读不出来（只拷了 .cst 的工程没有工程文件夹）时，管子参数按“物理角色”和手填的腔数交给策略对象，
        提示词里的管型节换成按它们算的要点（角色表、用户补充的角色、σ 范围、B-H 阈值）和工作比窗口。"""
        from engine import task_bo, tube_describe, tube_archive
        variables = [params("cav_r", 25.5, 29.3, 32.5), params("rc", 8, 11, 14), params("U", 390000, 450000, 610000),
                     params("rin", 20, 21, 22), params("B", 0.5, 0.5, 0.5, False)]
        cfg = config(parameters=variables, search=6, cavities=12, roles={
            "cathode_radius": "rc", "voltage": "U", "anode_inner_radius": "rin", "magnetic_field": "B", "cavity_radius": "cav_r"},
            customRoles=[{"name": "端帽", "param": "B", "note": "测试用的补充角色"}])
        policy = ColdBO(cfg)
        warm_cfg = {"structure": "geometry", "archive": False, "windowTubes": ["c10"]}
        with ExitStack() as stack:
            stack.enter_context(patch.object(tube_describe, "describe", side_effect=FileNotFoundError("没有建模历史树")))
            stack.enter_context(patch.object(tube_describe, "tube_section", Mock(side_effect=AssertionError("读不出结构就不该拼管型节"))))
            stack.enter_context(patch.object(tube_archive, "working_ratio_window_text", lambda *a, **k: "WINDOW"))
            task_bo.prepare_warm_start(policy, "X.cst", warm_cfg, "t")
        tube = warm_cfg["tube"]
        for piece in ("管型要点", "腔数 N = 12（手填）", "阳极内半径 r_a：rin，优化变量 20–22，基准 21",
                      "轴向磁场 B：B，固定 0.5", "Buneman-Hartree", "阴-阳极直径比", "N = 12",
                      "- 阴极半径：rc（优化变量 8–14，基准 11）", "- 阳极内半径：rin（优化变量 20–22，基准 21）",
                      "用户补充的角色", "- 端帽（B，固定 0.5）：测试用的补充角色", "WINDOW"):
            self.assertIn(piece, tube, piece)
        self.assertLess(tube.index("管型要点"), tube.index("WINDOW"))
        self.assertEqual(policy.bh_inputs(), {"r_a": 21.0, "r_a_var": "rin", "r_c": None, "n": 12, "b": 0.5})
        self.assertEqual((policy.band["cavities"], policy.idle_modules(), task_bo.startup_reminder(policy, None)), (12, [], None))
        x = policy._snap(np.array([0.5, 0.5, 0.5, 0.0]))                      # rin 取下限 20：工作比按候选自己的阳极内半径算（U 在量程中点 500 kV）
        self.assertAlmostEqual(policy.working_ratio_at(x), 500.0 / v_bh(5.8, 20, 11, 0.5, 6))

    def test_prepare_warm_start_survives_an_unreadable_structure_with_nothing_to_fall_back_on(self):
        from engine import task_bo, tube_describe
        policy = ColdBO(config(parameters=[params("Va", 390000, 450000, 610000)], search=6))
        warm_cfg = {"structure": "geometry"}
        with patch.object(tube_describe, "describe", side_effect=OSError("没有建模历史树")):
            task_bo.prepare_warm_start(policy, "X.cst", warm_cfg, "t")        # 不抛：任务不能死在第一次仿真之前
        self.assertNotIn("tube", warm_cfg)
        self.assertTrue(policy.needs_tube_parameters())

    def test_the_role_table_and_custom_roles_also_ride_along_when_the_structure_is_read(self):
        from engine import task_bo, tube_describe
        policy = ColdBO(config(parameters=[params("cathode_r", 8, 11, 14), params("Va", 390000, 450000, 610000)],
                               search=6, customRoles=[{"name": "端帽", "param": "cathode_r", "note": "补充角色"}]))
        warm_cfg = {"structure": "geometry", "archive": False}
        with patch.object(tube_describe, "tube_section", lambda work, p, **kw: "TUBE"), \
                patch.object(tube_describe, "describe", lambda work, p: ("", None, {})):
            task_bo.prepare_warm_start(policy, "X.cst", warm_cfg, "t")
        self.assertTrue(warm_cfg["tube"].startswith("TUBE\n\n"))
        self.assertIn("- 阴极半径：cathode_r（优化变量 8–14，基准 11）", warm_cfg["tube"])
        self.assertIn("- 端帽（cathode_r，优化变量 8–14，基准 11）：补充角色", warm_cfg["tube"])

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


PHYSICS = {"workingRatio": {"rA": 21.0, "b": 0.54, "n": 12, "low": 0.9, "high": 1.3, "multiplier": 0.1, "throughout": True}}


class PhysicsAndQuotaTests(unittest.TestCase):
    """工作比约束、搜索阶段的 LLM 名额和成绩单。"""

    @staticmethod
    def variables():
        return [params("anode_cavity_r", 25.5, 29.3, 32.5), params("anode_cavity_angle", 12, 15, 22),
                params("cathode_r", 8, 11, 14), params("slot_angle", 6, 8.5, 14),
                params("slot_z2", 27, 33, 39), params("plug_angle", 13, 17, 22),
                params("Va", 390000, 450000, 610000), params("slot_z1", 15, 15, 15, False),
                params("anode_h", 48, 48, 48, False)]

    def _policy(self, **overrides):
        """overrides 合并进 PHYSICS；要完全不带工作比约束时传 physics=None。"""
        cfg = config(parameters=self.variables(), search=28)
        cfg["algo"]["bo"].update(hybridRandom=10, centeredSlot=True, parameterDecimals=2, seed=21)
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
        np.testing.assert_allclose(policy._physics_adjustment(pool, False), [0.0, np.log(0.1), np.log(0.1)])
        np.testing.assert_allclose(policy._physics_adjustment(pool, True), [0.0, np.log(0.1), np.log(0.1)])   # throughout：有可行点也生效
        policy = self._policy(workingRatio={**PHYSICS["workingRatio"], "throughout": False})
        np.testing.assert_allclose(policy._physics_adjustment(pool, True), [0.0, 0.0, 0.0])    # 只在首个可行点之前生效
        with self.assertRaisesRegex(ValueError, "须为正"):
            self._policy(quota={"every": 0})
        with self.assertRaisesRegex(ValueError, "窗口或乘子"):
            self._policy(workingRatio={**PHYSICS["workingRatio"], "low": 1.4})

    def test_working_ratio_is_on_by_default_once_the_tube_parameters_arrive(self):
        variables = [params("anode_cavity_r", 25.5, 29.3, 32.5), params("cathode_r", 8, 11, 14),
                     params("Va", 390000, 450000, 610000), params("anode_in_r", 20, 22, 25), params("Bz", 0.4, 0.5, 0.6)]
        policy = ColdBO(config(parameters=variables, search=6))                                 # 不配 physics
        wr = policy.physics["workingRatio"]
        self.assertEqual((wr["rA"], wr["b"], wr["n"], wr["rC"], wr["f0"]), (None, None, None, None, 5.8))   # 默认开，管子参数还没到
        pool = np.array([policy._snap(np.array([0.5, 0.5, 0.5, 0.5, 0.6])),      # 阳极内半径 22.5 mm、阴极 11 mm、500 kV、0.52 T
                         policy._snap(np.array([0.5, 0.92, 0.9, 0.5, 0.0])),     # 大阴极、高电压、低磁场
                         policy._snap(np.array([0.5, 0.5, 0.5, 0.0, 0.6]))])     # 阳极内半径 20.0 mm（不同候选自带不同 rA）
        self.assertIsNone(policy.working_ratio_at(pool[0]))                                    # 参数没到：安全返回 None，不抛 TypeError
        np.testing.assert_allclose(policy._physics_adjustment(pool, False), [0.0, 0.0, 0.0])  # 参数没到：不生效
        disabled = ColdBO(config(parameters=variables, search=6, physics={"workingRatio": False}))
        self.assertIsNone(disabled.working_ratio_at(pool[0]))                                  # 显式关闭：也返回 None
        policy.set_tube_parameters(cavities=12, anode_inner_radius=22.0, magnetic_field=0.5, anode_inner_radius_variable="anode_in_r")
        self.assertFalse(policy.needs_tube_parameters())
        # 阳极内半径、磁场、阴极是优化变量：每个候选用自己的值
        for x in pool:
            own = policy.physical(x)
            self.assertAlmostEqual(policy.working_ratio_at(x), own["Va"] / 1e3 / v_bh(5.8, own["anode_in_r"], own["cathode_r"], own["Bz"], 6))
        self.assertNotAlmostEqual(policy.working_ratio_at(pool[0]), policy.working_ratio_at(pool[2]))  # rA 变化会反映到工作比
        self.assertTrue(0.9 <= policy.working_ratio_at(pool[0]) <= 1.3)
        self.assertGreater(policy.working_ratio_at(pool[1]), 1.3)                              # 阈值被大阴极、低磁场压低
        np.testing.assert_allclose(policy._physics_adjustment(pool[:2], False), [0.0, np.log(0.1)])

    def test_quota_steps_bypass_the_acquisition_and_the_trust_region(self):
        policy = self._policy(quota={"count": 5, "every": 5, "proposer": "llm"})
        state = self._state(policy)
        self.assertEqual(policy.quota_step(state), 1)                     # 第 5 个搜索步
        before = (state["radius"], state["successes"], state["failures"])
        forced, entry = task_bo.quota_proposal(policy, state, *self._llm())
        self.assertEqual(forced[1], "名额·LLM·改进")
        point = policy.propose(state, forced=forced)
        self.assertEqual((point["phase"], point["strategy"], point["label"]), ("search", "名额", "名额·LLM·改进"))
        judge = point["selection_audit"]["gp_judge"]
        self.assertTrue(1 <= judge["rank"] <= judge["pool"])              # GP 当时的看法留在裁判记录里
        self.assertEqual(point["selection_audit"]["selected_source"], "名额·LLM·改进")
        policy.observe(state, point, {"Eff": 1.0, "Freq": 4.4, "Eff_fluc_rel": 0.5}, 1.0)
        self.assertEqual((state["radius"], state["successes"], state["failures"]), before)   # 不计信赖域
        self.assertEqual(state["records"][-1]["quota"]["proposer"], "llm")
        self.assertEqual(policy.quota_step(state), None)                  # 第 6 步不是名额步
        self.assertEqual(policy.quota_step(self._state(policy, search_done=24)), 5)      # 第 25 步是最后一个名额
        self.assertIsNone(policy.quota_step(self._state(policy, search_done=25)))       # 第 26 步：名额用完
        policy = self._policy(quota={"count": 2, "every": 5})                             # 不写 proposer：只有 LLM 一种
        self.assertEqual(policy.quota["proposer"], "llm")
        self.assertEqual(policy.quota_step(self._state(policy, search_done=9)), 2)      # 名额 2 个：第 5、10 步
        self.assertIsNone(policy.quota_step(self._state(policy, search_done=14)))       # 第 15 步：名额用完

    def test_quota_falls_back_to_the_acquisition_when_the_llm_is_unavailable(self):
        policy = self._policy(quota={"proposer": "llm"})
        state = self._state(policy)
        forced, entry = task_bo.quota_proposal(policy, state, None, None)
        self.assertIsNone(forced)
        self.assertIn("LLM 不可用", entry["fallback"])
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

    def test_llm_quota_call_takes_its_effort_and_model_from_the_config(self):
        """名额的思考强度和模型来自 llmAssist.quota（任务运行器把它并进名额的调用设置）；不写就是 high 和后端的默认模型。"""
        policy = self._policy(quota={"proposer": "llm"})
        advisor, seen = self._llm()
        task_bo.quota_proposal(policy, self._state(policy), advisor, {})
        self.assertEqual((seen["kwargs"]["effort"], seen["kwargs"]["model"]), ("high", None))
        task_bo.quota_proposal(policy, self._state(policy), advisor, {"effort": "low", "model": "glm-5.3-flash"})
        self.assertEqual((seen["kwargs"]["effort"], seen["kwargs"]["model"]), ("low", "glm-5.3-flash"))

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

    def test_transcript_pairs_expectations_with_measurements_and_only_averages_a_consistent_bias(self):
        from engine import llm_hooks
        policy = self._policy(quota={"proposer": "llm"})
        policy.targets["Eff"]["unit"] = "%"
        state = self._state(policy, search_done=0)
        opening = policy.physical(state["records"][1]["x"])               # 第 2 个点是开局建议
        state["records"][1].update(label="开局建议", metrics={"Eff": 30.0, "Freq": 5.72, "Eff_fluc_rel": 0.1}, feasible=True, status="feasible")
        state["warm_start"] = {"designs": [{"params": opening, "expected_freq": 5.80, "expected_eff": 45, "expected_power": 2.0}]}
        item = {"role": "explore", "params": {}, "expected_freq": 5.95, "expected_eff": 50}
        state["records"][2].update(objective=0.5, quota={"proposer": "llm", "role": "explore", "item": item},
                                   metrics={"Eff": 0.5, "Freq": 6.7}, feasible=False)      # 读数不到最大值的 5%：死点
        text = llm_hooks.quota_transcript_text(policy, state)
        self.assertIn("#2 开局设计：预期 5.8 / 45 / 2 → 仿真读数 5.72 / 30 / —（可行），频率差 -0.080 GHz，效率差 -15.0 点", text)
        self.assertIn("#3 名额·探索：预期 5.95 / 50 / — → 未通过活点判据", text)
        self.assertNotIn("平均", text)                                                   # 只有一个起振的点：不给平均
        prompt = llm_hooks.inrun_prompt(policy, state, {"quota": {"ordinal": 2, "count": 5, "role": "explore"}})
        self.assertIn("## 你之前的提议：预期对仿真读数（成绩单）", prompt)
        self.assertIn("（你的开局设计）", prompt)
        self.assertIn("（你的名额·探索）", prompt)
        self.assertIn("执行的是“探索”那个候选", prompt)
        self.assertEqual(llm_hooks.quota_transcript_text(policy, policy.new_state()), "")
        self.assertEqual(llm_hooks.proposal_mark({"label": "铺开"}), "")
        # 样本不少于 3 个、方向一致：给平均；方向有高有低：只留逐点的差
        state["records"][1].update(metrics={"Eff": 30.0, "Freq": 5.82, "Eff_fluc_rel": 0.1})

        def proposal(index, expected, freq):
            state["records"][index].update(objective=40.0, metrics={"Eff": 40.0, "Freq": 5.8}, feasible=True,
                                           quota={"proposer": "llm", "role": "improve",
                                                  "item": {"role": "improve", "params": {}, "expected_freq": expected, "expected_eff": 40}})
            state["records"][index]["metrics"]["Freq"] = freq
        for index, expected, freq in ((4, 5.79, 5.80), (5, 5.77, 5.80), (6, 5.80, 5.82)):
            proposal(index, expected, freq)
        text = llm_hooks.quota_transcript_text(policy, state)
        self.assertIn("4 个有效点平均 +0.020 GHz（+0.010 到 +0.030）", text)
        self.assertIn("效率：仿真读数平均是预期的 0.92 倍", text)
        proposal(7, 5.90, 5.80)                                           # 实测比预期低：频率偏差的方向不一致了
        text = llm_hooks.quota_transcript_text(policy, state)
        self.assertNotIn("频率偏差", text)
        self.assertIn("频率差 -0.100 GHz", text)

    def test_execute_cold_bo_uses_the_quota_on_the_right_steps_and_keeps_a_log(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine)
        with session.begin() as db:
            db.add(Task(id="t", name="Cold BO", cst_path="dummy.cst", config_json="{}", status="running"))
        policy = self._policy(quota={"count": 5, "every": 5})
        state = policy.new_state()
        payloads, calls = [], []
        template = policy.physical(policy.anchor)

        def ask(system, prompt, **kwargs):                  # 每次调用给一批新的腔半径，免得和已评估的点重复
            calls.append(1)
            return {"json": {"diagnosis": "D", "candidates": [
                {"role": role, "params": {**template, "anode_cavity_r": 26.0 + 0.4 * k + 0.05 * len(calls)},
                 "expected_freq": 5.75, "expected_eff": 40, "expected_power": 1.2, "reason": "r"}
                for k, role in enumerate(("improve", "repair", "explore"))]}}
        with patch.object(task_bo, "SessionLocal", session):
            status = task_bo.execute_cold_bo("t", policy, state, lambda physical: {"Eff": 50.0, "Freq": 5.8, "Eff_fluc_rel": 0.1},
                                             payloads.append, lambda: False, advisor=SimpleNamespace(available=True, ask=ask))
        self.assertEqual(status, "completed")
        quota = [r for r in state["records"] if r.get("quota")]
        self.assertEqual([r["index"] for r in quota], [20, 25, 30, 35, 40])   # 第 5、10、15、20、25 个搜索步
        self.assertEqual([r["label"] for r in quota], ["名额·LLM·改进", "名额·LLM·探索"] * 2 + ["名额·LLM·改进"])
        self.assertEqual(len(state["quota_log"]), 5)
        self.assertNotIn("fallback", state["quota_log"][0])
        telemetry = next(p["telemetry"] for p in payloads if p.get("telemetry", {}).get("名额"))
        self.assertEqual(telemetry["名额"], "第 1 个 · llm · 改进")
        self.assertIn("GP 本来会选", telemetry)


class StuckJumpTests(unittest.TestCase):
    """主搜索的半径固定、卡住后换中心（12-10）：连续 4 个 GP 步没刷新最佳算卡住，手头没有现成的被挡高价值点时请 LLM 换片区，
    落点起振且带内就围着它走 3 步。换片区和周期名额：一个步只调一次，周期名额的间隔从换片区重新数。
    这里的仿真结果全部一样（可行、主目标 50），所以第 4 个搜索步之后一定卡住；换片区的落点给 45（起振、带内，但不比 50 好）。"""

    SAME = {"Eff": 50.0, "Freq": 5.8, "Eff_fluc_rel": 0.1}

    @staticmethod
    def _config(quota=None, **trust):
        cfg = config(parameters=PhysicsAndQuotaTests.variables(), search=28)
        cfg["algo"]["bo"].update(hybridRandom=10, centeredSlot=True, parameterDecimals=2, seed=21)
        cfg["algo"]["bo"]["physics"] = {**PHYSICS, **({"quota": quota} if quota else {})}
        cfg["algo"]["bo"]["trust"] = {"challengers": True, **trust}
        return cfg

    def _policy(self, quota=None, **trust):
        return ColdBO(self._config(quota, **trust))

    def _stuck(self, policy, search_done=None):
        """评估完全部开局点和 search_done 个搜索步（结果都一样）：连续 4 个 GP 步没刷新最佳，下一步卡住。"""
        state = policy.new_state()
        while len(state["records"]) < len(policy.initial) + (search_done or policy.challenger["stall"]):
            policy.observe(state, policy.propose(state), self.SAME, 1.0)
        return state

    def _llm(self, near=False):
        """假的 LLM。探索候选（换片区执行的角色）每次落在另一片：阴极 8.3 / 9.7 / 12.8 mm 配电压 400 / 510 / 600 kV 九选一，
        任意两个之间、离基准点都不少于全量程的两成；near 为 True 时探索候选放在基准点附近（不够远）。
        改进候选放在基准点附近，每次腔半径错开一点。返回 (advisor, 收到的提示词)。"""
        template = self._policy().physical(self._policy().anchor)
        prompts = []
        regions = [(cathode, va) for va in (400000, 510000, 600000) for cathode in (8.3, 9.7, 12.8)]

        def ask(system, prompt, **kwargs):
            prompts.append(prompt)
            k = len(prompts)
            around = {**template, "anode_cavity_r": 29.25 - 0.1 * k}
            far = {**template, "cathode_r": regions[(k - 1) % 9][0], "Va": regions[(k - 1) % 9][1]}

            def item(role, params):
                return {"role": role, "params": params, "expected_freq": 5.78, "expected_eff": 48, "reason": "r"}
            return {"json": {"diagnosis": "D", "candidates": [item("improve", around), item("explore", around if near else far)]}}
        return SimpleNamespace(available=True, ask=ask), prompts

    def _walk(self, policy, state, advisor, steps):
        """走 steps 步，顺序同任务运行器：先问大模型（周期名额 / 换片区），再选点，再出结果。
        返回每一步 (搜索步号, 大模型设计的角色或 None)。"""
        trace = []
        for _ in range(steps):
            forced, entry = task_bo.quota_proposal(policy, state, advisor, {})
            if entry is not None:
                state.setdefault("quota_log", []).append(entry)
            proposal = policy.propose(state, forced=forced)
            raw = {**self.SAME, "Eff": 45.0} if forced and forced[2]["role"] == "jump" else self.SAME
            policy.observe(state, proposal, raw, 1.0)
            trace.append((len(state["records"]) - len(policy.initial), forced[2]["role"] if forced else None))
        return trace

    def test_the_radius_stays_put_and_the_old_shrink_rule_is_opt_in(self):
        point = lambda policy, k: policy._point(policy._snap(np.array([0.02 * k, 0.5, 0.5, 0.5, 0.5, 0.5, 0.6])), "search", "t")
        for policy, expected in ((self._policy(), 0.35), (self._policy(shrink=True), 0.525)):
            state = policy.new_state()
            for k in range(1, 4):                                      # 连续有进步：新规则半径不动；老规则两次放大 1.5 倍
                policy.observe(state, point(policy, k), {"Eff": 10.0 + k, "Freq": 5.8}, 1.0)
            self.assertAlmostEqual(state["radius"], expected)
            self.assertEqual((state["failures"], state["sessions_failed"]), (0, 0))
        fixed = self._policy()
        state = fixed.new_state()
        for k in range(1, 25):                                         # 一直没进步：半径不动，卡住的计数一直数上去
            fixed.observe(state, point(fixed, k), {"Eff": 1.0, "Freq": 4.4}, 1.0)
            self.assertEqual((state["radius"], state["restart"]), (0.35, False))
        self.assertEqual(state["failures"], 23)                        # 第 1 个点是离约束最近的，算一步有进步
        old = self._policy(shrink=True)
        state = old.new_state()
        radii = []
        for k in range(1, 25):
            old.observe(state, point(old, k), {"Eff": 1.0, "Freq": 4.4}, 1.0)
            radii.append((round(state["radius"], 6), state["restart"]))
        self.assertEqual([radii[i] for i in (4, 8, 12, 16, 17)],
                         [(0.175, False), (0.0875, False), (0.04375, False), (0.35, True), (0.35, False)])   # 老规则：减半、缩到底重启

    def test_a_stalled_search_asks_the_llm_for_a_new_region_and_sessions_around_the_landing(self):
        policy = self._policy(quota={"count": 5, "every": 5})
        state = self._stuck(policy)
        self.assertEqual((state["failures"], state["radius"]), (4, 0.35))
        self.assertTrue(policy.jump_wanted(state))
        self.assertEqual(policy.quota_step(state), 1)                  # 这一步同时轮到第 1 个周期名额
        advisor, prompts = self._llm()
        forced, entry = task_bo.quota_proposal(policy, state, advisor, {})
        self.assertEqual(len(prompts), 1)                              # 同一个步只调一次
        self.assertIn("这一次是你的名额（第 1 个，共 5 个）", prompts[0])
        self.assertIn("已经连续 4 步没能刷新最佳可行点", prompts[0])
        self.assertIn("这一次执行“探索”那个候选，它要换一片区域", prompts[0])
        self.assertEqual((forced[1], forced[2]["role"], forced[2]["ordinal"], forced[2]["trigger"], forced[2]["attempt"]),
                         ("换片区·LLM", "jump", 1, "stuck", 1))
        self.assertEqual((entry["role"], entry["target_role"]), ("jump", "jump"))
        point = policy.propose(state, forced=forced)
        self.assertEqual((point["strategy"], point["label"], point["quota"]["role"]), ("换片区", "换片区·LLM", "jump"))
        self.assertTrue(1 <= point["selection_audit"]["gp_judge"]["rank"] <= point["selection_audit"]["gp_judge"]["pool"])
        policy.observe(state, point, {**self.SAME, "Eff": 45.0}, 1.0)
        landing = state["records"][-1]
        self.assertEqual({k: state["challenger"][k] for k in ("source", "index", "left")},
                         {"source": "llm", "index": landing["index"], "left": 3})
        self.assertEqual(state["failures"], 4)                        # 落点没有刷新最佳：卡住的计数不动
        self.assertFalse(policy.jump_wanted(state))                   # 会话进行中，不再请 LLM
        for left in (3, 2, 1):                                        # 围着落点走 3 步：GP 在落点周围 jumpRadius 里选
            step = policy.propose(state)
            self.assertEqual((step["challenger"]["source"], step["challenger"]["left"], step["radius"]),
                             ("llm", left, policy.challenger["jumpRadius"]))
            self.assertLessEqual(float(np.max(np.abs(np.array(step["x"]) - np.array(landing["x"])))),
                                 policy.challenger["jumpRadius"] + 1e-9)
            policy.observe(state, step, self.SAME, 1.0)
        self.assertNotIn("challenger", state)
        self.assertEqual((state["sessions_failed"], state["failures"], state["radius"]), (1, 4, 0.35))
        self.assertTrue(policy.jump_wanted(state))                    # 没换来更好的：接着换下一个片区，不回原中心
        # 落点自己就是新的最佳：计数清零，照样围着它走 3 步
        state = self._stuck(policy)
        advisor, _ = self._llm()
        forced, _ = task_bo.quota_proposal(policy, state, advisor, {})
        policy.observe(state, policy.propose(state, forced=forced), {**self.SAME, "Eff": 55.0}, 1.0)
        self.assertEqual((state["failures"], state["sessions_failed"]), (0, 0))
        self.assertEqual(state["challenger"]["left"], 3)

    def test_a_landing_that_did_not_oscillate_or_missed_the_band_is_a_failed_attempt(self):
        policy = self._policy(quota={"count": 5, "every": 5})
        for raw in ({"Eff": 0.2, "Freq": 5.8}, {**self.SAME, "Freq": 6.4}):
            state = self._stuck(policy)
            advisor, _ = self._llm()
            forced, _ = task_bo.quota_proposal(policy, state, advisor, {})
            policy.observe(state, policy.propose(state, forced=forced), raw, 1.0)
            self.assertNotIn("challenger", state)                     # 没起振、或者起振了但不在带内：不开会话
            self.assertEqual((state["sessions_failed"], state["failures"]), (1, 4))

    def test_three_failed_attempts_in_a_row_let_the_plain_search_run_first(self):
        policy = self._policy()                                       # 没配周期名额：卡住了照样换片区
        state = self._stuck(policy)
        advisor, prompts = self._llm()
        for attempt in (1, 2, 3):
            self.assertTrue(policy.jump_wanted(state))
            forced, entry = task_bo.quota_proposal(policy, state, advisor, {})
            self.assertEqual((entry["attempt"], entry["ordinal"]), (attempt, None))
            policy.observe(state, policy.propose(state, forced=forced), {"Eff": 0.2, "Freq": 5.8}, 1.0)
        self.assertEqual((state["sessions_failed"], state["failures"]), (0, 0))   # 连着 3 次没换成：卡住的计数清零
        self.assertFalse(policy.jump_wanted(state))                   # 先让常规搜索走满 4 步，再开下一批
        self.assertEqual(len(prompts), 3)

    def test_waiting_for_the_llm_is_reported_on_the_page(self):
        policy = self._policy()
        template = policy.physical(policy.anchor)
        calls = []

        def ask(system, prompt, **kwargs):
            calls.append(kwargs["on_wait"])
            for seconds in (31.0, 62.0, 93.0, 120.0):
                kwargs["on_wait"](seconds)
            return {"json": {"diagnosis": "D", "candidates": [
                {"role": "improve", "params": template, "expected_freq": 5.78, "expected_eff": 48, "reason": "r"},
                {"role": "explore", "params": {**template, "cathode_r": 8.3, "Va": 400000},
                 "expected_freq": 5.78, "expected_eff": 48, "reason": "r"}]},
                "meta": {"model": "glm-5.4", "latency_s": 128.4, "fell_back": False}}
        messages = []
        forced, _ = task_bo.quota_proposal(policy, self._stuck(policy), SimpleNamespace(available=True, ask=ask), {},
                                           lambda payload: messages.append(payload))
        self.assertEqual(forced[1], "换片区·LLM")
        self.assertEqual([m["message"] for m in messages], [
            "正在等大模型换片区…",                                  # 调用之前先报一声
            "正在等大模型换片区（已等 1 分钟）…",                    # 每满一分钟更新
            "正在等大模型换片区（已等 2 分钟）…",
            "换片区：大模型给出了新片区的落点（glm-5.4，用时 128 秒）"])
        self.assertTrue(all(m["type"] == "progress" and m["batch_logs"] == [] for m in messages))   # 只进日志，不动图表里的点
        task_bo.quota_proposal(policy, self._stuck(policy), SimpleNamespace(available=True, ask=ask), {})   # 没给 emit：照常工作
        self.assertEqual(len(calls), 2)
        self.assertIsNone(calls[1])

    def test_a_periodic_quota_and_a_silent_llm_report_waiting_too(self):
        policy = self._policy(quota={"count": 5, "every": 5}, challengers=False)
        template = policy.physical(policy.anchor)
        answer = {"json": {"diagnosis": "D", "candidates": [
            {"role": "improve", "params": {**template, "anode_cavity_r": 28.9}, "expected_freq": 5.78,
             "expected_eff": 48, "reason": "r"}]}, "meta": {"model": "glm-5.4", "latency_s": 200.0}}
        for outcome in (answer, None):
            with self.subTest(answered=outcome is not None):
                messages = []

                def ask(system, prompt, **kwargs):
                    self.assertIsNotNone(kwargs["on_wait"])
                    kwargs["on_wait"](65.0)
                    return outcome
                forced, entry = task_bo.quota_proposal(
                    policy, self._stuck(policy, search_done=4), SimpleNamespace(available=True, ask=ask), {},
                    lambda payload: messages.append(payload["message"]))
                self.assertEqual(messages[:2], ["正在等大模型给第 1 个名额的候选…", "正在等大模型给第 1 个名额的候选（已等 1 分钟）…"])
                if outcome:
                    self.assertEqual(forced[1], "名额·LLM·改进")
                    self.assertEqual(messages[2:], ["第 1 个名额：大模型给出了候选（glm-5.4，用时 200 秒）"])
                else:
                    self.assertIsNone(forced)                  # 没给点：后面由 execute_cold_bo 提醒“没生效”
                    self.assertEqual(len(messages), 2)

    def test_a_nearby_candidate_or_a_silent_llm_does_not_become_a_jump(self):
        policy = self._policy(quota={"count": 5, "every": 5})
        advisor, _ = self._llm(near=True)
        forced, entry = task_bo.quota_proposal(policy, self._stuck(policy), advisor, {})
        # 这一步本来轮到周期名额：探索候选不够远，就按这一步原本的角色（改进）取
        self.assertEqual((forced[1], forced[2]["role"], entry["jump_fallback"]),
                         ("名额·LLM·改进", "improve", "没有够远的“探索”候选，按这一步原本的名额角色取"))
        state = self._stuck(policy, search_done=8)                    # 下一步不是周期名额
        forced, entry = task_bo.quota_proposal(policy, state, advisor, {})
        self.assertIsNone(forced)
        self.assertIn("不少于 0.2", entry["fallback"])
        self.assertEqual((state["sessions_failed"], policy.propose(state)["strategy"]), (1, "cEI"))   # 这一步照常由 GP 选
        state = self._stuck(policy)
        entry = task_bo.quota_proposal(policy, state, None, None)[1]  # 没配置大模型：不试换片区，也不算没换成
        self.assertIn("LLM 不可用", entry["fallback"])
        self.assertEqual(state["sessions_failed"], 0)
        self.assertEqual(task_bo.quota_proposal(self._policy(), self._stuck(self._policy()), None, None), (None, None))

        def boom(*a, **k):
            raise RuntimeError("429")
        state = self._stuck(policy)
        forced, entry = task_bo.quota_proposal(policy, state, SimpleNamespace(available=True, ask=boom), {})
        self.assertIsNone(forced)
        self.assertIn("没有给出可用的候选", entry["fallback"])
        self.assertEqual(state["sessions_failed"], 1)

    def test_the_periodic_quota_restarts_its_interval_from_a_jump(self):
        """整轮走一遍（28 个搜索步，结果都一样）：换片区和周期名额落在哪里。老规则下周期名额是第 5、10、15、20、25 步。"""
        policy = self._policy(quota={"count": 5, "every": 5})
        advisor, prompts = self._llm()
        state = policy.new_state()
        trace = self._walk(policy, state, advisor, len(policy.initial) + 28)
        self.assertEqual([pair for pair in trace if pair[1]],
                         [(5, "jump"), (9, "jump"), (13, "jump"), (18, "settle"), (22, "jump"), (26, "jump")])
        self.assertEqual(len(prompts), 6)                             # 没有哪一步调了两次
        # 第 5 步撞上周期名额，按换片区问；第 9、13 步连着换（落点都没比 50 好）；连着 3 场没换成 → 常规搜索走 4 步；
        # 周期名额从第 13 步的换片区重新数：第 18 步，落点起振且带内所以按扎根问（上一次是大范围的设计，不再按改进问）；第 22 步又卡住，再换
        self.assertEqual([e.get("ordinal") for e in state["quota_log"]], [1, None, None, 3, None, None])
        self.assertEqual([e.get("target_role") for e in state["quota_log"]], ["jump", "jump", "jump", "settle", "jump", "jump"])
        settle = next(r for r in state["records"] if (r.get("quota") or {}).get("role") == "settle")
        self.assertEqual((settle["label"], settle["index"] - len(policy.initial), settle["quota"]["ordinal"]), ("名额·LLM·扎根", 18, 3))
        self.assertIsNone(policy.quota_step(state))                   # 第 29 步：离第 26 步的换片区只有 3 步
        self.assertEqual(state["radius"], 0.35)
        self.assertFalse(any(r.get("restart") for r in state["records"]))

    def test_periodic_quota_roles_alternate_after_a_jump(self):
        """换片区之后的第一个名额按扎根问（12-10 用户定）：落点起振且带内才算换成了；扎根算在改进那一侧，之后接着轮换。"""
        from engine import llm_hooks
        policy = self._policy(quota={"count": 5, "every": 5})
        state = self._stuck(policy)
        self.assertEqual([llm_hooks.quota_target_role(policy, state, k) for k in (1, 2)], ["improve", "explore"])   # 没执行过：按序号
        last = state["records"][-1]
        for done, step, expected in (("explore", 3, "improve"), ("improve", 3, "explore"), ("settle", 3, "explore"), ("repair", 3, "improve")):
            last.update(quota={"proposer": "llm", "role": done})
            self.assertEqual(llm_hooks.quota_target_role(policy, state, step), expected, done)
        last.update(quota={"proposer": "llm", "role": "jump"})        # 落点起振（主目标 50）并且在带内（5.8）
        self.assertEqual(llm_hooks.quota_target_role(policy, state, 3), "settle")
        self.assertTrue(policy.landing_ok(last, state["records"]))
        self.assertEqual(llm_hooks.last_landing(state["records"]), last)
        saved = dict(last["constraints"])
        last["constraints"]["Freq"] = 6.4                              # 落点出带：没站住，照常改进
        self.assertEqual(llm_hooks.quota_target_role(policy, state, 3), "improve")
        last["constraints"] = saved
        last["constraints"]["Freq"] = None                             # 落点没起振：同上
        last["metrics"] = {**last["metrics"], "Eff": 0.01}
        self.assertFalse(policy.landing_ok(last, state["records"]))
        self.assertEqual(llm_hooks.quota_target_role(policy, state, 3), "improve")
        # 扎根的名额：提示词把“改进”候选的出发点换成落点，取的也是“改进”候选，记的角色是扎根
        policy = self._policy(quota={"count": 5, "every": 5})
        state = self._stuck(policy)
        advisor, prompts = self._llm()
        forced, entry = task_bo.quota_proposal(policy, state, advisor, {})
        policy.observe(state, policy.propose(state, forced=forced), {**self.SAME, "Eff": 45.0}, 1.0)
        first = True
        for _ in range(policy.challenger["steps"]):                    # 围着落点走完 3 步，第一步刷出 55：不再卡住，不会又去换片区
            policy.observe(state, policy.propose(state), {**self.SAME, "Eff": 55.0} if first else self.SAME, 1.0)
            first = False
        self.assertFalse(policy.jump_wanted(state))
        self.assertIsNone(policy.quota_step(state))                    # 离落点（第 5 步）才 4 步
        policy.observe(state, policy.propose(state), self.SAME, 1.0)   # 第 9 步：GP
        self.assertEqual(policy.quota_step(state), 2)                  # 第 10 步：离落点 5 步，第 2 个名额
        forced, entry = task_bo.quota_proposal(policy, state, advisor, {})
        self.assertEqual((forced[1], forced[2]["role"], forced[2]["ordinal"]), ("名额·LLM·扎根", "settle", 2))
        self.assertEqual((entry["target_role"], llm_hooks.ROLE_CN["settle"]), ("settle", "扎根"))
        self.assertIn("这一次执行“改进”那个候选，但出发点是它，不是原来的最优可行点", prompts[-1])
        self.assertIn(f"上一次换片区的落点是第 {len(policy.initial) + 5} 个点（主目标 45）", prompts[-1])
        self.assertEqual(forced[2]["item"]["role"], "improve")
        text, _, meta = llm_hooks.quota_explanation(policy, entry, {"role": "settle", "target_role": "settle",
                                                                   "item": forced[2]["item"]}, 2)
        self.assertIn("换片区成功之后的第一个：按“扎根”执行", text)
        self.assertIn("采纳了模型的“扎根”候选", text)
        self.assertEqual(meta["target_role"], "settle")
        point = policy.forced_point(state, forced[0], forced[1], forced[2])
        self.assertEqual((point["strategy"], point["quota"]["role"]), ("名额", "settle"))
        policy.observe(state, point, self.SAME, 1.0)
        self.assertEqual(llm_hooks.quota_target_role(policy, state, 3), "explore")     # 扎根算改进那一侧，之后接着轮换
        self.assertIn("名额·扎根：预期", llm_hooks.quota_transcript_text(policy, state))

    def test_a_new_best_from_any_source_clears_the_stall(self):
        policy = self._policy(quota={"count": 5, "every": 5})
        state = self._stuck(policy)
        state["sessions_failed"] = 2
        point = policy.forced_point(state, policy._snap(np.array([0.3, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5])), "名额·LLM·改进",
                                   {"proposer": "llm", "role": "improve", "ordinal": 1})
        policy.observe(state, point, {"Eff": 55.0, "Freq": 5.8, "Eff_fluc_rel": 0.1}, 1.0)
        self.assertEqual((state["failures"], state["sessions_failed"]), (0, 0))   # 名额点刷新了最佳：卡住的计数从头来
        self.assertFalse(policy.jump_wanted(state))                                   # 不会刚到新片区就开会话

    def test_jump_landings_are_marked_for_the_llm_and_explained_in_the_log(self):
        from engine import llm_hooks
        policy = self._policy(quota={"count": 5, "every": 5})
        policy.targets["Eff"]["unit"] = "%"
        state = self._stuck(policy)
        advisor, _ = self._llm()
        forced, entry = task_bo.quota_proposal(policy, state, advisor, {})
        policy.observe(state, policy.propose(state, forced=forced), {**self.SAME, "Eff": 45.0}, 1.0)
        self.assertEqual(llm_hooks.proposal_mark(state["records"][-1]), "（你的换片区落点）")
        self.assertIn("名额·换片区：预期 5.78 / 48 / — → 仿真读数 5.8 / 45 / —", llm_hooks.quota_transcript_text(policy, state))
        self.assertIn("（你的换片区落点）", llm_hooks.inrun_prompt(policy, state, {}))
        text, point_index, meta = llm_hooks.quota_explanation(
            policy, {**entry, "target_role": "jump"}, {"role": "jump", "target_role": "jump", "item": forced[2]["item"]}, 1)
        self.assertIn("连续 4 步没刷新最佳，卡住后第 1 次换片区（同时是这一步的周期名额）。采纳了模型的“换片区”候选", text)
        self.assertEqual((point_index, meta["trigger"], meta["attempt"]), (entry["index"], "stuck", 1))
        # 还没有可行点时提示词说的是“换一片区域去找可行点”
        policy = self._policy()
        state = policy.new_state()
        while len(state["records"]) < len(policy.initial) + policy.challenger["stall"]:
            policy.observe(state, policy.propose(state), {"Eff": 1.0, "Freq": 4.4}, 1.0)
        self.assertTrue(all(not r["feasible"] for r in state["records"]))
        self.assertTrue(policy.jump_wanted(state))
        advisor, prompts = self._llm()
        task_bo.quota_proposal(policy, state, advisor, {})
        self.assertIn("还没有找到可行点，并且已经连续 4 步没能更接近可行", prompts[0])

    def test_execute_cold_bo_records_the_jump_and_the_session(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine)
        with session.begin() as db:
            db.add(Task(id="t", name="Cold BO", cst_path="dummy.cst", config_json="{}", status="running"))
        policy = self._policy(quota={"count": 5, "every": 5})
        advisor, _ = self._llm()
        state = policy.new_state()
        payloads = []
        with patch.object(task_bo, "SessionLocal", session):
            status = task_bo.execute_cold_bo("t", policy, state, lambda physical: self.SAME, payloads.append, lambda: False,
                                             advisor=advisor)
        self.assertEqual(status, "completed")
        designed = [r for r in state["records"] if (r.get("quota") or {}).get("role") == "jump"]
        self.assertEqual([r["index"] - len(policy.initial) for r in designed], [5, 9, 13, 22, 26])
        telemetry = [p["telemetry"] for p in payloads if p.get("telemetry", {}).get("选点策略") == "换片区"]
        self.assertEqual(len(telemetry), len(designed))
        self.assertEqual(telemetry[0]["换片区"], "连续 4 个 GP 步没刷新最佳，第 1 次换片区；同时是第 1 个名额")
        self.assertIn("LLM 预期 频率/效率/功率", telemetry[0])
        sessions = [p["telemetry"]["挑战者"] for p in payloads if p.get("telemetry", {}).get("挑战者")]
        self.assertEqual(len(sessions), policy.challenger["steps"] * (len(designed) - 1) + 2)   # 每个落点起振且带内，各围着走 3 步；最后一场走到预算用完
        self.assertIn("大模型换片区的落点", sessions[0])
        self.assertTrue(sessions[0].endswith("第 1/3 步"))
        with session() as db:
            saved = [row.metrics_json["_bo"] for row in db.query(Individual).filter_by(task_id="t").order_by(Individual.gen_index)]
        self.assertEqual([m["challenger"]["source"] for m in saved if m.get("challenger")], ["llm"] * len(sessions))
        self.assertEqual(len(state["quota_log"]), 6)                  # 5 次换片区 + 1 个周期名额（第 18 步）
        self.assertNotIn("fallback", state["quota_log"][0])


class TrustCenterTests(unittest.TestCase):
    """卡住后换中心里“现成的被挡高价值点”这一路（12-04 的挑战者）：读数高、只差一两条约束的点当会话的中心。
    死点不当中心、LLM 名额的“拉进带”角色已删。"""

    @staticmethod
    def variables():
        return [params("anode_cavity_r", 25.5, 29.3, 32.5), params("cathode_r", 8, 11, 14),
                params("slot_angle", 6, 8.5, 14), params("Va", 390000, 450000, 610000)]

    def _config(self, **bo):
        cfg = config(parameters=self.variables(), search=12)
        # 三条约束：频率带、效率相对波动 ≤ 20%、频率杂模比 ≤ 80%
        cfg["targetsList"][0]["constraints"] = {"enable": True, "max_fluc": 20}
        cfg["targetsList"][1]["constraints"] = {"enable": True, "max_side_ratio": 80}
        cfg["algo"]["bo"].update(hybridRandom=4, parameterDecimals=2, seed=21, **bo)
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

    def test_a_stalled_search_opens_a_session_around_a_blocked_high_value_point(self):
        """卡住后换中心（12-10）：连续 4 个 GP 步没刷新最佳算卡住；手头有被挡的高价值点（读数高、只差一两条约束）就围着它开会话，
        半径固定 0.175。一场没刷新最佳就接着换下一个，连着 3 场才先让常规搜索走 4 步。"""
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
        self.assertEqual([r["index"] for r, _ in policy.blocked_high_value(state["records"])], [2, 3])
        state["records"].append(self._record(policy, 4, x(0.85, 0.85, 0.85, 0.85), 1.2, 6.0, eff_fluc=0.5, side=0.9))  # 三条约束挡住 → 不算
        self.assertEqual([r["index"] for r, _ in policy.blocked_high_value(state["records"])], [2, 3])
        self.assertEqual(policy._challenger(state), None)                                      # 还没卡住，不开会话
        self.assertFalse(policy.jump_wanted(state))
        state["failures"] = policy.challenger["stall"]
        self.assertFalse(policy.jump_wanted(state))                                            # 卡住了，但有现成的被挡点：不用请 LLM
        point = policy.propose(state)
        session = state["challenger"]
        self.assertEqual((session["index"], session["source"], session["left"]), (2, "blocked", 3))
        self.assertLessEqual(float(np.max(np.abs(np.array(point["x"]) - state["records"][1]["x"]))), policy.CHALLENGER["radius"] + 1e-9)
        self.assertEqual(point["challenger"]["index"], 2)
        self.assertEqual(point["radius"], policy.CHALLENGER["radius"])
        for k in range(3):                                                                      # 会话里的点不动卡住的计数，主搜索的半径也不变
            policy.observe(state, {**point, "x": x(0.75 + 0.01 * k, 0.75, 0.75, 0.75)}, {"Eff": 30.0, "Freq": 5.4, "Eff_fluc_rel": 0.1}, 1.0)
        self.assertNotIn("challenger", state)                                                   # 3 步用完，会话结束
        self.assertEqual((state["radius"], state["failures"], state["sessions_failed"]), (0.35, 4, 1))   # 没刷出更好的点：算一场没换成的
        self.assertEqual(policy._challenger(state)["index"], 3)                                # 没有冷却期：直接换下一个被挡点
        state.pop("challenger")
        policy.jump_failed(state)
        policy.jump_failed(state)
        self.assertEqual((state["failures"], state["sessions_failed"]), (0, 0))                 # 连着 3 场：卡住的计数清零，先让常规搜索走 4 步
        self.assertIsNone(policy._challenger(state))
        # 以被挡点为中心的会话中途刷出了更好的可行点：会话立刻结束，计数清零
        state["failures"] = policy.challenger["stall"]
        state["challengers_tried"] = [2]                                    # 让第 3 个被挡点重新可用
        session = policy._challenger(state)
        self.assertEqual(session["index"], 3)
        policy.observe(state, {**policy._point(np.array(x(0.9, 0.9, 0.9, 0.9)), "search", "t"), "challenger": dict(session)},
                       {"Eff": 52.0, "Freq": 5.80, "Eff_fluc_rel": 0.05, "Freq_side_ratio": 0.2}, 1.0)
        self.assertNotIn("challenger", state)
        self.assertEqual((state["failures"], state["sessions_failed"]), (0, 0))
        # 开关关着：卡住了也不开会话
        plain = self._policy()
        plain_state = {**plain.new_state(), "records": list(state["records"]), "failures": plain.challenger["stall"]}
        self.assertNotIn("challenger", plain.propose(plain_state))
        with self.assertRaisesRegex(ValueError, "只能是 challengers"):
            self._policy(other=True)

    def test_challenger_margin_and_steps_can_be_changed(self):
        """挑战者的功率门槛（默认 0.2）和一场会话的步数（默认 3）可以改；不写就是原来的数。"""
        default = self._policy(challengers=True)
        self.assertEqual(default.challenger, ColdBO.CHALLENGER)
        x = lambda *v: list(default._snap(np.array(v)))
        records = [self._record(default, 1, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.80, feasible=True),
                   self._record(default, 2, x(0.8, 0.8, 0.6, 0.6), 2.0, 5.50),         # 读数高一倍，只被频率挡住
                   self._record(default, 3, x(0.9, 0.9, 0.9, 0.9), 1.3, 5.60),         # 高 30%
                   self._record(default, 8, x(0.6, 0.6, 0.6, 0.6), 1.12, 5.60)]        # 高 12%：默认门槛下不算
        blocked = lambda policy: [r["index"] for r, _ in policy.blocked_high_value(records)]
        self.assertEqual(blocked(default), [2, 3])
        self.assertEqual(blocked(self._policy(challengers=True, margin=0.1)), [2, 3, 8])
        self.assertEqual(blocked(self._policy(challengers=True, margin=0.5)), [2])
        one = self._policy(challengers=True, steps=1)
        state = {**one.new_state(), "records": records, "failures": one.challenger["stall"]}   # 卡住了
        session = one._challenger(state)
        self.assertEqual((session["index"], session["left"]), (2, 1))
        one.observe(state, {**one._point(np.array(x(0.8, 0.8, 0.8, 0.8)), "search", "t"), "challenger": dict(session)},
                    {"Eff": 30.0, "Freq": 5.4, "Eff_fluc_rel": 0.1}, 1.0)
        self.assertNotIn("challenger", state)                                          # 步数改成 1：走一步会话就结束
        for trust, message in [({"challengers": True, "margin": -0.1}, "主目标改善门槛不能为负"),
                               ({"challengers": True, "steps": 0}, "步数须为正整数"),
                               ({"challengers": True, "radius": 0.3}, "只能是 challengers")]:
            with self.assertRaisesRegex(ValueError, message):
                self._policy(**trust)

    def test_frequency_moves_follow_a_linear_frequency(self):
        """斜率（物理单位）、方向稳定度、单独动一个变量改到哪里进带，都由引擎的频率 GP 重采样后取中位数算，
        只用传进去的记录。模块 1 的拉进带靠它；给 LLM 的那段文本已随拉进带角色删除。"""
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
        self.assertLess(info["effect"]["cathode_r"], policy.discernible)
        self.assertLess(info["effect"]["Va"], policy.discernible)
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


class BandModuleTests(unittest.TestCase):
    """模块 1（拉进带 + 救活，默认开）、模块 2（锁频投影，默认开）、锚定预测（默认关）。温和倾斜已删。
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
        cfg["algo"]["bo"].update(hybridRandom=4, parameterDecimals=2, seed=21, **bo)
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

    def _default_config(self, variables=None, **bo):
        """引擎默认（不显式关任何开关）；bo 里给的照常传进去。"""
        cfg = self._config(variables=variables)
        for key in ("band", "lock", "trust"):
            cfg["algo"]["bo"].pop(key)
        cfg["algo"]["bo"].update(bo)
        return cfg

    def test_module_1_lock_and_challengers_are_on_by_default_and_anchor_is_off(self):
        plain = ColdBO(self._default_config())
        self.assertEqual((plain.band["pullIn"], plain.band["rescue"], plain.band["cavities"], plain.band["ratio"],
                          plain.band["sigma"]), (True, True, None, 1.05, (0.85, 3.83)))   # 模块 1 默认开
        self.assertAlmostEqual(plain.band["reach"], 0.2)                        # 离带阈值默认一个带宽
        self.assertAlmostEqual(plain.lock_margin, 0.025)                         # 带宽的 1/8
        self.assertEqual((plain.anchor_radius, plain.trust), (None, {"challengers": True, "shrink": False}))
        off = ColdBO(self._default_config(band={"enabled": False}, lock=False, trust={"challengers": False}))
        self.assertEqual((off.band["pullIn"], off.band["rescue"], off.lock_margin, off.anchor_radius, off.trust),
                         (False, False, None, None, {"challengers": False, "shrink": False}))
        halves = ColdBO(self._default_config(band={"pullIn": False, "rescue": False}))
        self.assertEqual((halves.band["pullIn"], halves.band["rescue"]), (False, False))    # 两个子键还能各自关，默认一起开
        no_frequency = self._default_config()
        no_frequency["targetsList"][1] = {"name": "Freq", "path": "sig", "mode": "maximize"}     # 没有频率带约束
        quiet = ColdBO(no_frequency)
        self.assertEqual((quiet.band["pullIn"], quiet.band["rescue"], quiet.anchor_radius, quiet.lock_margin),
                         (False, False, None, None))                           # 都要频率带约束：没有时静默不生效
        for bo, message in [({"band": {"other": 1}}, "进带模块的选项只能是"),
                            ({"band": {"reach": 0}}, "离带距离"),
                            ({"band": {"ratio": 0}}, "电压倍数"),
                            ({"band": {"cavities": 11}}, "偶数腔数"),
                            ({"band": {"sigma": [0.85]}}, "σ 公式"),
                            ({"anchor": {"radius": 0}}, "锚定半径须为正"),
                            ({"anchor": {"r": 0.2}}, "只能是 radius"),
                            ({"lock": {"margin": -0.1}}, "锁频余量不能为负"),
                            ({"lock": {"m": 0.1}}, "锁频投影的选项只能是"),
                            ({"band": "false"}, "布尔值或对象"),
                            ({"lock": "false"}, "布尔值或对象"),
                            ({"roles": ["Va"]}, "角色对应表"),
                            ({"trust": {"other": True}}, "只能是 challengers")]:
            with self.assertRaisesRegex(ValueError, message):
                ColdBO(self._default_config(**bo))
        # 救活要的参数（阴极、电压、阳极内半径、磁场）缺哪个就不救：用到的时候才判，参数后补上也能救
        no_field = ColdBO(self._default_config(variables=self.variables(drop=("Bz",))))
        self.assertTrue(no_field.band["rescue"])
        self.assertFalse(no_field._rescue_ready())
        alive = self._record(no_field, 0, [0.3, 0.4, 0.3, 0.4], 1.0, 5.3)   # 活着、离带很远：轮不到它
        dead = self._record(no_field, 1, [0.5] * 4, 0.001, 5.80)             # 死在带内（读数不到最大值的 5%）
        no_field.set_tube_parameters(cavities=12)
        self.assertIsNone(no_field._band_step({**no_field.new_state(), "records": [alive, dead]}))
        no_field.fixed["Bz"] = 0.5
        self.assertEqual(no_field._band_step({**no_field.new_state(), "records": [alive, dead]})["label"], "救活")

    def test_pull_in_moves_one_frequency_knob_of_the_nearest_alive_point_to_the_band_center(self):
        self.assertAlmostEqual(ColdBO(self._default_config()).band["reach"], 0.2)      # 默认：离带一个带宽之内都算近
        policy = ColdBO(self._config(band={"pullIn": True, "rescue": False, "reach": 0.15}))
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
        far = ColdBO(self._config(band={"pullIn": True, "rescue": False, "reach": 0.2}))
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
        policy = ColdBO(self._config(band={"pullIn": False, "rescue": True, "cavities": 12, "ratio": 1.05, "reach": 0.15}))
        x = lambda *v: list(policy._snap(np.array(v)))
        dead = self._record(policy, 91, x(0.6, 0.2, 0.4, 0.6), 0.001, 5.80)               # 死在带内
        state = {**policy.new_state(), "records": self._law_records(policy, off_band=True) + [dead]}
        step = policy._band_step(state)
        self.assertEqual((step["label"], step["band"]["kind"], step["band"]["from"]), ("救活", "rescue", 91))
        physical = policy.physical(step["x"])
        handbook = (0.85 - 3.83 / 12) * 22                                                 # 手册 σ = 0.85 − 3.83/N，N = 12
        self.assertAlmostEqual(physical["cathode_r"], handbook, delta=0.005)
        self.assertEqual(physical["Va"], round(1.05 * v_bh(5.8, 22, physical["cathode_r"], 0.5, 6) * 1e3, 2))
        for name in ("anode_cavity_r", "slot_angle"):                                      # 几何不动
            self.assertEqual(physical[name], policy.physical(dead["x"])[name])
        self.assertEqual(step["band"]["cathode_radius"], physical["cathode_r"])
        self.assertEqual(step["band"]["voltage"], physical["Va"])
        self.assertEqual(state["band_tried"], [91])
        self.assertIsNone(policy._band_target(state)[1])                                   # 没有别的死点在带边：不救第二次
        revived = {**dead, "index": 92, "band": {"kind": "rescue", "from": 91}}
        self.assertEqual(policy._band_target({**policy.new_state(), "records": [dead, revived]}), (None, None))   # 救完仍然死的点不再当出发点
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
        """进带模块的步不碰信赖域（半径、成败计数、排队的重启）。只动一样（12-10）：还没有可行点时，它成了离可行最近的点，
        卡住的计数清零——不然刚被拉进带、进带模块一没得做就被判卡住去换片区。"""
        policy = ColdBO(self._config(trust={"challengers": True, "shrink": True}))
        proposal = {**policy._point([0.5] * 4, "search", "救活", strategy="进带", model="—"), "band": {"kind": "rescue", "from": 1}}
        quiet = {"Eff": 0.0, "Freq": 5.8, "Eff_fluc_rel": 0.0, "Freq_side_ratio": 0.2}

        def rescued(raw):
            state = policy.new_state()
            state["records"] = [self._record(policy, 1, [0.5] * 4, 0.3, 5.6)]             # 离带下缘 0.1
            state.update(failures=2, sessions_failed=1, restart=True)
            return state, policy.observe(state, proposal, raw, 1.0)

        state, observation = rescued({**quiet, "Freq": 5.5, "Eff_fluc_rel": 0.5})        # 没起振，离带更远：计数不动
        self.assertEqual((observation["band"]["from"], state["radius"], state["failures"], state["sessions_failed"],
                          state["successes"], state["restart"]), (1, 0.35, 2, 1, 0, True))
        policy.observe(state, policy._point([0.6] * 4, "search", "覆盖", strategy="寻找可行点", model="GP"),
                       {**quiet, "Freq": 5.0}, 1.0)                                        # 普通步：计一次失败、取消排队的重启
        self.assertEqual((state["radius"], state["failures"], state["restart"]), (0.35, 3, False))
        state, observation = rescued({**quiet, "Freq": 5.65})                              # 没起振，但离可行更近了：卡住的计数清零，场数不动
        self.assertFalse(observation["feasible"])
        self.assertEqual((state["failures"], state["sessions_failed"], state["radius"], state["successes"], state["restart"]),
                         (0, 1, 0.35, 0, True))
        state, observation = rescued(quiet)                                                # 救活了：第一个可行点，计数和场数都清零
        self.assertTrue(observation["feasible"])
        self.assertEqual((state["failures"], state["sessions_failed"], state["radius"], state["successes"], state["restart"]),
                         (0, 0, 0.35, 0, True))

    def test_a_stalled_search_pulls_in_before_asking_the_llm_for_a_new_region(self):
        """换片区是最后一招（12-10 用户定）：还没有可行点、卡住时，进带模块有可拉、可救的近带点就先走它（一次仿真，不调大模型）；
        没有近带点、都试过了、或者连走满 3 步，才去请 LLM 换片区。有了可行点之后照旧（那时进带模块已经不出手）。"""
        policy = ColdBO(self._config(search=28, trust={"challengers": True}, band={"pullIn": True, "rescue": False, "reach": 0.15}))
        x = lambda *v: list(policy._snap(np.array(v)))
        below = self._record(policy, 90, x(0.4, 0.5, 0.9, 0.5), 1.6, 5.57)                # 活着，带下缘之外 0.13
        state = {**policy.new_state(), "records": self._law_records(policy, power=0.02) + [below]}
        self._pad(policy, state)
        state["failures"] = policy.challenger["stall"]
        asked = []

        def ask(system, prompt, **kwargs):
            asked.append(prompt)
            return {"json": {"candidates": []}, "meta": {}}

        advisor = SimpleNamespace(available=True, ask=ask)
        self.assertTrue(policy.band_ready(state))
        self.assertNotIn("band_tried", state)                                               # 只问不改
        self.assertFalse(policy.jump_wanted(state))                                         # 卡住了，但先拉进带，不请 LLM
        self.assertEqual(task_bo.quota_proposal(policy, state, advisor, {}), (None, None))
        self.assertEqual(asked, [])
        self.assertEqual(policy.propose(state)["band"]["from"], 90)
        state["failures"] = policy.challenger["stall"]
        self.assertFalse(policy.band_ready(state))                                          # 这个出发点试过了，另一个活点太远
        self.assertTrue(policy.jump_wanted(state))                                          # 才轮到换片区
        state["records"].append(self._record(policy, 91, x(0.5, 0.5, 0.5, 0.5), 1.0, 5.8, feasible=True))
        self.assertFalse(policy.band_ready(state))                                          # 有了可行点：进带模块不出手，换中心照旧
        # 连走满 3 步后那一步不让给常规搜索：卡住就去换片区；常规步落地后进带模块又能走
        both = ColdBO(self._config(search=28, trust={"challengers": True}, band={"pullIn": True, "rescue": True, "cavities": 12}))
        alive = self._record(both, 92, x(0.4, 0.5, 0.9, 0.5), 1.6, 5.57)
        chained = {**both.new_state(), "records": self._law_records(both, power=0.02, off_band=True) + [alive]}
        self._pad(both, chained)
        chained["failures"] = both.challenger["stall"]
        for k in range(both.BAND_RUN):
            chained["records"].append({**alive, "index": 200 + k, "band": {"kind": "pullIn", "from": 92 + k}})
        self.assertFalse(both.band_ready(chained))
        self.assertTrue(both.jump_wanted(chained))
        chained["records"].append({**alive, "index": 300})
        self.assertTrue(both.band_ready(chained))
        self.assertFalse(both.jump_wanted(chained))

    def test_a_pull_in_that_gets_closer_clears_the_stall(self):
        """拉进带的点成了离可行最近的点：卡住的计数清零，接下来照常搜索，不会刚进带就被判卡住去换片区。"""
        policy = ColdBO(self._config(search=28, trust={"challengers": True}, band={"pullIn": True, "rescue": False, "reach": 0.15}))
        x = lambda *v: list(policy._snap(np.array(v)))
        gap = lambda r: min(r["constraints"]["Freq"] - 5.7, 5.9 - r["constraints"]["Freq"])
        rows = [r for r in self._law_records(policy, count=60, off_band=True) if abs(gap(r)) >= 0.08][:14]   # 都离带不少于 0.08
        below = self._record(policy, 90, x(0.4, 0.5, 0.9, 0.5), 1.6, 5.57)
        state = {**policy.new_state(), "records": rows + [below], "failures": policy.challenger["stall"], "sessions_failed": 1}
        step = policy.propose(state)
        self.assertEqual(step["label"], "拉进带")
        policy.observe(state, step, {"Eff": 40.0, "Freq": 5.65, "Eff_fluc_rel": 0.05, "Freq_side_ratio": 0.2}, 1.0)   # 起振了、进到离带 0.05，还不行
        self.assertEqual((state["records"][-1]["feasible"], state["failures"], state["sessions_failed"]), (False, 0, 1))
        self.assertFalse(policy.jump_wanted(state))

    def test_anchored_frequency_borrows_the_measurement_of_a_nearby_clean_alive_point(self):
        policy = ColdBO(self._config(anchor={"radius": 0.2}))
        x = lambda *v: list(policy._snap(np.array(v)))
        rows = self._law_records(policy, side=0.9)                                          # 谱不干净：能进 GP，当不了锚
        anchor = self._record(policy, 80, x(0.5, 0.5, 0.5, 0.5), 1.0, 5.80)                # 实测比规律（5.75）高 0.05
        models = policy._resampled_frequency_models(rows)
        self.assertEqual((len(models), policy._resampled_frequency_models(rows[:5])), (policy.BOOTSTRAP, []))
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
        model = gp([r["x"] for r in records], [r["constraints"]["Freq"] for r in records])
        self.assertTrue(0 < (np.abs(model.predict(np.array(pool)) - 5.8) > 0.08).sum() < len(pool))   # 原池里有带外的，也有带内的
        locked, locked_labels, resampled = on._lock_pool(state, list(pool), list(labels), seen, [])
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
        cathode = round((0.85 - 3.83 / 12) * 22, 2)
        voltage = round(1.05 * v_bh(5.8, 22, cathode, 0.5, 6) * 1e3, 2)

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
        self.assertEqual(saved.metrics_json["_bo"]["band"], {"kind": "rescue", "from": 1, "cathode_radius": cathode, "voltage": voltage})

    def test_lock_projection_uses_challenger_center_during_challenger_session(self):
        policy = ColdBO(self._config(lock={"margin": 0.02}, trust={"challengers": True}))
        x = lambda *v: list(policy._snap(np.array(v)))
        good = self._record(policy, 70, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.81, feasible=True)
        blocked = self._record(policy, 71, x(0.1, 0.5, 0.8, 0.5), 2.0, 5.55, feasible=False)   # 高功率但带外，成为挑战者中心
        # 卡住了（连续 4 个 GP 步没刷新最佳）才开会话；手头有现成的被挡点，不用请 LLM
        state = {**policy.new_state(), "records": self._law_records(policy) + [good, blocked], "failures": policy.challenger["stall"]}
        seen_at = []
        original = policy._slope_at

        def spy_slope(models, at):
            seen_at.append(np.asarray(at, dtype=float))
            return original(models, at)

        with patch.object(policy, "_slope_at", side_effect=spy_slope):
            chosen = policy._search(state)
        self.assertEqual(chosen["challenger"]["index"], 71)
        self.assertTrue(seen_at)
        np.testing.assert_allclose(seen_at[0], blocked["x"])                                    # 锁频梯度在挑战者中心求，不在 best 处求

    def test_lock_soft_limit_keeps_candidates_that_only_slightly_miss_the_cut(self):
        """软限制（lock.soft，默认关 = 硬砍）：预测只出砍线一点点的候选不砍也不投影、照常打分；更远的才砍和投影。"""
        plain = ColdBO(self._config())
        x = lambda *v: list(plain._snap(np.array(v)))
        good = self._record(plain, 70, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.81, feasible=True)
        state = {**plain.new_state(), "records": self._law_records(plain) + [good]}
        pool, labels, seen = plain._candidate_pool(copy.deepcopy(state))
        model = gp([r["x"] for r in state["records"]], [r["constraints"]["Freq"] for r in state["records"]])

        def run(policy):
            """锁频之后的候选：返回 (预测频率, 标签, 留下的原候选的位置)。带是 5.7–5.9，余量 0.02，砍线是 5.72–5.88。"""
            locked, locked_labels, _ = policy._lock_pool(copy.deepcopy(state), list(pool), list(labels), seen, [])
            originals = [i for i, label in enumerate(locked_labels) if label != "锁频投影"]
            return np.asarray(model.predict(np.array(locked)), dtype=float), locked_labels, originals

        hard = ColdBO(self._config(lock={"margin": 0.02}))
        self.assertEqual((hard.lock_soft, hard.lock_restart_free), (None, False))         # 不写：硬砍、重启步照常锁频
        predicted, hard_labels, originals = run(hard)
        self.assertTrue(np.all(np.abs(predicted[originals] - 5.8) <= 0.08 + 1e-6))        # 砍线外的原候选一个不留
        self.assertGreater(hard_labels.count("锁频投影"), 0)
        for soft, reach in ((True, 0.1), (0.05, 0.05)):                                   # true = 半个带宽；写数就是那么多 GHz
            policy = ColdBO(self._config(lock={"margin": 0.02, "soft": soft}))
            self.assertAlmostEqual(policy.lock_soft, reach)
            kept, labels_now, kept_originals = run(policy)
            self.assertGreater(len(kept_originals), len(originals))                       # 出砍线不远的原候选留下了
            self.assertTrue([i for i in kept_originals if 0.08 < abs(kept[i] - 5.8) <= 0.08 + reach + 1e-6])
            self.assertTrue(np.all(np.abs(kept[kept_originals] - 5.8) <= 0.08 + reach + 1e-6))   # 出得更远的还是不留
            self.assertLessEqual(labels_now.count("锁频投影"), hard_labels.count("锁频投影"))   # 要投影的不会更多
        self.assertEqual(ColdBO(self._config(lock={"margin": 0.02, "soft": False})).lock_soft, None)
        self.assertEqual(run(ColdBO(self._config(lock={"margin": 0.02, "soft": 0})))[1], hard_labels)   # 软限制 0 = 硬砍
        with self.assertRaisesRegex(ValueError, "出带距离不能为负"):
            ColdBO(self._config(lock={"soft": -0.1}))

    def test_lock_projection_survives_a_pool_whose_outside_candidates_are_all_too_far(self):
        """砍线外的候选一个都够不着时（要挪超过 LOCK_REACH）：没有投影可复核，不再拿空数组去预测。
        12-07 查明：归档 284 个锁频状态里 1 个（宽框 LLM 70 点第 26 步之前）会这样，原来报 ValueError、任务以 error 结束。"""
        policy = ColdBO(self._config(lock={"margin": 0.02}))
        x = lambda *v: list(policy._snap(np.array(v)))
        good = self._record(policy, 70, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.81, feasible=True)
        state = {**policy.new_state(), "records": self._law_records(policy) + [good]}
        far = [x(0.05, 0.5, 0.9, 0.5), x(0.1, 0.5, 0.9, 0.5)]                             # 预测 5.36、5.39：离带中心 0.4 以上，挪不回来
        self._pad(policy, state)
        locked, labels, _ = policy._lock_pool(state, far, ["覆盖", "覆盖"], set(), [])
        self.assertEqual((locked, labels), (far, ["覆盖", "覆盖"]))                        # 一个都不剩：原样返回，照常选点
        near = x(0.6, 0.5, 0.5, 0.5)                                                      # 预测 5.81，在砍线内
        locked, labels, _ = policy._lock_pool(state, far + [near], ["覆盖"] * 3, set(), [])
        self.assertEqual(([list(p) for p in locked], labels), ([near], ["覆盖"]))         # 只留下带内的那一个
        with patch.object(policy, "_candidate_pool", return_value=(far, ["覆盖"] * 2, set())):
            selected = policy._search(state)
        self.assertEqual(selected["label"], "覆盖")
        self.assertIn(selected["x"], far)

    def test_lock_can_leave_the_restart_step_alone(self):
        """重启步豁免（lock.restartFree，默认关）：开着时重启那一步不砍也不投影，选点和锁频关着一样。"""
        plain = ColdBO(self._config())
        x = lambda *v: list(plain._snap(np.array(v)))
        good = self._record(plain, 70, x(0.5, 0.5, 0.3, 0.3), 1.0, 5.81, feasible=True)
        state = {**plain.new_state(), "records": self._law_records(plain) + [good], "restart": True}
        locked = ColdBO(self._config(lock={"margin": 0.02}))
        free = ColdBO(self._config(lock={"margin": 0.02, "restartFree": True}))
        with patch.object(locked, "_lock_pool", wraps=locked._lock_pool) as spy:
            bound = locked._search(copy.deepcopy(state))
        self.assertEqual(spy.call_count, 1)                                              # 默认：重启步照常锁频
        with patch.object(free, "_lock_pool", side_effect=AssertionError("重启步不该调用锁频投影")):
            unbound = free._search(copy.deepcopy(state))
        self.assertEqual(unbound["x"], plain._search(copy.deepcopy(state))["x"])         # 和锁频关着选的是同一个点
        self.assertNotEqual(unbound["x"], bound["x"])
        walking = {**copy.deepcopy(state), "restart": False}
        chosen = free._search(walking)["selection_audit"]["selected_choice"]["predicted_frequency"]
        self.assertTrue(5.72 - 1e-9 <= chosen <= 5.88 + 1e-9)                             # 不是重启步：照常锁频

    def test_discernible_defaults_to_a_third_of_the_band(self):
        """“对频率有可辨影响”的门槛（GHz）：默认带宽的 1/3，bo.discernible 可以改。
        规律是 f = 5.6 + 0.6·腔半径 − 0.3·缝角，所以默认时两个旋钮都算有影响，门槛抬到 0.5 只剩腔半径。"""
        plain = ColdBO(self._default_config())
        self.assertAlmostEqual(plain.discernible, 0.2 / 3)                                # 带宽 0.2 GHz
        records = self._law_records(plain, power=0.02) + [self._record(plain, 90, [0.1, 0.5, 0.9, 0.5], 1.6, 5.39)]
        for value, knobs in ((None, ["anode_cavity_r", "slot_angle"]), (0.5, ["anode_cavity_r"]), (1.0, [])):
            policy = ColdBO(self._default_config(**({"discernible": value} if value is not None else {})))
            self.assertAlmostEqual(policy.discernible, value if value is not None else 0.2 / 3)
            info = policy.frequency_moves(records, records[-1]["x"], at=5.39)
            self.assertEqual(sorted(info["moves"]), knobs)                               # 拉进带：门槛以下的旋钮不动
            models = policy._resampled_frequency_models(records)
            _, relevant = policy._slope_at(models, records[-1]["x"])
            self.assertEqual([policy.names[i] for i in np.nonzero(relevant)[0]], knobs)   # 锁频投影：同一个门槛
        no_frequency = self._default_config()
        no_frequency["targetsList"][1] = {"name": "Freq", "path": "sig", "mode": "maximize"}
        self.assertEqual(ColdBO(no_frequency).discernible, 0.05)                         # 没有频率带约束时的老数
        with self.assertRaisesRegex(ValueError, "可辨影响门槛须为正"):
            ColdBO(self._default_config(discernible=0))

    def test_band_skipped_makes_replay_from_records_match_live_band_tried(self):
        policy = ColdBO(self._config(band={"pullIn": True, "rescue": False, "reach": 0.15}, search=6))
        x = lambda *v: list(policy._snap(np.array(v)))
        weak = lambda p: 5.3 + 0.1 * p[0] + 0.1 * p[2]
        rng = np.random.default_rng(5)
        rows = [self._record(policy, k + 1, list(policy._snap(rng.random(4))), 1.0, weak(policy._snap(rng.random(4))))
                for k in range(len(policy.initial))]
        target = self._record(policy, 90, x(0.5, 0.5, 0.5, 0.5), 1.6, 5.60)
        state = {**policy.new_state(), "records": rows + [target]}
        proposal = policy.propose(state)                                                        # 拉进带走不动，退回常规搜索
        self.assertNotIn("band", proposal)
        self.assertEqual(proposal["band_skipped"], [90])
        policy.observe(state, proposal, {"Eff": 10.0, "Freq": 5.35, "Eff_fluc_rel": 0.05, "Freq_side_ratio": 0.2}, 1.0)
        # 仅凭 records 重建状态（没有 state["band_tried"]）：#90 同样被视为已尝试，不再重复选中
        replayed = {**policy.new_state(), "records": list(state["records"])}
        self.assertEqual(policy._band_target(replayed), (None, None))


class RoleSeamTests(unittest.TestCase):
    """物理角色 → 参数名。别的管子上变量名不同：联合扰动配哪两对、救活改哪两个变量、工作比用哪些参数，都按角色取。"""

    @staticmethod
    def config_with_roles(**bo):
        variables = [params("cav_r", 25.5, 29.3, 32.5), params("rc", 8, 11, 14), params("ang", 6, 8.5, 14),
                     params("U", 390000, 450000, 610000), params("rin", 22, 22, 22, False), params("B", 0.5, 0.5, 0.5, False)]
        cfg = config(parameters=variables, search=6, band={}, roles={
            "cathode_radius": "rc", "voltage": "U", "anode_inner_radius": "rin",
            "magnetic_field": "B", "cavity_radius": "cav_r", "slot_angle": "ang"}, **bo)
        cfg["algo"]["bo"].update(hybridRandom=4, seed=21)
        return cfg

    def test_roles_decide_pairing_rescue_and_working_ratio(self):
        policy = ColdBO(self.config_with_roles())
        self.assertEqual((policy.named("cathode_radius"), policy.variable("anode_inner_radius"), policy.named("nothing")),
                         ("rc", None, None))                       # rin 是固定参数：有名字，但不是优化变量
        joint = [p for p in policy.initial if "pair" in p]
        self.assertEqual({frozenset(policy.names[i] for i in p["pair"]) for p in joint},
                         {frozenset({"cav_r", "ang"}), frozenset({"rc", "U"})})
        self.assertTrue(all(p["label"].startswith("联合扰动") for p in joint))
        dead = {**policy._point([0.5] * 4, "search", "t"), "index": 1, "status": "infeasible", "objective": 0.0, "feasible": False,
                "constraints": {"Freq": 5.8}, "metrics": {"Eff": 0.0, "Freq": 5.8}}
        policy.set_tube_parameters(cavities=12, anode_inner_radius=22.0, magnetic_field=0.5)
        step = policy._band_step({**policy.new_state(), "records": [dead]})
        physical = policy.physical(step["x"])
        cathode = (0.85 - 3.83 / 12) * 22
        self.assertAlmostEqual(physical["rc"], cathode, delta=0.005)                # 改的是扮演“阴极半径”的 rc
        self.assertAlmostEqual(physical["U"] / 1e3, 1.05 * v_bh(5.8, 22, cathode, 0.5, 6), delta=0.01)   # 和扮演“电压”的 U
        untouched = policy.physical(dead["x"])
        self.assertEqual((physical["cav_r"], physical["ang"]), (untouched["cav_r"], untouched["ang"]))   # 别的变量不动
        self.assertEqual(policy.bh_inputs(), {"r_a": 22.0, "r_a_var": None, "r_c": None, "n": 12, "b": 0.5})
        x = policy._snap(np.array([0.5, 0.5, 0.5, 0.5]))
        self.assertAlmostEqual(policy.working_ratio_at(x), 500.0 / v_bh(5.8, 22, 11, 0.5, 6))     # 电压取 U，阴极取 rc
        # tube_archive.wr_of 和 tube_describe.tube_section 同样按角色取自定义参数名（U / rc / B / rin）
        from engine import tube_archive, tube_describe
        info = {"n": 12, "r_tip": 22.0, "cathode_r": 11.0, "cathode_variable": True}
        self.assertAlmostEqual(tube_archive.wr_of({"U": 500000, "rc": 11.0, "B": 0.5, "rin": 22.0}, 5.8, info, policy),
                               500.0 / v_bh(5.8, 22, 11, 0.5, 6))
        section = tube_describe.tube_section("dummy.cst", policy, described=("DESC", None, info))
        self.assertIn("Buneman-Hartree", section)
        self.assertIn("B = 0.5 T", section)

    def test_rescue_needs_cathode_and_voltage_to_be_variables(self):
        """救活要改阴极半径和电压：它们是固定参数时改不了，不救，也不能报错（12-05 清洗后的自查发现过一次崩溃）。"""
        dead_of = lambda policy: {                                         # noqa: E731
            **policy._point([0.5] * len(policy.names), "search", "t"), "index": 1, "status": "infeasible",
            "objective": 0.0, "feasible": False, "constraints": {"Freq": 5.8}, "metrics": {"Eff": 0.0, "Freq": 5.8}}
        for fixed in ("rc", "U"):
            cfg = self.config_with_roles()
            next(p for p in cfg["paramsList"] if p["name"] == fixed)["opt"] = False
            policy = ColdBO(cfg)
            policy.set_tube_parameters(cavities=12, anode_inner_radius=22.0, magnetic_field=0.5, cathode_radius=11.0)
            self.assertTrue(policy.band["rescue"])
            self.assertFalse(policy._rescue_ready())                        # 参数都在，但改不了：不救
            state = {**policy.new_state(), "records": [dead_of(policy)]}
            self.assertIsNone(policy._band_step(state))
            self.assertIsNotNone(policy._search(state))                      # 照常选点，不抛异常

    def test_roles_and_a_typed_cavity_count_replace_the_tube_description(self):
        """12-21：读不出工程结构（别的电脑上只拷了 .cst）时，角色表和手填的腔数就是管子参数的来源，
        起振修复和工作比约束照常工作。"""
        cfg = self.config_with_roles(cavities=12)
        cfg["algo"]["bo"]["band"] = {"enabled": True}                              # 起振修复开着
        policy = ColdBO(cfg)
        self.assertEqual((policy.band["cavities"], policy.physics["workingRatio"]["n"]), (12, 12))   # 手填的腔数直接生效
        self.assertTrue(policy.needs_tube_parameters())                             # 阳极内半径、磁场还没交给策略对象
        policy.set_tube_parameters()                                                # 工程结构没读出来：什么都不给
        self.assertEqual(policy.bh_inputs(), {"r_a": 22.0, "r_a_var": None, "r_c": None, "n": 12, "b": 0.5})
        self.assertEqual(policy.tube_sources, {"cavities": "手填", "rA": "角色表", "b": "角色表"})
        self.assertEqual((policy.idle_modules(), policy.needs_tube_parameters()), ([], False))
        x = policy._snap(np.array([0.5, 0.5, 0.5, 0.5]))                       # U 在量程中点：500 kV
        self.assertAlmostEqual(policy.working_ratio_at(x), 500.0 / v_bh(5.8, 22, 11, 0.5, 6))
        # 后来读到了工程结构：手填的腔数和已经按角色表取到的数都不被覆盖
        policy.set_tube_parameters(cavities=10, anode_inner_radius=21.5)
        self.assertEqual((policy.band["cavities"], policy.bh_inputs()["r_a"]), (12, 22.0))
        self.assertEqual(policy.tube_sources, {"cavities": "手填", "rA": "角色表", "b": "角色表"})
        # 起振修复照常工作
        dead = {**policy._point([0.5] * 4, "search", "t"), "index": 1, "status": "infeasible", "objective": 0.0, "feasible": False,
                "constraints": {"Freq": 5.8}, "metrics": {"Eff": 0.0, "Freq": 5.8}}
        step = policy._band_step({**policy.new_state(), "records": [dead]})
        self.assertIsNotNone(step)
        cathode = (0.85 - 3.83 / 12) * 22
        self.assertAlmostEqual(policy.physical(step["x"])["rc"], cathode, delta=0.005)

    def test_tube_description_wins_over_the_role_table_only_where_the_role_had_nothing(self):
        """管型描述读到的数照旧交给策略对象；磁场是优化变量时取基准值（约束真正用的是候选自己的值）。"""
        cfg = self.config_with_roles()
        next(p for p in cfg["paramsList"] if p["name"] == "B").update(opt=True, min=0.4, max=0.6)
        policy = ColdBO(cfg)
        policy.set_tube_parameters(cavities=6, anode_inner_radius=22.0, cathode_radius=11.0, magnetic_field=0.55)
        self.assertEqual(policy.bh_inputs(), {"r_a": 22.0, "r_a_var": None, "r_c": 11.0, "n": 6, "b": 0.55})
        self.assertEqual(policy.tube_sources, {"cavities": "管型描述", "rA": "管型描述", "rC": "管型描述", "b": "管型描述"})
        plain = ColdBO(cfg)
        plain.set_tube_parameters()
        self.assertEqual(plain.bh_inputs(), {"r_a": 22.0, "r_a_var": None, "r_c": None, "n": None, "b": 0.5})   # B 的基准值

    def test_custom_roles_and_the_cavity_count_are_checked(self):
        """补充角色只进提示词：名字和说明去首尾空白，参数表里没有的参数名不收（换了管子的旧配置）；不成形状的直接报错。"""
        policy = ColdBO(self.config_with_roles(customRoles=[
            {"name": " 端帽 ", "param": "rc", "note": " 阴极两端的圆盘，挡住电子从两端跑掉 "},
            {"name": "没写参数", "param": "", "note": "x"},
            {"name": "别的管子的参数", "param": "cathode_r", "note": "x"},      # 这根管子的阴极叫 rc：默认名 cathode_r 不收
            {"name": "  ", "param": "Va", "note": "x"},
            {"name": "没写说明", "param": "ang"}]))                            # 说明可以不写
        self.assertEqual(policy.custom_roles, [("端帽", "rc", "阴极两端的圆盘，挡住电子从两端跑掉"), ("没写说明", "ang", "")])
        self.assertEqual(ColdBO(self.config_with_roles()).custom_roles, [])
        for bad in ({"name": "端帽"}, "端帽", [None], [{"name": 1, "param": "Va", "note": "x"}], [{"name": "端帽", "param": "Va", "note": 3}]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "补充角色"):
                ColdBO(self.config_with_roles(customRoles=bad))
        for bad in (11, 0, -2, 12.5):
            with self.subTest(cavities=bad), self.assertRaisesRegex(ValueError, "偶数"):
                ColdBO(self.config_with_roles(cavities=bad))
        self.assertEqual(ColdBO(self.config_with_roles(cavities=8)).tube_sources, {"cavities": "手填"})
        self.assertEqual(ColdBO(self.config_with_roles()).tube_sources, {})


class IdleModuleNoticeTests(unittest.TestCase):
    """12-07：配置里开着、这次却不生效的功能，引擎要把它们说出来（开跑前和名额落空时的提醒）。只提醒，不改任何行为。"""

    @staticmethod
    def variables():
        return [params("anode_cavity_r", 25.5, 28, 32.5), params("slot_angle", 12, 16, 22), params("cathode_r", 8, 11, 14),
                params("Va", 390000, 450000, 610000), params("Bz", 0.5, 0.5, 0.5, False)]

    def test_nothing_is_said_when_every_switched_on_module_can_work(self):
        policy = ColdBO(config(parameters=self.variables(), search=6))
        policy.set_tube_parameters(cavities=12, anode_inner_radius=22.0, anode_inner_radius_variable="anode_cavity_r",
                                   magnetic_field=0.5)
        self.assertEqual(policy.idle_modules(), [])
        self.assertIsNone(task_bo.startup_reminder(policy, SimpleNamespace(available=True)))

    def test_no_frequency_target(self):
        cfg = config(parameters=self.variables(), search=6)
        del cfg["targetsList"][1]                                # 只剩主目标：引擎没有频率带
        cfg["algo"]["bo"].update(band={"enabled": True}, lock={"enabled": True}, anchor={"radius": 0.2},
                                 physics={"workingRatio": {"enabled": True}})
        policy = ColdBO(cfg)
        self.assertEqual(policy.idle_modules(), ["模块 1、模块 2、锚定预测（没有定值模式的频率目标）",
                                                 "工作比约束（没有定值模式的频率目标）"])
        self.assertEqual(task_bo.startup_reminder(policy, None),
                         "提醒：以下功能开着、这次不生效，照常按没有它们来跑：模块 1、模块 2、锚定预测（没有定值模式的频率目标）；"
                         "工作比约束（没有定值模式的频率目标）")
        # 关着的开关不提
        cfg["algo"]["bo"].update(band={"enabled": False}, lock={"enabled": False}, anchor=None,
                                 physics={"workingRatio": False})
        self.assertEqual(ColdBO(cfg).idle_modules(), [])

    def test_tube_parameters_that_did_not_arrive(self):
        cfg = config(parameters=self.variables(), search=6)
        cfg["algo"]["bo"]["band"] = {"enabled": True}
        policy = ColdBO(cfg)                                     # 任务刚启动，管型描述还没跑
        # 12-21 起每一样带上原因：阳极内半径没对应到参数（默认名 anode_inner_r 不在这根管子的参数表里），
        # 磁场对应到了 Bz、数值等交给策略对象时按角色表取，腔数没处取
        self.assertEqual(policy.idle_modules(), [
            "起振修复（阳极内半径：没对应到参数；腔数：没填，管型描述也没读到）",
            "工作比约束（阳极内半径：没对应到参数，管型描述也没读到；磁场：对应到了参数，数值还没取到；腔数：没填，管型描述也没读到）"])
        policy.set_tube_parameters(cavities=12)                   # 只读到腔数：磁场按角色表（Bz 是固定参数）补上，还差阳极内半径
        self.assertEqual(policy.idle_modules(), ["起振修复（阳极内半径：没对应到参数）", "工作比约束（阳极内半径：没对应到参数，管型描述也没读到）"])
        policy.set_tube_parameters(anode_inner_radius=22.0, anode_inner_radius_variable="anode_cavity_r", magnetic_field=0.5)
        self.assertEqual(policy.idle_modules(), [])

    def test_cathode_and_cavity_count_are_reported_separately(self):
        """阴极没对应到参数、腔数没填时各说各的；阴极对应到了参数（哪怕是固定参数）就不算缺。"""
        cfg = config(parameters=[params("Va", 390000, 450000, 610000), params("rin", 21, 21, 21, False),
                                 params("Bz", 0.54, 0.54, 0.54, False)], search=6, band={"enabled": True},
                     roles={"anode_inner_radius": "rin"})
        policy = ColdBO(cfg)
        policy.set_tube_parameters()                             # 工程结构没读出来：阳极内半径和磁场按角色表取到了，腔数和阴极没有
        self.assertEqual(policy.idle_modules(), [
            "起振修复（阴极半径和电压要都是优化变量；腔数：没填，管型描述也没读到）",
            "工作比约束（腔数：没填，管型描述也没读到；阴极半径：没对应到参数）"])
        cfg["algo"]["bo"]["cavities"] = 10
        policy = ColdBO(cfg)
        policy.set_tube_parameters()
        self.assertEqual(policy.idle_modules(), ["起振修复（阴极半径和电压要都是优化变量）", "工作比约束（阴极半径：没对应到参数）"])

    def test_voltage_role_missing_and_unconfigured_llm(self):
        policy = ColdBO(config(parameters=[params("x", 0, 0.5, 1)], search=6))
        self.assertEqual(policy.idle_modules(), ["工作比约束（没认出哪个变量是电压）"])
        policy = ColdBO(config(parameters=[params("x", 0, 0.5, 1)], search=6, physics={"workingRatio": False}))
        self.assertIsNone(task_bo.startup_reminder(policy, None))
        self.assertEqual(task_bo.startup_reminder(policy, SimpleNamespace(available=False)),
                         "提醒：以下功能开着、这次不生效，照常按没有它们来跑：大模型（后端没有配置：开局设计、名额、复盘都会跳过）")

    def test_a_sensitivity_source_that_cannot_be_read_is_announced(self):
        policy = ColdBO(config(parameters=[params("x", 0, 0.5, 1)], search=6, physics={"workingRatio": False}))
        # 配置里指了敏感度来源，这次却没读进来（选错了任务、归档记录不在）：说一声，不然提示词里悄悄少了方向表
        self.assertEqual(task_bo.startup_reminder(policy, None, {"sensitivitiesFrom": "sim_none"}),
                         "提醒：以下功能开着、这次不生效，照常按没有它们来跑："
                         "敏感度来源 sim_none（读不进它的轴向实验记录，方向表不带）")
        policy.archived_slopes = {"Freq": {"x": 1.0}}
        self.assertIsNone(task_bo.startup_reminder(policy, None, {"sensitivitiesFrom": "sim_none"}))
        self.assertIsNone(task_bo.startup_reminder(policy, None, {}))      # 没指来源的不提

    def test_a_quota_step_that_fell_back_says_so(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        session = sessionmaker(bind=engine)
        with session.begin() as db:
            db.add(Task(id="t", name="Cold BO", cst_path="dummy.cst", config_json="{}", status="running"))
        cfg = config(parameters=PhysicsAndQuotaTests.variables(), search=28)
        cfg["algo"]["bo"].update(hybridRandom=10, centeredSlot=True, parameterDecimals=2, seed=21,
                                 physics={**PHYSICS, "quota": {"count": 5, "every": 5}})
        policy = ColdBO(cfg)
        state = policy.new_state()
        payloads = []
        with patch.object(task_bo, "SessionLocal", session):
            status = task_bo.execute_cold_bo("t", policy, state, lambda physical: {"Eff": 50.0, "Freq": 5.8, "Eff_fluc_rel": 0.1},
                                             payloads.append, lambda: False, advisor=SimpleNamespace(available=False))
        self.assertEqual(status, "completed")
        self.assertFalse(any(r.get("quota") for r in state["records"]))          # 没有大模型：名额点一个都没有
        reminders = [p for p in payloads if str(p.get("message", "")).startswith("提醒：")]
        self.assertEqual([p["message"] for p in reminders],
                         [f"提醒：第 {k} 个名额没生效（LLM 不可用，这一步退回采集函数选点）" for k in range(1, 6)])
        for payload in reminders:                                               # 不带点、不动遥测：只进日志
            self.assertEqual((payload["type"], payload["batch_logs"], payload["waves_dict"]), ("progress", [], {}))
            self.assertNotIn("telemetry", payload)


if __name__ == "__main__":
    unittest.main()
