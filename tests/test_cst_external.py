"""离线模拟 CST 结果树，验证导入与新仿真使用相同的指标提取器。"""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from engine.cst_external import cst_result_paths, preview_cst_results, read_cst_runs


POWER = r"Tables\1D Results\Power"
FREQ = r"Tables\1D Results\FFT"


class SavedResults:
    def __init__(self):
        self.ids = {POWER: [0, 1, 2, 3], FREQ: [0, 1, 2, 3]}
        self.final = [0, 2, 3]
        self.calls = []
        self.params = {i: {"gap": gap, "Va": 500000, "derived": gap * 2}
                       for i, gap in enumerate([12, 10, 10, 12])}

    def get_tree_items(self):
        return list(self.ids)

    def get_all_run_ids(self):
        return self.final

    def get_run_ids(self, path):
        return self.ids[path]

    def get_parameter_combination(self, run_id):
        return self.params[run_id]

    def get_result_item(self, path, run_id):
        self.calls.append((path, run_id))
        gap = self.params[run_id]["gap"]
        if path == POWER:
            x, y = list(range(24)), [0] * 11 + [gap * 1e8] * 13
        else:
            x, y = [5, 5.6, 5.8, 6.0, 6.2], [0, 1, 4, 1, 0]
        return SimpleNamespace(run_id=run_id, treepath=path, get_xdata=lambda: x, get_ydata=lambda: y,
                               get_parameter_combination=lambda: self.params[run_id])


class CstExternalTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "管子.5.8.cst"
        self.path.write_bytes(b"test")
        self.folder = self.path.with_suffix("") / "Result"
        self.folder.mkdir(parents=True)
        self.tree = SavedResults()
        self.open = Mock(return_value=SimpleNamespace(get_3d=lambda: self.tree))
        results = SimpleNamespace(ProjectFile=self.open)
        modules = patch.dict(sys.modules, {"cst": SimpleNamespace(results=results), "cst.results": results})
        modules.start()
        self.addCleanup(modules.stop)
        self.config = {
            "cstPath": str(self.path),
            "env": {"stableTime": 10},
            "paramsList": [{"name": "gap"}, {"name": "Va", "opt": False, "val": 500000}],
            "targetsList": [
                {"name": "功率", "path": POWER, "multiplier": 1e-9},
                {"name": "频率", "path": FREQ, "extractMethod": "freq_peak"},
            ],
        }

    def test_preview_only_samples_one_common_saved_run_if_requested(self):
        targets = self.config["targetsList"]
        paths = preview_cst_results(self.config, targets)
        self.assertEqual(paths["runs_checked"], 0)
        self.assertFalse(self.tree.calls)
        self.tree.ids[FREQ].remove(2)
        result = preview_cst_results(self.config, targets, sample_result=True)
        self.assertEqual(result["sample_run_id"], 3)
        self.assertEqual(self.tree.calls, [(POWER, 3), (FREQ, 3)])
        self.tree.ids[FREQ] = [1]
        with self.assertRaisesRegex(ValueError, "找不到"):
            preview_cst_results(self.config, targets, sample_result=True)

    def test_scan_and_extract_by_run_with_fixed_window(self):
        self.assertEqual(cst_result_paths(self.path), [POWER, FREQ])
        self.open.assert_called_once_with(str(self.path), allow_interactive=False)
        self.open.reset_mock()
        data = read_cst_runs(self.config)
        self.open.assert_called_once_with(str(self.path), allow_interactive=False)
        self.assertEqual(data["paths"], [POWER, FREQ])
        self.assertEqual([row["run_id"] for row in data["runs"]], [2, 3])
        self.assertEqual([row["run_id"] for row in data["skipped"]], [0])
        self.assertIn("Run 3 重复", data["skipped"][0]["reason"])
        self.assertEqual(self.tree.calls, [(path, i) for i in [2, 3, 0] for path in [POWER, FREQ]])
        for run, gap in zip(data["runs"], [10, 12]):
            self.assertEqual(run["params"], {"gap": gap, "Va": 500000, "derived": gap * 2})
            metrics = run["metrics"]
            self.assertAlmostEqual(metrics["功率"], gap / 10)
            self.assertAlmostEqual(metrics["功率_fluc_rel"], 0)
            self.assertEqual(metrics["功率_curve"]["y"][0], 0)
            self.assertEqual(metrics["频率"], 5.8)
            self.assertIn("频率_signal", metrics)
        json.dumps(data, allow_nan=False)

    def test_run_zero_can_be_the_only_measurement(self):
        self.tree.final = [0]
        self.config["env"]["stableTime"] = 0
        data = read_cst_runs(self.config)
        self.assertEqual(len(data["runs"]), 1)
        self.assertEqual(data["runs"][0]["run_id"], 0)
        self.assertAlmostEqual(data["runs"][0]["metrics"]["功率"], 1.2 * 13 / 23)

    def test_same_setting_with_different_measurements_is_preserved(self):
        original = self.tree.get_result_item

        def changed(path, run_id):
            result = original(path, run_id)
            if run_id == 0 and path == POWER:
                result.get_ydata = lambda: [2e9] * 24
            return result

        self.tree.get_result_item = changed
        data = read_cst_runs(self.config)
        self.assertEqual([row["run_id"] for row in data["runs"]], [2, 3, 0])
        self.assertEqual(data["runs"][-1]["metrics"]["功率"], 2)

    def test_incomplete_or_misaligned_runs_do_not_borrow_other_results(self):
        self.tree.ids[FREQ] = [0, 3]
        self.tree.params[3] = {"gap": 12}  # 配置有固定 Va，但此 Run 没有存下，不能补写
        self.tree.params[0]["gap"] = float("nan")
        data = read_cst_runs(self.config)
        self.assertEqual(data["runs"], [])
        reasons = {r["run_id"]: r["reason"] for r in data["skipped"]}
        self.assertIn(FREQ, reasons[2])
        self.assertIn("Va", reasons[3])
        self.assertIn("gap", reasons[0])
        self.assertEqual(self.tree.calls, [])

    def test_item_identity_and_parameters_must_agree_with_tree(self):
        original = self.tree.get_result_item

        def wrong(path, run_id):
            result = original(path, run_id)
            if run_id == 2:
                result.get_parameter_combination = lambda: self.tree.params[0]
            elif run_id == 3:
                result.run_id = 0
            return result

        self.tree.get_result_item = wrong
        data = read_cst_runs(self.config)
        self.assertEqual([row["run_id"] for row in data["runs"]], [0])
        self.assertIn("参数", data["skipped"][0]["reason"])
        self.assertIn("编号", data["skipped"][1]["reason"])

    def test_inadequate_window_cannot_be_imported_as_zero(self):
        self.config["env"]["stableTime"] = 23
        data = read_cst_runs(self.config)
        self.assertEqual(data["runs"], [])
        self.assertTrue(all("统计起点" in r["reason"] for r in data["skipped"]))

    def test_invalid_window_is_rejected_before_reading(self):
        for start in [None, False, "", -1, float("inf"), float("nan")]:
            with self.subTest(start=start), self.assertRaisesRegex(ValueError, "起振时间"):
                read_cst_runs({**self.config, "env": {"stableTime": start}})
        self.open.assert_not_called()

    def test_missing_result_path_and_paired_directory(self):
        del self.tree.ids[FREQ]
        with self.assertRaisesRegex(ValueError, "结果路径"):
            read_cst_runs(self.config)
        self.folder.rmdir()
        with self.assertRaisesRegex(ValueError, "配套结果目录"):
            cst_result_paths(self.path)
        with self.assertRaisesRegex(ValueError, "源工程"):
            cst_result_paths(self.folder)

    def test_saved_model_and_paired_directory_must_agree_when_available(self):
        for name in ("Model/Parameters.json", "Model/3D/ModelHistory.json"):
            counterpart = self.folder.parent / name
            counterpart.parent.mkdir(exist_ok=True, parents=True)
            with self.subTest(name=name), patch("engine.cst_external._packed_entries",
                                                return_value={name: '{"a":1,"b":2}'}):
                counterpart.write_text('{"b": 2, "a": 1}', encoding="utf-8-sig")
                self.assertEqual(cst_result_paths(self.path), [POWER, FREQ])
                self.open.reset_mock()
                counterpart.write_text('{"b":2,"a":3}', encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "不一致"):
                    read_cst_runs(self.config)
                self.open.assert_not_called()
