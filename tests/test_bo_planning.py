"""逐点 BO 的预算、只读预览和真正提交时的复核。全部使用临时工程、内存库及模拟结果。"""
import asyncio
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi import BackgroundTasks
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
import main
from database import Base, Individual, Task
from engine import bo_planning, cst_external, cst_wrapper, nn_service, precheck, review_facts, task_bo, task_sweep
from engine.bo_cold import ColdBO
from engine.job_files import project_revision
from schemas import OptimizationConfig


def variable(name):
    return dict(name=name, id=name, min=0., val=.5, max=1., opt=True)


class BoPlanningTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.source = self.root / "test.cst"
        self.source.write_bytes(b"synthetic")
        self.results = self.source.with_suffix("") / "Result"
        self.results.mkdir(parents=True)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        stack.callback(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        stack.enter_context(patch.object(main, "SessionLocal", self.sessions))
        stack.enter_context(patch.object(database, "SessionLocal", side_effect=AssertionError("禁止读默认库")))
        stack.enter_context(patch.object(main, "ARCHIVE_ROOT", self.root / "runs"))
        stack.enter_context(patch.object(main, "get_running_task_id", return_value=None))
        stack.enter_context(patch.object(main, "manager", main.ConnectionManager()))
        stack.enter_context(patch.dict(main.task_status_flags, clear=True))
        self.reader = stack.enter_context(patch.object(cst_external, "cst_result_paths", return_value=["p"]))
        self.params = stack.enter_context(patch.object(cst_wrapper, "parse_cst_parameters", return_value={"x": .5}))
        self.client = TestClient(main.app)
        stack.callback(self.client.close)
        self.bo = {"objective": "Power", "hybridRandom": 1, "confirmationCount": 0,
                   "jointPerturbation": False, "reuse": {"enabled": True, "verify": 0}}
        self.cfg = {"cstPath": str(self.source), "paramsList": [variable("x")],
                    "taskName": "test", "env": {"stableTime": 1.0},
                    "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 3, "bo": self.bo},
                    "targetsList": [{"name": "Power", "path": "p", "mode": "maximize",
                                     "constraints": {"enable": True, "max_fluc": 10}}]}

    def preview(self, limit=None):
        response = self.client.post("/api/bo/preview", json={"config": self.cfg, "maxCalls": limit})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def submit(self):
        # 仅建档、核对任务参数，不执行 BackgroundTasks。
        return asyncio.run(main.start_optimization(OptimizationConfig.model_validate(self.cfg), BackgroundTasks()))

    def add_dataset(self):
        config = {**self.cfg, "projectRevision": project_revision(self.source), "cstDataset": True}
        with self.sessions.begin() as db:
            db.add(Task(id="old", name="old", cst_path=str(self.source), status="imported", config_json=config))
            # 第二点与开局重合；第三点主目标不准入，仍能训练约束；第四点在当前范围外。
            for i, x in enumerate([.15, .5, .7, 1.2]):
                db.add(Individual(task_id="old", gen_index=i + 1, ind_index=1, params_json={"x": x},
                                  metrics_json={"Power": 100 - i, "Power_fluc_rel": .05 if i < 2 else 1.}))

    def pair(self, objective="Power"):
        self.reader.return_value = ["p", "eff"]
        self.bo["objective"] = objective
        self.cfg["targetsList"] = [
            {"name": name, "path": path, "extractMethod": "time_mean",
             "mode": "maximize" if name == objective else "constraint_only",
             "quantity": quantity, "sourceUnit": unit, "outputUnit": unit,
             "constraints": {"enable": True, "fluc_type": "relative", "max_fluc": 10}}
            for name, path, quantity, unit in (("Power", "p", "power", "W"), ("Eff", "eff", "efficiency", "%"))
        ]

    def test_both_time_curves_gate_one_objective_and_review(self):
        for primary, companion in (("Power", "Eff"), ("Eff", "Power")):
            with self.subTest(primary=primary):
                self.pair(primary)
                policy = ColdBO(self.cfg)
                expected = {"Power_fluc_rel", "Eff_fluc_rel"}
                self.assertEqual({m["key"] for m in policy.model_plan()},
                                 {"objective:" + primary, *("constraint:" + k for k in expected)})
                facts = review_facts.bundle(policy, {})
                self.assertEqual(facts["objective"]["metric"], primary)
                self.assertEqual({c["metric"]: (c["high"], c["required"]) for c in facts["constraints"]},
                                 {k: (.1, True) for k in expected})
                data = Mock()
                curves = {}
                for t, mean, delta in zip(self.cfg["targetsList"], (100, 50), (10, 2)):
                    item = curves[t["path"]] = Mock()
                    item.get_xdata.return_value = list(range(42))
                    item.get_ydata.return_value = [0, 0] + [mean - delta, mean + delta] * 20
                data.get_3d.return_value.get_result_item.side_effect = curves.get
                readings = {}
                for t in policy.targets.values():
                    readings.update(cst_wrapper._extract_target(data, t, 1.))
                self.assertEqual(policy.assess(readings)["constraints"], {"Power_fluc_rel": .1, "Eff_fluc_rel": .04})
                for value in (.01, 9999):
                    verdict = policy.assess({**readings, companion: value})
                    self.assertTrue(verdict["feasible"])
                    self.assertEqual(verdict["objective"], readings[primary])
                for key in expected:
                    self.assertEqual(policy.assess({**readings, key: .101})["status"], "infeasible")
                    self.assertIsNone(policy.assess({**readings, key: .101})["objective"])
                for key in (companion, primary, *expected):
                    verdict = policy.assess({**readings, key: None})
                    self.assertEqual(verdict["status"], "unavailable")
                    self.assertFalse(verdict["feasible"])
                    self.assertIsNone(verdict["objective"])

    def test_pair_rejudges_old_multi_target_runs_and_imported_datasets(self):
        self.pair()
        old = deepcopy(self.cfg)
        old["projectRevision"] = project_revision(self.source)
        for t in old["targetsList"]:
            t["mode"] = "maximize"
            t["constraints"]["max_fluc"] = 15
        with self.sessions.begin() as db:
            for source, x in (("simulation", .1), ("dataset", .6)):
                imported = source == "dataset"
                db.add(Task(id=source, name=source, cst_path=str(self.source),
                            status="imported" if imported else "completed",
                            config_json={**old, "cstDataset": imported}))
                for i, fluctuation in enumerate((.07, .11, None)):
                    raw = {"Power": 100 + i, "Power_fluc_rel": .04, "Eff": 90, "Eff_fluc_rel": fluctuation,
                           "_bo": {"feasible": True}}
                    db.add(Individual(task_id=source, gen_index=i + 1, ind_index=1,
                                      params_json={"x": x + i / 10}, metrics_json=raw))
        result = self.preview()
        self.assertEqual(result["status"], "ok", result)
        history = result["history"]
        self.assertEqual((history["usable"], history["feasible"]), (6, 2))
        self.assertEqual({m["key"]: m["count"] for m in history["models"]},
                         {"objective:Power": 2, "constraint:Power_fluc_rel": 6, "constraint:Eff_fluc_rel": 4})
        self.reader.return_value = ["p"]
        self.assertEqual(self.preview()["status"], "blocked")
        self.reader.return_value = ["p", "eff"]
        started = self.submit()
        with self.sessions() as db:
            frozen = db.get(Task, started["task_id"]).config_json
            self.assertEqual(frozen["targetsList"], self.cfg["targetsList"])
            self.assertEqual(db.get(Task, "simulation").config_json["targetsList"], old["targetsList"])
            rows = frozen["bo_reuse_plan"]["candidates"]
            self.assertEqual([r["objective"] for r in rows if r["feasible"]], [100, 100])
            self.assertTrue(all(r["objective"] is None for r in rows if not r["feasible"]))
        self.cfg["targetsList"][1]["path"] = "other"
        self.reader.return_value = ["p", "other"]
        self.assertEqual(self.preview()["history"]["usable"], 0)

    def test_pair_survives_save_load_and_rejects_malformed_limits(self):
        self.pair()
        with patch.object(main, "CONFIG_DIR", self.root / "configs"):
            saved = self.client.post("/api/save_config", json=self.cfg).json()
            self.assertEqual(saved["status"], "success")
            loaded = self.client.post("/api/load_config", json={"cstPath": str(self.source)}).json()
            self.assertEqual(loaded["config"], self.cfg)
        for i, change in [(1, {"path": " P "}), (1, {"path": ""}), (1, {"extractMethod": "0d_scalar"}),
                          (0, {"constraints": {"enable": False}}),
                          (1, {"constraints": {"enable": True, "max_fluc": 11}}),
                          (1, {"constraints": {"enable": True, "max_fluc": 10, "min": 0}}),
                          (1, {"constraints": {"enable": True, "max_fluc": 10, "fluc_type": "absolute"}})]:
            with self.subTest(change=change):
                self.pair()
                self.cfg["targetsList"][i].update(change)
                self.assertEqual(self.preview()["status"], "blocked")
                self.assertEqual(self.submit().status_code, 422)
        self.pair()
        self.bo["objective"] = "Eff"
        self.assertEqual(self.submit().status_code, 422)
        with self.sessions() as db:
            self.assertEqual(db.query(Task).count(), 0)

    def test_constraint_only_never_scores_in_other_algorithms(self):
        self.pair()
        for kind in ("BO", "SAEA-GA", "SAEA-PSO"):
            self.cfg["algo"]["type"] = kind
            self.assertEqual(self.submit().status_code, 422)
        targets = self.cfg["targetsList"]
        with self.assertRaisesRegex(ValueError, "逐点 BO"):
            task_sweep.validate_sweep_config({"paramsList": [{**variable("x"), "isSweep": True, "points": 2}],
                                             "targetsList": targets})
        with patch.dict(nn_service.NN_STATE, {"config": {}, "outputs_config": []}):
            with self.assertRaisesRegex(nn_service.HTTPException, "逐点 BO"):
                nn_service._bind_model_config({"online": {"targetsList": targets}})

    def test_imported_points_and_admission_match_the_frozen_plan(self):
        self.bo.update(llmAssist={"enabled": True}, maxCalls=5)
        self.bo["reuse"]["verify"] = 2
        self.add_dataset()
        with patch.object(main, "run_precheck") as advisor, patch.object(task_bo, "run_single_simulation") as solve:
            result = self.preview()
            advisor.assert_not_called()
            solve.assert_not_called()
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["project"]["revision"], project_revision(self.source))
        self.assertFalse((self.root / "runs").exists())
        self.assertEqual(result["budget"], dict(opening=2, search=1, limit=5, verify_requested=2,
                         spread_requested=1, spread_actual=1, spread_skipped=0, joint_pairs=[], joint_actual=0,
                         verify_used=1, confirmation=0, upper_bound=4, reserved_total=5, minimum=5))
        history = result["history"]
        self.assertEqual((history["usable"], history["feasible"], history["excluded"]), (3, 2, 1))
        self.assertEqual(history["sources"][0]["task"], "old")
        reasons = history["sources"][0]["exclusion_reasons"]
        self.assertEqual([(r["cause"], r["count"]) for r in reasons], [("variables", 1)])
        self.assertIn("超出", reasons[0]["example"])
        self.assertEqual([(m["count"], m["total"], m["excluded"]) for m in history["models"]],
                         [(2, 3, 1), (3, 3, 0)])
        with self.sessions() as db:
            self.assertEqual(db.query(Task).count(), 1)
        self.cfg["algo"]["nGen"] = result["budget"]["search"]
        started = self.submit()
        self.assertEqual(started["total_gen"], 4)
        with self.sessions() as db:
            frozen = db.get(Task, started["task_id"]).config_json
            self.assertEqual(frozen["bo_reuse_plan"]["budget"]["verify_used"], 1)
            self.assertEqual(frozen["algo"]["bo"]["maxCalls"], 5)
            self.assertNotIn("exclusion_reasons", frozen["bo_reuse_plan"]["tasks"][0])

    def test_preview_reports_task_and_point_exclusions_separately(self):
        self.add_dataset()
        with self.sessions.begin() as db:
            db.add(Task(id="prior", name="prior", cst_path=str(self.source), status="completed",
                        config_json=deepcopy(self.cfg)))  # 旧任务缺少工程摘要
            for i, x in enumerate([1.3, 1.4, .15], start=5):
                db.add(Individual(task_id="old", gen_index=i, ind_index=1, params_json={"x": x},
                                  metrics_json={"Power": 85, "Power_fluc_rel": .04}))
        history = self.preview()["history"]
        tasks = {t["task"]: t for t in history["sources"]}
        self.assertIn("摘要", tasks["prior"]["reason"])
        self.assertEqual(tasks["prior"]["exclusion_reasons"], [])
        self.assertIsNone(tasks["old"]["reason"])
        groups = tasks["old"]["exclusion_reasons"]
        self.assertEqual({g["cause"]: g["count"] for g in groups}, {"variables": 3, "duplicate": 1})
        self.assertTrue(all(g["label"] and g["example"] and "parameters" not in g for g in groups))
        self.assertEqual((history["usable"], history["excluded"], history["duplicates"]), (3, 4, 1))

    def test_no_results_no_history_and_no_automatic_session(self):
        self.results.rmdir()
        self.bo["reuse"]["verify"] = 2
        saved = deepcopy(self.cfg)
        result = bo_planning.preview_bo(self.cfg, 6, db=None, run_root=self.root)
        self.assertEqual(self.cfg, saved)
        self.assertEqual(result["status"], "review", result)
        self.assertEqual(result["history"]["status"], "not_checked")
        self.assertEqual(result["results"]["status"], "missing")
        self.assertTrue(result["needs_baseline_check"])
        self.assertNotIn("duration",result)
        self.assertEqual(result["budget"]["upper_bound"], 6)
        self.reader.assert_not_called()
        # 未锁定上限时按原配置实际排点，没有历史就不复验。
        self.assertEqual(self.preview()["budget"]["search"], 3)
        self.assertEqual(self.submit()["total_gen"], 5)

    def test_duration_only_from_valid_timing_for_same_revision_even_if_reuse_is_off(self):
        self.bo["reuse"]["enabled"] = False
        cfg = {**self.cfg, "projectRevision": project_revision(self.source)}
        def add(db, key, saved, status="completed", values=(9,)):
            db.add(Task(id=key, name=key, cst_path=saved["cstPath"], status=status, config_json=saved))
            for index, secs in enumerate(values):
                meta = {"status": "infeasible" if index==1 else "feasible", "seconds": secs}
                if secs == 1024:
                    meta["status"] = "solve_error"
                db.add(Individual(task_id=key, gen_index=index+1, ind_index=1,
                                  params_json={"x": .4}, metrics_json={"_bo":meta}))
        with self.sessions.begin() as db:
            add(db,"another",dict(cfg,cstPath=str(self.root / "other.cst")))
            add(db,"unknown",self.cfg)
            add(db,"changed",dict(cfg,projectRevision="f"*64))
            add(db,"external",dict(cfg,cstDataset=True),status="imported")
            add(db,"bad",cfg,values=(None,True,-1,0,"20",1024))
        self.assertNotIn("duration",self.preview())
        with self.sessions.begin() as db:
            add(db,"source",cfg,values=(100,110,300))
        report=self.preview(5)
        self.assertEqual(report["duration"],dict(samples=3,median_seconds=110,calls=5,seconds=550))
        self.assertEqual(report["history"]["status"],"disabled")

    def test_empty_saved_tree_and_probe_status(self):
        self.reader.side_effect = cst_external.NoSavedResults("未求解")
        report=self.preview()
        self.assertEqual(report["status"],"review")
        self.assertTrue(report["needs_baseline_check"])
        self.assertEqual(report["results"]["status"],"missing")
        with patch.object(cst_external,"preview_cst_results",return_value={"status":"ok","checked":1,
                "missing":[],"runs_checked":1,"sample_run_id":8}) as probe:
            report=self.client.post("/api/bo/preview",json={"config":self.cfg,"sampleResult":True}).json()
        self.assertTrue(probe.call_args.kwargs["sample_result"])
        self.assertEqual(report["results"]["sample_run_id"],8)
        self.assertFalse(report.get("needs_baseline_check"))

    def test_cap_reserves_verify_before_history_changes_and_never_changes_submission(self):
        self.bo.update(maxCalls=5, confirmationCount=1)
        self.bo["reuse"]["verify"] = 1
        result = self.preview()
        self.assertEqual(result["budget"]["search"], 2)
        self.assertEqual(result["budget"]["confirmation"], 0)
        self.assertEqual(result["budget"]["upper_bound"], 4)
        self.assertEqual(self.preview(3)["status"], "blocked")
        self.cfg["algo"]["nGen"] = 3  # Even without a confirmation tail, one verify call is reserved.
        self.assertEqual(self.submit().status_code, 422)
        self.add_dataset()
        self.assertEqual(self.submit().status_code, 422)
        with self.sessions() as db:
            self.assertEqual(db.query(Task).count(), 1)
        self.cfg["algo"]["nGen"] = 2
        self.assertEqual(self.submit()["total_gen"], 5)

    def test_role_changes_rejected_before_creating_task(self):
        self.cfg["paramsList"] = [variable(n) for n in "xyzw"]
        self.params.return_value = dict.fromkeys("xyzw", .5)
        self.bo.update(jointPerturbation=True, roleMode="project", maxCalls=5)
        self.cfg["algo"]["nGen"] = 1
        self.assertEqual(self.preview()["budget"]["opening"], 4)
        roles = dict(cathode_radius="x", voltage="y", cavity_radius="z", slot_angle="w")
        with patch.object(precheck, "saved_roles", return_value=roles):
            self.assertEqual(self.preview()["budget"]["opening"], 6)
            self.assertEqual(self.submit().status_code, 422)
        with self.sessions() as db:
            self.assertEqual(db.query(Task).count(), 0)

    def test_path_parameter_revision_grid_and_missing_input(self):
        self.reader.return_value = ["other"]
        self.assertEqual(self.preview()["status"], "blocked")
        self.reader.side_effect = ValueError("尚未计算")
        self.assertEqual(self.preview()["status"], "review")
        self.params.return_value = {"y": 1}
        self.assertEqual(self.preview()["status"], "blocked")
        self.cfg["projectRevision"] = "stale"
        self.assertIn("工程文件", self.preview()["errors"][0])
        self.assertEqual(self.submit().status_code, 409)
        self.cfg.pop("projectRevision")
        self.bo["parameterDecimals"] = 2
        self.assertIn("精度", self.preview(200)["errors"][0])
        self.cfg["env"].clear()
        self.assertIn("stableTime", self.preview()["errors"][0])

    def test_disabled_history_and_invalid_limits(self):
        self.bo["reuse"] = {"enabled": False, "verify": 3}
        self.assertEqual(self.preview(0)["status"], "blocked")
        result = self.preview(3)
        self.assertEqual(result["budget"]["verify_requested"], 0)
        self.assertEqual(result["history"]["status"], "disabled")
        for limit in (True, 0, -1, 2.5):
            self.bo["maxCalls"] = limit
            self.assertEqual(self.preview()["status"], "blocked")
            response = self.client.post("/api/start_optimization", json=self.cfg)
            self.assertEqual(response.status_code, 422, response.text)

    def test_preview_never_flushes_and_marks_unavailable_history_for_review(self):
        with self.sessions() as db:
            candidate = Task(id="other", name="other", cst_path=str(self.source), status="imported", config_json={})
            db.add(candidate)
            result = bo_planning.preview_bo(self.cfg, db=db, run_root=self.root)
            self.assertIn(candidate, db.new)
            self.assertEqual(result["history"]["status"], "empty")
            with patch.object(db, "query", side_effect=OSError("unavailable")):
                result = bo_planning.preview_bo(self.cfg, db=db, run_root=self.root)
            self.assertEqual((result["status"], result["history"]["status"]), ("review", "unavailable"))

    def test_unreadable_sample_is_review_but_mid_check_project_swap_blocks(self):
        (self.results / "saved-result").write_bytes(b"existing")
        with patch.object(cst_external, "_open_project", side_effect=ValueError("no run")), self.sessions() as db:
            report = bo_planning.preview_bo(self.cfg, db=db, run_root=self.root, sample_result=True)
        self.assertEqual((report["status"], report["results"]["status"]), ("review", "unverified"))
        self.assertTrue(report["needs_baseline_check"])
        policy = ColdBO(OptimizationConfig.model_validate(self.cfg).model_dump())
        with patch.object(cst_external, "preview_cst_results", side_effect=ValueError("missing sample")):
            self.assertTrue(bo_planning.needs_baseline_check(policy))
        with patch.object(cst_external, "preview_cst_results", return_value={"missing": ["p"]}):
            with self.assertRaisesRegex(ValueError, "未找到"):
                bo_planning.needs_baseline_check(policy)
        with patch.object(cst_external, "preview_cst_results", return_value={"missing": [], "runs_checked": 1}):
            self.assertFalse(bo_planning.needs_baseline_check(policy))

        def swap(path):
            self.source.write_bytes(b"replacement")
            return ["p"]

        self.reader.side_effect = swap
        self.assertEqual(self.preview()["status"], "blocked")

    def test_runtime_cannot_send_an_additional_point_after_cap(self):
        self.bo["maxCalls"] = 3
        policy = ColdBO(self.cfg)
        state = policy.new_state()
        state["records"] = [{"status": "solve_error"}, {"origin": "reuse"}, {"phase": "baseline"}]
        evaluate = Mock()
        status = task_bo.execute_cold_bo("test", policy, state, evaluate, Mock(), lambda: False)
        self.assertEqual(status, "completed")
        evaluate.assert_not_called()
