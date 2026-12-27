"""HTTP, data-center and BO reuse of CST imports. These fixtures never launch CST."""

from copy import deepcopy
import unittest
from unittest.mock import patch

from skopt import Optimizer
from sqlalchemy import event

import test_workflow_bo as cold
import test_workflow_tasks as batch
from database import Task, Waveform
from engine import cst_external, task_reuse
from engine.bo_cold import ColdBO


class DatasetTests(unittest.TestCase):
    def fixture(self, cls=batch.TaskWorkflowTests):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case = case
        self.config = case.config("BO") if cls is batch.TaskWorkflowTests else case.payload
        self.client = case.client
        self.runs = []
        for index, x in enumerate((0.1, 0.7), 1):
            params = {p["name"]: p["val"] for p in self.config["paramsList"]}
            params["x"] = x
            name = self.config["targetsList"][0]["name"]
            self.runs.append({"run_id": 10 * index, "params": params, "metrics": {
                name: index * 2., name + "_curve": {"x": [0, 4, 9], "y": [0, index * 2., index * 2.]}}})
        stub = patch.object(cst_external, "read_cst_runs",
                            side_effect=lambda cfg: {"runs": deepcopy(self.runs), "skipped": [], "paths": ["synthetic"]})
        self.addCleanup(stub.stop)
        self.reader = stub.start()
        return case

    def post(self, op, expected=200, **kwargs):
        response = self.client.post("/api/cst_datasets/" + op, json={"config": self.config, **kwargs})
        self.assertEqual(response.status_code, expected, response.text[:500])
        return response.json()

    def save(self):
        preview = self.post("preview")
        return self.post("import", fingerprint=preview["fingerprint"], name="导入扫描")["task_id"]

    def test_preview_import_dedup_export_and_delete(self):
        case = self.fixture()
        with patch.object(cst_external, "cst_result_paths", return_value=["synthetic"]):
            self.assertEqual(self.post("paths", cstPath=str(case.source))["paths"], ["synthetic"])
        preview = self.post("preview")
        self.assertEqual((preview["total"], preview["accepted"], preview["skipped"]), (2, 2, 0))
        self.assertNotIn("value_curve", preview["rows"][0]["metrics"])
        self.assertEqual(self.client.get("/api/tasks").json(), [])
        task_id = self.save()
        self.assertEqual(task_id, self.post("preview")["existing_id"])
        self.config["taskName"] = "新名字"
        self.config["paramsList"][0]["id"] = "new_id"
        same = self.post("import", fingerprint=preview["fingerprint"], name="重试")
        self.assertTrue(same["duplicate"])
        self.assertEqual(same["task_id"], task_id)
        self.assertEqual(len(self.client.get("/api/tasks").json()), 1)
        task = case.task(task_id)
        self.assertEqual((task["name"], task["status"]), ("导入扫描", "imported"))
        self.assertFalse(task["has_checkpoint"] or task["can_extend"])
        self.assertEqual(task["config_json"]["cstDataset"]["count"], 2)
        rows = case.rows(task_id)
        self.assertEqual([r["metrics_json"]["_bo"]["run_id"] for r in rows], [10, 20])
        for idx, row in enumerate(rows):
            self.assertTrue(row["has_waveform"])
            wave = self.client.get(f"/api/individuals/{row['id']}/waveform").json()["waveforms"]
            self.assertEqual(wave["value_curve"]["y"][-1], (idx + 1) * 2)
        self.assertEqual(self.client.get(f"/api/tasks/{task_id}/export").status_code, 200)
        case.environment.open_project.assert_not_called()
        case.solver.assert_not_called()
        self.assertEqual(self.client.delete(f"/api/tasks/{task_id}").status_code, 200)
        with case.sessions() as db:
            self.assertEqual(db.query(Waveform).count(), 0)
        self.assertIsNone(self.post("preview")["existing_id"])

    def test_skip_mismatched_values_and_block_empty(self):
        self.fixture()
        self.runs[1]["params"]["offset"] = 9
        preview = self.post("preview")
        self.assertEqual(preview["accepted"], 1)
        self.assertIn("固定参数", preview["rows"][1]["reason"])
        self.assertTrue(any("offset" in line for line in preview["warnings"]))
        self.runs[0]["params"]["x"] = 99
        self.post("import", 409, fingerprint=preview["fingerprint"])
        preview = self.post("preview")
        self.assertEqual(preview["accepted"], 0)
        self.post("import", 422, fingerprint=preview["fingerprint"])
        self.assertEqual(self.client.get("/api/tasks").json(), [])

    def test_changed_result_or_project_cannot_commit_stale_preview(self):
        case = self.fixture()
        preview = self.post("preview")
        self.runs[0]["metrics"]["value_curve"]["y"][0] = 1.0
        self.post("import", 409, fingerprint=preview["fingerprint"])
        self.runs[0]["metrics"]["value_curve"]["y"][0] = 0
        case.source.write_bytes(b"other version")
        self.post("import", 409, fingerprint=preview["fingerprint"])
        self.assertEqual(self.client.get("/api/tasks").json(), [])

    def test_failed_write_rolls_back_whole_dataset(self):
        case = self.fixture()
        preview = self.post("preview")
        def fail(_mapper, _connection, row):
            if row.gen_index == 2:
                raise ValueError("simulated transaction error")
        event.listen(Waveform, "before_insert", fail)
        self.addCleanup(event.remove, Waveform, "before_insert", fail)
        self.post("import", 422, fingerprint=preview["fingerprint"])
        self.assertEqual(self.client.get("/api/tasks").json(), [])
        with case.sessions() as db:
            self.assertEqual(db.query(Waveform).count(), 0)

    def test_other_algorithms_disabled_and_missing_origin(self):
        self.fixture()
        for algo in ("PSO", "SAEA-GA"):
            self.config["algo"]["type"] = algo
            self.post("preview", 422)
        self.config["algo"]["type"] = "BO"
        for env in ({}, {"stableTime": -2}, {"stableTime": None}, {"stableTime": 1, "useStableTime": False}):
            self.config["env"] = env
            self.post("preview", 422)
        self.reader.assert_not_called()
        self.config["env"] = {"stableTime": 0}
        self.assertEqual(self.post("preview")["accepted"], 2)

    def test_rejects_user_overrides_of_formula_parameters(self):
        self.fixture()
        with patch("engine.cst_dataset.parse_cst_parameters", return_value={"x": 4, "y": 4}):
            self.assertIn("派生参数", self.post("preview", 422)["detail"])
        self.reader.assert_not_called()

    def test_ignored_ui_defaults_do_not_duplicate_or_prevent_reuse(self):
        case = self.fixture()
        original = self.save()
        self.config["paramsList"].reverse()
        self.config["targetsList"][0].update(freq_interp=True, bw_threshold=-10, bw_compare="less",
                                             require_extremum=False, extremum_type="min", multiplier=1,
                                             constraints={"enable": False, "fluc_type": "relative"})
        self.assertEqual(self.post("preview")["existing_id"], original)
        saved = case.task(original)["config_json"]
        saved["targetsList"] = self.config["targetsList"]
        with case.sessions() as db:
            self.assertEqual(len(task_reuse.batch_dataset_history(saved, db)), 2)
            saved["algo"]["type"] = "BO-COLD"
            self.assertEqual(len(task_reuse.plan(ColdBO(saved), db=db)["candidates"]), 2)

    def test_ordinary_bo_rescores_and_fits_before_first_ask(self):
        case = self.fixture()
        task_id = self.save()
        self.config["targetsList"][0]["weight"] = 2
        self.config["algo"].update(nPop=1, nGen=1)
        actual = []
        original = Optimizer.ask
        def observe(optimizer, *args, **kwargs):
            actual.append(deepcopy((optimizer.Xi, optimizer.yi, len(optimizer.models))))
            return original(optimizer, *args, **kwargs)
        with patch.object(Optimizer, "ask", observe):
            response = self.client.post("/api/start_optimization", json=self.config)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(actual[0], ([[.7, 4], [.1, 4]], [-80., -40.], 1))
        new_task = case.task(response.json()["task_id"])
        self.assertEqual(new_task["config_json"]["bo_imports"][0]["source"], task_id)
        self.assertEqual(new_task["config_json"]["projectEvidence"], case.task(task_id)["config_json"]["projectEvidence"])
        self.assertEqual(new_task["status"], "completed")
        self.assertEqual(case.solver.call_count, 1)

    def test_ordinary_and_hybrid_select_only_compatible_points(self):
        case = self.fixture()
        task_id = self.save()
        saved = case.task(task_id)["config_json"]
        def counts(changed):
            with case.sessions() as db:
                batch_count = len(task_reuse.batch_dataset_history(changed, db))
                hybrid = deepcopy(changed)
                hybrid["algo"]["type"] = "BO-COLD"
                hybrid["algo"]["bo"]["roleMode"] = "project"
                return batch_count, len(task_reuse.plan(ColdBO(hybrid), db=db)["candidates"])
        self.assertEqual(counts(saved), (2, 2))
        for key, value in (("projectRevision", "bad"), ("cstPath", "other.cst"), ("env", {"stableTime": 2})):
            self.assertEqual(counts({**saved, key: value}), (0, 0))
        changed = deepcopy(saved)
        changed["paramsList"][0]["min"] = .5
        self.assertEqual(counts(changed), (1, 1))
        changed["paramsList"][-1]["val"] = 8
        self.assertEqual(counts(changed), (0, 0))
        changed = deepcopy(saved)
        changed["targetsList"][0]["path"] = "different"
        self.assertEqual(counts(changed), (0, 0))
        changed = deepcopy(saved)
        changed["algo"]["bo"]["reuse"] = {"enabled": False}
        self.assertEqual(counts(changed), (0, 0))

    def test_batch_excludes_invalid_and_missing_but_can_rescore_valid_observations(self):
        case = self.fixture()
        self.config["targetsList"][0]["constraints"] = {"enable": True, "min": 10}
        task_id = self.save()
        saved = case.task(task_id)["config_json"]
        self.assertFalse(any(row["is_valid"] for row in case.rows(task_id)))
        with case.sessions() as db:
            points = task_reuse.batch_dataset_history(saved, db)
            self.assertEqual(points, [])
            saved["targetsList"][0]["constraints"]["min"] = 0
            self.assertEqual(len(task_reuse.batch_dataset_history(saved, db)), 2)
            saved["targetsList"][0]["constraints"]["max_fluc"] = 10
            self.assertEqual(task_reuse.batch_dataset_history(saved, db), [])
        self.config["targetsList"][0]["constraints"]["max_fluc"] = 10
        self.assertEqual(self.post("preview")["accepted"], 0)

    def test_hybrid_dataset_reaches_real_task_history_without_extra_solves(self):
        case = self.fixture(cold.PointWorkflowTests)
        model = case.source.with_suffix("") / "Model"
        (model / "3D").mkdir(parents=True)
        (model / "Parameters.json").write_text('{"parameters":[{"name":"x","expr":"0.5"}]}', encoding="utf8")
        (model / "3D" / "ModelHistory.json").write_text('{"history":[{"code":["PRIVATE"]}]}', encoding="utf8")
        task_id = self.save()
        with case.sessions() as db:
            cfg = db.get(Task, task_id).config_json
            evidence = cfg["projectEvidence"]
            self.assertEqual(evidence["history"]["count"], 1)
            self.assertIn("x", evidence["parameters"])
            self.assertNotIn("PRIVATE", str(evidence))
            policy = ColdBO(cfg)
            policy.adopt_reuse(task_reuse.plan(policy, db=db))
            trained = policy.predict_point([], [.5])[0]
            self.assertEqual(trained["count"], 2)
            self.assertIsNotNone(trained["predicted"])
        run_id = case.start()
        with case.sessions() as db:
            cfg = db.get(Task, run_id).config_json
            self.assertEqual(cfg["projectEvidence"], evidence)
            history = cfg["bo_reuse_plan"]
            self.assertEqual(len(history["candidates"]), 2)
            self.assertEqual(history["candidates"][0]["source"], task_id)
        self.assertEqual(case.solver.call_count, 3)
        self.assertEqual(len(case.rows(run_id)), 3)
