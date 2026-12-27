"""Exercise the task routes, workers, checkpoints, and result readers together.

The solver and its desktop environment are synthetic. All requests, including
the ASGI startup hook, operate on a private SQLite file and project copies.
"""
import io
import json
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import ModuleType
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy.orm import sessionmaker

import database
import main
import project_config
from database import Checkpoint, Generation, Individual, Task, Waveform
from engine import api_data_center, checkpoint_manager, job_files, task_saea, task_sweep


def synthetic_sample(project, params, targets, env, path):
    value = params["x"] + 2 * params["y"] + params["offset"]
    return {"value": value, "value_curve": {"x": [0, 1], "y": [0, value]}}


class TaskWorkflowTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory()))
        self.source = root / "测试 sample.cst"
        self.source.write_bytes(b"synthetic")
        engine = database._create_sqlite_engine(f"sqlite:///{(root / 'test.db').as_posix()}")
        stack.callback(engine.dispose)
        self.sessions = sessionmaker(bind=engine, autoflush=False)
        stack.enter_context(patch.object(database, "engine", engine))
        for module in (database, main, api_data_center, checkpoint_manager, task_saea, task_sweep):
            stack.enter_context(patch.object(module, "SessionLocal", self.sessions))
        stack.enter_context(patch.object(main, "CONFIG_DIR", str(root / "configs")))
        stack.enter_context(patch.object(main, "ARCHIVE_ROOT", root / "runs"))
        stack.enter_context(patch.object(job_files, "PROJECT_ROOT", root / "jobs"))
        stack.enter_context(patch.object(main, "manager", main.ConnectionManager()))
        stack.enter_context(patch.dict(main.task_status_flags, clear=True))
        stack.callback(np.random.set_state, np.random.get_state())
        np.random.seed(42)

        # Replace only the two solver imports. Restoring all of sys.modules would
        # also discard unrelated libraries first imported inside a worker.
        package = ModuleType("cst")
        package.interface = ModuleType("cst.interface")
        self.environment = Mock()
        package.interface.DesignEnvironment = lambda: self.environment
        for name, module in (("cst", package), ("cst.interface", package.interface)):
            if name in sys.modules:
                stack.callback(sys.modules.__setitem__, name, sys.modules[name])
            else:
                stack.callback(sys.modules.pop, name, None)
            sys.modules[name] = module
        self.solver = Mock(side_effect=synthetic_sample)
        for module in (task_saea, task_sweep):
            stack.enter_context(patch.object(module, "run_single_simulation", self.solver))
            stack.enter_context(patch.object(module, "ErrorPackager"))
        self.client = stack.enter_context(TestClient(main.app))

    def config(self, kind):
        config = {
            "taskName": "测试 " + kind, "cstPath": str(self.source),
            "env": {"stableTime": 3.0, "useStableTime": kind != "sweep"},
            "targetsList": [{"name": "value", "path": "synthetic", "mode": "maximize",
                             "weight": 1, "reference_scale": 10}],
        }
        if kind == "sweep":
            config.update(configType="sweep", paramsList=[
                {"name": "x", "isSweep": True, "min": 1, "max": 2, "points": 2},
                {"name": "y", "isSweep": True, "min": 0, "max": 2, "points": 3},
                {"name": "offset", "isSweep": False, "val": 4},
            ])
        else:
            config.update(configType="optimization", paramsList=[
                {"name": name, "id": name, "min": 0, "max": 5, "val": 4, "opt": name != "offset"}
                for name in ("x", "y", "offset")
            ], algo={
                "type": kind, "nPop": 4, "nGen": 2, "injectJson": '{"x":1,"y":2}',
                "ga": {"recCode": "xovdp", "pc": .7, "mutCode": "mutuni", "pm": .25},
                "pso": {"w": .8, "c1": 1.5, "c2": 1.5},
                "bo": {"useAutoAcq": True, "kappa": 2.7, "xi": .05},
            })
        return config

    def start(self, kind):
        route = "start_sweep" if kind == "sweep" else "start_optimization"
        response = self.client.post(f"/api/{route}", json=self.config(kind))
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["status"], "success")
        self.assertTrue(data["task_id"].startswith("sweep_" if kind == "sweep" else "sim_"))
        return data["task_id"]

    def task(self, task_id):
        tasks = self.client.get("/api/tasks").json()
        return next(task for task in tasks if task["id"] == task_id)

    def rows(self, task_id):
        result = self.client.get(f"/api/tasks/{task_id}/individuals").json()
        self.assertEqual(result["stats"]["totalInds"], len(result["individuals"]))
        return result["individuals"]

    def terminal_frame(self, task_id):
        # End the WebSocket context before joining the reader on a timeout.
        with ThreadPoolExecutor(max_workers=1) as reader:
            with self.client.websocket_connect(f"/ws/progress/{task_id}") as ws:
                return reader.submit(ws.receive_json).result(timeout=5)

    def test_no_launch_when_project_missing_injection_is_invalid_or_targets_do_not_score(self):
        for algo in ("SAEA-GA", "PSO", "BO"):
            for reason in ("display", "duplicate", "window", "missing", "outside", "partial",
                           "freq_point", "stale_fluc", "ratio", "bad_bounds"):
                if reason in ("outside", "partial") and algo == "BO":
                    continue
                with self.subTest(algo=algo, reason=reason):
                    cfg = self.config(algo)
                    target = cfg["targetsList"][0]
                    if reason == "display":
                        target["mode"] = "display_only"
                    elif reason == "duplicate":
                        cfg["targetsList"].append({**target, "path": "another"})
                    elif reason == "window":
                        target.update(mode="target", extractMethod="freq_peak", target_val=6, tolerance=.1,
                                      constraints={"enable": True, "max_diff": .01})
                    elif reason == "freq_point":
                        target.update(extractMethod="freq_point")
                    elif reason == "stale_fluc":
                        target.update(extractMethod="0d_scalar", constraints={"enable": True, "max_fluc": 1.})
                    elif reason == "ratio":
                        target.update(mode="target", extractMethod="time_fft", target_val=6, tolerance=.1,
                                      constraints={"enable": True, "max_side_ratio_B": 9.})
                    elif reason == "bad_bounds":
                        first = next(p for p in cfg["paramsList"] if p["opt"])
                        first["min"] = first["max"]
                    elif reason == "missing":
                        cfg["cstPath"] += ".missing.cst"
                    else:
                        cfg["algo"]["injectJson"] = ('{"x":9,"y":2}' if reason == "outside"
                                                     else '{"x":1,"y":"not a number"}')
                    reply = self.client.post("/api/start_optimization", json=cfg)
                    self.assertIn(reply.status_code, (409, 422), reply.text)
        self.assertFalse(self.client.get("/api/tasks").json())
        self.environment.open_project.assert_not_called()
        self.solver.assert_not_called()

    def test_all_failed_sweep_retains_copy_and_has_no_success_event(self):
        self.solver.side_effect = lambda *a: {"error": "synthetic solver failed"}
        with self.copy_mode("clean"):
            task = self.start("sweep")
        self.assertEqual(self.task(task)["status"], "error")
        self.assertEqual(self.terminal_frame(task)["type"], "error")
        self.assertTrue(Path(self.solver.call_args.args[4]).is_file())
        self.assertEqual(len(self.rows(task)), 6)
        self.assertFalse(any(r["is_valid"] for r in self.rows(task)))
        self.assertTrue(all(c.args[3]["requireFreshResults"] for c in self.solver.call_args_list))

    def test_terminal_write_retries_after_one_transaction_fails(self):
        from sqlalchemy import event
        from engine.task_runtime import get_running_task_id
        for algo, expected in (("sweep", "stopped"), ("SAEA-GA", "stopped"), ("PSO", "completed")):
            self.solver.side_effect = InterruptedError() if expected == "stopped" else synthetic_sample
            attempts = []
            def fail_once(conn, cursor, statement, params, *_):
                if statement.lower().startswith("update tasks set status") and params[0] == expected:
                    attempts.append(expected)
                    if len(attempts) == 1:
                        raise RuntimeError("synthetic commit failure")
            event.listen(database.engine, "before_cursor_execute", fail_once)
            try:
                task = self.start(algo)
            finally:
                event.remove(database.engine, "before_cursor_execute", fail_once)
            self.assertEqual(attempts, [expected, expected])
            self.assertEqual(self.task(task)["status"], expected)
            self.assertIsNone(get_running_task_id())

    def test_invalid_ga_checkpoint_rejected_before_admission_and_resume_excludes_delete(self):
        self.solver.side_effect = InterruptedError()
        task = self.start("SAEA-GA")
        with self.sessions.begin() as db:
            row = db.get(Checkpoint, task)
            original = dict(row.state_json)
            row.state_json = {**original, "opt_names": ["bad"]}
        self.solver.reset_mock()
        self.assertEqual(self.client.post(f"/api/resume_optimization/{task}").status_code, 409)
        self.assertEqual(self.task(task)["status"], "stopped")
        self.solver.assert_not_called()
        with self.sessions.begin() as db:
            db.get(Checkpoint, task).state_json = original
        at_check, proceed = Event(), Event()
        verify = main.check_resume_project
        def paused(*args):
            result = verify(*args)
            at_check.set()
            self.assertTrue(proceed.wait(10))
            return result
        self.solver.side_effect = synthetic_sample
        with patch.object(main, "check_resume_project", paused), ThreadPoolExecutor(max_workers=1) as workers:
            request = workers.submit(self.client.post, f"/api/resume_optimization/{task}")
            try:
                self.assertTrue(at_check.wait(5))
                self.assertEqual(self.client.delete(f"/api/tasks/{task}").status_code, 409)
            finally:
                proceed.set()
            self.assertEqual(request.result(timeout=10).status_code, 200)
        self.assertEqual(self.task(task)["status"], "completed")
        self.assertEqual(len(self.rows(task)), 8)

    def test_config_files_round_trip_independently_for_the_same_project(self):
        for kind in ("sweep", "SAEA-GA"):
            response = self.client.post("/api/save_config", json=self.config(kind))
            self.assertEqual(response.json()["status"], "success")
        for kind in ("sweep", "SAEA-GA"):
            config = self.config(kind)
            request = {key: config[key] for key in ("configType", "cstPath")}
            self.assertEqual(self.client.post("/api/load_config", json=request).json()["config"], config)
        self.assertEqual(self.client.get("/api/tasks").json(), [])

    def test_parameter_import_prefers_numeric_json_and_falls_back_to_par(self):
        request = {"cstPath": str(self.source)}
        route = "/api/parse_cst_params"
        self.assertEqual(self.client.post(route, json=request).json()["status"], "error")
        model = self.source.with_suffix("") / "Model"
        model.mkdir(parents=True)
        legacy = model / "Model.par"
        legacy.write_text('x = "4";\ny = 5;\nformula = x + y;\n', encoding="utf-8")
        self.assertEqual(self.client.post(route, json=request).json()["params"], {"x": 4, "y": 5})
        (model / "Parameters.json").write_text(json.dumps({"parameters": [
            {"name": "x", "expr": "-1.5e-2"}, {"name": "y", "expr": "x + 1"},
        ]}), encoding="utf-8")
        self.assertEqual(self.client.post(route, json=request).json()["params"], {"x": -.015})
        self.environment.open_project.assert_not_called()

    def test_config_and_sweep_guard_against_replaced_file_but_ignore_timestamp_changes(self):
        for kind in ("sweep", "BO-COLD"):
            config = self.config(kind)
            request = {key: config[key] for key in ("configType", "cstPath")}
            saved = self.client.post("/api/save_config", json=config).json()
            self.assertTrue(saved["projectRevision"])
            self.source.touch()
            same = self.client.post("/api/load_config", json=request).json()
            self.assertEqual(same["status"], "success")
            self.assertEqual(same["projectRevision"], saved["projectRevision"])
            self.source.write_bytes(b"changed: " + kind.encode())
            different = self.client.post("/api/load_config", json=request).json()
            self.assertEqual(different["status"], "project_changed")
            self.assertNotIn("config", different)
            config["projectRevision"] = saved["projectRevision"]
            self.assertEqual(self.client.post("/api/save_config", json=config).status_code, 409)
            if kind == "sweep":
                self.assertEqual(self.client.post("/api/start_sweep", json=config).status_code, 422)
        self.environment.open_project.assert_not_called()

    def test_disabled_precheck_starts_neither_a_model_call_nor_a_task(self):
        with patch.object(main, "precheck_advisor") as advisor, patch.object(main, "run_precheck") as run:
            for kind, enabled, precheck in (("PSO", True, True), ("BO-COLD", False, True),
                                            ("BO-COLD", True, False)):
                config = self.config(kind)
                config["algo"]["bo"]["llmAssist"] = {"enabled": enabled, "precheck": precheck}
                report = self.client.post("/api/precheck", json=config).json()["precheck"]
                self.assertEqual(report["state"], "unavailable")
                self.assertTrue(report["reason"])
                self.assertEqual(report["findings"], [])
            advisor.assert_not_called()
            run.assert_not_called()
        self.assertEqual(self.client.get("/api/tasks").json(), [])
        self.solver.assert_not_called()

    def test_invalid_launches_leave_no_database_or_worker_state(self):
        for kind in ("sweep", "SAEA-GA"):
            route = "/api/start_" + self.config(kind)["configType"]
            invalid = [{"paramsList": []}, {"targetsList": []}, {"cstPath": "  "}]
            if kind == "SAEA-GA":
                invalid.append({"algo": {**self.config(kind)["algo"], "nGen": 0}})
                invalid.extend({"env": env} for env in ({}, {"stableTime": None},
                                                         {"stableTime": 3, "useStableTime": False}))
            for change in invalid:
                with self.subTest(kind=kind, change=change):
                    response = self.client.post(route, json={**self.config(kind), **change})
                    self.assertEqual(response.status_code, 422, response.text)
        self.environment.open_project.assert_not_called()
        self.solver.assert_not_called()
        self.assertEqual(self.client.get("/api/tasks").json(), [])
        self.assertEqual(self.client.get("/api/get_running_task").json(), {"status": "none"})

    def test_sweep_grid_history_waveform_export_and_delete(self):
        task_id = self.start("sweep")
        self.assertEqual(self.terminal_frame(task_id)["type"], "finish")
        self.assertEqual(self.task(task_id)["status"], "completed")
        self.assertEqual(self.solver.call_count, 6)
        for call in self.solver.call_args_list:
            _, _, _, env, path = call.args
            self.assertEqual(env["task_id"], task_id)
            self.assertFalse(env["useStableTime"])
            self.assertEqual(Path(path), job_files.PROJECT_ROOT / task_id / self.source.name)
        self.assertEqual(self.source.read_bytes(), b"synthetic")
        rows = self.rows(task_id)
        expected = [5, 7, 9, 6, 8, 10]
        self.assertEqual([row["metrics_json"]["value"] for row in rows], expected)
        self.assertEqual([row["ind_index"] for row in rows], list(range(1, 7)))
        self.assertTrue(all(row["is_valid"] and row["has_waveform"] for row in rows))
        recent = self.client.get("/api/recent_tasks?task_type=sweep").json()["tasks"]
        self.assertEqual([(t["id"], t["currentGen"], t["totalGen"]) for t in recent], [(task_id, 6, 6)])
        self.assertEqual(self.client.get("/api/recent_tasks?task_type=opt").json()["total"], 0)
        history = self.client.get(f"/api/get_task_data/{task_id}?include_waveforms=false").json()
        self.assertEqual(history["all_data_pool"], {})
        self.assertEqual({r["id"] for r in history["scatter_data"]}, {r["id"] for r in rows})
        wave_url = f"/api/individuals/{rows[2]['id']}/waveform"
        self.assertEqual(self.client.get(wave_url).json()["waveforms"]["value"], {"x": [0, 1], "y": [0, 9]})
        export = self.client.get(f"/api/tasks/{task_id}/export")
        self.assertEqual(export.status_code, 200)
        book = load_workbook(io.BytesIO(export.content), read_only=True)
        try:
            header, *data = book.active.values
            self.assertEqual([row[header.index("指标_value")] for row in data], expected)
            self.assertEqual([row[header.index("参数_offset")] for row in data], [4] * 6)
        finally:
            book.close()
        self.assertEqual(self.client.delete(f"/api/tasks/{task_id}").json()["status"], "success")
        self.assertEqual(self.client.get(wave_url).status_code, 404)
        with self.sessions() as db:
            for model in (Task, Individual, Waveform):
                self.assertEqual(db.query(model).count(), 0)

    def copy_mode(self, mode, **settings):
        """设置页“工程副本”的取值写进一份临时设置文件（engine/job_files.py 建副本时现读）。"""
        path = Path(self.source).parent / f"copy_{mode}_{'_'.join(sorted(settings))}.json"
        path.write_text(json.dumps({"project_copy_mode": mode, **settings}), encoding="utf-8")
        return patch.object(project_config, "get_settings_path", return_value=path)

    def test_sweep_and_batch_run_on_the_source_project_when_copying_is_off(self):
        for kind in ("sweep", "SAEA-GA"):
            with self.subTest(kind=kind):
                self.solver.reset_mock()
                self.environment.reset_mock()
                with self.copy_mode("none"):
                    task_id = self.start(kind)
                self.assertEqual(self.task(task_id)["status"], "completed")
                self.assertTrue(self.solver.call_args_list)
                for call in self.solver.call_args_list:
                    self.assertEqual(Path(call.args[4]), self.source.resolve())
                # 批次任务每个个体开一次工程，开的都是源工程
                opened = {call.args[0] for call in self.environment.open_project.call_args_list}
                self.assertEqual(opened, {str(self.source.resolve())})
                self.assertFalse((job_files.PROJECT_ROOT / task_id).exists())
        self.assertEqual(self.source.read_bytes(), b"synthetic")

    def test_finished_task_removes_its_copy_only_when_configured(self):
        for kind in ("sweep", "SAEA-GA"):
            with self.subTest(kind=kind):
                kept = self.start(kind)
                self.assertEqual(self.task(kept)["status"], "completed")
                self.assertTrue((job_files.PROJECT_ROOT / kept / self.source.name).is_file())
                with self.copy_mode("clean"):
                    removed = self.start(kind)
                self.assertEqual(self.task(removed)["status"], "completed")
                self.assertFalse((job_files.PROJECT_ROOT / removed).exists())
        self.assertEqual(self.source.read_bytes(), b"synthetic")

    def test_configured_directory_holds_sweep_and_batch_copies_too(self):
        target = Path(self.source).parent / "copies"
        with self.copy_mode("keep", work_dir=str(target)):
            for kind in ("sweep", "SAEA-GA"):
                task_id = self.start(kind)
                self.assertEqual(self.task(task_id)["status"], "completed")
                self.assertTrue((target / task_id / self.source.name).is_file())
                self.assertFalse((job_files.PROJECT_ROOT / task_id).exists())

    def test_sweep_skips_failed_sample_but_keeps_its_position(self):
        self.solver.side_effect = [{"error": "synthetic failure"}, *[{"value": i} for i in range(1, 6)]]
        task_id = self.start("sweep")
        self.assertEqual(self.task(task_id)["status"], "completed")
        rows = self.rows(task_id)
        self.assertEqual([r["is_valid"] for r in rows], [False] + [True] * 5)
        self.assertEqual(rows[0]["metrics_json"], {})
        self.assertFalse(rows[0]["has_waveform"])
        self.assertEqual(rows[-1]["metrics_json"], {"value": 5})

    def test_live_sweep_frames_agree_with_durable_rows(self):
        entered, release = Event(), Event()

        def wait_for_subscriber(*args):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("test failed to subscribe")
            return synthetic_sample(*args)

        self.solver.side_effect = wait_for_subscriber
        with ThreadPoolExecutor(max_workers=2) as workers:
            future = workers.submit(self.start, "sweep")
            try:
                self.assertTrue(entered.wait(5))
                active = self.client.get("/api/get_running_task").json()
                task_id = active["task_id"]
                self.assertEqual((active["currentGen"], active["totalGen"]), (0, 6))
                with self.client.websocket_connect(f"/ws/progress/{task_id}") as ws:
                    release.set()
                    self.assertEqual(future.result(timeout=5), task_id)
                    frames = [workers.submit(ws.receive_json).result(timeout=5) for _ in range(7)]
            finally:
                release.set()
        self.assertEqual(frames.pop()["type"], "finish")
        self.assertEqual([(f["type"], f["current"], f["total"]) for f in frames],
                         [("sweep_progress", i, 6) for i in range(1, 7)])
        for frame, row in zip(frames, self.rows(task_id), strict=True):
            self.assertEqual(frame["data"]["params"], row["params_json"])
            self.assertEqual(frame["data"]["metrics"], row["metrics_json"])
            self.assertEqual(frame["data"]["waves"]["value"]["y"][-1], row["metrics_json"]["value"])

    def test_batch_optimizers_persist_one_complete_history_per_run(self):
        for kind in ("SAEA-GA", "PSO", "BO"):
            with self.subTest(kind=kind):
                task_id = self.start(kind)
                task = self.task(task_id)
                self.assertEqual(task["status"], "completed")
                self.assertFalse(task["has_checkpoint"])
                self.assertEqual(task["config_json"]["algo"]["type"], kind)
                rows = self.rows(task_id)
                self.assertEqual([(r["gen_index"], r["ind_index"]) for r in rows],
                                 [(g, i) for g in (1, 2) for i in range(1, 5)])
                if kind != "BO":
                    self.assertEqual(rows[0]["params_json"], {"x": 1, "y": 2, "offset": 4})
                for row in rows:
                    params = row["params_json"]
                    self.assertEqual(params["offset"], 4)
                    self.assertTrue(row["is_valid"])
                    self.assertAlmostEqual(row["score"], row["metrics_json"]["value"] * 10, places=6)
                history = self.client.get(f"/api/get_task_data/{task_id}").json()
                self.assertEqual(history["trend_data"]["axis"], [1, 2])
                self.assertEqual(history["trend_data"]["value"], [
                    max(r["metrics_json"]["value"] for r in rows if r["gen_index"] == gen)
                    for gen in (1, 2)
                ])
                self.assertEqual(history["all_data_pool"]["2"]["1"]["value_curve"]["y"][-1],
                                 rows[4]["metrics_json"]["value"])
                # SAEA-GA 跑完留下的是完成快照（追加要点数或代数时照它接着算），不再是可续跑的断点；
                # PSO / BO 从来不存断点，仍然没有可恢复的东西
                self.assertEqual(self.client.post(f"/api/resume_optimization/{task_id}").status_code,
                                 409 if kind == "SAEA-GA" else 404)

    def test_exclusive_worker_stop_and_resume_mid_generation(self):
        entered, release = Event(), Event()

        def blocked_sample(*args):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("test failed to release the synthetic solver")
            return synthetic_sample(*args)

        self.solver.side_effect = blocked_sample
        with ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(self.start, "SAEA-GA")
            try:
                self.assertTrue(entered.wait(5))
                active = self.client.get("/api/get_running_task").json()
                task_id = active["task_id"]
                self.assertEqual((active["task_status"], active["currentGen"], active["totalGen"]),
                                 ("running", 0, 2))
                pause = self.client.post(f"/api/pause_optimization/{task_id}")
                self.assertEqual(pause.json()["status"], "error")
                self.assertEqual(self.client.post("/api/start_sweep", json=self.config("sweep")).status_code, 409)
                for _ in range(2):
                    stop = self.client.post(f"/api/stop_optimization/{task_id}").json()
                    self.assertEqual(stop["task_status"], "stopping")
                self.assertEqual(self.task(task_id)["status"], "stopping")
                self.assertEqual(self.client.delete(f"/api/tasks/{task_id}").status_code, 409)
                self.assertEqual(self.client.post(f"/api/resume_optimization/{task_id}").status_code, 409)
                conflict = self.client.post("/api/start_optimization", json=self.config("PSO"))
                self.assertEqual(conflict.status_code, 409)
                self.assertEqual(conflict.json()["task_id"], task_id)
            finally:
                release.set()
            self.assertEqual(future.result(timeout=5), task_id)

        self.assertEqual(self.terminal_frame(task_id)["type"], "stopped")
        self.assertEqual(self.task(task_id)["status"], "stopped")
        self.assertTrue(self.task(task_id)["has_checkpoint"])
        first, = self.rows(task_id)
        with self.sessions() as db:
            checkpoint = db.get(Checkpoint, task_id)
            self.assertEqual(checkpoint.state_json["pending_gen"], 1)
            plan = checkpoint.state_json["Chrom"]
            self.assertEqual(db.query(Generation).count(), 0)
        self.solver.side_effect = synthetic_sample
        resumed = self.client.post(f"/api/resume_optimization/{task_id}").json()
        self.assertEqual((resumed["task_id"], resumed["resume_gen"]), (task_id, 1))
        self.assertEqual(self.terminal_frame(task_id)["type"], "finish")
        self.assertEqual(self.task(task_id)["status"], "completed")
        self.assertFalse(self.task(task_id)["has_checkpoint"])
        rows = self.rows(task_id)
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0], first)
        self.assertEqual([[r["params_json"][v] for v in ("x", "y")] for r in rows[:4]], plan)
        self.assertEqual(len(self.client.get("/api/tasks").json()), 1)

    def test_restart_recovers_running_row_with_a_pending_checkpoint(self):
        self.solver.side_effect = InterruptedError("synthetic interruption")
        task_id = self.start("SAEA-GA")
        self.assertEqual(self.task(task_id)["status"], "stopped")
        # A process killed between committing the plan and updating task status
        # leaves this combination on disk. No worker is running during startup.
        with self.sessions.begin() as db:
            db.get(Task, task_id).status = "running"
            self.assertEqual(db.get(Checkpoint, task_id).gen, 0)
        self.solver.side_effect = synthetic_sample
        with TestClient(main.app) as restarted:
            task, = restarted.get("/api/tasks").json()
            self.assertEqual((task["id"], task["status"], task["has_checkpoint"]), (task_id, "stopped", True))
            self.assertEqual(restarted.get("/api/get_running_task").json()["status"], "none")
            response = restarted.post(f"/api/resume_optimization/{task_id}")
            self.assertEqual(response.json()["resume_gen"], 1)
        self.assertEqual(self.task(task_id)["status"], "completed")
        self.assertFalse(self.task(task_id)["has_checkpoint"])
        self.assertEqual(len(self.rows(task_id)), 8)

    def test_open_failure_is_replayed_and_releases_worker(self):
        self.environment.open_project.side_effect = RuntimeError("synthetic open failure")
        task_id = self.start("PSO")
        self.assertEqual(self.task(task_id)["status"], "error")
        terminal = self.terminal_frame(task_id)
        self.assertEqual(terminal["type"], "error")
        self.assertIn("synthetic open failure", terminal["message"])
        self.assertEqual(self.rows(task_id), [])
        self.environment.close.assert_called_once()
        self.assertEqual(self.client.get("/api/get_running_task").json()["status"], "none")
        self.environment.open_project.side_effect = None
        self.assertEqual(self.task(self.start("sweep"))["status"], "completed")

    def test_missing_sweep_metric_does_not_abort_the_rest_of_the_grid(self):
        # Preserve each requested position, including one with no reading.
        self.solver.side_effect = [{"value": None}, *[{"value": i} for i in range(1, 6)]]
        task_id = self.start("sweep")
        self.assertEqual(self.task(task_id)["status"], "completed")
        rows = self.rows(task_id)
        self.assertEqual([r["is_valid"] for r in rows], [False] + [True] * 5)
        self.assertEqual(rows[-1]["metrics_json"]["value"], 5)

    def test_batch_bo_solver_failure_is_not_a_valid_sample(self):
        # An optimizer penalty alone does not make a sample valid.
        self.solver.side_effect = lambda *args: {"error": "synthetic failure"}
        task_id = self.start("BO")
        rows = self.rows(task_id)
        self.assertEqual(len(rows), 8)
        self.assertTrue(all(not row["is_valid"] for row in rows))
        with self.sessions() as db:
            generations = db.query(Generation).filter_by(task_id=task_id).all()
            self.assertEqual(len(generations), 2)
            self.assertTrue(all(row.best_score is None for row in generations))

    def test_sweep_rejects_bad_grid_and_missing_measurements_before_start(self):
        for field, index, changes in (
            ("paramsList", 0, {"points": None}), ("paramsList", 0, {"points": 0}),
            ("paramsList", 0, {"points": 2.5}), ("paramsList", 0, {"points": True}),
            ("paramsList", 0, {"min": None}), ("paramsList", 0, {"max": "nan"}),
            ("paramsList", 2, {"val": ""}), ("paramsList", 2, {"val": False}),
            ("targetsList", 0, {"path": "  "}), ("targetsList", 0, {"path": None}),
            ("targetsList", 0, {"multiplier": None}), ("targetsList", 0, {"multiplier": 0}),
            ("targetsList", 0, {"multiplier": "inf"}), ("targetsList", 0, {"multiplier": True}),
            ("targetsList", 0, {"extractMethod": "freq_peak", "multiplier": -1}),
            ("targetsList", 0, {"extractMethod": "time_fft", "multiplier": -1}),
        ):
            with self.subTest(field=field, changes=changes):
                config = self.config("sweep")
                config[field][index].update(changes)
                response = self.client.post("/api/start_sweep", json=config)
                self.assertEqual(response.status_code, 422, response.text)
        self.environment.open_project.assert_not_called()
        self.solver.assert_not_called()
        with self.sessions() as db:
            self.assertEqual(db.query(Task).count(), 0)

    def test_sweep_allows_legacy_single_point_descending_grid_and_signed_scalars(self):
        config = self.config("sweep")
        config["paramsList"][0] = {"name": "x", "isSweep": True, "min": "0"}
        config["paramsList"][1].update(min=1, max=0, points="2")
        config["paramsList"][2]["val"] = "0"
        config["targetsList"][0]["multiplier"] = -1
        response = self.client.post("/api/start_sweep", json=config)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([call.args[1] for call in self.solver.call_args_list],
                         [{"x": 0, "y": 1, "offset": 0}, {"x": 0, "y": 0, "offset": 0}])

    def test_sweep_time_window_honors_project_settings_and_legacy_defaults(self):
        self.assertEqual(task_sweep.sweep_environment({}), {"useStableTime": True, "stableTime": 20.0})
        for start in (None, False, "bad", float("inf")):
            with self.assertRaisesRegex(ValueError, "稳态起始时间"):
                task_sweep.sweep_environment({"env": {"stableTime": start}})
        for enabled, start in ((True, 0.0), (True, 0.003), (False, None)):
            with self.subTest(enabled=enabled, start=start):
                payload = self.config("sweep")
                payload["env"] = {"useStableTime": enabled, "stableTime": start, "pollInterval": 2.0}
                self.solver.reset_mock()
                task = self.client.post("/api/start_sweep", json=payload).json()
                self.assertEqual(len(self.rows(task["task_id"])), 6)
                self.assertEqual(self.solver.call_count, 6)
                for call in self.solver.call_args_list:
                    env = call.args[3]
                    self.assertIs(env["useStableTime"], enabled)
                    self.assertEqual(env["stableTime"], start)
                    self.assertEqual(env["pollInterval"], 2.0)

    def test_sweep_keeps_partial_data_and_real_zero_but_rejects_missing_or_nonfinite(self):
        config = self.config("sweep")
        config["targetsList"].append({"name": "extra", "path": "synthetic"})
        self.solver.side_effect = [
            {"value": 0, "extra": 0}, {"value": None, "extra": 3}, {"extra": 4},
            {"value": float("nan"), "extra": 6}, {"value": 5, "extra": 8}, {"value": 3, "extra": None},
        ]
        task = self.client.post("/api/start_sweep", json=config).json()
        rows = self.rows(task["task_id"])
        self.assertEqual([r["is_valid"] for r in rows], [True, False, False, False, True, False])
        self.assertEqual(rows[1]["metrics_json"], {"value": None, "extra": 3})
        self.assertIsNone(rows[3]["metrics_json"]["value"])
        self.assertEqual(rows[0]["metrics_json"]["value"], 0)


if __name__ == "__main__":
    unittest.main()
