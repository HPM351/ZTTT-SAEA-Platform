"""搜索回放的针对性用例：反解配置、重评分、违反度口径、调频分类、开关与只读库入口。

只跑本文件相关的部分（`python tests/test_bo_search_replay.py`）。
全部使用仓内样例和临时数据库。真实归档抽样只在另行授权的离线评估中执行。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.bo_replay import fixture_db                     # noqa: E402
from tools.bo_replay import replay                         # noqa: E402
from tools.bo_replay import search_report as sr            # noqa: E402
from tools.bo_replay import trajectory as tr               # noqa: E402
from tools.bo_replay import versions                       # noqa: E402

FIXTURES = Path(__file__).resolve().parent.parent / "tools" / "bo_replay" / "fixtures" / "mini_bo_runs"


def fixture_trajectories():
    return tr.load_archive_root(FIXTURES)


class ReconstructionTests(unittest.TestCase):
    """反解出来的配置要能装起策略，且反解与假定分得开。"""

    def test_direction_checks_model_and_does_not_guess_from_confirmations(self):
        rows = [dict(feasible=True, objective=x, phase=phase, origin=origin)
                for x, phase, origin in [(5, "search", "engine"), (3, "search", "engine"),
                                         (9, "search", "reuse"), (12, "confirmation", "engine")]]
        view = {"objective": "p", "best_feasible": {"objective": 9},
                "pre_confirmation_candidate": {"objective": 5}}
        self.assertEqual(sr.objective_mode(view, rows), "maximize")
        view["best_feasible"]["objective"] = 3
        self.assertIsNone(sr.objective_mode(view, rows))
        view["models"] = [{"metric": "p", "kind": "objective", "direction": "minimize"}]
        self.assertEqual(sr.objective_mode(view, rows), "minimize")
        self.assertIsNone(sr.objective_mode({"best_feasible": {"objective": 5}}, rows[:1]))

    def test_search_report_marks_unknown_direction_without_producing_decisions(self):
        traj = fixture_trajectories()[0]
        summary, records, parameters = sr.archive_records(traj)
        summary.pop("objective_mode")
        traj["objective_mode"] = None
        with self.assertRaisesRegex(ValueError, "方向未知"):
            sr.reconstruct(traj, summary, records, parameters)
        from unittest.mock import patch
        with patch.object(sr, "archive_records", return_value=(summary, records, parameters)):
            result = sr.build([traj], ids={traj["project"]: "p"}, decision_tasks=[traj["task"]],
                              decision_steps=1, labels=["worktree"])
        self.assertIn("skipped_reason", result["reconstruction"][traj["task"]])
        self.assertFalse(result["decisions"])

    def test_spans_and_limits_come_from_the_archive(self):
        traj = fixture_trajectories()[0]
        summary, records, parameters = sr.archive_records(traj)
        bo, config, meta = sr.policy(traj, versions.bo_module("worktree"), summary, records, parameters)
        self.assertEqual([entry["name"] for entry in config["paramsList"]], traj["variables"])
        self.assertEqual([(bound.metric, bound.low, bound.high) for bound in bo.limits],
                         [("功率 (MW)", 500.0, float("inf"))])
        self.assertEqual(meta["recovered"]["objective_mode"], "maximize")
        self.assertTrue(meta["counts"]["initial"] >= 1)
        # 认不出来的写明是假定：种子、结果路径、提取方式
        self.assertFalse(meta["assumed"]["seed_archived"])
        self.assertIn("占位串", meta["assumed"]["result_paths"])

    def test_objective_always_gets_a_target(self):
        """有的存档只在约束里列派生项，主目标照样要进 targetsList，否则策略装不起来。"""
        traj = next(item for item in fixture_trajectories() if item["task"] == "sim_fixture_c")
        summary, records, parameters = sr.archive_records(traj)
        bo, _config, _meta = sr.policy(traj, versions.bo_module("worktree"), summary, records, parameters)
        self.assertEqual(bo.objective, "效率")
        self.assertIn("效率", bo.targets)

    def test_budget_is_aligned_with_the_archive(self):
        """预算对齐：预算装得下时 max_calls 与存档预算一致；装不下时写明原因，不假装对齐。"""
        traj = fixture_trajectories()[0]
        summary, records, parameters = sr.archive_records(traj)
        bo, _config, meta = sr.policy(traj, versions.bo_module("worktree"), summary, records, parameters)
        alignment = meta["budget_alignment"]
        self.assertGreaterEqual(alignment["after"]["search"], 1)
        if alignment["aligned"]:
            self.assertEqual(bo.max_calls, int(traj["budget"]))
        else:
            self.assertIn("预算", alignment["reason"])

    def test_budget_alignment_on_a_portable_archive(self):
        """用相同的 12 腔、46 次预算约束检查开局和搜索步数的反推。"""
        traj = {**fixture_trajectories()[0], "budget": 46}
        summary, records, parameters = sr.archive_records(traj)
        bo, _config, meta = sr.policy(traj, versions.bo_module("worktree"), summary, records, parameters,
                                      tube=12)
        self.assertTrue(meta["budget_alignment"]["aligned"], meta["budget_alignment"])
        self.assertEqual(bo.max_calls, int(traj["budget"]))
        self.assertGreaterEqual(meta["budget_alignment"]["after"]["opening"], 1)
        self.assertEqual(bo.search_calls, 46 - len(bo.initial) - bo.confirm_calls)

    def test_cavities_and_band_are_recovered_from_the_project(self):
        info = sr.profile(fixture_trajectories()[0], "P1")
        self.assertEqual(sr.cavity_hint("sample/5.8-12cavity_with cold.cst"), 12)
        self.assertEqual(sr.cavity_hint("sample/cband_10_cavity.cst"), 10)
        self.assertIsNone(sr.cavity_hint("sample/aco_fr.cst"))
        self.assertEqual(info["project_id"], "P1")
        self.assertEqual(info["objective"], "功率 (MW)")
        self.assertEqual(info["cavities"], 10)
        self.assertIn("10腔", sr.tube_label(info))
        self.assertIn(str(info["variable_count"]), sr.tube_label(info))

    def test_strata_group_same_tube_across_projects(self):
        """工程路径不进分层键：同一根管型换了工程路径也落在同一层（任务 3 F2 的口径）。"""
        first = sr.profile(fixture_trajectories()[0], "P1")
        other = sr.profile({**fixture_trajectories()[0], "project": r"elsewhere\cband_10_cavity.cst"},
                           "P2")
        self.assertEqual(first["project_id"], "P1")
        self.assertEqual(other["project_id"], "P2")
        self.assertEqual(sr.stratum_key(first), sr.stratum_key(other))


class PointTests(unittest.TestCase):
    """逐点重评分、违反度与调频分类。"""

    def setUp(self):
        self.trajectories = fixture_trajectories()
        self.traj = self.trajectories[0]
        replay.prepare(self.trajectories)
        self.summary, self.records, self.parameters = sr.archive_records(self.traj)
        self.bo, self.config, self.meta = sr.policy(self.traj, versions.bo_module("worktree"),
                                                    self.summary, self.records, self.parameters)

    def test_rescore_agrees_with_the_archive(self):
        rows, agreement = sr.rescore(self.traj, self.bo, self.records)
        self.assertEqual(len(rows), len(self.records))
        self.assertEqual(agreement["counts"]["objective_agree"], len(rows))
        for row in rows:
            self.assertIn(row["status_rescored"], tr.MEASURED | tr.MISSING | tr.FAILED)

    def test_violation_rows_are_keyed_by_point(self):
        """ranked 是按违反度排的，点号必须按记录对象认，不能按顺序认。"""
        gaps, ranked = sr.violation_rows(self.bo, self.records)
        self.assertTrue(gaps)
        self.assertTrue(set(gaps) <= set(range(1, len(self.records) + 1)))
        # 求解没跑完或读不满的点不进排名（引擎的 _measured 判据）
        measured = {position for position, record in enumerate(self.records, start=1)
                    if record.get("status") in tr.MEASURED}
        self.assertTrue(set(gaps) <= measured)
        for position, row in gaps.items():
            self.assertGreaterEqual(row["gap"], 0.0)
            self.assertIsInstance(row["near_feasible"], bool)
        self.assertEqual(sorted(item.distance for item in ranked), [item.distance for item in ranked])

    def test_single_and_joint_perturbations_are_separated(self):
        gaps, _ = sr.violation_rows(self.bo, self.records)
        rows, matchable = sr.perturbation_rows(self.traj, self.bo, self.records, gaps)
        kinds = {row["kind"] for row in rows}
        self.assertTrue(kinds <= {"single", "joint", "joint_other"})
        self.assertIn("counts", matchable)
        self.assertIn("shared_variables", matchable)
        for row in rows:
            if row["kind"] == "single":
                self.assertEqual(len(row["variables"]), 1)
            else:
                self.assertEqual(len(row["variables"]), 2)

    def test_replicates_and_confirmations_are_counted_separately(self):
        gaps, _ = sr.violation_rows(self.bo, self.records)
        _rows, _matchable = sr.perturbation_rows(self.traj, self.bo, self.records, gaps)
        report = sr.replicate_rows(self.traj, self.records, self.traj["points"])
        self.assertIn("replicate_measurements", report["counts"])
        self.assertIn("confirmation_repeats", report["counts"])
        for item in report["replicates"]:
            self.assertIn("relative", item)

    def test_unit_invariance_holds(self):
        """等价量纲换算：判定不变、预测按同一系数缩放。"""
        report = sr.unit_invariance(self.traj, versions.bo_module("worktree"), self.config,
                                    self.records, self.traj["points"])
        if report["passed"] is None:
            self.assertIn("note", report)
            return
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["verdicts_disagree"], 0)
        self.assertLess(report["prediction"]["relative_difference"], 1e-9)

    def test_decision_positions_cover_the_head_and_the_first_feasible_step(self):
        positions = sr.decision_positions(self.records, 1)
        search = [index for index, record in enumerate(self.records, start=1)
                  if record.get("phase") == "search"]
        self.assertTrue(set(search[:2]) <= set(positions))
        first = next((index for index, record in enumerate(self.records, start=1)
                      if record.get("feasible")), None)
        if first is not None and first + 1 <= len(self.records):
            self.assertIn(first + 1, positions)
        self.assertTrue(set(positions) <= set(range(1, len(self.records) + 1)))


class ReadOnlyLibraryTests(unittest.TestCase):
    """库的只读约定：不创建、不写原库、尊重 WAL、清理临时副本。"""

    def setUp(self):
        import tempfile
        holder = tempfile.TemporaryDirectory(prefix="bo_search_test_")
        self.addCleanup(holder.cleanup)
        self.holder = Path(holder.name)
        self.path, _connection = fixture_db.write_database(self.holder / "library.db")
        self.connection = _connection
        self.addCleanup(self.connection.close)
        sr._LIBRARY.clear()

    def tearDown(self):
        sr.close_library()
        sr._LIBRARY.clear()

    def test_missing_library_is_not_created(self):
        absent = self.holder / "nope.db"
        self.assertIsNone(sr.library(absent))
        self.assertIsNone(sr.read_only(absent))
        self.assertEqual(sr.db_rows(absent, "tasks"), [])
        self.assertFalse(absent.exists())
        self.assertIsNone(sr.library(None))
        self.assertEqual(sr.task_names(None), {})

    def test_reuse_switch_uses_only_the_supplied_history_and_pairs_real_choices(self):
        cfg = deepcopy(fixture_db.CONFIG)
        cfg["projectRevision"] = "fixture-r1"
        cfg["algo"]["nGen"] = 20
        self.connection.execute("update tasks set config_json=?", (json.dumps(cfg),))
        self.connection.commit()
        module = versions.bo_module("worktree")
        bo = module.ColdBO(cfg)
        records = [{**point, "index": i, "metrics": {"功率 (MW)": 350 + i},
                    "status": "feasible", "feasible": True, "objective": 350 + i}
                   for i, point in enumerate(bo.initial, 1)]
        positions = [len(records) + 1]
        args = ({"task": "target"}, {"project_id": "P1", "tube": "test"}, module, cfg,
                records, positions, sr.switch_baseline(bo, records, positions), None)
        with patch.object(sr, "SWITCHES", [("reuse.enabled", "复用")]):
            missing = sr.switch_rows(*args)
            pair = sr.switch_rows(*args, history_factory=sr.library(self.path)["session"])
        self.assertTrue(all(not row["evaluable"] and row["decision_changed"] is None for row in missing))
        self.assertEqual(pair[0]["reuse_candidates"], 0)
        self.assertGreater(pair[1]["reuse_candidates"], 0)
        self.assertEqual([r["triggered"] for r in pair], [0, 1])
        self.assertEqual([r["evaluable"] for r in pair], [1, 1], pair)
        self.assertEqual([r["seed"] for r in pair], [4, 4])
        self.assertTrue(all(len(row["decision_coordinates"]) == 1 for row in pair))
        self.assertEqual(pair[0]["decision_changed"], any(
            pair[0][key] != pair[1][key] for key in ("decision_labels", "decision_coordinates")))
        self.assertIn(pair[0]["decision_changed"], (0, 1))
        self.assertEqual(pair[0]["decision_changed"], pair[1]["decision_changed"])

    def test_database_reconstructs_stored_attempts_and_disabled_score(self):
        cfg = deepcopy(fixture_db.CONFIG)
        cfg["projectRevision"] = "fixture-r1"
        cfg["targetsList"][0]["constraints"] = {"enable": True, "max_fluc": 10}
        db = self.connection
        db.execute("update tasks set config_json=?", (json.dumps(cfg),))
        for index in (1, 2, 4):
            data = json.loads(db.execute("select metrics_json from individuals where gen_index=?",
                                         (index,)).fetchone()[0])
            for key in ("objective", "feasible", "index"):
                data["_bo"].pop(key)
            data["功率 (MW)_fluc_rel"] = 0.25 if index == 2 else 0.02
            if index == 4:
                data["_bo"].update(phase="reuse", reuse={"source": "prior", "source_index": 9})
            db.execute("update individuals set metrics_json=? where gen_index=?", (json.dumps(data), index))
        db.commit()
        traj = tr.load_db(self.path)[0]
        self.assertEqual(traj["project_revision"], "fixture-r1")
        self.assertEqual(tr.first_feasible(traj["points"]), 4)
        self.assertEqual([p["objective"] for p in traj["points"]], [300, None, None, 600, None])
        self.assertEqual(traj["points"][3]["reuse_index"], 9)
        self.assertEqual(traj["points"][3]["reuse_source"], "prior")
        self.assertEqual(traj["points"][3]["coord"], [0.75, 2/3])
        summary = {"projectRevision": "fixture-r1", "variable_names": ["a", "b"],
                   "records": [{"index": i, "x": [a/4, b/3], "feasible": feasible,
                                "objective": None if i == 2 else reading}
                               for i, a, b, reading, feasible in fixture_db.READINGS]}
        archive = tr.trajectory_from("anon", summary, origin="archive")
        for field in ("coord", "feasible", "objective", "scored"):
            self.assertEqual([p[field] for p in traj["points"]], [p[field] for p in archive["points"]])
        self.assertEqual(traj["version"], archive["version"])

    def test_two_individuals_in_a_generation_keep_different_coordinates(self):
        db = self.connection
        db.execute("update individuals set gen_index=1, ind_index=2 where gen_index=2")
        db.execute("update individuals set is_valid=0")
        db.commit()
        rows = tr.load_db(self.path)[0]["points"]
        self.assertIsNone(tr.first_feasible(rows))
        self.assertEqual([(r["stored_index"], r["individual"]) for r in rows[:2]], [(1, 1), (1, 2)])
        self.assertEqual([r["variables"]["a"] for r in rows[:2]], [1, 2])
        self.assertEqual(rows[1]["coord"], [0.5, 0.5])

    def test_wal_contents_reach_the_read_only_copy(self):
        """带未 checkpoint 的 WAL：只读备份要看得见 WAL 里的行。"""
        writer = sqlite3.connect(self.path)
        writer.execute("insert into tasks (id, name, status, created_at, config_json) "
                       "values ('wal_task', 'WAL 任务', 'completed', '2026-01-01', '{}')")
        writer.commit()                      # 不 checkpoint，内容留在 -wal 里
        self.assertTrue(Path(str(self.path) + "-wal").is_file())
        rows = sr.db_rows(self.path, "tasks")
        self.assertIn("wal_task", {row["id"] for row in rows})
        writer.close()

    def test_orm_only_touches_the_copy(self):
        """历史重判用的 ORM 绑在副本上：原库文件的字节数不变，副本里查得到同一批任务。"""
        before = Path(self.path).stat().st_size
        expected = len(sr.db_rows(self.path, "tasks"))
        entry = sr.library(self.path)
        self.assertIsNotNone(entry)
        self.assertNotEqual(entry["path"], str(self.path))
        session = entry["session"]()
        try:
            self.assertEqual(session.query(database.Task).count(), expected)
        finally:
            session.close()
        self.assertEqual(Path(self.path).stat().st_size, before)
        self.assertEqual(sr.library(self.path)["path"], entry["path"])   # 只备一份

    def test_close_removes_only_its_own_copies(self):
        entry = sr.library(self.path)
        holder = Path(entry["holder"])
        self.assertTrue(holder.is_dir())
        sr.close_library()
        self.assertFalse(holder.exists())
        self.assertTrue(Path(self.path).is_file())
        self.assertTrue(sr._LIBRARY == {})


class DecisionEvidenceTests(unittest.TestCase):
    def test_stopped_after_event_is_not_censored(self):
        traj = {**fixture_trajectories()[0], "status": "stopped"}
        result = sr.trajectory_summary(traj, traj["points"])
        self.assertFalse(result["censored"])
        self.assertIsNone(result["censor_kind"])
        self.assertEqual((result["attempts_to_first_feasible"], result["effective_to_first_feasible"]), (6, 4))
        self.assertEqual(sr.trajectory_summary(traj, traj["points"][:2])["censor_kind"], "stopped")

    def test_prefix_identity_checks_coordinates_and_configuration_source(self):
        class Policy:
            def __init__(self, config):
                self.config = config

            def new_state(self):
                return {"records": []}

            def propose(self, state):
                return {"label": "覆盖", "x": [next(predictions)]}

            def observe(self, state, proposal, readings, seconds):
                state["records"].append({"index": len(state["records"]) + 1})

        config = {"seed": 11}
        records = [{"phase": "baseline"}, {"phase": "search"}, {"phase": "search", "x": [0.9]}]
        args = ({"task": "sample"}, {"project_id": "P1", "tube": "T"}, Policy(config))
        predictions = iter([0.2, 0.6])
        rows, verdict = sr.leak_rows(*args, records, {2}, "worktree", fixed_config=config)
        self.assertFalse(verdict["passed"])
        self.assertEqual(rows[0]["same_label"], 1)
        self.assertAlmostEqual(rows[0]["distance"], 0.4)
        self.assertEqual(rows[0]["prefix_indices"], [1])
        predictions = iter([0.2] * 6)
        strict, verdict = sr.leak_rows(*args, records, {2}, "worktree", fixed_config=config)
        shortened, _ = sr.leak_rows(*args, records[:2], {2}, "worktree", fixed_config=config)
        self.assertEqual(strict, shortened)
        self.assertTrue(verdict["passed"])
        self.assertIsNone(sr.leak_rows(*args, records, {2}, "worktree")[1]["passed"])

    def test_lock_projection_changes_actual_pool_and_band_bypasses_it(self):
        class Policy:
            def _point_key(self, x):
                return tuple(x)

            def _candidate_pool(self, state, center):
                return [[0.2]], ["覆盖"], set()

            def _lock_pool(self, pool):
                return [[0.5]]

            def _physics_adjustment(self, pool, ready):
                return [0]

            def propose(self, state):
                if state.get("forced"):
                    return {"x": [0.5], "phase": "search", "band": {"kind": "pullIn"}}
                pool, _, _ = self._candidate_pool(state, center=[0.6])
                final = self._lock_pool(pool)
                self._physics_adjustment(final, True)
                return {"x": final[0], "phase": "search"}

        for key, expected in ((0.2, (1, 0)), (0.5, (0, 1))):
            row = {}
            sr._observe_proposal(Policy(), {}, [key], row)
            self.assertTrue(row["challenger_center"])
            self.assertEqual((row["recorded_in_pool"], row["recorded_in_final_pool"]), expected)
        sr._observe_proposal(Policy(), {"forced": True}, [0.5], row)
        self.assertIsNone(row["recorded_in_final_pool"])
        self.assertEqual(row["pool_scope"], "bypass")

    def test_repair_requires_source_and_opposite_directions(self):
        policy = SimpleNamespace(frequency="f", limits=[SimpleNamespace(metric="f", low=5.7, high=5.9)])
        base = {"index": 1, "phase": "baseline", "status": "infeasible", "x": [0.5, 0.5], "metrics": {"f": 5.5}}
        step = {**base, "phase": "search", "band": {"kind": "pullIn", "from": 1}, "metrics": {"f": 5.8}}
        data = [base, {**step, "index": 2, "x": [0.6, 0.5], "phase": "confirmation"},
                {**step, "index": 3, "x": [0.6, 0.6]}, {**step, "index": 4, "x": [0.8, 0.6]}]
        info = {"task": "anon", "variables": ["a", "b"], "budget": 6}
        rows, stats = sr.perturbation_rows(info, policy, data, {})
        self.assertEqual((len(rows), stats["both_directions"], stats["matched_comparisons"]), (2, 0, 0))
        data.extend([{**step, "index": 5, "x": [0.3, 0.4]}, {**step, "index": 6, "x": [0.6, 0.5]}])
        rows, stats = sr.perturbation_rows(info, policy, data, {})
        self.assertEqual((stats["both_directions"], stats["matched_comparisons"]), (1, 2))
        self.assertEqual(rows[0]["task"], "anon")
        self.assertAlmostEqual(rows[0]["before_offset"], 0.3)
        self.assertEqual(stats["entered_band"], 4)

    def test_strict_json_and_anonymous_project_groups(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.json"
            secret = str(Path(tmp) / "private.cst")
            versions.write_reference(path, {"limits": [-float("inf"), float("inf")],
                                             "inputs": [{"project": secret}], "group_by": "project",
                                             "group": secret})
            data = json.loads(path.read_text("utf8"), parse_constant=self.fail)
            self.assertNotIn("private.cst", str(data))
            self.assertEqual(data["inputs"][0]["project"], data["group"])
            self.assertEqual(versions.reference(path)["limits"], [-float("inf"), float("inf")])
            with self.assertRaises(ValueError):
                versions.write_reference(path, {"invalid": float("nan")})


import database                                     # noqa: E402  （放在用例里，避免导入即建引擎）

if __name__ == "__main__":
    unittest.main()
