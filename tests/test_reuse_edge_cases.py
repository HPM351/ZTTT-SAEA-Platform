"""复用、追加和导出边界。只用合成工程、临时 SQLite 与求解器替身。"""
from copy import deepcopy
from io import BytesIO
import json
import unittest
from unittest.mock import patch

import numpy as np
from openpyxl import load_workbook

import test_task_reuse as history
import test_workflow_bo as workflow
from database import Checkpoint, Individual, Task
from engine import evaluator, task_bo, task_reuse
from engine.bo_cold import ColdBO
from engine.job_files import project_revision


class ReuseEdgeCases(unittest.TestCase):
    def fixture(self, cls=workflow.PointWorkflowTests):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_export_keeps_signal_out_of_numeric_columns_and_reads_legacy_rows(self):
        case = self.fixture()
        signal = {"kind": "weak", "label": "弱信号", "reasons": ["主峰幅度不足"]}
        with case.sessions.begin() as db:
            db.add(Task(id="example", name="合成样本", config_json={}, status="completed"))
            db.flush()
            db.add_all([Individual(task_id="example", gen_index=i, ind_index=1, score=float(i),
                                   params_json={"x": .25}, metrics_json=metrics)
                        for i, metrics in enumerate(({"功率": 1.25}, {"功率": 2., "功率_signal": signal}), 1)])
        response = case.client.get("/api/tasks/example/export")
        self.assertEqual(response.status_code, 200)
        book = load_workbook(BytesIO(response.content), data_only=True, read_only=True)
        self.addCleanup(book.close)
        headers, old, new = list(book["CST_Opt_Data"].values)
        self.assertEqual([key for key in headers if key.startswith("指标_")], ["指标_功率"])
        self.assertEqual([r[headers.index("指标_功率")] for r in (old, new)], [1.25, 2.])
        col = headers.index("诊断_功率")
        self.assertIsNone(old[col])
        self.assertEqual(json.loads(new[col]), signal)
        self.assertIn("主峰幅度不足", new[col])
        self.assertEqual(case.rows("example")[1]["metrics_json"]["功率_signal"], signal)

    def test_start_api_rejects_noninteger_and_out_of_range_verify_before_task_creation(self):
        case = self.fixture()
        for bad in (True, False, -1, 1.9, 13, "2", None):
            with self.subTest(value=bad):
                case.options["reuse"] = {"enabled": True, "verify": bad}
                result = case.client.post("/api/start_optimization", json=case.payload)
                self.assertEqual(result.status_code, 422, result.text)
                self.assertIn("复验", result.text)
        self.assertEqual(case.request("GET", "tasks"), [])
        case.solver.assert_not_called()
        case.environment.open_project.assert_not_called()
        for good in (0, 12):
            case.options["reuse"] = {"enabled": True, "verify": good}
            task = case.request("POST", "start_optimization", json=case.payload)["task_id"]
            with case.sessions() as db:
                saved = db.get(Task, task).config_json
                self.assertEqual(saved["algo"]["bo"]["reuse"]["verify"], good)

    def with_history(self, grid=False):
        case = self.fixture()
        if grid:
            case.payload["paramsList"][0].update(max=.04, val=.02)
            case.options["parameterDecimals"] = 2
        cfg = {**deepcopy(case.payload), "projectRevision": project_revision(case.source)}
        with case.sessions.begin() as db:
            db.add(Task(id="old", name="旧判定", cst_path=str(case.source),
                        config_json=cfg, status="completed"))
            db.flush()
            # 老写入端没有 _bo.feasible，实际标记在 Individual.is_valid。
            for i, x in enumerate((.02, 0., .04) if grid else (.5, .13, .87), 1):
                db.add(Individual(task_id="old", gen_index=i, ind_index=1,
                                  params_json={"x": x}, is_valid=False,
                                  metrics_json={"cost": 10 + i, "_bo": {"phase": "search",
                                                "status": "infeasible", "constraints": {}}}))
        case.options["reuse"] = {"enabled": True, "verify": 4}
        return case

    def test_effective_plan_and_previous_result_survive_stop_resume_and_append(self):
        case = self.with_history()
        case.existing_results()  # 已核对结果树的任务，仍按旧顺序先执行复验。
        case.solver.side_effect = [{"cost": 2.}, {"cost": 3.}, InterruptedError("synthetic stop")]
        task = case.start(expected=5)
        restored = case.request("GET", f"get_task_data/{task}")
        self.assertEqual(restored["total_gen"], 5)
        config = restored["config_json"]
        plan = config["bo_reuse_plan"]
        self.assertEqual((plan["budget"]["verify"], plan["budget"]["verify_used"],
                          plan["budget"]["total"], config["bo_total_calls"]), (4, 2, 5, 5))
        self.assertEqual(len(plan["dropped"]), 1)
        self.assertEqual(sum(p["reverify"] for p in plan["candidates"]), 2)
        with case.sessions() as db:
            self.assertEqual(db.get(Task, task).status, "stopped")
            state = db.get(Checkpoint, task).state_json["bo_state"]
            self.assertEqual(state["reuse"]["budget"], plan["budget"])
        before = case.rows(task)
        for row in before[:2]:
            reuse = row["metrics_json"]["_bo"]["reuse"]
            self.assertEqual(reuse["source"], "old")
            self.assertIs(reuse["previous"]["feasible"], False)
            self.assertTrue(row["is_valid"])
        self.assertEqual({r["metrics_json"]["_bo"]["reuse"]["source_index"] for r in before[:2]}, {2, 3})
        case.solver.side_effect = None
        case.request("POST", f"resume_optimization/{task}")
        info = case.request("GET", f"extend_optimization/{task}")
        self.assertEqual((info["extendable"], info["total"]), (True, 5), info)
        response = case.request("POST", f"extend_optimization/{task}", json={"extra": 1})
        self.assertEqual((response["total"], response["new_total"]), (5, 6))
        after = case.rows(task)
        self.assertEqual(after[:len(before)], before)
        self.assertEqual([r["metrics_json"]["_bo"]["phase"] for r in after],
                         ["reuse", "reuse", "baseline", "sensitivity", "search", "search"])
        summary = json.loads((case.archive / task / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual((summary["budget"], summary["completed"], summary["reuse"]["budget"]["total"]),
                         (6, 6, 6))
        self.assertEqual(summary["reuse"]["verify"], plan["verify"])
        self.assertEqual(case.solver.call_count, 6)

    def test_append_counts_already_executed_reverification_from_legacy_checkpoint(self):
        case = self.with_history()
        task = case.start(expected=5)
        with case.sessions.begin() as db:
            old = db.get(Task, task)
            cfg = deepcopy(old.config_json)
            cfg.pop("bo_reuse_plan")
            cfg["bo_total_calls"] = 3
            old.config_json = cfg
            ckpt = db.get(Checkpoint, task)
            envelope = deepcopy(ckpt.state_json)
            envelope["bo_state"]["reuse"].pop("frozen")
            ckpt.state_json = envelope
        before = case.rows(task)
        self.assertEqual(len(before), 5)
        info = case.request("GET", f"extend_optimization/{task}")
        self.assertEqual((info["extendable"], info["total"]), (True, 5), info)
        result = case.request("POST", f"extend_optimization/{task}", json={"extra": 1})
        self.assertEqual((result["total"], result["new_total"]), (5, 6))
        self.assertEqual(case.solver.call_count, 6)
        self.assertEqual(case.rows(task)[:5], before)

    def test_append_does_not_silently_drop_reverified_points_to_fit_the_grid(self):
        case = self.with_history(grid=True)
        task = case.start(expected=5)
        before = case.rows(task)
        self.assertEqual(sorted(row["params_json"]["x"] for row in before), [0., .01, .02, .03, .04])
        with case.sessions() as db:
            config = db.get(Task, task).config_json
            snapshot = db.get(Checkpoint, task).state_json
        reply = case.client.post(f"/api/extend_optimization/{task}", json={"extra": 1})
        self.assertEqual(reply.status_code, 422, reply.text)
        self.assertIn("参数组合", reply.text)
        self.assertEqual(case.solver.call_count, 5)
        self.assertEqual(case.rows(task), before)
        with case.sessions() as db:
            self.assertEqual(db.get(Task, task).config_json, config)
            self.assertEqual(db.get(Checkpoint, task).state_json, snapshot)

    def test_warm_suggestions_cannot_repeat_reverification_or_shorten_frozen_opening(self):
        case = self.fixture(history.ReusePlanTests)
        cfg = history.current_config(reuse={"verify": 4})
        policy = ColdBO(cfg)
        policy.adopt_reuse(task_reuse.plan(policy, factory=case.sessions))
        cfg["bo_reuse_plan"] = policy.reuse_report
        original = policy.initial
        for x in (policy.reuse_points[0]["x"], original[2]["x"]):
            with self.subTest(x=x):
                active = ColdBO(deepcopy(cfg))
                self.assertEqual(active.initial, original)
                task_bo.apply_warm_points(active, active.new_state(), [x])
                self.assertFalse(active.warm_points)
                points = [p["x"] for p in active.reuse_points + active.initial]
                self.assertEqual(len(points), len(original) + 1)
                self.assertEqual(len({active._point_key(v) for v in points}), len(points))
                self.assertEqual(active.max_calls, active.reuse_report["budget"]["total"])
        # 一次复验后，基准点实际是第 2 点，首个建议点是第 3 点。
        state = policy.new_state()
        reading = {"功率": 1., "功率_fluc_rel": .01, "频率": 5.8, "频率_side_ratio": 0.}
        policy.observe(state, policy.propose(state), reading, 1.)
        baseline = policy.observe(state, policy.propose(state), reading, 1.)
        self.assertIn("第 2 次仿真", task_bo.llm_hooks.baseline_context_text(policy, baseline))
        task_bo.apply_warm_points(policy, state, [[.7]])
        proposal = {"designs": [{"params": policy.physical([.7])}]}
        _, index, details = task_bo.llm_hooks.warm_start_explanation(policy, proposal, policy.initial)
        self.assertEqual((index, details["designs"][0]["point_index"]), (3, 3))

    def test_reverification_does_not_change_direction_or_last_search_step(self):
        config = history.current_config(trust={"challengers": True}, physics={"quota": {"every": 3, "count": 1}})
        config["paramsList"].append(history.variable("d", low=1, base=2, high=3))
        policy = ColdBO(config)
        data = {"功率_fluc_rel": .01, "频率": 5.8, "频率_side_ratio": 0.}
        for prefix in (0, 2):
            with self.subTest(prefix=prefix):
                state = policy.new_state()
                for i in range(prefix):
                    point = policy._point([i / 10, .5], "reuse", "历史复验", origin="reuse")
                    policy.observe(state, point, {**data, "功率": 3.}, 1.)
                for point in policy.initial:
                    improves = point.get("pair") and point["x"][0] > .5
                    policy.observe(state, point, {**data, "功率": 2. if improves else 1.}, 1.)
                with patch.object(policy, "_sensitivities", return_value=(np.zeros(2), set())):
                    directions = policy._directions(state["records"])
                self.assertEqual([d.tolist() for d in directions], [[1., 1.]])
                for i in range(2):
                    point = policy._point([.8 + i / 10, .5], "search", "选点")
                    policy.observe(state, point, {**data, "功率": 1.}, 1.)
                state["failures"] = policy.challenger["stall"]
                self.assertEqual(policy.quota_step(state), 1)
                self.assertTrue(policy.jump_wanted(state))
                policy.observe(state, policy._point([.95, .5], "search", "选点"), {**data, "功率": 1.}, 1.)
                self.assertIsNone(policy.quota_step(state))
                self.assertFalse(policy.jump_wanted(state))

    def test_frequency_center_change_reassesses_same_path_and_preserves_old_verdict(self):
        case = self.fixture(history.ReusePlanTests)
        config = history.current_config(tol=.05)
        config["targetsList"][1]["target_val"] = 5.79
        with case.sessions.begin() as db:
            old = db.query(Individual).filter_by(task_id="old", gen_index=6).one()
            raw = deepcopy(old.metrics_json)
            raw["_bo"].pop("feasible")
            raw.update({"频率": 5.8, "频率_side_ratio": 0.})
            old.metrics_json = raw
            old.is_valid = True
            wave = db.query(history.Waveform).filter_by(individual_id=old.id).one()
            wave.waves_json = {"频率_curve": {"x": [5.7, 5.8, 5.83, 5.87, 5.95], "y": [0, 1, 0, .9, 0]}}
        report = task_reuse.plan(ColdBO(config), factory=case.sessions)
        found = [row for row in report["candidates"] if row["source_index"] == 6]
        self.assertEqual(len(found), 1, report["excluded"])
        item, = found
        self.assertEqual(item["metrics"]["频率_side_ratio"], .9)
        self.assertEqual(item["objective"], 1.05)
        self.assertIs(item["previous"]["feasible"], True)
        self.assertIs(item["feasible"], False)
        with case.sessions() as db:
            old = db.query(Individual).filter_by(task_id="old", gen_index=6).one()
            self.assertEqual(old.metrics_json["频率_side_ratio"], 0.)

    def test_thinned_preview_cannot_substitute_for_a_complete_spectrum(self):
        x = np.linspace(5.6, 6., 8001)
        y = np.zeros_like(x)
        kept = np.linspace(0, len(x) - 1, 3998, dtype=int)
        main = kept[len(kept) // 2]
        other = next(i for i in range(5399, 5405) if i not in kept)
        y[main], y[other] = 1., .9
        curve = evaluator._preview(x, y)
        self.assertNotIn(.9, curve["y"])
        self.assertLess(len(curve["x"]), 4000)
        saved = task_bo._curve_data({"频率_curve": curve})
        legacy = {"频率_curve": {k: curve[k] for k in ("x", "y")}}
        for payload in (saved, legacy):
            data = {"功率": 1., "频率": float(x[main]), "频率_side_ratio": 0.,
                    "频率_signal": {"kind": "oscillating"}}
            notes = task_reuse.update_band(ColdBO(history.current_config()), history.old_config(), data, payload)
            self.assertTrue(notes)
            self.assertNotIn("频率_side_ratio", data)
            self.assertNotIn("频率_signal", data)
            self.assertEqual(data["功率"], 1.)

    def test_fft_band_reassessment_uses_interpolated_peak_at_closed_edge(self):
        old, new = history.old_config(), history.current_config()
        for cfg in (old, new):
            cfg["targetsList"][1]["extractMethod"] = "time_fft"
        # 插值后的主峰在 5.85，原 FFT 格点 5.86 在带外。
        curve = {"频率_curve": {"x": [5.64, 5.75, 5.86, 5.97, 6.08], "y": [0, .1, 1, .05, 0]}}
        data = {"频率": 5.85, "频率_side_ratio": 1.}
        self.assertFalse(task_reuse.update_band(ColdBO(new), old, data, curve))
        self.assertEqual(data["频率_side_ratio"], 0.)
        self.assertEqual(data["频率_signal"]["peaks"]["main"], 5.85)
        self.assertIs(data["频率_signal"]["peaks"]["in_band"], True)

    def test_incomplete_spectrum_retains_independent_ambiguity_but_drops_old_band_flags(self):
        policy = ColdBO(history.current_config())
        data = {"频率": 5.8, "频率_side_ratio": .9,
                "频率_signal": {"kind": "anomalous_peak", "peaks": {"ambiguous": True, "masked": True}}}
        self.assertTrue(task_reuse.update_band(policy, history.old_config(), data, {}))
        self.assertNotIn("频率_side_ratio", data)
        self.assertTrue(data["频率_signal"]["peaks"]["ambiguous"])
        self.assertNotIn("masked", data["频率_signal"]["peaks"])
        state = policy.new_state()
        policy.observe(state, policy._point([.25], "reuse", "复验"), data, 1.)
        self.assertEqual(policy._frequency_rows(state["records"]), [])

    def test_missing_revision_on_both_sides_cannot_prove_project_identity(self):
        previous, current = history.old_config(), history.current_config()
        previous.pop("projectRevision")
        current.pop("projectRevision")
        causes = task_reuse.setup_causes(previous, ColdBO(current))
        self.assertTrue(any(reason == "project" and "摘要" in note for reason, note in causes), causes)
