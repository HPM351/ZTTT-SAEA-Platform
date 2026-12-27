"""离线回放工具的小夹具回归：只用 tools/bo_replay/fixtures 与临时库，不碰真实数据。

覆盖交接点名的六种情形：缺字段、重复设计、单位换算、未来数据（无泄漏）、仿真失败，
外加只读库的 WAL、分组格式和三个版本的标识。
"""
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.bo_replay import fixture_db, freeze_base, replay, trajectory as tr, versions

FIXTURES = Path(freeze_base.__file__).resolve().parent / "fixtures" / "mini_bo_runs"


def fixture_trajectories(task: str | None = None, dedupe_scope: str = "task") -> list[dict]:
    """三个合成任务，跑完去重与前缀派生列。"""
    trajectories = tr.load_archive_root(FIXTURES, task)
    replay.prepare(trajectories, scope=dedupe_scope)
    return trajectories


def points_of(trajectories, task: str) -> list[dict]:
    return [point for traj in trajectories if traj["task"] == task for point in traj["points"]]


class FixtureTrajectoryTests(unittest.TestCase):
    def test_attempts_and_successful_evaluations_are_counted_apart(self):
        counts = replay.totals(fixture_trajectories())
        self.assertEqual(counts["attempts"], 11)            # 提交过的点数
        self.assertEqual(counts["measured"], 8)             # 取到读数的点数
        self.assertEqual(counts["scored"], 8)
        self.assertEqual(counts["feasible"], 2)
        self.assertEqual((counts["solve_error"], counts["interrupted"], counts["unavailable"]), (1, 1, 1))
        self.assertEqual(counts["seconds_total"], 120.0)    # A 49 + B 41 + C 30，缺 seconds 记 0
        self.assertEqual(counts["first_feasible"], 2)       # 各任务里最早的那个可行点号
        self.assertFalse(counts["no_feasible"])
        self.assertEqual(counts["budget"], 54)              # 6 + 2 + 46

    def test_missing_fields_stay_missing_and_do_not_break_the_prefix_columns(self):
        points = points_of(fixture_trajectories(), "sim_fixture_a")
        self.assertIsNone(points[4]["label"])               # 第 5 点没有选点来源
        self.assertIsNone(points[4]["seconds"])             # 也没有评估耗时
        self.assertFalse(points[4]["measured"])             # 缺测不算成功评估
        self.assertEqual(points[4]["cumulative_seconds"], 36.0)
        other = points_of(fixture_trajectories(), "sim_fixture_c")
        self.assertIsNone(other[2]["seconds"])
        self.assertEqual(other[1]["cumulative_seconds"], 30.0)
        self.assertEqual(other[2]["cumulative_seconds"], 30.0)   # 缺字段不让累计变错

    def test_solver_failure_and_interruption_are_not_duplicate_designs(self):
        trajectories = fixture_trajectories()
        failed = points_of(trajectories, "sim_fixture_a")[3]
        self.assertEqual((failed["status"], failed["failure_kind"]), ("solve_error", "license"))
        self.assertIsNone(failed["duplicate_of"])           # 失败后重算同一设计不算重复
        stopped = points_of(trajectories, "sim_fixture_c")
        self.assertEqual(stopped[1]["status"], "interrupted")
        self.assertIsNone(stopped[1]["duplicate_of"])       # 中断点与第 3 点同设计也不判重
        self.assertEqual(points_of(trajectories, "sim_fixture_a")[2]["duplicate_of"], "sim_fixture_a#2")

    def test_direction_prefix_ignores_confirmation_and_future_extrema(self):
        traj = fixture_trajectories()[0]
        rows = traj["points"]
        for p, score in zip(rows, (3, 1, 9)):
            p.update(feasible=True, objective=score, phase="search")
        rows[1]["phase"] = "confirmation"
        traj["config"] = {"targetsList": [{"name": traj["objective"], "mode": "minimize"}]}
        replay.prepare([traj])
        self.assertEqual([p["best_so_far"] for p in rows[:4]], [None, 3, 3, 3])
        self.assertEqual(rows[2]["observed_best_so_far"], 1)
        traj.update(config=None, objective_mode=None, best_feasible={"objective": 3})
        replay.prepare([traj])
        self.assertTrue(all(p["best_so_far"] is None for p in rows))

    def test_design_identity_needs_same_revision_names_units_fixed_values_and_coord_space(self):
        def sample(task, name="a", revision="r", fixed=1, unit="mm"):
            return tr.trajectory_from(task, {"source": "p.cst", "projectRevision": revision,
                "variable_names": [name], "parameter_units": {name: unit},
                "records": [{"status": "feasible", "metrics": {"x": 1}, "x": [1.0],
                             "_params": {name: 1, "fixed": fixed}}]}, origin="archive")
        group = [sample("a"), sample("b", "b"), sample("c", revision="r2"), sample("d", fixed=2),
                 sample("e", unit="m"), sample("f", revision=None), sample("g", revision=None),
                 sample("h"), sample("i")]
        group[-1]["points"][0].update(variables={}, _parameters={})
        self.assertEqual(tr.dedupe_trajectories(group, scope="project"), 1)
        self.assertEqual(group[-2]["points"][0]["duplicate_of"], "a#1")
        self.assertIsNone(group[-1]["points"][0]["duplicate_of"])

    def test_units_for_absolute_fluctuation_and_dimension_conflicts(self):
        self.assertEqual(tr.to_canonical(1, "功率 (GW)_fluc_abs"), (1000, "MW"))
        self.assertEqual(tr.to_canonical(.42, "效率 (1)"), (42, "%"))
        self.assertEqual(tr.to_canonical(1, "功率 (GHz)"), (None, None))
        traj = fixture_trajectories()[0]
        traj["points"][0]["_metrics"]["功率 (GHz)"] = 1
        row = tr.unit_report([traj])[traj["task"]]["功率 (GHz)"]
        self.assertFalse(row["converted"])
        self.assertIn("冲突", row["issue"])

    def test_scope_decides_which_repeats_count(self):
        self.assertEqual(tr.dedupe_trajectories(fixture_trajectories(), scope="task"), 1)
        self.assertEqual(tr.dedupe_trajectories(fixture_trajectories(), scope="project"), 3)
        self.assertEqual(tr.dedupe_trajectories(fixture_trajectories(), scope="all"), 3)
        self.assertEqual(points_of(fixture_trajectories(dedupe_scope="project"), "sim_fixture_b")[0]
                         ["duplicate_of"], "sim_fixture_a#1")
        self.assertEqual(points_of(fixture_trajectories(dedupe_scope="project"), "sim_fixture_b")[1]
                         ["duplicate_of"], "sim_fixture_a#6")

    def test_no_feasible_point_is_reported_as_such(self):
        counts = tr.accounting(points_of(fixture_trajectories(), "sim_fixture_c"))
        self.assertIsNone(counts["first_feasible"])
        self.assertTrue(counts["no_feasible"])
        self.assertEqual(counts["feasible"], 0)

    def test_units_convert_to_one_column_and_undeclared_units_are_flagged(self):
        trajectories = fixture_trajectories()
        points = {traj["task"]: traj["points"] for traj in trajectories}
        self.assertEqual(points["sim_fixture_a"][0]["objective_canonical"], 300.0)
        self.assertEqual(points["sim_fixture_b"][0]["objective_canonical"], 300.0)   # 0.3 GW
        self.assertEqual(points["sim_fixture_b"][0]["objective_canonical_unit"], "MW")
        self.assertEqual(points["sim_fixture_c"][0]["objective_canonical"], 12.0)    # 效率没写单位
        self.assertIsNone(points["sim_fixture_c"][0]["objective_canonical_unit"])
        self.assertEqual(tr.to_canonical(1e3, "功率 (kW)"), (1.0, "MW"))
        self.assertEqual(tr.to_canonical(2.5, "频率 (GHz)"), (2.5, "GHz"))
        self.assertEqual(tr.metric_unit("频率 (GHz)_side_ratio"), None)
        self.assertEqual(tr.canonical_unit("功率 (GW)_fluc_abs"), "MW")
        self.assertIsNone(tr.canonical_unit("频率 (GHz)_side_ratio"))
        self.assertEqual(tr.unit_report(trajectories)["sim_fixture_b"]["功率 (GW)"],
                         {"declared": "GW", "family": "power", "canonical": "MW", "converted": True})
        self.assertFalse(tr.unit_report(trajectories)["sim_fixture_c"]["效率"]["converted"])

    def test_grouping_reports_one_row_per_group_with_the_same_columns(self):
        trajectories = fixture_trajectories()
        rows = {row["group"]: row for row in tr.groups(trajectories, "project")}
        self.assertEqual(sorted(rows), ["F:/fixture/aco_fr.cst", "F:/fixture/cband_10_cavity.cst"])
        wide = rows["F:/fixture/cband_10_cavity.cst"]
        self.assertEqual(wide["tasks"], "sim_fixture_a;sim_fixture_b")
        self.assertEqual(wide["attempts"], 8)
        designs = {row["group"]: row for row in tr.groups(trajectories, "design")}
        self.assertEqual(len(designs), 5)                   # 五个不同的设计，跨任务合并
        repeated = next(row for key, row in designs.items() if "('a', '', 2.0)" in key and "('b', '', 1.5)" in key)
        self.assertEqual((repeated["attempts"], repeated["duplicates"]), (2, 1))
        self.assertEqual(repeated["group_by"], "design")
        self.assertTrue(all(list(row) == list(tr.GROUP_COLUMNS) for row in designs.values()))
        self.assertEqual({row["group"] for row in tr.groups(trajectories, "time")}, {"unknown"})


class ReadOnlyDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="bo_replay_test_"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.database, self.connection = fixture_db.write_database(self.folder / "fixture.db")
        self.addCleanup(self.connection.close)

    def test_wal_content_is_read_without_touching_the_live_database(self):
        before = {path.name: (path.stat().st_size, path.stat().st_mtime_ns)
                  for path in self.folder.iterdir()}
        trajectories = tr.load_db(self.database)
        self.assertEqual(len(trajectories), 1)
        traj = trajectories[0]
        self.assertIn("WAL", traj["read_note"])
        self.assertEqual([point["point"] for point in traj["points"]], [1, 2, 3, 4, 5])
        self.assertEqual(traj["points"][4]["status"], "interrupted")     # 最后一点只在 WAL 里
        self.assertEqual(traj["variables"], ["a", "b"])                  # 非 opt 的 fixed 不进变量
        self.assertEqual(traj["points"][0]["variables"], {"a": 1.0, "b": 1.0})
        after = {path.name: (path.stat().st_size, path.stat().st_mtime_ns)
                 for path in self.folder.iterdir()}
        self.assertEqual(before, after)                                  # 活库和 WAL 都没被改写

    def test_snapshot_digest_includes_committed_wal_and_ignores_uncommitted(self):
        before = tr.load_db(self.database)[0]
        self.assertIn("sqlite-query", before["digest_method"])
        self.connection.execute("UPDATE tasks SET name='更名'")
        self.assertEqual(tr.load_db(self.database)[0]["digest"], before["digest"])
        self.connection.commit()
        with patch.object(tr, "sha256", side_effect=AssertionError("禁止反复读取主库文件")):
            after = tr.load_db(self.database)[0]
        self.assertNotEqual(after["digest"], before["digest"])
        self.assertEqual(after["name"], "更名")
        self.connection.execute("pragma wal_checkpoint(truncate)")
        self.assertEqual(tr.load_db(self.database)[0]["digest"], after["digest"])

    def test_failures_and_missing_readings_survive_the_database_path(self):
        traj = tr.load_db(self.database)[0]
        points = traj["points"]
        self.assertFalse(points[2]["measured"])                          # 求解失败没有读数
        self.assertEqual(points[2]["failure_kind"], "postprocessing_timeout")
        self.assertIsNone(points[2]["objective"])
        self.assertTrue(points[3]["feasible"])
        replay.prepare([traj], scope="task")
        self.assertEqual(points[3]["is_first_feasible"], 1)
        self.assertEqual(points[3]["measured_before"], 2)     # 第 3 点求解失败，没有读数
        self.assertEqual(traj["objective"], "功率 (MW)")  # 从库的任务配置恢复主目标
        self.assertEqual(points[3]["objective_canonical"], 600.0)

    def test_coordinates_come_from_the_declared_spans(self):
        traj = tr.load_db(self.database)[0]
        coords = tr.normalized_coords(traj["config"], traj["points"][0]["variables"], traj["points"][0])
        self.assertAlmostEqual(coords[0], 0.25)
        self.assertAlmostEqual(coords[1], 1 / 3)


class ReplayCommandTests(unittest.TestCase):
    def run_replay(self, *arguments) -> tuple[Path, dict]:
        folder = Path(tempfile.mkdtemp(prefix="bo_replay_out_"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        with patch.object(sys, "argv", ["replay.py", *arguments, "--out", str(folder)]):
            code = replay.main()
        self.assertEqual(code, 0)
        return folder, json.loads((folder / "summary.json").read_text(encoding="utf-8"))

    def test_fixture_run_writes_points_groups_and_a_versioned_summary(self):
        folder, summary = self.run_replay("--fixture", "--group", "design")
        lines = (folder / "points.csv").read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(lines[0].lstrip("\ufeff").split(","), list(tr.POINT_COLUMNS))
        self.assertEqual(len(lines), 12)                                 # 表头加 11 个点
        groups = (folder / "groups.csv").read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(groups[0].lstrip("\ufeff").split(","), list(tr.GROUP_COLUMNS))
        self.assertEqual(len(groups), 6)                                 # 五个设计一组都不止
        self.assertEqual(list(summary["versions"]), list(versions.ORDER))
        self.assertEqual(summary["versions"]["pre_p0"]["revision"], versions.PRE_P0)
        self.assertTrue(summary["versions"]["worktree"]["available"])
        self.assertEqual(summary["group_by"], "design")
        self.assertEqual(len(summary["inputs"]), 3)
        self.assertTrue(all(len(row["digest"]) == 64 for row in summary["inputs"]))
        self.assertEqual(summary["prepared"]["dedupe_scope"], "task")

    def test_prefix_predictions_ignore_later_points_and_versions_stay_comparable(self):
        # 本机有 Git 对象时比 pre_p0 与 p0；隔离副本里只有活文件，退化成只比 worktree。
        labels = [label for label in versions.ORDER if versions.available(label, ROOT)][:2] \
            or [versions.WORKTREE]
        out, summary = self.run_replay("--fixture-db", "--leak-check", "--compare",
                                       ",".join(labels))
        self.assertTrue(summary["leak_check"]["passed"], summary["leak_check"])
        self.assertGreater(summary["leak_check"]["comparisons"], 0)
        self.assertEqual(summary["compare"]["labels"], labels)
        text = (out / "compare.csv").read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(text[0], "task,point,version,trained_on,predicted")
        self.assertEqual(len(text), 1 + len(labels) * 5)                 # 五个点、每个被比较的版本一行
        self.assertEqual({line.split(",")[2] for line in text[1:]}, set(labels))


class FrozenVersionTests(unittest.TestCase):
    def test_the_frozen_identifiers_point_at_the_documented_objects(self):
        self.assertEqual(versions.PRE_P0, "9aa9ade7c6b32e904c4ce59bee60ab5cf8fda5f6")
        self.assertEqual(versions.P0, "3d800f0716bc7cfdc1eb7befd435f62090702c99")
        self.assertEqual(versions.ORDER, ("pre_p0", "p0", "worktree"))
        self.assertEqual(versions.revision("worktree"), "worktree")
        self.assertTrue(hasattr(versions.bo_module("worktree", ROOT), "ColdBO"))

    def test_the_p0_base_really_carries_the_p0_markers(self):
        text = (ROOT / "engine" / "bo_cold.py").read_text(encoding="utf-8")
        self.assertIn("near_indices", text)                 # 底本确实是 P0，不是 v0.7.5 旧版
        self.assertIn("linked_side_ratios", text)
        if versions.available("p0", ROOT):                  # 本机有 Git 对象时才比旧版
            self.assertIn("near_indices", versions.source("p0", ROOT).decode("utf-8"))
            self.assertNotIn("near_indices", versions.source("pre_p0", ROOT).decode("utf-8"))
            described = versions.describe(ROOT)
            self.assertEqual(described["p0"]["subject"],
                             "On master: ordewell: stashed before an isolated run")

    def test_the_worktree_holds_the_p0_base_file_by_file(self):
        rows = freeze_base.inspect(ROOT)
        self.assertEqual(len(rows), len(freeze_base.P0_FILES) + len(freeze_base.P0_TESTS))
        self.assertEqual({row["path"] for row in rows},
                         set(freeze_base.P0_FILES) | set(freeze_base.P0_TESTS))
        # 底本要么仍是 P0 原件，要么被后续任务改过；不允许缺失，也不允许退回旧版。
        self.assertEqual({row["state"] for row in rows} & {"missing", "pre_p0"}, set())
        self.assertEqual({row["path"] for row in freeze_base.strict(ROOT)},
                         {row["path"] for row in rows if row["state"] != "p0"})


class FrozenManifestTests(unittest.TestCase):
    """冻结清单与四种状态怎么判：期望内容写在测试里，不查 git，也不依赖盘符或本地 stash。"""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="bo_replay_base_"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.sha = freeze_base.git_blob_sha1

    def write(self, path: str, data: bytes) -> None:
        target = self.folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def manifest(self):
        files = {"engine/keep.py": self.sha(b"keep\n"), "engine/edit.py": self.sha(b"p0 edit\n"),
                 "engine/old.py": self.sha(b"keep\n"), "engine/gone.py": self.sha(b"gone\n")}
        previous = {"engine/keep.py": self.sha(b"older\n"), "engine/edit.py": self.sha(b"older\n"),
                    "engine/old.py": self.sha(b"older\n")}
        return files, previous

    def test_the_frozen_manifest_is_the_documented_list(self):
        self.assertEqual(freeze_base.PRE_P0, "9aa9ade7c6b32e904c4ce59bee60ab5cf8fda5f6")
        self.assertEqual(freeze_base.P0, "3d800f0716bc7cfdc1eb7befd435f62090702c99")
        self.assertEqual(len(freeze_base.P0_FILES), 11)
        self.assertEqual(set(freeze_base.P0_FILES), {
            "engine/bo_cold.py", "engine/cst_wrapper.py", "engine/evaluator.py", "engine/task_bo.py",
            "hpm-frontend/src/components/BoStrategyGuide.vue", "hpm-frontend/src/content/platformManual.js",
            "hpm-frontend/src/utils/boPointAnalysis.js", "hpm-frontend/src/views/CstOpt.vue",
            "hpm-frontend/src/views/DataCenter.vue",
            "hpm-frontend/tests/point-analysis-and-rules.test.cjs",
            "hpm-frontend/tests/task-views.test.cjs"})
        self.assertEqual(freeze_base.P0_FILES["engine/bo_cold.py"],
                         "ead129db81e1f0ab0fdceab59ff73c3b2d86859d")
        self.assertEqual(freeze_base.P0_FILES["engine/task_bo.py"],
                         "205f9b271a313da7bea16fda02ce3406d9cb346d")
        self.assertNotIn(".gitignore", freeze_base.P0_FILES)      # 无关内容不在底本里
        self.assertFalse(any(path.startswith("desktop/") for path in freeze_base.P0_FILES))
        self.assertEqual(set(freeze_base.P0_TESTS), {
            "tests/test_bo_first_feasible.py", "tests/test_bo_joint_repair.py",
            "tests/test_bo_solver_retry.py"})
        self.assertEqual(freeze_base.P0_TESTS["tests/test_bo_joint_repair.py"],
                         "b883bcb0684562ddb3227aa15f1ebaffed21619a533b4c3f733acadee97d5004")

    def test_the_four_states_are_told_apart(self):
        files, previous = self.manifest()
        self.write("engine/keep.py", b"keep\r\n")           # 工作树是 CRLF，clean 后与原件相同
        self.write("engine/edit.py", b"p0 edit and more\n")  # 后续任务改过
        self.write("engine/old.py", b"older\n")              # 仍是 P0 之前的旧版
        # engine/gone.py 不写，就是缺失
        rows = {row["path"]: row for row in freeze_base.inspect(self.folder, files, {}, previous)}
        self.assertEqual(rows["engine/keep.py"]["state"], "p0")
        self.assertEqual(rows["engine/edit.py"]["state"], "drifted")
        self.assertEqual(rows["engine/old.py"]["state"], "pre_p0")
        self.assertEqual(rows["engine/gone.py"]["state"], "missing")
        self.assertEqual(rows["engine/gone.py"]["bytes"], 0)
        self.assertEqual({row["path"] for row in freeze_base.strict(self.folder, files, {}, previous)},
                         {"engine/edit.py", "engine/old.py", "engine/gone.py"})

    def test_copy_fills_the_base_and_keeps_later_edits(self):
        files, previous = self.manifest()
        self.write("engine/edit.py", b"p0 edit and more\n")
        blobs = {"engine/keep.py": b"keep\n", "engine/gone.py": b"gone\n", "engine/old.py": b"keep\n"}
        written = freeze_base.copy_base(self.folder, freeze_base.inspect(self.folder, files, {}, previous),
                                        blobs=blobs)
        self.assertEqual(sorted(written), ["engine/gone.py", "engine/keep.py", "engine/old.py"])
        self.assertEqual((self.folder / "engine/gone.py").read_bytes(), b"gone\r\n")
        self.assertEqual((self.folder / "engine/old.py").read_bytes(), b"keep\r\n")
        self.assertEqual((self.folder / "engine/edit.py").read_bytes(), b"p0 edit and more\n")
        rows = {row["path"]: row["state"]
                for row in freeze_base.inspect(self.folder, files, {}, previous)}
        self.assertEqual(rows["engine/edit.py"], "drifted")     # 原件留着，只是被报出来
        self.assertEqual(freeze_base.copy_base(self.folder, freeze_base.inspect(
            self.folder, files, {}, previous), blobs=blobs), [])

    def test_an_untracked_test_is_copied_by_digest_and_refused_when_it_differs(self):
        tests = {"tests/spec.py": hashlib.sha256(b"spec\n").hexdigest()}
        origin = self.folder / "origin"                 # 主目录那一份，与隔离树分开
        rows = freeze_base.inspect(self.folder, {}, tests, {})
        self.assertEqual(rows[0]["state"], "missing")
        with self.assertRaises(SystemExit):            # 不在 Git 对象里，必须给 --from
            freeze_base.copy_base(self.folder, rows)
        for data, raised in ((b"another digest\n", True), (b"spec\r\n", True), (b"spec\n", False)):
            (origin / "tests").mkdir(parents=True, exist_ok=True)
            (origin / "tests" / "spec.py").write_bytes(data)
            pending = freeze_base.inspect(self.folder, {}, tests, {})
            if raised:
                with self.assertRaises(SystemExit):    # 逐字节比摘要，换行符不同也拒绝
                    freeze_base.copy_base(self.folder, pending, source=origin)
                self.assertFalse((self.folder / "tests/spec.py").exists())
            else:
                self.assertEqual(freeze_base.copy_base(self.folder, pending, source=origin),
                                 ["tests/spec.py"])
        self.assertEqual(freeze_base.inspect(self.folder, {}, tests, {})[0]["state"], "p0")


if __name__ == "__main__":
    unittest.main()
