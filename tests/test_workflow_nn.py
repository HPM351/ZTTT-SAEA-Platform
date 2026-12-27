"""神经网络路由集成测试。只使用临时线性模型、人工样本和替身求解器。"""

import json
import os
import random
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient
from sklearn.preprocessing import StandardScaler
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

import database as db
import main
import project_config
from engine import job_files, nn_service as nn


def make_bundle(folder, *, classifier=False):
    """两项回归输出为 2u-v、u+2v，仅第一项反标准化。可选的分类头恒返回正值。"""
    torch = nn.torch

    class LinearPair(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.layer = torch.nn.Linear(2, 2, bias=False)
            with torch.no_grad():
                self.layer.weight.copy_(torch.tensor([[2., -1.], [1., 2.]]))

        def forward(self, values):
            result = self.layer(values)
            if classifier:
                return torch.ones_like(result[:, :1]), result[:, :1], result[:, 1:]
            return result[:, :1], result[:, 1:]

    name = "triple" if classifier else "pair"
    manifest = {
        "model_id": name, "display_name": "Synthetic " + name,
        "meta": {"topology": "three_heads" if classifier else "two_heads"},
        "input_features": [{"name": key, "cst_name": key} for key in ("x", "y")],
        "outputs": [{"name": "quality", "model_index": int(classifier), "needs_inverse": True},
                    {"name": "cost", "model_index": 1 + int(classifier), "needs_inverse": False}],
    }
    if classifier:
        manifest["outputs"].insert(0, {"name": "Class_Logit", "model_index": 0,
                                       "type": "classification", "needs_inverse": False})
    model = torch.jit.trace(LinearPair().eval(), torch.zeros(1, 2))
    torch.jit.save(model, str(folder / f"{name}_traced.pt"))
    torch.save({"scaler_X": StandardScaler().fit([[1, 4], [3, 8]]),
                "scaler_y": StandardScaler().fit([[8], [12]])}, folder / f"{name}_meta.pth")
    (folder / f"{name}.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "incomplete.json").write_text('{"model_id":"incomplete"}', encoding="utf-8")


@unittest.skipUnless(nn.TORCH_AVAILABLE, "神经网络集成测试需要可选的 PyTorch 组件")
class NeuralNetworkWorkflowTests(unittest.TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.models = self.root / "models"
        self.models.mkdir()
        self.settings = self.root / "settings.json"
        stack.enter_context(patch.dict(os.environ, {
            "HPM_MODELS_DIR": str(self.models), "HPM_SETTINGS_FILE": str(self.settings),
            "HPM_DESKTOP_MODE": "0", "HPM_DATA_DIR": str(self.root),
        }))
        stack.enter_context(nn.torch.random.fork_rng(devices=[]))
        stack.callback(np.random.set_state, np.random.get_state())
        stack.callback(random.setstate, random.getstate())
        random.seed(17)
        np.random.seed(17)
        make_bundle(self.models)
        stack.enter_context(patch.dict(nn.task_status_flags, clear=True))
        stack.enter_context(patch.multiple(nn, NN_STATE={"model": None, "scaler_X": None},
                                           _nn_task_metadata={}, nn_ws_manager=nn.NNConnectionManager()))
        stack.enter_context(patch.object(job_files, "PROJECT_ROOT", self.root / "copies"))
        engine = db._create_sqlite_engine(f"sqlite:///{self.root / 'nn.db'}")
        stack.callback(engine.dispose)
        db.Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)
        stack.enter_context(patch.object(nn, "SessionLocal", self.session))
        # 使用生产路由与中间件。无需启动应用生命周期，测试库已在上方初始化。
        self.client = TestClient(main.app)
        stack.callback(self.client.close)
        self.config = {
            "bounds": [[1, 3], [4, 8]], "param_names": ["x", "y"],
            "pop_size": 6, "n_gen": 2, "pc": 0.7, "pm": 0.2,
            "online": {"enable": False, "targetsList": [
                {"name": "quality", "mode": "maximize", "weight": 1, "reference_scale": 10},
                {"name": "cost", "mode": "display_only"},
            ]},
        }

    def load(self, model="pair"):
        response = self.client.post("/api/nn/load", json={"model_name": model})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["input_dim"], 2)
        self.assertEqual(nn.NN_STATE["model_id"], model)

    def start(self):
        # TestClient 等待后台作业收尾。先验证终态存在，再从真实 WS 读取积压的图表和完成通知。
        response = self.client.post("/api/nn/start_evolve", json=self.config)
        self.assertEqual(response.status_code, 200, response.text)
        task_id = response.json()["task_id"]
        self.assertTrue(task_id.startswith("nn_"))
        self.assertNotIn(task_id, nn._nn_task_metadata)
        self.assertIsNotNone(nn.nn_ws_manager._terminal)
        return task_id

    def monitor(self, task_id, after=0):
        frames = []
        with ThreadPoolExecutor(max_workers=1) as reader:
            with self.client.websocket_connect(f"/api/nn/ws/monitor/{task_id}?after={after}") as socket:
                for _ in range(50):
                    frame = reader.submit(socket.receive_json).result(timeout=5)
                    if frame.get("status") in ("complete", "stopped") or frame.get("type") == "error":
                        return frames, frame
                    if "gen" in frame:
                        frames.append(frame)
        self.fail("监控数据没有终态")

    def test_status_catalog_and_failed_switch_keep_loaded_model(self):
        status = self.client.get("/api/nn/status").json()
        self.assertTrue(status["available"])
        self.assertEqual(Path(status["models_dir"]), self.models)
        catalog = self.client.get("/api/nn/models_list").json()
        self.assertEqual([m["model_id"] for m in catalog["models"]], ["pair"])
        self.load()
        missing = self.client.post("/api/nn/load", json={"model_name": "incomplete"})
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(nn.NN_STATE["model_id"], "pair")

    def test_disabled_addon_is_visible_but_unavailable(self):
        self.settings.write_text('{"addons":{"pytorch_enabled":false}}', encoding="utf-8")
        status = self.client.get("/api/nn/status").json()
        self.assertTrue(status["installed"])
        self.assertFalse(status["available"])
        self.assertFalse(self.client.get("/api/nn/models_list").json()["torch_enabled"])
        self.assertEqual(self.client.post("/api/nn/load", json={"model_name": "pair"}).status_code, 503)

    def test_unloaded_model_and_malformed_input_are_rejected(self):
        self.assertEqual(self.client.post("/api/nn/predict", json={"features": [2, 6]}).status_code, 400)
        self.assertEqual(self.client.get("/api/nn/global_importance").status_code, 400)
        self.assertEqual(self.client.post("/api/nn/start_evolve", json=self.config).status_code, 409)
        self.load()
        self.assertEqual(self.client.post("/api/nn/predict", json={"features": ["bad"]}).status_code, 422)
        for invalid in ({"n_gen": 0}, {"pop_size": 0}, {"bounds": [[1, 3]]},
                        {"bounds": [[3, 1], [4, 8]]}, {"online": {"enable": True, "cstPath": ""}}):
            with self.subTest(invalid=invalid):
                response = self.client.post("/api/nn/start_evolve", json={**self.config, **invalid})
                self.assertEqual(response.status_code, 422)
        self.assertEqual(nn.task_status_flags, {})

    def test_active_job_prevents_second_start_and_model_switch(self):
        self.load()
        nn.task_status_flags["nn_existing"] = "stopping"
        self.assertEqual(self.client.post("/api/nn/start_evolve", json=self.config).status_code, 409)
        self.assertEqual(self.client.post("/api/nn/load", json={"model_name": "pair"}).status_code, 409)
        self.assertEqual(nn.task_status_flags, {"nn_existing": "stopping"})

    def test_invalid_evolution_settings_fail_before_a_task_is_created(self):
        self.load()
        online = {"enable": True, "cstPath": "synthetic", "targetsList": [
            {"name": "quality", "path": "q"}, {"name": "cost", "path": "c"}]}
        for overrides in (
            {"pop_size": None}, {"n_gen": 1.5}, {"pop_size": True}, {"pm": 1.1},
            {"bounds": [[0, None], [1, 2]]}, {"bounds": [None, [1, 2]]},
            {"online": {**online, "stableTime": None}}, {"online": {**online, "stableTime": -1}},
            {"online": {**online, "kSamples": 2.5}}, {"online": {**online, "kSamples": 7}},
            {"online": {**online, "targetsList": [
                {"name": "quality", "path": "q", "extractMethod": "freq_peak", "multiplier": "-1"},
                {"name": "cost", "path": "c"}]}},
        ):
            with self.subTest(overrides=overrides):
                result = self.client.post("/api/nn/start_evolve", json={**self.config, **overrides})
                self.assertEqual(result.status_code, 422, result.text)
                self.assertEqual(nn.task_status_flags, {})

    def test_model_identity_input_order_and_required_measurement_paths_are_verified(self):
        self.load()
        for overrides, status in [
            ({"model_id": "other"}, 409),
            ({"param_names": ["y", "x"]}, 422),
            ({"online": {"enable": True, "cstPath": "synthetic",
                         "targetsList": [{"name": "quality", "path": "quality"},
                                         {"name": "cost", "path": "  "}]}}, 422),
        ]:
            with self.subTest(overrides=overrides):
                result = self.client.post("/api/nn/start_evolve", json={**self.config, **overrides})
                self.assertEqual(result.status_code, status)
                self.assertEqual(nn.task_status_flags, {})

    def test_incomplete_scaler_does_not_replace_working_model(self):
        self.load()
        previous = nn.NN_STATE["model"]
        nn.torch.save({"scaler_X": StandardScaler().fit([[1, 4], [3, 8]])}, self.models / "pair_meta.pth")
        result = self.client.post("/api/nn/load", json={"model_name": "pair"})
        self.assertEqual(result.status_code, 422)
        self.assertIn("输出缩放器", result.json()["detail"])
        self.assertIs(nn.NN_STATE["model"], previous)

    def test_opposite_gradients_do_not_cancel_or_attribute_unused_input(self):
        self.load()
        nn.NN_STATE["model"] = lambda x: (x[:, :1], -x[:, :1])
        result = self.client.get("/api/nn/global_importance").json()
        self.assertEqual(result["importance"], [100, 0])
        nn.NN_STATE["model"] = lambda x: (x[:, :1]*0, x[:, 1:]*0)
        result = self.client.get("/api/nn/global_importance").json()
        self.assertEqual(result["importance"], [0, 0])

    def test_offline_champion_advances_with_new_maximum(self):
        self.load()
        self.config["online"]["targetsList"][0]["reference_scale"] = 1
        with patch.object(nn.ea, "crtpc", return_value=np.array([[1.,4.],[1.,5.],[1.,6.],[1.,7.],[1.,8.],[2.,8.]])), \
             patch.object(nn.ea, "mutate", return_value=np.tile([[3.,4.]], (5,1))):
            task_id = self.start()
        frames, terminal = self.monitor(task_id)
        self.assertEqual(terminal.get("status"), "complete", terminal)
        self.assertEqual([f["best_global_metrics"]["quality"] for f in frames], [8, 16])

    def test_all_classifier_rejected_does_not_recommend_any_point(self):
        make_bundle(self.models, classifier=True)
        self.load("triple")
        nn.NN_STATE["model"] = lambda x: (-nn.torch.ones_like(x[:, :1]), x[:, :1], x[:,1:])
        frames, terminal = self.monitor(self.start())
        self.assertEqual(terminal.get("type"), "error", terminal)
        self.assertTrue(frames)
        self.assertTrue(all(f["best_global_metrics"]["params"] is None for f in frames))

    def test_predictions_and_gradients_respect_selected_output(self):
        self.load()
        for index, gradient in enumerate(([66.67, -33.33], [33.33, 66.67])):
            result = self.client.post("/api/nn/predict", json={"features": [3, 4], "target_index": index})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["raw_predictions"], [16, -1])
            self.assertEqual(result.json()["local_shap"], gradient)
        result = self.client.get("/api/nn/global_importance").json()
        np.testing.assert_allclose(result["heads"]["quality"], [200/3, 100/3], atol=1e-4)
        np.testing.assert_allclose(result["heads"]["cost"], [100/3, 200/3], atol=1e-4)
        np.testing.assert_allclose(result["importance"], [50, 50], atol=1e-4)

    def test_scan_matches_analytical_grid_for_both_outputs(self):
        self.load()
        for index, channel in enumerate(("quality", "cost")):
            response = self.client.post("/api/nn/scan3d", json={
                "scan_x": "x", "scan_y": "y", "base_params": {"x": 2, "y": 6},
                "x_min": 1, "x_max": 3, "y_min": 4, "y_max": 8, "grid_size": 3,
                "target_index": index, "target_name": channel, "needs_inverse": index == 0,
            })
            self.assertEqual(response.status_code, 200, response.text)
            expected = [[x, y, (8 + 4*x - y, x + y - 8)[index]] for y in (4, 6, 8) for x in (1, 2, 3)]
            np.testing.assert_allclose(response.json()["surface_data"], expected, atol=1e-6)

    def test_offline_evolution_stream_and_cursor_replay(self):
        self.load()
        task_id = self.start()
        frames, terminal = self.monitor(task_id)
        self.assertEqual(terminal, {"status": "complete"})
        self.assertEqual(nn.task_status_flags[task_id], "completed")
        self.assertEqual([frame["gen"] for frame in frames], [1, 2])
        best = -np.inf
        for frame in frames:
            self.assertEqual(frame["heatmap_cols"], ["x", "y", "quality", "cost"])
            self.assertEqual(len(frame["heatmap_data"]), 16)
            self.assertEqual(len(frame["parallel_data"]), self.config["pop_size"])
            for x, y, cost, quality in frame["parallel_data"]:
                self.assertAlmostEqual(quality, 8 + 4*x - y, places=5)
                self.assertAlmostEqual(cost, x + y - 8, places=5)
            values = [p["quality"] for p in frame["pareto_data"]]
            best = max(best, max(values))
            self.assertAlmostEqual(frame["best_global_metrics"]["quality"], best, places=5)
            np.testing.assert_allclose(frame["boxplot_data"]["quality"], np.percentile(values, [0, 25, 50, 75, 100]))
        self.assertEqual(self.monitor(task_id, after=1), ([frames[1]], terminal))
        self.assertEqual(self.monitor(task_id, after=2), ([], terminal))
        with self.session() as session:
            self.assertEqual(session.query(db.Task).count(), 0)

    def test_interrupt_and_exception_reach_monitor_as_distinct_terminal_events(self):
        self.load()
        for failure, expected in [(InterruptedError(), "stopped"), (ValueError("fixture error"), "error")]:
            with self.subTest(expected=expected), patch.object(nn.ea, "crtfld", side_effect=failure), \
                    patch.object(nn.traceback, "print_exc"):
                task_id = self.start()
                frames, terminal = self.monitor(task_id)
                self.assertEqual(frames, [])
                self.assertEqual(nn.task_status_flags[task_id], expected)
                self.assertEqual(terminal.get("status", terminal.get("type")), expected)
                if expected == "error":
                    self.assertIn("fixture error", terminal["message"])

    def run_with_solver(self, model="pair", values=(8, 3), *, stop_on_read=False, cost=1, count=1):
        # 隔离按需导入的求解器。只恢复替换的三个模块，避免影响 PyTorch 在首次微调时导入的库。
        package = ModuleType("cst")
        package.interface = ModuleType("cst.interface")
        environment = Mock()
        package.interface.DesignEnvironment = lambda: environment
        wrapper = ModuleType("engine.cst_wrapper")
        qualities = iter(values)

        def measure(project, params, targets, env, path):
            # 与真实接口一致，路径为空的目标没有对应读数。
            if stop_on_read:
                nn.task_status_flags[env["task_id"]] = "stopping"
            readings = {"quality": next(qualities), "cost": cost}
            metrics = {t["name"]: readings[t["name"]] for t in targets if t.get("path")}
            metrics["quality_curve"] = {"x": [0, 1], "y": [0, metrics["quality"]]}
            return metrics

        wrapper.run_single_simulation = Mock(side_effect=measure)
        for module in (package, package.interface, wrapper):
            name = module.__name__
            if name in sys.modules:
                self.stack.callback(sys.modules.__setitem__, name, sys.modules[name])
            else:
                self.stack.callback(sys.modules.pop, name, None)
            sys.modules[name] = module
        source = self.root / "synthetic.cst"
        source.write_bytes(b"synthetic")
        self.config["online"].update(enable=True, cstPath=str(source), kSamples=count, taskName="synthetic")
        for target in self.config["online"]["targetsList"]:
            target.setdefault("path", "synthetic/" + target["name"])
        self.load(model)
        task_id = self.start()
        frames, terminal = self.monitor(task_id)
        environment.close.assert_called_once()
        return task_id, frames, terminal

    def test_stop_after_last_measurement_prevents_training_and_model_publication(self):
        self.config["n_gen"] = 1
        task_id, frames, terminal = self.run_with_solver(stop_on_read=True)
        self.assertEqual(terminal["status"], "stopped")
        self.assertEqual(nn.NN_STATE["model_id"], "pair")
        self.assertFalse(list(self.models.glob("Finetuned_*")))
        with self.session() as session:
            self.assertEqual(session.query(db.NnOnlineLog).count(), 0)
            self.assertEqual(session.get(db.Task, task_id).status, "stopped")

    def test_zero_denominator_retains_absolute_errors_and_selection_reason(self):
        self.config["n_gen"] = 1
        task_id, frames, terminal = self.run_with_solver(values=(0,0), cost=0, count=2)
        self.assertEqual(terminal.get("status"), "complete", terminal)
        self.assertIsNone(frames[0]["online_metrics"]["error"])
        self.assertEqual(frames[0]["online_metrics"]["error_heads"], 0)
        self.assertGreater(frames[0]["online_metrics"]["absolute_errors"]["quality"], 0)
        with self.session() as session:
            self.assertEqual({i.metrics_json["_nn_selection"] for i in session.query(db.Individual)}, {"random", "ranked"})
            self.assertIsNone(session.query(db.NnOnlineLog).one().error)
        self.assertEqual(nn.NN_STATE["config"]["meta"]["evaluation_status"], "not_evaluated")

    def synthetic_online_run(self):
        task_id, frames, terminal = self.run_with_solver()
        self.assertEqual(terminal.get("status"), "complete", terminal)
        self.assertEqual([frame["gen"] for frame in frames], [1, 2])
        return task_id, frames, terminal["model_id"]

    def classifier_run(self, include_classifier):
        make_bundle(self.models, classifier=True)
        targets = [{"name": name, "path": "synthetic/" + name, "mode": "maximize",
                    "weight": 50, "reference_scale": 10} for name in ("quality", "cost")]
        if include_classifier:
            targets.insert(0, {"name": "Class_Logit", "path": "", "mode": "maximize",
                               "weight": 0, "reference_scale": 100})
        self.config["online"]["targetsList"] = targets
        return self.run_with_solver("triple")

    def assert_published(self, task_id, terminal):
        with self.session() as session:
            valid = session.query(db.Individual).filter_by(task_id=task_id, is_valid=True).count()
            logs = session.query(db.NnOnlineLog).filter_by(task_id=task_id).count()
            self.assertEqual(session.get(db.Task, task_id).status, "completed")
        self.assertEqual(terminal.get("status"), "complete", terminal)
        self.assertTrue(terminal.get("model_id"), f"未发布新模型，有效样本 {valid}，训练日志 {logs}，终态 {terminal}")
        self.assertNotIn(terminal["model_id"], {"pair", "triple"})
        self.assertEqual((valid, logs), (2, 2))
        self.load(terminal["model_id"])

    def copy_mode(self, mode, **settings):
        """设置页“工程副本”的取值写进一份临时设置文件（engine/job_files.py 建副本时现读）。"""
        path = self.root / f"copy_{mode}.json"
        path.write_text(json.dumps({"project_copy_mode": mode, **settings}), encoding="utf-8")
        return patch.object(project_config, "get_settings_path", return_value=path)

    def test_online_copy_follows_the_copy_setting(self):
        # 设置页“工程副本”（12-13）：默认复制到副本目录；选了成功后删除就不留；选了不复制就直接打开源工程
        task_id, _, terminal = self.run_with_solver()
        self.assertEqual(terminal.get("status"), "complete", terminal)
        self.assertTrue((self.root / "copies" / task_id / "synthetic.cst").is_file())
        with self.copy_mode("clean"):
            task_id, _, terminal = self.run_with_solver()
        self.assertEqual(terminal.get("status"), "complete", terminal)
        self.assertFalse((self.root / "copies" / task_id).exists())
        opened, real = [], nn.working_project
        with self.copy_mode("none"), \
                patch.object(nn, "working_project", side_effect=lambda *a, **k: opened.append(real(*a, **k)) or opened[-1]):
            task_id, _, terminal = self.run_with_solver()
        self.assertEqual(terminal.get("status"), "complete", terminal)
        self.assertEqual(opened, [str((self.root / "synthetic.cst").resolve())])
        self.assertFalse((self.root / "copies" / task_id).exists())

    def test_online_classifier_trains_when_only_measured_targets_are_scored(self):
        task_id, _, terminal = self.classifier_run(include_classifier=False)
        self.assert_published(task_id, terminal)

    def test_online_unmeasured_zero_weight_classifier_must_not_silently_skip_training(self):
        # 审阅第 09 条。对照组使用同一个三头模型和两项读数，实验组仅新增页面默认的空路径分类行。
        task_id, _, terminal = self.classifier_run(include_classifier=True)
        self.assert_published(task_id, terminal)
        with self.session() as session:
            config = session.get(db.Task, task_id).config_json
            self.assertEqual([t["name"] for t in config["online"]["targetsList"]], ["quality", "cost"])
            self.assertEqual(config["model_snapshot"]["outputs"][0]["name"], "Class_Logit")

    def test_online_all_missing_measurements_report_no_samples_without_new_model(self):
        with patch.object(nn.traceback, "print_exc"):
            task_id, _, terminal = self.run_with_solver(values=(None, None))
        self.assertEqual(terminal.get("type"), "error")
        self.assertRegex(terminal.get("message", ""), r"样本|无有效数据|no (valid|trainable) samples")
        self.assertEqual(nn.task_status_flags[task_id], "error")
        self.assertEqual(self.client.get("/api/nn/models_list").json()["count"], 1)
        with self.session() as session:
            self.assertEqual(session.get(db.Task, task_id).status, "error")
            self.assertEqual(session.query(db.NnOnlineLog).count(), 0)
            self.assertEqual(session.query(db.Individual).filter_by(is_valid=False).count(), 2)

    def test_online_skips_missing_measurements_and_retains_valid_zero(self):
        task_id, frames, terminal = self.run_with_solver(values=(None, 0))
        self.assertEqual(terminal.get("status"), "complete", terminal)
        self.assertTrue(terminal.get("model_id"))
        self.assertNotIn("online_metrics", frames[0])
        self.assertIn("online_metrics", frames[1])
        self.assertEqual(frames[1]["best_global_metrics"]["quality"], 0)
        with self.session() as session:
            self.assertEqual(session.query(db.NnOnlineLog).filter_by(task_id=task_id).one().gen_index, 2)
            self.assertEqual(session.query(db.Individual).filter_by(is_valid=True).one().gen_index, 2)

    def test_online_fixture_persists_samples_and_publishes_reloadable_model(self):
        original = (self.models / "pair_traced.pt").read_bytes()
        task_id, frames, model_id = self.synthetic_online_run()
        self.assertNotEqual(model_id, "pair")
        self.assertEqual((self.models / "pair_traced.pt").read_bytes(), original)
        self.assertTrue(all(np.isfinite(f["online_metrics"]["loss"]) for f in frames))
        with self.session() as session:
            self.assertEqual(session.get(db.Task, task_id).status, "completed")
            config = session.get(db.Task, task_id).config_json
            self.assertEqual(config["model_id"], "pair")
            self.assertEqual(config["saved_model_id"], model_id)
            self.assertEqual([f["cst_name"] for f in config["model_snapshot"]["input_features"]], ["x", "y"])
            self.assertEqual([o["name"] for o in config["model_snapshot"]["outputs"]], ["quality", "cost"])
            self.assertEqual(session.query(db.NnOnlineLog).filter_by(task_id=task_id).count(), 2)
            self.assertEqual(session.query(db.Waveform).filter_by(task_id=task_id).count(), 2)
            samples = session.query(db.Individual).filter_by(task_id=task_id).order_by(db.Individual.gen_index)
            self.assertEqual([row.metrics_json["quality"] for row in samples], [8, 3])
        catalog = self.client.get("/api/nn/models_list").json()
        self.assertEqual({item["model_id"] for item in catalog["models"]}, {"pair", model_id})
        self.load(model_id)

    def test_online_global_best_must_not_drop_to_a_weaker_generation(self):
        # 每代只有一个验证样本，第二代质量从 8 降至 3，历史最高分仍属于第一代。
        _, frames, _ = self.synthetic_online_run()
        self.assertEqual([f["best_global_metrics"]["quality"] for f in frames], [8, 8])
        self.assertEqual(frames[0]["best_global_metrics"]["params"], frames[1]["best_global_metrics"]["params"])

    def test_failed_training_log_must_not_publish_and_report_success(self):
        # 审阅第 17 条。仅拒绝临时库第一代日志，样本、后续日志、任务状态均可正常提交。
        with self.session() as session:
            engine = session.get_bind()
        with engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TRIGGER reject_first_log BEFORE INSERT ON nn_online_logs
                WHEN NEW.gen_index = 1 BEGIN SELECT RAISE(ABORT, 'fixture missing first log'); END
            """)
        errors = []

        def capture_error(context):
            errors.append(str(context.original_exception))

        event.listen(engine, "handle_error", capture_error)
        self.stack.callback(event.remove, engine, "handle_error", capture_error)
        with patch.object(nn.traceback, "print_exc"):
            task_id, frames, terminal = self.run_with_solver()
        self.assertIn("fixture missing first log", errors)
        trained = [f["gen"] for f in frames if "online_metrics" in f]
        with self.session() as session:
            persisted = [r.gen_index for r in session.query(db.NnOnlineLog).filter_by(task_id=task_id)]
            status = session.get(db.Task, task_id).status
        published = {m["model_id"] for m in self.client.get("/api/nn/models_list").json()["models"]} - {"pair"}
        self.assertFalse(published and (terminal.get("status") == "complete" or status == "completed"),
                         f"写入错误 {errors}，训练代 {trained}，已存代 {persisted}，发布数 {len(published)}，"
                         f"任务状态 {status}，监控终态 {terminal.get('status')}")
        self.assertFalse(published)
        self.assertEqual(status, "error")
        self.assertEqual(terminal.get("type"), "error")
        self.assertIn("训练日志写入失败", terminal["message"])
        self.assertEqual(persisted, [])

    def test_sample_write_failure_aborts_before_training_or_publish(self):
        with self.session.begin() as session:
            session.connection().exec_driver_sql("""
                CREATE TRIGGER reject_sample BEFORE INSERT ON individuals
                BEGIN SELECT RAISE(ABORT, 'fixture missing sample'); END
            """)
        with patch.object(nn.traceback, "print_exc"):
            task_id, frames, terminal = self.run_with_solver()
        self.assertEqual(frames, [])
        self.assertEqual(terminal.get("type"), "error")
        self.assertIn("样本或波形写入失败", terminal["message"])
        self.assertEqual(self.client.get("/api/nn/models_list").json()["count"], 1)
        with self.session() as session:
            self.assertEqual(session.query(db.Individual).count(), 0)
            self.assertEqual(session.query(db.NnOnlineLog).count(), 0)
            self.assertEqual(session.get(db.Task, task_id).status, "error")

    def test_final_status_write_failure_rolls_back_new_model(self):
        with self.session.begin() as session:
            session.connection().exec_driver_sql("""
                CREATE TRIGGER reject_completion BEFORE UPDATE ON tasks WHEN NEW.status = 'completed'
                BEGIN SELECT RAISE(ABORT, 'fixture missing completion'); END
            """)
        with patch.object(nn.traceback, "print_exc"):
            task_id, _, terminal = self.run_with_solver()
        self.assertEqual(terminal.get("type"), "error")
        self.assertIn("新模型保存失败", terminal["message"])
        self.assertEqual(nn.NN_STATE["model_id"], "pair")
        self.assertFalse(list(self.models.glob("Finetuned_*")))
        with self.session() as session:
            self.assertEqual(session.get(db.Task, task_id).status, "error")
