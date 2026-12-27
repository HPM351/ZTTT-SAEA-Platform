"""Offline CST measurement tests. Never open a live solver or use an actual project."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from engine.bo_cold import ColdBO
from engine.cst_wrapper import _extract_target, _run_completed, parse_cst_parameters, run_single_simulation
from engine.evaluator import (analyze_spectrum, analyze_time_spectrum, extract_bandwidth,
                              extract_freq_point, get_time_domain_metric)


def curve(x, y):
    return SimpleNamespace(get_xdata=lambda: x, get_ydata=lambda: y)


def results(x, y):
    tree = Mock()
    tree.get_result_item.return_value = curve(x, y)
    return SimpleNamespace(get_3d=lambda: tree)


def target(method, **opts):
    return {"name": "reading", "path": " custom/project/signal ", "extractMethod": method, **opts}


class ParameterImportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "另一种管子.2026.cst"
        self.model = self.path.with_suffix("") / "Model"
        self.table = self.model / "Parameters.json"

    def test_missing_path_does_not_search_the_current_project(self):
        for path in ("", " ", ".", None):
            self.assertEqual(parse_cst_parameters(path), {})

    def test_numeric_zero_and_unicode_survive_bad_or_derived_rows(self):
        self.model.mkdir(parents=True)
        rows = [{"name": "偏置", "expr": 0}, None, {"name": "nan", "expr": "nan"},
                {"name": "flag", "expr": False}, {"name": "infinite", "expr": "1e400"},
                {"name": "l", "expr": "w * 1.5", "value": 6}, {"name": "gap_U", "expr": "-2e-12"}]
        self.table.write_text(json.dumps({"parameters": rows}), encoding="utf-8-sig")
        self.assertEqual(parse_cst_parameters(self.path), {"偏置": 0, "gap_U": -2e-12})

    def test_project_folder_overrides_packed_parameters_and_preserves_formulas(self):
        key = "Model/Parameters.json"
        text = json.dumps({"parameters": [{"name": "A", "expr": "0.05"}]})
        with patch("engine.tube_describe._packed_entries", return_value={key: text}) as read:
            self.assertEqual(parse_cst_parameters(self.path), {"A": .05})
            self.model.mkdir(parents=True)
            self.table.write_text(json.dumps({"parameters": [{"name": "A", "expr": "2*B"}]}), encoding="utf8")
            (self.model / "Model.par").write_text("A = 3;\n", encoding="utf8")
            self.assertEqual(parse_cst_parameters(self.path), {})
            read.assert_called_once()

    def test_project_copy_uses_the_saved_file_not_the_previous_tubes_sidecar(self):
        from engine import tube_describe
        self.path.write_bytes(b"new-tube")
        self.model.mkdir(parents=True)
        self.table.write_text(json.dumps({"parameters": [{"name": "gap", "expr": "99"}]}))
        data = {"Model/Parameters.json": json.dumps({"parameters": [{"name": "gap", "expr": "0.2"}]}),
                "Model/3D/ModelHistory.json": json.dumps({"history": ["current model"]})}
        with patch.object(tube_describe, "_packed_entries", return_value=data):
            with patch("engine.job_files.copies_enabled", return_value=True):
                self.assertEqual(parse_cst_parameters(self.path), {"gap": .2})
                self.assertEqual(tube_describe.read_project(self.path)[0][0]["expr"], "0.2")
            with patch("engine.job_files.copies_enabled", return_value=False):
                self.assertEqual(parse_cst_parameters(self.path), {"gap": 99})

    def test_incomplete_packed_model_cannot_pull_parameters_from_old_sidecar(self):
        self.path.write_bytes(b"other project")
        self.model.mkdir(parents=True)
        self.table.write_text(json.dumps({"parameters": [{"name": "old", "expr": "99"}]}))
        (self.model / "Model.par").write_text("old = 8;\n")
        for packed in ({"Model/3D/ModelHistory.json": "{}"}, {"Model/Parameters.json": "{"}):
            with patch("engine.tube_describe._packed_entries", return_value=packed), \
                    patch("engine.job_files.copies_enabled", return_value=True):
                self.assertEqual(parse_cst_parameters(self.path), {})

    def test_parameter_import_uses_the_projects_packed_entry_reader(self):
        from engine.tube_describe import PACKED_HEADER, PACKED_SIGNATURE
        name = b"Model\\Parameters.json"
        data = json.dumps({"parameters": [{"name": "my_offset", "expr": "1e-10"}]}).encode("utf-8-sig")
        header = PACKED_HEADER.pack(20, 0, 0, 0, 0, 0, 0, len(data), len(data), len(name), 0)
        self.path.write_bytes(PACKED_SIGNATURE + header + name + data)
        self.assertEqual(parse_cst_parameters(self.path), {"my_offset": 1.e-10})

    def test_legacy_table_does_not_join_tokens_or_import_infinity(self):
        self.model.mkdir(parents=True)
        (self.model / "Model.par").write_text('角 = "20";\nB = 2;3;\nc = Inf;\n', encoding="gbk")
        self.assertEqual(parse_cst_parameters(self.path), {"角": 20})


class MeasurementTests(unittest.TestCase):
    def test_small_scale_relative_fluctuation_and_negative_multiplier(self):
        for factor in (1, 1e-15, 1e9):
            y = np.tile([3.0, 5.0], 6) * factor
            sample = results(np.arange(12), y)
            d = _extract_target(sample, target("time_mean", multiplier=-1/factor), None)
            self.assertAlmostEqual(d["reading"], -4.0)
            self.assertAlmostEqual(d["reading_fluc_abs"], 1.0)
            self.assertAlmostEqual(d["reading_fluc_rel"], .25)
            self.assertEqual(d["reading_curve"]["y"], y.tolist())

    def test_zero_mean_is_not_a_zero_percent_ripple(self):
        data = results(np.arange(-6, 6), np.tile([-2., 2.], 6))
        d = _extract_target(data, target("time_mean"), None)
        self.assertEqual(d["reading"], 0)
        self.assertIsNone(d["reading_fluc_rel"])
        self.assertEqual(d["reading_fluc_abs"], 2)
        with_cutoff = _extract_target(data, target("time_mean"), 0)
        self.assertIsNone(with_cutoff["reading"])
        self.assertIsNone(with_cutoff["reading_fluc_abs"])

    def test_spectrum_handles_small_amplitudes_and_side_peaks_below_five_percent(self):
        for scale in (1., 1e-14, 1e5):
            obj = results([0, 2, 3, 4, 5], np.array([20, 0, 1, 0, .03]) * scale)
            main, ratio, _ = analyze_spectrum(obj, "freq", 3, .1)
            self.assertEqual((main, ratio), (3, 0))
            obj = results(np.arange(7), np.array([50, 0, 1, 0, .03, 0, 0])*scale)
            main, ratio, _ = analyze_spectrum(obj, "freq", 2, .2)
            self.assertEqual(main, 2)
            self.assertAlmostEqual(ratio, .03)

    def test_frequency_unit_conversion_and_closed_band_edges(self):
        for axis_scale in (1, 1e3, 1e9):
            x = np.array([0, 2.0, 2.1, 2.2, 2.3, 2.4, 2.5])*axis_scale
            obj = results(x, [0, 10, 0, 8, 0, .3, 0])
            cfg = target("freq_peak", mode="target", target_val=2.1, multiplier=1 / axis_scale,
                         constraints={"enable": True, "max_diff": .1, "max_side_ratio": 1})
            d = _extract_target(obj, cfg, None)
            self.assertAlmostEqual(d["reading"], 2.)
            self.assertAlmostEqual(d["reading_side_ratio"], .03)
            self.assertEqual(d["reading_curve"]["x"], x.tolist())
            obj.get_3d().get_result_item.assert_called_once_with("custom/project/signal")

    def test_time_fft_uses_ns_and_scales_frequency_but_not_ratio(self):
        t = np.arange(4096) / 32.
        y = np.sin(2*np.pi*2*t) + .02*np.sin(2*np.pi*3*t)
        for factor in (1, 1e-18):
            cfg = target("time_fft", mode="target", target_val=2000, multiplier=1000,
                         constraints={"enable": True, "max_diff": 20})
            d = _extract_target(results(t, y * factor), cfg, None)
            self.assertAlmostEqual(d["reading"], 2000., places=3)
            self.assertAlmostEqual(d["reading_side_ratio"], .02, places=4)
        self.assertEqual(analyze_time_spectrum(results(t, np.ones_like(t)), "x", None)[0], -1)
        t[5] += .01
        self.assertEqual(analyze_time_spectrum(results(t, y), "x", None)[0], -1)

    def test_frequency_point_rejects_extrapolation_and_nonmonotone_axes(self):
        for interp in (True, False):
            for x in ([1,2,3], [1,3,2], [1,2,2]):
                wanted = 1.5 if x != [1,2,3] else .9
                sample = results(x, [4,3,2])
                self.assertFalse(extract_freq_point(sample, "x", wanted, interp)["valid"])
        d = _extract_target(results([1,2], [1,4]), target("freq_point", target_freq=5, require_extremum=True), None)
        for key in ("reading", "reading_actual_freq", "reading_is_extremum", "reading_extremum_val"):
            self.assertIsNone(d[key])

    def test_extremum_uses_measured_neighbour_and_permits_ties_on_irregular_grids(self):
        for scale in (1, 1000):
            for wanted, hit in [(1.03, 0), (1.05, 1), (3.13, 1)]:
                axis = np.array([1.0, 1.03, 1.05, 3.0, 4.0]) * scale
                sample = results(axis, [0, -5, -8, -8, -2])
                cfg = target("freq_point", target_freq=wanted*scale, require_extremum=True, multiplier=2)
                data = _extract_target(sample, cfg, None)
                self.assertEqual(data["reading_is_extremum"], hit)
                self.assertEqual(data["reading_extremum_val"], -16)
                sample.get_3d().get_result_item.assert_called_once()

    def test_descending_bandwidth_returns_widest_measured_segment(self):
        d = _extract_target(results([8,7,3,2,1], [-19,-12,-8,-12,-15]),
                            target("bandwidth", bw_freq_range=[3,8], multiplier=1000), None)
        self.assertEqual(d["reading"], 1000)
        self.assertEqual(d["reading_start_freq"], 7)
        self.assertEqual(d["reading_end_freq"], 8)
        self.assertIsNone(_extract_target(results([0,1], [5,6]), target("bandwidth"), None)["reading"])

    def test_no_silent_conversion_of_invalid_or_complex_measurements(self):
        for y in ([1, float("inf"), 4], [1, float("nan"), 4], [1, 2+3j, 4], [1,2]):
            obj = results([1,2,3], y)
            self.assertFalse(extract_freq_point(obj, "x", 2)["valid"])
            self.assertFalse(extract_bandwidth(obj, "x", .1)["valid"])
            self.assertEqual(analyze_spectrum(obj, "x")[0], -1)
            self.assertFalse(get_time_domain_metric(obj, "x", None)["valid"])
        self.assertEqual(_extract_target(results([0], [2+0j]), target("0d_scalar"), None)["reading"], 2)
        with self.assertRaises(ValueError):
            _extract_target(results([0,1], [2,8]), target("0d_scalar"), None)
        with self.assertRaises(ValueError):
            _extract_target(results(range(12), [2]*12), target("typo"), None)

    def test_downsampling_retains_peak_without_changing_measurement(self):
        y = np.zeros(12000)
        y[8701] = 2
        frequency, _, preview = analyze_spectrum(results(np.arange(len(y)), y), "x")
        self.assertEqual(frequency, 8701)
        self.assertLessEqual(len(preview["x"]), 4000)
        self.assertEqual(preview["x"][preview["y"].index(2)], frequency)


class SignalDiagnosisTests(unittest.TestCase):
    """信号诊断随读数一起落库。字段口径见 engine/signal_diagnosis.py 的模块说明。"""

    def test_a_narrow_competitor_missing_from_the_preview_still_blocks_admission(self):
        x = np.arange(16000) * .001
        y = np.zeros_like(x)
        y[5700], y[6201] = 1.0, .95
        obj = results(x, y)
        cfg = target("freq_peak", mode="target", target_val=5.7, tolerance=.1)
        measured = _extract_target(obj, cfg, None)
        obj.get_3d().get_result_item.assert_called_once()
        self.assertLessEqual(len(measured["reading_curve"]["x"]), 4000)
        self.assertNotIn(.95, measured["reading_curve"]["y"])
        self.assertEqual(measured["reading_signal"]["samples"], len(x))
        self.assertEqual(measured["reading_signal"]["kind"], "anomalous_peak")
        self.assertEqual(measured["reading_signal"]["peaks"]["main"], measured["reading"])
        policy = ColdBO({"paramsList": [{"name": "gap", "min": 0, "max": 1, "val": .5, "opt": True}],
                         "targetsList": [{"name": "P", "mode": "maximize", "path": "P"}, cfg],
                         "algo": {"type": "BO-COLD", "nGen": 1}})
        state = policy.new_state()
        policy.observe(state, policy._point([.5], "sensitivity", "样例"), {"P": 1, **measured}, 1)
        self.assertEqual(policy._frequency_rows(state["records"]), [])
        json.dumps(measured, allow_nan=False)

    def test_power_target_records_its_own_time_domain_verdict(self):
        t = np.arange(1600) * 0.01
        d = _extract_target(results(t, np.sin(2 * np.pi * 5.75 * t)),
                            target("time_mean", outputUnit="GW"), 8.0)
        report = d["reading_signal"]
        self.assertEqual(report["kind"], "oscillating")
        self.assertEqual(report["unit"], {"time": "CST 原单位", "value": "GW"})
        self.assertEqual(report["samples"], 1600)
        # 功率目标没有频带，峰值判定为未知；用户统计窗按原样报覆盖
        self.assertIsNone(report["peaks"])
        self.assertEqual(report["window"]["start"], 8.0)
        self.assertIs(report["window"]["covers"], True)

    def test_unreadable_curve_leaves_the_measurement_missing_and_says_why(self):
        d = _extract_target(results([0, 1], [float("nan"), 2.0]), target("time_mean"), None)
        self.assertIsNone(d["reading"])
        report = d["reading_signal"]
        self.assertEqual(report["kind"], "unknown")
        self.assertEqual(report["samples"], 0)
        self.assertIn("结果树读不出", "".join(report["reasons"]))

    def test_diagnosis_failure_never_breaks_the_measurement(self):
        with patch("engine.cst_wrapper.diagnose", side_effect=RuntimeError("谱算不下去")):
            d = _extract_target(results(np.arange(12), np.tile([3., 5.], 6)), target("time_mean"), None)
        self.assertAlmostEqual(d["reading"], 4.0)
        self.assertIn("谱算不下去", "".join(d["reading_signal"]["reasons"]))

    def test_frequency_target_gets_peak_verdicts_without_a_second_read(self):
        axis = np.arange(0, 10.01, 0.01)          # 结果树里存的就是（频率，幅度）谱
        amp = (np.exp(-((axis - 5.75) / .05) ** 2) + 0.95 * np.exp(-((axis - 6.875) / .05) ** 2))
        obj = results(axis, amp)
        cfg = target("freq_peak", mode="target", target_val=5.75,
                     constraints={"enable": True, "max_diff": .2})
        d = _extract_target(obj, cfg, None)
        report = d["reading_signal"]
        self.assertEqual(report["kind"], "anomalous_peak")
        self.assertIs(report["peaks"]["ambiguous"], True)
        self.assertAlmostEqual(report["peaks"]["main"], 5.75, places=3)
        self.assertIsNone(report["onset"]["time"])
        self.assertIn("起振", report["onset"]["reason"])
        obj.get_3d().get_result_item.assert_called_once()

    def test_side_ratio_rides_along_with_the_peak_verdict(self):
        obj = results(np.array([0, 2, 2.1, 2.2, 2.3, 2.4, 2.5]),
                      np.array([0, 10, 0, 8, 0, .3, 0]))
        cfg = target("freq_peak", mode="target", target_val=2.1,
                     constraints={"enable": True, "max_diff": .1, "max_side_ratio": 1})
        d = _extract_target(obj, cfg, None)
        self.assertAlmostEqual(d["reading_side_ratio"], .03)
        self.assertAlmostEqual(d["reading_signal"]["peaks"]["side_ratio"], .03)

    def test_methods_without_a_time_signal_record_no_diagnosis(self):
        d = _extract_target(results([1, 2, 3], [4, 3, 2]), target("freq_point", target_freq=2), None)
        self.assertNotIn("reading_signal", d)


class CSTWorkflowTests(unittest.TestCase):
    """Drive the actual write, run, verification and extraction paths through a fake CST."""

    def simulate(self, targets, samples, *, fresh=True, params=None, running=None, **env):
        modeler = self.modeler = Mock()
        modeler.is_solver_running.side_effect = running or [False, True, False]
        modeler.get_active_solver_name.return_value = "other"
        modeler.get_solver_run_info.return_value = {"state": "SUCCESS"}
        modeler.GetNumberOfParameters.return_value = int(bool(params))
        modeler.GetParameterName.return_value = "offset"
        modeler.GetParameterNValue.return_value = 0.
        tree = self.tree = Mock()
        tree.get_parameter_combination.return_value = {"offset": 0.}
        tree.get_result_item.side_effect = samples.__getitem__
        sdk = SimpleNamespace(ProjectFile=Mock(return_value=SimpleNamespace(get_3d=lambda: tree)))
        cfg = dict(paramSettle=0., requireFreshResults=fresh, rebuildSettle=0., **env)
        with patch("engine.cst_wrapper.time.sleep"), patch("engine.cst_wrapper.ErrorPackager"), \
                patch("engine.cst_wrapper._log"), patch.dict("sys.modules", {
                    "cst": SimpleNamespace(results=sdk), "cst.results": sdk,
                }):
            return run_single_simulation(Mock(model3d=modeler), params or {}, targets, cfg, "fake-only.cst")

    def test_legacy_flag_cannot_accept_old_result_when_solver_did_not_start(self):
        for flag in (False, True):
            result = self.simulate([target("time_mean")], {}, fresh=flag, params={"offset": 1},
                                   running=[False]*62)
            self.assertIn("未进入求解状态", result["error"])
            self.tree.get_result_item.assert_not_called()

    def test_subnanounit_parameter_change_is_written_and_stale_run_rejected(self):
        d = self.simulate([], {}, params={"offset": 1.e-13})
        self.modeler.StoreDoubleParameter.assert_called_once_with("offset", 1.e-13)
        self.assertIn("offset", d["error"])
        self.tree.get_result_item.assert_not_called()

    def test_invalid_polling_does_not_launch_the_solver(self):
        for value in (0, -1, float("nan")):
            d = self.simulate([], {}, pollInterval=value)
            self.assertIn("轮询", d["error"])
            self.modeler.start_solver.assert_not_called()

    def test_completion_during_the_last_partial_poll_is_not_a_timeout(self):
        d = self.simulate([], {}, running=[False, True, True, False], pollInterval=15, solverTimeout=3)
        self.assertEqual(d, {})
        self.modeler.abort_solver.assert_not_called()

    def test_cancel_during_curve_read_is_not_a_missing_measurement(self):
        with self.assertRaises(InterruptedError):
            self.simulate([target("time_mean")], Mock(__getitem__=Mock(side_effect=InterruptedError)))

    def test_unavailable_path_does_not_replace_valid_data_with_a_failure(self):
        good = target("time_mean", name="box_∆", path=" 外部曲线\\A ", multiplier=1e-6)
        d = self.simulate([target("0d_scalar", name="no_scalar"), good,
                           target("time_mean", name="no_wave")],
                          {"外部曲线\\A": curve(range(-1, 10), [1e6]*11)}, useStableTime=False)
        self.assertNotIn("error", d)
        self.assertIsNone(d["no_scalar"])
        self.assertIsNone(d["no_wave"])
        self.assertEqual(d["box_∆"], 1.)

    def test_power_and_carrier_measurement_agree_between_cst_and_bo(self):
        for factor in (1., 1000.):
            power = target("time_mean", name="P_custom", mode="maximize", path="T1", multiplier=-1e-6,
                           constraints={"enable": True, "max_fluc": .5, "fluc_type": "absolute"})
            carrier = target("freq_peak", name="f_custom", mode="target", path="T2", multiplier=factor,
                             target_val=2.*factor, tolerance=.02*factor,
                             constraints={"enable": True, "max_diff": .02*factor, "max_side_ratio": 1})
            policy = ColdBO({"algo": {"type": "BO-COLD", "nGen": 2, "bo": {"objective": "P_custom"}},
                             "paramsList": [{"name": "gap", "opt": True, "min": 1., "val": 2., "max": 3.}],
                             "targetsList": [power, carrier]})
            for fresh in (True, False):
                samples = {"T1": curve(range(12), np.tile([-1.1e6, -.9e6], 6)),
                           "T2": curve(range(6), [0, 0, 10, 0, .3, 0])}
                d = self.simulate(list(policy.targets.values()), samples, fresh=fresh, useStableTime=False)
                self.assertAlmostEqual(d["P_custom_fluc_abs"], .1)
                self.assertAlmostEqual(d["f_custom_side_ratio"], .03)
                self.assertEqual(d["f_custom"], 2*factor)
                measured = policy.assess(d)
                self.assertEqual(measured["objective"], 1.)
                self.assertEqual(measured["status"], "infeasible")
                self.assertFalse(measured["feasible"])

    def test_old_run_overview_does_not_confirm_an_aborted_pic_run(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "Model.log").write_text("PIC Solver finished successfully", encoding="utf8")
            overview = folder / "simulation_overview.json"
            overview.write_text(json.dumps({"solver_runs_and_tasks": {"solver_run": {"return_code": 1}}}))
            before = {overview.name: overview.stat().st_mtime_ns}
            self.assertFalse(_run_completed(folder, before))
