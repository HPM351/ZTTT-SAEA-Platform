"""逐点任务的 HTTP 行为、断点与记录。仅使用临时文件、通用数值样本和本地替身。"""
from copy import deepcopy
import json
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

import database
import main
import project_config
from database import Checkpoint, Task
from engine import api_data_center, checkpoint_manager, llm_store, precheck, task_bo, task_runtime


class PointWorkflowTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory()))
        self.source = root / "synthetic.cst"
        self.source.write_bytes(b"source")
        self.archive = root / "runs"
        engine = database._create_sqlite_engine(f"sqlite:///{(root / 'test.db').as_posix()}")
        stack.callback(engine.dispose)
        self.sessions = sessionmaker(bind=engine, autoflush=False)
        stack.enter_context(patch.object(database, "engine", engine))
        for module in (database, main, api_data_center, checkpoint_manager, llm_store, task_bo):
            stack.enter_context(patch.object(module, "SessionLocal", self.sessions))
        for module in (main, task_bo):
            stack.enter_context(patch.object(module, "ARCHIVE_ROOT", self.archive))
        stack.enter_context(patch.object(main, "manager", main.ConnectionManager()))
        stack.enter_context(patch.dict(main.task_status_flags, clear=True))

        interface = ModuleType("cst.interface")
        self.environment = Mock()
        self.environment.pid.return_value = 0
        interface.DesignEnvironment = SimpleNamespace(new=lambda: self.environment)
        if interface.__name__ in sys.modules:
            stack.callback(sys.modules.__setitem__, interface.__name__, sys.modules[interface.__name__])
        else:
            stack.callback(sys.modules.pop, interface.__name__, None)
        sys.modules[interface.__name__] = interface
        self.solver = stack.enter_context(patch.object(task_bo, "run_single_simulation"))
        self.solver.return_value = {"cost": 2.0}
        self.advisor = SimpleNamespace(available=False, model="offline", fallback_models=[])
        stack.enter_context(patch.object(main, "precheck_advisor", return_value=self.advisor))
        stack.enter_context(patch.object(task_bo, "LLMAdvisor", return_value=self.advisor))
        stack.enter_context(patch.object(task_bo, "release_rag_model"))
        stack.enter_context(patch.object(precheck.tube_describe, "describe", return_value=("", {}, {})))
        stack.enter_context(patch.object(precheck.lawlib, "binding_block", return_value=(None, "")))
        stack.enter_context(patch.object(precheck.lawlib, "agent_bind"))
        self.client = stack.enter_context(TestClient(main.app))
        self.options = {
            "hybridRandom": 1, "jointPerturbation": False, "confirmationCount": 0,
            "objective": "cost", "band": {"enabled": False}, "lock": {"enabled": False},
            "physics": {"workingRatio": False}, "trust": {"challengers": False},
        }
        self.payload = {
            "cstPath": str(self.source), "taskName": "通用测试",
            "env": {"stableTime": 3.0}, "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 1,
                                                  "bo": self.options},
            "paramsList": [self.variable("x")],
            "targetsList": [{"name": "cost", "mode": "minimize", "path": "synthetic"}],
        }

    @staticmethod
    def variable(name):
        return {"id": name, "name": name, "min": 0, "max": 1, "val": .5, "opt": True}

    def request(self, method, path, **kwargs):
        response = self.client.request(method, "/api/" + path, **kwargs)
        self.assertEqual(response.status_code, 200, response.text[:300])
        return response.json()

    def start(self, expected=3):
        data = self.request("POST", "start_optimization", json=self.payload)
        self.assertEqual((data["status"], data["total_gen"]), ("success", expected))
        return data["task_id"]

    def rows(self, task_id):
        return self.request("GET", f"tasks/{task_id}/individuals")["individuals"]

    def existing_results(self):
        """模拟启动前已有可读结果树，允许新的个别设计点出现缺测。"""
        folder = self.source.with_suffix("") / "Result"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "Model.log").write_text("synthetic", encoding="utf-8")
        # 通过正式抽查逻辑，模拟同一个 Run 的参数、时间轴和读数。
        params = {p["name"]: p["val"] for p in self.payload["paramsList"]}
        tree = SimpleNamespace(
            get_tree_items=lambda: ["synthetic"], get_all_run_ids=lambda: [1],
            get_run_ids=lambda name: [1] if name == "synthetic" else [],
            get_parameter_combination=lambda run: params,
            get_result_item=lambda name, run: SimpleNamespace(
                run_id=run, treepath=name, get_xdata=lambda: list(range(20)),
                get_ydata=lambda: [2.] * 20, get_parameter_combination=lambda: params))
        project = patch("engine.cst_external._open_project", return_value=SimpleNamespace(get_3d=lambda: tree))
        project.start()
        self.addCleanup(project.stop)

    def test_bad_parameters_and_absent_objectives_create_no_task(self):
        for changed in ({"paramsList": [self.variable("x"), self.variable("x")]},
                        {"paramsList": [{**self.variable("x"), "val": 2}]},
                        {"targetsList": [{"name": "cost", "mode": "minimize", "path": ""}]}):
            with self.subTest(changed=changed):
                response = self.client.post("/api/start_optimization", json={**self.payload, **changed})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["status"], "error")
        self.assertEqual(self.request("GET", "tasks"), [])
        self.environment.open_project.assert_not_called()
        self.solver.assert_not_called()

    def test_minimum_and_missing_value_agree_across_history_and_archive(self):
        self.existing_results()
        self.options.update(confirmationCount=1, parameterDecimals=2)
        self.payload["env"].update(solverTimeout=7200, pollInterval=4)
        self.solver.side_effect = [{"cost": None}, {"cost": 4}, {"cost": 2}, {"cost": 2}]
        task_id = self.start(expected=3)
        rows = self.rows(task_id)
        self.assertEqual([r["score"] for r in rows], [None, -4, -2])
        self.assertEqual([r["is_valid"] for r in rows], [False, True, True])
        self.assertEqual([r["metrics_json"]["_bo"]["phase"] for r in rows],
                         ["baseline", "sensitivity", "search"])
        self.assertEqual(rows[0]["metrics_json"]["_bo"]["status"], "unavailable")
        self.assertEqual(self.solver.call_count, 3)
        history = self.request("GET", f"get_task_data/{task_id}?include_waveforms=false")
        self.assertEqual(history["total_gen"], 3)
        self.assertEqual(history["trend_data"]["cost"], [None, 4, 2])
        summary = json.loads((self.archive / task_id / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual((summary["status"], summary["completed"], summary["budget"]), ("completed", 3, 3))
        self.assertFalse(summary["candidate_confirmed"])
        self.assertEqual(summary["pre_confirmation_candidate"]["index"], 3)
        for call in self.solver.call_args_list:
            self.assertEqual(call.args[3]["parameterPrecision"], {"x": 2})
            self.assertEqual((call.args[3]["solverTimeout"], call.args[3]["pollInterval"]), (7200, 4))
            self.assertEqual(Path(call.args[4]), self.archive / task_id / self.source.name)
        self.assertEqual(self.source.read_bytes(), b"source")

    def test_export_keeps_gp_training_counts_separate_from_measured_results(self):
        self.existing_results()
        from io import BytesIO
        from openpyxl import load_workbook
        self.payload["targetsList"][0]["constraints"] = {"enable": True, "max": 8}
        self.solver.side_effect = [{"cost": None}, {"cost": 4}, {"cost": 2}]
        task_id = self.start()
        response = self.client.get(f"/api/tasks/{task_id}/export")
        self.assertEqual(response.status_code, 200)
        book = load_workbook(BytesIO(response.content), read_only=True)
        self.addCleanup(book.close)
        headers, _, _, last = list(book.active.values)
        row = dict(zip(headers, last))
        self.assertEqual((row["主目标名"], row["主目标入模点数"], row["约束入模点数_cost"]), ("cost", 1, 1))
        self.assertEqual((row["目标预测"], row["指标_cost"], row["可行点的cost"]), (4, 2, 2))
        self.assertGreater(row["目标预测标准差"], 0)

    def test_a_finished_point_task_leaves_its_diagnosis_and_ledger_read_back_everywhere(self):
        """跑完的逐点任务：信号诊断与逐模型准入写进记录，推送、数据库回读、导出和归档读的是同一份。"""
        self.existing_results()
        from engine.signal_diagnosis import TIME_UNIT, unknown_report
        self.payload["algo"]["nGen"] = 2
        self.payload["algo"]["bo"].update(confirmationCount=0)
        self.solver.side_effect = [{"cost": None},
                                   {"cost": 4, "cost_signal": {**unknown_report(), "kind": "weak", "label": "弱信号",
                                                               "snr": 3.1}},
                                   {"cost": 2, "cost_signal": {**unknown_report(), "kind": "oscillating",
                                                               "label": "稳态振荡"}},
                                   {"cost": 1.5, "cost_signal": {**unknown_report(), "kind": "oscillating",
                                                                 "label": "稳态振荡"}}]
        sent = []

        async def capture(message, task_id):
            sent.append(json.loads(message))

        with patch.object(main.manager, "begin_run", return_value=SimpleNamespace(send_to_task=capture)):
            task_id = self.start(expected=4)
        rows = self.rows(task_id)
        self.assertEqual([r["metrics_json"]["_bo"]["phase"] for r in rows],
                         ["baseline", "sensitivity", "search", "search"])
        # 没跑出来的那一点不补诊断；跑出来的按原单位记
        self.assertNotIn("cost_signal", rows[0]["metrics_json"])
        self.assertEqual(rows[1]["metrics_json"]["cost_signal"]["kind"], "weak")
        # 时间轴写记录自己的单位；这个任务没声明读数单位，值一栏就空着，不拿默认单位补
        self.assertEqual(rows[1]["metrics_json"]["cost_signal"]["unit"]["time"], TIME_UNIT)
        self.assertIsNone(rows[1]["metrics_json"]["cost_signal"]["unit"]["value"])
        self.assertEqual(rows[2]["metrics_json"]["cost_signal"]["label"], "稳态振荡")
        # 逐模型准入：读数缺失与弱信号都点名，训练集只收可信的点
        ledger = {item["key"]: item
                  for item in rows[-1]["metrics_json"]["_bo"]["selection_audit"]["models"]}
        objective = ledger["objective:cost"]
        self.assertEqual([(entry["index"], entry["cause"]) for entry in objective["excluded"]],
                         [(1, "missing")])
        self.assertTrue(any("3.1" in note["reason"] for note in objective["notes"]))
        self.assertEqual(objective["training"], [2, 3])
        self.assertEqual((objective["count"], objective["total"]), (2, 3))
        # 推送里的遥测与记录同源：旧记录没有这两项时也不写默认值
        telemetry = [message["telemetry"] for message in sent if isinstance(message.get("telemetry"), dict)]
        pushed = [(key, value) for item in telemetry for key, value in item.items() if isinstance(value, str)]
        self.assertTrue(any("弱信号" in value for key, value in pushed))
        self.assertTrue(any(key == "信号状态" and value.startswith("cost：弱信号") for key, value in pushed))
        self.assertTrue(any(key == "模型准入" and "主目标·cost 入模 2/3 点" in value
                            and "读数缺失 1" in value and "信号不可信 1" not in value for key, value in pushed))
        self.assertTrue(any(key == "模型预测" and value.startswith("cost ") for key, value in pushed))
        # 数据中心导出：同一份准入写成一格
        from io import BytesIO
        from openpyxl import load_workbook
        book = load_workbook(BytesIO(self.client.get(f"/api/tasks/{task_id}/export").content), read_only=True)
        self.addCleanup(book.close)
        sheet = list(book.active.values)
        row = dict(zip(sheet[0], sheet[-1]))
        self.assertEqual(row["逐模型准入"], "cost 2/3 点（读数缺失 1）")
        # 归档：summary.json 带逐模型准入与复用结论，旧任务没有这些键也不会被补上
        summary = json.loads((self.archive / task_id / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual([item["key"] for item in summary["models"]], ["objective:cost"])
        self.assertEqual(summary["extensions"], [])
        self.assertTrue(summary["reuse"]["enabled"])
        self.assertEqual(summary["reuse"]["candidates"], [])

    def test_resume_rejects_rebound_variable_before_state_changes(self):
        self.solver.side_effect = InterruptedError("fixture")
        task_id = self.start()
        with self.sessions.begin() as db:
            task = db.get(Task, task_id)
            config = deepcopy(task.config_json)
            config["paramsList"][0]["name"] = "new_name_same_dimension"
            task.config_json = config
        response = self.client.post(f"/api/resume_optimization/{task_id}")
        self.assertEqual(response.status_code, 409)
        self.assertIn("不一致", response.json()["message"])
        self.assertEqual(self.solver.call_count, 1)
        with self.sessions() as db:
            self.assertEqual(db.get(Task, task_id).status, "stopped")
            self.assertEqual(db.get(Checkpoint, task_id).gen, 1)

    def test_a_replaced_working_copy_cannot_accept_the_previous_tasks_checkpoint(self):
        self.solver.side_effect = InterruptedError("fixture")
        task_id = self.start()
        copy = self.archive / task_id / self.source.name
        copy.write_bytes(b"unrelated-tube")
        response = self.client.post(f"/api/resume_optimization/{task_id}")
        self.assertEqual(response.status_code, 409)
        self.assertIn("副本", response.json()["message"])
        self.assertEqual(self.solver.call_count, 1)
        with self.sessions() as db:
            self.assertEqual(db.get(Task, task_id).status, "stopped")
            self.assertEqual(db.get(Checkpoint, task_id).gen, 1)

    def test_direct_run_allows_solver_save_but_refuses_another_tube_on_resume(self):
        def stopped(*args):
            self.source.write_bytes(b"saved-by-solver")
            raise InterruptedError("fixture")
        self.solver.side_effect = stopped
        with self.copy_mode("none"):
            task_id = self.start()
            self.source.write_bytes(b"different-tube")
            response = self.client.post(f"/api/resume_optimization/{task_id}")
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.solver.call_count, 1)
            self.source.write_bytes(b"saved-by-solver")
            self.solver.side_effect = [{"cost": 4}, {"cost": 3}]
            self.request("POST", f"resume_optimization/{task_id}")
            self.assertEqual(self.solver.call_count, 3)

    def test_precheck_and_old_parameter_import_cannot_start_a_replaced_file(self):
        self.options["llmAssist"] = {"enabled": True, "precheck": True, "report": False}
        report = self.request("POST", "precheck", json=self.payload)["precheck"]
        self.options.update(precheckDecision="skipped", precheckId=report["precheckId"])
        revision = main.project_revision(self.source)
        self.source.write_bytes(b"replaced-under-the-same-name")
        self.assertEqual(self.client.post("/api/start_optimization", json=self.payload).status_code, 422)
        self.payload["projectRevision"] = revision
        self.assertEqual(self.client.post("/api/start_optimization", json=self.payload).status_code, 409)
        self.solver.assert_not_called()

    def test_cst_launch_refuses_unknown_extraction_and_ambiguous_batch_inputs(self):
        for field in ("solverTimeout", "pollInterval"):
            bad = deepcopy(self.payload)
            bad["env"][field] = 0
            self.assertEqual(self.client.post("/api/start_optimization", json=bad).status_code, 422)
        for kind in ("BO", "BO-COLD"):
            payload = deepcopy(self.payload)
            payload["algo"]["type"] = kind
            payload["targetsList"][0]["extractMethod"] = "unsupported"
            self.assertEqual(self.client.post("/api/start_optimization", json=payload).status_code, 422)
        payload = deepcopy(self.payload)
        payload["algo"].update(type="BO", bo=None)
        payload["paramsList"].append(self.variable("x"))
        self.assertEqual(self.client.post("/api/start_optimization", json=payload).status_code, 422)
        self.solver.assert_not_called()

    def copy_mode(self, mode, **settings):
        """设置页“工程副本”的取值写进一份临时设置文件（engine/job_files.py 建副本时现读）。"""
        path = Path(self.source).parent / f"copy_{mode}_{'_'.join(sorted(settings))}.json"
        path.write_text(json.dumps({"project_copy_mode": mode, **settings}), encoding="utf-8")
        return patch.object(project_config, "get_settings_path", return_value=path)

    def test_copy_is_kept_by_default_and_removed_after_a_finished_task_when_configured(self):
        def sample(project, params, targets, cfg, path, env):
            # 模仿 CST：打开副本后在它旁边生成工程文件夹（结果和缓存）
            folder = Path(path).with_suffix("")
            (folder / "Result").mkdir(parents=True, exist_ok=True)
            (folder / "Result" / "run.bin").write_bytes(b"\0" * 16)
            return {"cost": 2.0}

        self.solver.side_effect = sample
        kept = self.start()
        self.assertTrue((self.archive / kept / self.source.name).is_file())
        self.assertTrue((self.archive / kept / self.source.stem / "Result" / "run.bin").is_file())
        with self.copy_mode("clean"):
            removed = self.start()
        self.assertEqual([p.name for p in (self.archive / removed).iterdir()], ["summary.json"])
        self.assertEqual(self.source.read_bytes(), b"source")

    def test_stopped_task_keeps_its_copy_for_resume_even_when_removal_is_configured(self):
        self.solver.side_effect = [InterruptedError("fixture"), {"cost": 4}, {"cost": 3}]
        with self.copy_mode("clean"):
            task_id = self.start()
            self.assertTrue((self.archive / task_id / self.source.name).is_file())
            self.request("POST", f"resume_optimization/{task_id}")
        self.assertEqual([p.name for p in (self.archive / task_id).iterdir()], ["summary.json"])
        self.assertEqual(self.solver.call_count, 3)

    def test_without_a_copy_the_task_runs_on_the_source_project(self):
        with self.copy_mode("none"):
            task_id = self.start()
        self.environment.open_project.assert_called_once_with(str(self.source.resolve()))
        for call in self.solver.call_args_list:
            self.assertEqual(Path(call.args[4]), self.source.resolve())
        self.assertEqual([p.name for p in (self.archive / task_id).iterdir()], ["summary.json"])
        self.assertEqual(self.source.read_bytes(), b"source")

    def test_configured_directory_holds_bo_copies_too(self):
        target = Path(self.source).parent / "copies"
        with self.copy_mode("keep", work_dir=str(target)):
            task_id = self.start()
        for call in self.solver.call_args_list:
            self.assertEqual(Path(call.args[4]), target / task_id / self.source.name)
        self.assertTrue((target / task_id / self.source.name).is_file())
        self.assertEqual([p.name for p in (self.archive / task_id).iterdir()], ["summary.json"])

    def test_pause_request_can_be_withdrawn_then_acknowledged_and_resumed(self):
        entered, release = Event(), Event()

        def sample(*args):
            entered.set()
            if not release.wait(10):
                raise TimeoutError("synthetic solver not released")
            return {"cost": 2.0}

        self.solver.side_effect = sample
        with ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(self.start)
            try:
                self.assertTrue(entered.wait(5))
                task_id = self.request("GET", "get_running_task")["task_id"]
                pause, resume = f"pause_optimization/{task_id}", f"resume_pause/{task_id}"
                first = self.request("POST", pause)
                self.assertEqual((first["pause_state"], first["paused"]), ("pending", False))
                self.assertEqual(self.request("POST", resume)["pause_state"], "none")
                self.assertEqual(self.request("POST", pause)["pause_state"], "pending")
                release.set()
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    state = self.request("GET", "get_running_task")
                    if state.get("paused"):
                        break
                    Event().wait(.02)
                self.assertEqual(state["pause_state"], "paused")
                # Once the worker is known to be paused, read a fresh, stable snapshot.
                stable = self.request("GET", "get_running_task")
                self.assertEqual((stable["pause_state"], stable["currentGen"]), ("paused", 1))
                self.assertEqual(self.solver.call_count, 1)
                self.assertEqual(len(self.rows(task_id)), 1)
                resumed = self.request("POST", resume)
                self.assertFalse(resumed["pause_requested"])
                self.assertIn(resumed["pause_state"], ("resuming", "none"))
                self.assertEqual(future.result(timeout=12), task_id)
            finally:
                # Never leave a paused background thread alive during fixture teardown.
                if not future.done():
                    for key in tuple(main.task_status_flags):
                        if main.task_status_flags[key] == "running":
                            main.task_status_flags[key] = "stopping"
                release.set()
        self.assertEqual(self.solver.call_count, 3)
        self.assertEqual(self.request("GET", "get_running_task"), {"status": "none"})
        self.assertEqual(self.request("POST", pause)["status"], "error")
        self.assertEqual(self.request("POST", resume)["status"], "error")
        self.assertFalse((self.archive / task_id / "pause_requested").exists())

    def test_poll_during_pause_acknowledgement_does_not_mix_old_progress_with_new_state(self):
        # Reproduce the transition during a single GET without timing-dependent sleeps.
        task_id = "sim_mid_poll"
        with self.sessions.begin() as db:
            db.add(Task(id=task_id, name="poll", config_json=self.payload, status="running"))
        main.task_status_flags[task_id] = "running"
        self.request("POST", f"pause_optimization/{task_id}")
        read = main._running_task_summary
        with ExitStack() as stack:
            def advance_after_read(tid):
                snapshot = read(tid)
                if snapshot["currentGen"] == 0:
                    with self.sessions.begin() as db:
                        db.add(database.Generation(task_id=tid, gen_index=1, best_score=-2))
                    stack.enter_context(task_runtime.waiting_at_pause(tid))
                return snapshot

            with patch.object(main, "_running_task_summary", side_effect=advance_after_read):
                transition = self.request("GET", "get_running_task")
            stable = self.request("GET", "get_running_task")
            self.assertEqual((stable["pause_state"], stable["currentGen"]), ("paused", 1))
            self.assertIn((transition["pause_state"], transition["currentGen"]), [("pending", 0), ("paused", 1)])

    def test_interrupted_attempt_survives_resume_and_baseline_is_verified_again(self):
        self.solver.side_effect = [InterruptedError("fixture"), {"cost": 4}, {"cost": 3}]
        task_id = self.start()
        first, = self.rows(task_id)
        self.assertEqual(first["metrics_json"]["_bo"]["status"], "interrupted")
        self.assertFalse(first["is_valid"])
        with self.sessions() as db:
            self.assertEqual(db.get(Task, task_id).status, "stopped")
            self.assertEqual(db.get(Checkpoint, task_id).gen, 1)
        resumed = self.request("POST", f"resume_optimization/{task_id}")
        self.assertEqual((resumed["task_id"], resumed["resume_gen"]), (task_id, 2))
        rows = self.rows(task_id)
        self.assertEqual(first, rows[0])
        self.assertEqual(rows[1]["params_json"], first["params_json"])
        self.assertTrue(self.solver.call_args_list[1].args[3]["verifyBaseline"])
        self.assertEqual([r["gen_index"] for r in rows], [1, 2, 3])
        self.assertEqual(self.solver.call_count, 3)
        with self.sessions() as db:
            self.assertEqual(db.get(Task, task_id).status, "completed")
            # 跑完不删断点：留成完成快照（追加时照它接着算），gen 就是做完的点数
            snapshot = db.get(Checkpoint, task_id)
            self.assertEqual((snapshot.gen, bool(snapshot.finished)), (3, True))

    def test_precheck_report_is_attached_once_to_both_readers(self):
        self.options["llmAssist"] = {"enabled": True, "precheck": True, "report": False}
        report = self.request("POST", "precheck", json=self.payload)["precheck"]
        self.assertEqual(report["state"], "findings")
        self.assertTrue(report["findings"])
        self.assertEqual(self.request("GET", "tasks"), [])
        self.solver.assert_not_called()
        self.options.update(precheckDecision="skipped", precheckId=report["precheckId"])
        self.solver.side_effect = [InterruptedError("fixture"), {"cost": 3}, {"cost": 2}]
        task_id = self.start()
        self.request("POST", f"resume_optimization/{task_id}")
        archive = f"llm/records/{task_id}"
        calls = f"llm_calls/{task_id}"
        entry, = self.request("GET", archive)["records"]
        call, = self.request("GET", calls)["calls"]
        for item in (entry, call):
            self.assertEqual(item["tag"], "precheck")
            self.assertTrue({"system", "response", "reasoning", "prompt"}.isdisjoint(item))
        stored = self.request("GET", f"{calls}/{call['id']}")
        log = self.request("GET", f"{archive}/{entry['id']}")
        self.assertEqual(stored["response"], log["response"])
        self.assertIn(report["findings"][0]["text"], stored["response"])
        self.assertEqual(stored["meta"]["decision"], "skipped")
        self.assertEqual(self.client.get(f"/api/llm_calls/sim_other/{call['id']}").status_code, 404)

    def test_precheck_rejects_changed_inputs_and_keeps_same_project_reports_separate(self):
        self.options["llmAssist"] = {"enabled": True, "report": False}
        first = self.request("POST", "precheck", json=self.payload)["precheck"]
        changed = deepcopy(self.payload)
        changed["paramsList"][0]["max"] = .5
        second = self.request("POST", "precheck", json=changed)["precheck"]
        self.assertNotEqual(first["precheckId"], second["precheckId"])
        self.assertNotEqual(first["findings"], second["findings"])
        self.options.update(precheckDecision="skipped", precheckId=first["precheckId"])
        other = self.source.with_name("other.cst")
        other.write_bytes(b"other")
        for mutate in (
            lambda p: p.update(cstPath=str(other)),
            lambda p: p["paramsList"][0].update(max=2),
            lambda p: p["algo"]["bo"].update(precheckId=second["precheckId"]),
            lambda p: p["algo"]["bo"].update(precheckDecision="passed"),
            lambda p: p["algo"]["bo"].update(roles={"voltage": "x"}),
        ):
            body = deepcopy(self.payload)
            mutate(body)
            result = self.client.post("/api/start_optimization", json=body)
            self.assertEqual(result.status_code, 422, result.text)
            self.assertIn("体检", result.json()["message"])
        self.assertEqual(self.request("GET", "tasks"), [])
        self.solver.assert_not_called()
        task_id = self.start()
        with self.sessions() as db:
            saved = db.get(Task, task_id).config_json["algo"]["bo"]
            self.assertEqual(saved["precheckId"], first["precheckId"])
        entry, = self.request("GET", f"llm/records/{task_id}")["records"]
        self.assertEqual(entry["tag"], "precheck")
        detail = self.request("GET", f"llm/records/{task_id}/{entry['id']}")
        self.assertEqual(detail["response"], precheck.report_text(first, "skipped"))

    def test_file_records_skip_incomplete_lines_and_project_review_fields(self):
        folder = self.archive / "sim_fixture" / "llm"
        folder.mkdir(parents=True)
        entry = {"tag": "review", "response": "A" * 190, "reasoning": "fixture", "prompt": "input",
                 "model": "local-stub", "ts": 1, "usage": {"total_tokens": 7}}
        (folder / "llm_log.jsonl").write_text(json.dumps(entry) + '\n{"unfinished":', encoding="utf-8")
        review = {"agent_reply": "合成记录", "tool_calls": [{"tool": "summary", "details": "fixture"}]}
        (folder / "review.json").write_text(json.dumps(review), encoding="utf-8")
        route = "llm/records/sim_fixture"
        log, report = self.request("GET", route)["records"]
        self.assertEqual((log["id"], log["preview"], log["tokens"]), ("log-0", "A" * 160, 7))
        self.assertTrue(log["has_reasoning"])
        detail = self.request("GET", route + "/log-0")
        self.assertEqual((detail["response"], detail["prompt"]), ("A" * 190, "input"))
        self.assertEqual(report["preview"], "合成记录")
        self.assertEqual(json.loads(self.request("GET", route + "/review")["response"]),
                         {"复盘报告": "合成记录", "用过的工具": ["summary"]})
        for record_id in ("log-1", "log-20", "unknown"):
            self.assertEqual(self.client.get(f"/api/{route}/{record_id}").status_code, 404)

    def test_resume_retains_saved_opening_order_when_model_becomes_unavailable(self):
        self.check_opening_order(legacy=False)

    def test_legacy_checkpoint_restores_delayed_opening_order_from_saved_suggestions(self):
        self.check_opening_order(legacy=True)

    def check_opening_order(self, legacy):
        self.payload["paramsList"].append(self.variable("y"))
        self.options.update(hybridRandom=3, jointPerturbation=True, llmAssist={
            "enabled": True, "precheck": False, "report": False,
            "warmStart": {"count": 2, "afterSpread": True},
        })
        self.advisor.available = True
        staged = [[.25, .25], [.75, .75]]
        self.solver.side_effect = [*[{"cost": 1}] * 4, InterruptedError("fixture"), {"cost": 2}, {"cost": 3}]
        with patch.object(task_bo.llm_hooks, "run_warm_start", return_value=staged) as suggest:
            task_id = self.start(expected=7)
            with self.sessions.begin() as db:
                row = db.get(Checkpoint, task_id)
                checkpoint = deepcopy(row.state_json)
                saved = checkpoint["bo_state"]
                self.assertEqual(saved["warm_points"], staged)
                self.assertEqual(len(saved["records"]), 5)
                plan = saved["opening_plan"]["points"]
                self.assertEqual([p["x"] for p in plan[4:]], staged)
                if legacy:
                    del saved["opening_plan"]
                    row.state_json = checkpoint
            self.advisor.available = False
            self.request("POST", f"resume_optimization/{task_id}")
            suggest.assert_called_once()
        rows = self.rows(task_id)
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[5]["params_json"], {"x": .75, "y": .75})
        self.assertEqual([r["params_json"] for r in rows[:6]], [dict(zip(("x", "y"), p["x"])) for p in plan])

    def test_resume_keeps_existing_plan_when_model_becomes_available(self):
        self.options["llmAssist"] = {"enabled": True, "report": False, "warmStart": {"count": 1}}
        self.solver.side_effect = [InterruptedError("fixture"), {"cost": 2}, {"cost": 3}]
        task_id = self.start()
        with self.sessions() as db:
            plan = db.get(Checkpoint, task_id).state_json["bo_state"]["opening_plan"]["points"]
        self.advisor.available = True
        with patch.object(task_bo.llm_hooks, "run_warm_start", return_value=[[.3]]) as suggest, \
                patch.object(task_bo.ColdBO, "_initial_points", side_effect=AssertionError("plan rebuilt")):
            self.request("POST", f"resume_optimization/{task_id}")
            suggest.assert_not_called()
        rows = self.rows(task_id)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["params_json"], {"x": plan[0]["x"][0]})
        self.assertTrue(self.solver.call_args_list[1].args[3]["verifyBaseline"])


if __name__ == "__main__":
    unittest.main()
