"""隔离模拟 MAGIC 进程、运行目录及输出，不启动本机求解器。"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from engine import magic_bridge as bridge


class MagicBridgeTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.template = self.root / bridge.TEMPLATE_NAME
        self.template.write_text("cathode_r = 12 mm ; ! example\nslot_z2 = 3mm;\n"
                                 "CTXVoltageMax = +500kilovolts ;\n"
                                 "FUNCTION CTXBz(r,phi,z) = 0.54tesla ;\n! example = 0.11tesla ;\n",
                                 encoding="utf-8")
        resolver = patch.object(bridge, "_resolve_template_dir", return_value=self.root)
        resolver.start()
        self.addCleanup(resolver.stop)

    def test_literals_preserve_units_delimiters_comments_and_precision(self):
        path = bridge.generate_deck({"cathode_r": 10, "slot_z2": 5, "Bz": .65, "Va": 500400}, self.root)
        self.assertEqual(path.read_text(encoding="utf-8"), "cathode_r = 10 mm ; ! example\nslot_z2 = 5mm;\n"
                         "CTXVoltageMax = +500.4kilovolts ;\n"
                         "FUNCTION CTXBz(r,phi,z) = 0.65tesla ;\n! example = 0.11tesla ;\n")

    def test_a12_template_supports_previous_filename_and_prefers_current_name(self):
        original = self.template.read_text(encoding="utf-8")
        self.assertEqual(self.template.name, "A12_pic_1M.m3d")
        self.template.rename(self.root / "CTX12_pic_1M.m3d")
        self.assertIn("slot_z2 = 10mm", bridge.generate_deck({"slot_z2": 10}, self.root).read_text("utf-8"))
        self.template.write_text("! A12\n" + original, encoding="utf-8")
        self.assertTrue(bridge.generate_deck({"slot_z2": 10}, self.root).read_text("utf-8").startswith("! A12"))

    def test_unrecognized_value_unit_or_ambiguous_target_rejected(self):
        for text in ("! slot_z2 = 1mm;", "slot_z2 = a+3mm;", "slot_z2 = 8cm;",
                     "slot_z2 = 2mm;\nslot_z2 = 3mm;", "slot_z2 = 8mm"):
            with self.subTest(template=text), self.assertRaises(ValueError):
                self.template.write_text(text, encoding="utf-8")
                bridge.generate_deck({"slot_z2": 10}, self.root)
        self.assertFalse((self.root / "verify.m3d").exists())

    def test_exit_and_fresh_log_required_and_timeout_reaped(self):
        marker = "Simulation completed successfully"
        for index, (code, content, success) in enumerate([(2, "", False), (0, "", False), (2, marker, False),
                (0, "*** ERROR ***\n" + marker, False), (0, "running", False), (0, marker, True), (None, "", False)]):
            with self.subTest(code=code, content=content):
                deck = bridge.generate_deck({"slot_z2": 5}, self.root / str(index))
                def wait(timeout):
                    if content:
                        deck.with_suffix(".log").write_text(content, encoding="utf-8")
                    if code is None and timeout == 2:
                        raise subprocess.TimeoutExpired("mock", 2)
                    return code
                fake = Mock()
                fake.wait.side_effect = wait
                with patch.object(bridge, "_resolve_magic_exe", return_value=str(deck)), \
                        patch.object(bridge.subprocess, "run", return_value=Mock(returncode=0, stdout="")), \
                        patch.object(bridge.subprocess, "Popen", return_value=fake):
                    out = bridge.run_magic(deck, timeout=2)
                    self.assertEqual(out["completed"], success, out)
                    if code is None:
                        fake.kill.assert_called_once()
                        self.assertEqual(fake.wait.call_count, 2)

    def test_old_csv_and_log_never_accepted(self):
        for index, name in enumerate(["verify.log", "h1.1.csv", "h2.2.csv"]):
            deck = bridge.generate_deck({"slot_z2": 3}, self.root / str(index))
            (deck.parent / name).write_text("Simulation completed successfully")
            with patch.object(bridge.subprocess, "run") as proc:
                self.assertFalse(bridge.run_magic(deck)["completed"])
                proc.assert_not_called()

    def trace(self, directory, filename, name, label, pairs):
        data = f'"name","{name}"\n"xlabel","{label}"\n"ylabel","Power (W)"\nt,v\n'
        (directory / filename).write_text(data + "\n".join(f"{x},{y}" for x, y in pairs), encoding="utf-8")

    def test_sub_band_peak_does_not_hide_a_valid_frequency(self):
        for factor, unit in [(1., "GHz"), (1e9, "Hz")]:
            self.trace(self.root, "h1.2.csv", "FFT", f"Frequency ({unit})",
                       [(0, 40), (.117 * factor, 20)] +
                       [(.1 * i * factor, 10 if i == 54 else 1) for i in range(2, 101)])
            self.assertAlmostEqual(bridge._extract_frequency_from_fft(self.root), 5.4)

    def test_unmapped_active_parameter_stops_before_running_a_partial_design(self):
        policy = Mock(config={"paramsList": [{"name":"slot_z2", "opt":True}, {"name":"unknown", "opt":True}]})
        policy.physical.return_value = {"slot_z2": 5., "unknown": 8.}
        with patch.object(bridge, "run_magic") as run:
            output = bridge.verify_point(policy, np.array([.5, .6]), self.root)
            self.assertIn("unknown", output["error"])
            self.assertEqual(output["agreement"], {})
            run.assert_not_called()

    def test_frequency_unit_before_filter_and_unknown_unit_explained(self):
        for unit, factor in [("Hz", 1e9), ("MHz", 1e3), ("GHz", 1), ("rad", 1)]:
            self.trace(self.root, "h1.2.csv", "FFT", f"Frequency ({unit}) $$$RANGE(0,20)",
                       [(i * factor, 500 if i == 6 else 1) for i in range(1, 13)])
            issues = []
            peak = bridge._extract_frequency_from_fft(self.root, issues)
            if unit == "rad":
                self.assertIsNone(peak)
                self.assertIn("单位未知", issues[0])
            else:
                self.assertAlmostEqual(peak, 6)
                self.assertFalse(issues)

    def test_known_best_from_state_new_directory_each_run_and_stable_time(self):
        policy = Mock(config={"env": {"stableTime": 12}}, targets={})
        policy.physical.side_effect = lambda x: {"slot_z2": 10 * x[0]}
        record = dict(index=3, x=[.5], metrics={"功率 (MW)": 1500}, feasible=True)
        policy.best.return_value = record
        def fake_run(path):
            self.trace(path.parent, "h1.1.csv", "FIELD_POWER @RFPROBE", "Time (ns)",
                       [(i, 1e9 if i < 30 else 2e9) for i in range(40)])
            return {"completed": True}
        with patch.object(bridge, "run_magic", side_effect=fake_run):
            out = bridge.verify_best("task", policy, {"records": [record]}, self.root)
            self.assertEqual(out["best_index"], 3)
            self.assertAlmostEqual(out["agreement"]["功率 (GW)"]["magic"], 38 / 28)
            self.assertEqual(out["agreement"]["功率 (GW)"]["cst"], 1.5)
            policy.config["env"]["useStableTime"] = False
            again = bridge.verify_best("task", policy, {"records": [record]}, self.root)
            self.assertAlmostEqual(again["agreement"]["功率 (GW)"]["magic"], 1.25)
            self.assertNotEqual(again["work_dir"], out["work_dir"])
            self.assertEqual(json.loads((self.root / "task/magic_verify/comparison.json").read_text(
                encoding="utf-8"))["work_dir"], again["work_dir"])
            record["metrics"] = {"功率 (GHz)": 1500}
            mismatch = bridge.verify_best("task", policy, {"records": [record]}, self.root)
            self.assertIn("没有可比", mismatch["error"])
            self.assertEqual(mismatch["agreement"], {})

    def test_different_parameter_keys_or_values_do_not_start_solver(self):
        policy = Mock()
        policy.physical.side_effect = lambda x: {"slot_z2": 10 * x[0]}
        with patch.object(bridge, "run_magic") as run:
            for params in ({"different": 5}, {"slot_z2": 6}):
                out = bridge.verify_point(policy, np.array([.5]), self.root, record={"_params": params})
                self.assertIn("不一致", out["error"])
            run.assert_not_called()
