"""报告汇总索引的定向用例：分母重算、核对项与链接检查。

全部走合成夹具，不读原库、不跑求解器；真实交付目录存在时再跑一遍实物核对。
"""
import csv
import io
import json
from contextlib import redirect_stdout
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.bo_replay import report_index

DECISION_COLUMNS = ["task", "point", "version", "hit_grid", "hit_loose", "recorded_in_pool", "note"]
SUMMARY_COLUMNS = ["task", "point", "version", "hit_grid", "hit_loose", "recorded_in_pool"]


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False)


def write_decisions(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=DECISION_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in DECISION_COLUMNS})


def search_summary(rows, tasks, **extra):
    """按明细行现算汇总，模拟 search_report.totals 的口径。"""
    totals = {
        "trajectories": tasks, "points": len(rows) * 2, "measured": len(rows) * 2,
        "scored": len(rows), "feasible": 1, "budget_total": 10, "censored": 0, "no_feasible": 0,
        "decisions": {"rows": len(rows), "usable": len(rows), "attributable": len(rows),
                      "record_hit_grid": sum(int(row["hit_grid"]) for row in rows),
                      "record_hit_loose": sum(int(row["hit_loose"]) for row in rows),
                      "recorded_in_pool": sum(int(row["recorded_in_pool"]) for row in rows),
                      "pool_rows": len(rows)},
        "pairs": {"rows": 2, "matched": 1},
        "perturbations": {"single": 1, "joint": 1, "joint_other": 0},
        "switch_table": {"rows": 2, "changed": 1},
        "leak": {"rows": 1, "identical": 1},
        "unit_invariance": {"passed": 1, "total": 1},
        "rescore": {"points": len(rows) * 2, "feasible_agree": len(rows) * 2,
                    "objective_agree": len(rows) * 2, "status_agree": len(rows) * 2},
    }
    totals.update(extra.pop("totals", {}))
    payload = {"totals": totals, "version_comparison": extra.get("version_comparison", {}),
               "reconstruction": extra.get("reconstruction", {})}
    return payload


def decision_row(task, point, version, **overrides):
    row = {"task": task, "point": str(point), "version": version,
           "hit_grid": "0", "hit_loose": "0", "recorded_in_pool": "0", "note": ""}
    row.update({key: str(value) for key, value in overrides.items()})
    return row


class SyntheticDeliveryTests(unittest.TestCase):
    """在临时目录里搭一份最小交付，验索引本身的算法。"""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="bo_report_index_")
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.delivery = self.root / "docs" / "bo_replay"

    def write_delivery(self, *, main_rows, extra_rows, tasks=2, gp=True, state=True,
                       reports=True, broken_link=False, missing=()):
        write_decisions(self.delivery / "out_search" / "search_decisions.csv", main_rows)
        write_decisions(self.delivery / "out_search_versions" / "search_decisions.csv", extra_rows)
        main_payload = search_summary(main_rows, tasks)
        totals = main_payload["totals"]
        if "out_search/search_summary.json" not in missing:
            write_json(self.delivery / "out_search" / "search_summary.json", main_payload)
        if "out_search_versions/search_summary.json" not in missing:
            write_json(self.delivery / "out_search_versions" / "search_summary.json",
                       search_summary(extra_rows, tasks))
        if gp:
            write_json(self.delivery / "out_gp" / "gp_evidence.json", {
                "history": {"tasks": 3, "points": 9, "positions": 4, "models": 6, "scored": 4,
                            "covered": 2, "switch_rows": 2, "window_rows": 1},
                "fixtures": {"tasks": 1, "points": 2, "positions": 2, "models": 3, "scored": 2,
                             "covered": 1, "switch_rows": 0, "window_rows": 0},
                "history_batches": {
                    "before_run5": {"tasks": 3, "points": 9, "positions": 4, "models": 6,
                                    "scored": 4, "switch_rows": 2, "window_rows": 1},
                },
            })
        if state:
            write_json(self.delivery / "out_state" / "state_evidence.json", {
                "seed": 7,
                "history": {"denominators": {"observations": 8, "candidates": 6, "excluded": 2},
                            "causes": {"duplicate": 1, "failed": 1}, "reuse_rate": 0.75},
                "continuation": [{"engine": "point", "label": "合成", "equal_records": 3,
                                  "same_fields": {"x": 3, "objective": 3},
                                  "oneshot": {"records": 4}, "split": {"records": 4}}],
            })
        write_json(self.delivery / "out" / "summary.json",
                   {"group_by": "task", "inputs": [{}], "totals": {"attempts": 4, "measured": 3, "feasible": 1}})
        for name in ("out_archives_projects", "out_fixture", "out_fixture_db"):
            write_json(self.delivery / name / "summary.json", {"inputs": [], "totals": {}})
        write_json(self.delivery / "out_archives" / "summary.json",
                   {"group_by": "task", "inputs": [{}, {}],
                    "totals": {"attempts": totals["points"], "measured": totals["measured"],
                               "feasible": totals["feasible"], "budget": totals["budget_total"]}})
        self.archives_totals = totals
        write_json(self.delivery / "base_freeze.json",
                   {"pre_p0": "a" * 40, "p0": "b" * 40,
                    "files": [{"path": "engine/bo_cold.py", "state": "p0"},
                              {"path": "engine/task_bo.py", "state": "p0"}]})
        if reports:
            for name in report_index.REPORTS:
                path = self.delivery / name
                path.parent.mkdir(parents=True, exist_ok=True)
                text = "引用 45 个位置、3,052 点与 266/288 的口径。"
                if broken_link and name == "README.md":
                    text += "\n[缺料](out_nobody/summary.json)\n"
                path.write_text(text, encoding="utf-8")

    def test_union_positions_and_overlap_are_recomputed(self):
        main_rows = [decision_row("t1", 1, version) for version in ("pre_p0", "p0", "worktree")]
        main_rows += [decision_row("t1", 2, version) for version in ("pre_p0", "p0", "worktree")]
        extra_rows = [decision_row("t1", 2, version, note="补查") for version in ("pre_p0", "p0", "worktree")]
        extra_rows += [decision_row("t2", 5, version) for version in ("pre_p0", "p0", "worktree")]
        self.write_delivery(main_rows=main_rows, extra_rows=extra_rows)
        index = report_index.build(self.root)
        merged = index["decisions"]
        self.assertEqual(merged["batches"]["out_search/search_decisions.csv"]["positions"], 2)
        self.assertEqual(merged["batches"]["out_search_versions/search_decisions.csv"]["positions"], 2)
        self.assertEqual(merged["overlap_positions"], 1)
        self.assertEqual(merged["overlap_rows"], 3)
        self.assertEqual(merged["union_positions"], 3)
        self.assertEqual(merged["union_tasks"], 2)
        self.assertFalse(merged["overlap_identical"])  # 补查那三行带了 note

    def test_identical_overlap_rows_pass_and_differing_fail(self):
        rows = [decision_row("t1", 1, version) for version in ("pre_p0", "p0", "worktree")]
        self.write_delivery(main_rows=rows, extra_rows=list(rows))
        index = report_index.build(self.root)
        self.assertTrue(index["decisions"]["overlap_identical"])
        self.assertEqual(index["summary"]["failed"], 0)
        by_name = {row["name"]: row for row in index["checks"]}
        self.assertTrue(by_name["重叠部分逐列相同"]["ok"])
        self.assertEqual(by_name["两批去重后的位置数＝主批＋补查－重叠"]["actual"], 1)

    def test_summary_numbers_are_checked_against_the_detail_rows(self):
        rows = [decision_row("t1", 1, "pre_p0", hit_grid="1", recorded_in_pool="1")]
        payload = search_summary(rows, 1)
        payload["totals"]["decisions"]["rows"] = 99  # 故意写错
        self.write_delivery(main_rows=rows, extra_rows=[])
        write_json(self.delivery / "out_search" / "search_summary.json", payload)
        index = report_index.build(self.root)
        by_name = {row["name"]: row for row in index["checks"]}
        failed = by_name["主批决策行数＝明细行数"]
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["actual"], 99)
        self.assertEqual(failed["expected"], 1)

    def test_gp_batch_sums_and_state_ratio_are_recomputed(self):
        self.write_delivery(main_rows=[decision_row("t1", 1, "p0")], extra_rows=[])
        gp_path = self.delivery / "out_gp" / "gp_evidence.json"
        payload = json.loads(gp_path.read_text(encoding="utf-8"))
        payload["history"]["points"] = 10  # 两批之和是 9
        write_json(gp_path, payload)
        state_path = self.delivery / "out_state" / "state_evidence.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["history"]["reuse_rate"] = 0.5  # 实为 6/8
        write_json(state_path, state)
        index = report_index.build(self.root)
        by_name = {row["name"]: row for row in index["checks"]}
        self.assertFalse(by_name["GP 历史points＝各批之和"]["ok"])
        self.assertFalse(by_name["复用候选比例＝候选/观测"]["ok"])
        self.assertTrue(by_name["复用排除数＝重复＋失败"]["ok"])

    def test_continuation_compares_design_vector_with_the_recorded_count(self):
        self.write_delivery(main_rows=[decision_row("t1", 1, "p0")], extra_rows=[])
        path = self.delivery / "out_state" / "state_evidence.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["continuation"][0]["same_fields"]["x"] = 2
        write_json(path, state)
        index = report_index.build(self.root)
        by_name = {row["name"]: row for row in index["checks"]}
        case = by_name["追加对照「合成」逐位置一致数＝设计向量一致数"]
        self.assertFalse(case["ok"])
        self.assertEqual((case["actual"], case["expected"]), (2, 3))

    def check_index(self, expected, fragment):
        result = io.StringIO()
        with redirect_stdout(result):
            code = report_index.main(["--root", str(self.root), "--check"])
        self.assertEqual(code, expected, result.getvalue())
        self.assertIn(fragment, result.getvalue())

    def test_check_compares_source_hashes_and_individual_checks(self):
        rows = [decision_row("t1", 1, "p0")]
        self.write_delivery(main_rows=rows, extra_rows=rows)
        target = self.delivery / "report_index.json"
        index = report_index.build(self.root)
        write_json(target, index)
        self.check_index(0, "全部通过")
        index["checks"][0]["actual"] = 999
        write_json(target, index)
        self.check_index(1, index["checks"][0]["name"])
        write_json(target, report_index.build(self.root))
        path = self.delivery / "out" / "summary.json"
        path.write_bytes(path.read_bytes() + b" ")
        self.check_index(1, "out/summary.json")

    def test_matching_failed_index_and_broken_link_are_not_success(self):
        rows = [decision_row("t1", 1, "p0")]
        self.write_delivery(main_rows=rows, extra_rows=rows, broken_link=True)
        target = self.delivery / "report_index.json"
        write_json(target, report_index.build(self.root))
        self.check_index(1, "断链")
        self.write_delivery(main_rows=rows, extra_rows=[dict(rows[0], note="不一致")])
        write_json(target, report_index.build(self.root))
        self.check_index(1, "重叠部分逐列相同")

    def test_missing_source_is_recorded_and_check_rejects_partial_index(self):
        self.write_delivery(main_rows=[decision_row("t1", 1, "p0")], extra_rows=[],
                           gp=False, state=False, missing=("out_search/search_summary.json",))
        index = report_index.build(self.root)
        self.assertIn("out_gp/gp_evidence.json", index["missing_sources"])
        self.assertIn("out_search/search_summary.json", index["missing_sources"])
        self.assertIn("out_state/state_evidence.json", index["missing_sources"])
        self.assertEqual(index["summary"]["failed"], 0)
        write_json(self.delivery / "report_index.json", index)
        self.check_index(2, "out_state/state_evidence.json")

    def test_broken_links_are_listed(self):
        self.write_delivery(main_rows=[decision_row("t1", 1, "p0")], extra_rows=[], broken_link=True)
        index = report_index.build(self.root)
        self.assertEqual(index["links"]["broken"], ["README.md → out_nobody/summary.json"])
        self.assertGreater(index["links"]["checked"], 0)

    def test_replay_and_freeze_numbers_are_carried_through(self):
        self.write_delivery(main_rows=[decision_row("t1", 1, "p0")], extra_rows=[])
        index = report_index.build(self.root)
        denominators = index["denominators"]
        self.assertEqual(denominators["freeze"]["files"], {"p0": 2})
        self.assertEqual(denominators["replay"]["out_archives/summary.json"]["totals"]["attempts"],
                         self.archives_totals["points"])
        by_name = {row["name"]: row for row in index["checks"]}
        self.assertTrue(by_name["存档回放：可行点不多于有读数的点"]["ok"])
        self.assertTrue(by_name["搜索回放与轨迹回放的点数一致"]["ok"])
        self.assertTrue(by_name["搜索回放与轨迹回放的预算一致"]["ok"])

    def test_seed_shapes_are_counted_without_task_ids(self):
        """主批 38 条存档里，种子有档案出处的与假定的分开数，索引里不留任务号。"""
        reconstruction = {
            "sim_aaa": {"reconstruction": {"assumed": {"seed": 7, "seed_archived": False}}},
            "sim_bbb": {"reconstruction": {"assumed": {"seed": 21, "seed_archived": True}}},
            "sim_ccc": {"reconstruction": {"assumed": {"seed": 7, "seed_archived": False}}},
        }
        rows = [decision_row("sim_aaa", 1, "p0")]
        self.write_delivery(main_rows=rows, extra_rows=[], tasks=3)
        write_json(self.delivery / "out_search" / "search_summary.json",
                   search_summary(rows, 3, reconstruction=reconstruction))
        index = report_index.build(self.root)
        seeds = index["denominators"]["search_main"]["reconstruction_seeds"]
        self.assertEqual(seeds, {"7/assumed": 2, "21/archived": 1})
        self.assertNotIn("sim_aaa", json.dumps(index["denominators"], ensure_ascii=False))


class StagedCopyTests(unittest.TestCase):
    """统一入口的隔离副本要带得上本目录的证据，否则索引用例在 check_project 里会整片跳过。"""

    def test_stage_copies_the_delivery_evidence(self):
        from tools import check_project
        with tempfile.TemporaryDirectory(prefix="bo_stage_") as folder:
            check_project.stage(Path(folder))
            staged = Path(folder)
            for name in ("tools/bo_replay/report_index.py",
                         "docs/bo_replay/UNIFIED_REPORT.md",
                         "docs/bo_replay/report_index.json",
                         "docs/bo_replay/out_gp/gp_evidence.json",
                         "docs/bo_replay/out_state/state_evidence.json",
                         "docs/bo_replay/out_search/search_decisions.csv",
                         "docs/bo_replay/out_search_versions/search_summary.json",
                         "docs/bo_replay/out_archives/summary.json"):
                self.assertTrue((staged / name).is_file(), "隔离副本缺 %s" % name)
            index = report_index.build(staged)
            self.assertEqual(index["summary"]["failed"], 0)
            self.assertEqual(index["decisions"]["union_positions"], 45)


class DeliveredTreeTests(unittest.TestCase):
    """交付目录齐全时，用实物再核一遍统一报告引用的分母。"""

    @classmethod
    def setUpClass(cls):
        cls.index = report_index.build(ROOT)

    def require_delivery(self):
        self.assertEqual(self.index["missing_sources"], [])

    def test_first_event_and_limits_of_archive_evidence(self):
        main = self.index["denominators"]["search_main"]
        event = main["first_event"]
        self.assertEqual((event["observed"], event["censored"], event["stopped_without_event"]), (27, 11, 5))
        self.assertEqual((len(event["attempts"]), len(event["effective"])), (27, 27))
        self.assertEqual((main["leak_label_matches"], main["strict_checked"], main["leak_identical"]),
                         (8, 0, None))
        self.assertEqual((main["decision_final_pool_rows"], main["repair_comparisons"]), (0, 0))
        switches = main["switch_evidence"]
        self.assertEqual((switches["constructed"], switches["labels_present"], switches["evaluable_pairs"]),
                         (110, 88, 0))

    def test_every_check_passes_on_the_delivery(self):
        self.require_delivery()
        self.assertEqual(self.index["summary"]["failed"], 0)
        self.assertEqual(self.index["summary"]["broken_links"], 0)

    def test_decision_denominators_match_the_two_reports(self):
        self.require_delivery()
        merged = self.index["decisions"]
        main = merged["batches"]["out_search/search_decisions.csv"]
        extra = merged["batches"]["out_search_versions/search_decisions.csv"]
        self.assertEqual((main["tasks"], main["positions"], main["rows"]), (4, 22, 66))
        self.assertEqual((extra["tasks"], extra["positions"], extra["rows"]), (2, 27, 81))
        self.assertEqual((merged["union_tasks"], merged["union_positions"]), (5, 45))
        self.assertEqual((merged["overlap_positions"], merged["overlap_rows"]), (4, 12))
        self.assertTrue(merged["overlap_identical"])
        self.assertEqual((main["hit_grid"], main["hit_loose"], main["recorded_in_pool"]), (0, 0, 0))
        self.assertEqual(extra["recorded_in_pool"], 3)

    def test_gp_and_state_denominators(self):
        self.require_delivery()
        denominators = self.index["denominators"]
        gp = denominators["gp"]
        self.assertEqual((gp["history"]["tasks"], gp["history"]["points"], gp["history"]["positions"]),
                         (42, 3052, 255))
        self.assertEqual((gp["fixtures"]["tasks"], gp["fixtures"]["points"]), (7, 29))
        state = denominators["state"]["history"]["denominators"]
        self.assertEqual((state["observations"], state["candidates"], state["excluded"]), (288, 266, 22))

    def test_replay_totals_are_the_documented_ones(self):
        self.require_delivery()
        denominators = self.index["denominators"]["replay"]
        self.assertEqual(denominators["out_archives/summary.json"]["totals"]["attempts"], 1523)
        self.assertEqual(denominators["out_archives/summary.json"]["totals"]["budget"], 1758)
        self.assertEqual(denominators["out/summary.json"]["totals"]["first_feasible"], 29)
        self.assertEqual(denominators["out_fixture/summary.json"]["totals"]["attempts"], 11)

    def test_main_batch_seeds_are_assumed_for_every_decision_task(self):
        self.require_delivery()
        seeds = self.index["denominators"]["search_main"]["reconstruction_seeds"]
        self.assertEqual(sum(seeds.values()), 38)
        self.assertEqual(seeds["7/assumed"], 26)
        self.assertEqual(sum(count for name, count in seeds.items() if name.endswith("/database_hint")), 12)
        versions = self.index["denominators"]["search_versions"]["reconstruction_seeds"]
        self.assertEqual(versions, {"7/assumed": 2})


def load_tests(loader, standard_tests, pattern):
    # Real experiment reports are local research data. A source checkout only
    # ships the synthetic fixtures. A partial local delivery still fails loudly.
    if (ROOT / "docs" / "bo_replay").exists():
        return standard_tests
    return loader.loadTestsFromTestCase(SyntheticDeliveryTests)


if __name__ == "__main__":
    unittest.main()
