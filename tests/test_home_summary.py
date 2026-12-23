"""首页的两块数据和 CST 探针（engine/home_summary.py、/api/health）：最近几天的任务、这根管子的纪录、在线的判定。"""
import os
import sys
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import main  # noqa: E402
from database import Base, Generation, Individual, Task  # noqa: E402
from engine import home_summary  # noqa: E402

TUBE = r"F:\models\5.8-12cavity_with cold.cst"
OTHER = r"F:\models\C_260515.cst"


def bo_config(objective="功率 (GW)"):
    return {"algo": {"type": "BO-COLD", "nGen": 10, "bo": {}}, "bo_total_calls": 13,
            "targetsList": [{"name": "效率 (%)", "path": "eff", "mode": "maximize"},
                            {"name": objective, "path": "p", "mode": "maximize"},
                            {"name": "频率 (GHz)", "path": "f", "mode": "target", "target_val": 5.8, "tolerance": 0.1}]}


def add_task(db, task_id, name, days_ago, tube=TUBE, config=None, kind="opt", status="completed"):
    task = Task(id=task_id, name=name, cst_path=tube, config_json=config, status=status,
                created_at=datetime.now() - timedelta(days=days_ago))
    db.add(task)
    return task


def add_point(db, task_id, index, efficiency, power, frequency, feasible=True, power_name="功率 (GW)"):
    db.add(Individual(task_id=task_id, gen_index=index, ind_index=1, params_json={},
                      score=power if feasible and isinstance(power, (int, float)) else None,
                      metrics_json={"效率 (%)": efficiency, power_name: power, "频率 (GHz)": frequency},
                      is_valid=feasible))


def memory_session(test):
    """一个独立的内存任务库，表结构是真的。"""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    test.addCleanup(engine.dispose)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.session = memory_session(self)
        with self.session.begin() as db:
            add_task(db, "sim_new", "最近的", 0.2)
            add_task(db, "sim_week", "一周内", 5)
            add_task(db, "sim_old1", "上个月 1", 20)
            add_task(db, "sim_old2", "上个月 2", 30)
            add_task(db, "sweep_1", "扫参", 1, kind="sweep", config={"paramsList": [{"name": "a", "isSweep": True, "points": 4}]})
            add_task(db, "nn_1", "在线学习", 2, kind="nn", config={"algo": {"type": "SAEA-GA", "nGen": 8}})
            add_task(db, "sim_hidden", "归档的", 0.1, status="archived_logs")
            db.add(Generation(task_id="sim_new", gen_index=7, best_score=1.5, best_metrics_json={}))
            db.add(Generation(task_id="sim_old1", gen_index=30, best_score=0.5, best_metrics_json={}))
            db.add(Generation(task_id="nn_1", gen_index=3, best_score=9.0, best_metrics_json={}))
            db.add(Individual(task_id="sweep_1", gen_index=0, ind_index=6, params_json={}, metrics_json={}))


class RecentTasksTests(Sandbox):
    def test_weekly_list_groups_queries_for_104_tasks(self):
        with self.session.begin() as db:
            for i in range(100):
                add_task(db, f"sim_bulk_{i}", "test", 1)
                db.add(Generation(task_id=f"sim_bulk_{i}", gen_index=i + 1, best_score=i))
        with self.session() as db:
            statements = []
            def counted(*args):
                statements.append(args[2])
            engine = db.get_bind()
            event.listen(engine, "after_cursor_execute", counted)
            try:
                result = home_summary.recent_tasks(db, days=7, limit=0)
            finally:
                event.remove(engine, "after_cursor_execute", counted)
            self.assertEqual(result["total"], 104)
            rows = {r["id"]: r for r in result["tasks"]}
            self.assertEqual(rows["sim_bulk_99"]["currentGen"], 100)
            self.assertLessEqual(len(statements), 5)

    def test_without_a_window_it_is_still_the_latest_five(self):
        result = home_summary.recent_tasks(self.session())
        self.assertEqual([t["id"] for t in result["tasks"]], ["sim_new", "sweep_1", "nn_1", "sim_week", "sim_old1"])
        self.assertEqual((result["total"], result["days"], result["fallback"]), (5, 0, False))
        self.assertEqual(result["tasks"][0]["currentGen"], 7)
        self.assertEqual(result["tasks"][0]["bestEff"], "Score: 1.50e+00")
        # 混合 BO 已跑完：总量就是已完成的点数
        self.assertEqual(result["tasks"][0]["totalGen"], 50)
        sweep = result["tasks"][1]
        self.assertEqual((sweep["type"], sweep["currentGen"], sweep["totalGen"], sweep["bestEff"]), ("sweep", 6, 4, "--"))
        self.assertEqual(home_summary.recent_tasks(self.session(), "sweep")["tasks"][0]["id"], "sweep_1")

    def test_a_window_gives_every_task_in_it_with_the_real_total(self):
        result = home_summary.recent_tasks(self.session(), days=7, limit=0)
        self.assertEqual([t["id"] for t in result["tasks"]], ["sim_new", "sweep_1", "nn_1", "sim_week"])
        self.assertEqual((result["total"], result["fallback"]), (4, False))       # 归档的不算

    def test_an_empty_window_falls_back_to_the_latest_five_and_says_so(self):
        session = memory_session(self)
        with session.begin() as db:
            for k, days in enumerate((12, 13, 14, 15, 16, 17)):
                add_task(db, f"sim_old{k}", f"半个月前 {k}", days)
        result = home_summary.recent_tasks(session(), days=7, limit=0)
        self.assertEqual(result["fallback"], True)
        self.assertEqual([t["id"] for t in result["tasks"]], [f"sim_old{k}" for k in range(5)])
        # 窗口里有任务、只是条数设了上限：不算退回
        self.assertEqual(home_summary.recent_tasks(self.session(), days=7, limit=1)["fallback"], False)

    def test_total_of_a_cold_bo_run_follows_what_the_backend_recorded(self):
        # 还在跑的混合 BO：总量是启动时记下的总点数；别的算法是配置里的代数
        with self.session.begin() as db:
            add_task(db, "sim_bo", "混合 BO", 0, status="running",
                     config={"algo": {"type": "BO-COLD", "nGen": 10}, "bo_total_calls": 13})
            db.add(Generation(task_id="sim_bo", gen_index=4, best_score=1.0))
        row = home_summary.recent_tasks(self.session())["tasks"][0]
        self.assertEqual((row["totalGen"], row["currentGen"], row["bestEff"]), (13, 4, "Score: 1.00e+00"))

    def test_objective_skips_unmeasured_target_and_supports_archives_without_paths(self):
        cfg = {"algo": {"type": "BO-COLD"}, "targetsList": [
            {"name": "效率", "path": " ", "mode": "maximize"},
            {"name": "cost", "path": "value", "mode": "minimize"}]}
        self.assertEqual(home_summary.bo_objective(cfg), ("cost", True))
        for target in cfg["targetsList"]:
            del target["path"]
        self.assertEqual(home_summary.bo_objective(cfg), ("效率", False))

    def test_a_cold_bo_row_says_which_objective_the_number_is(self):
        # 混合 BO 的最高分不是综合分，是最优可行点的主目标：行里带上是哪个目标、是不是最小化（最小化目标库里记的是相反数）。
        # 取法同引擎：指定了就用它，没指定先找效率、再取第一个最大/最小化目标
        with self.session.begin() as db:
            chosen = bo_config()
            chosen["algo"]["bo"] = {"objective": "功率 (GW)"}
            add_task(db, "sim_bo", "指定了功率", 0, config=chosen)
            add_task(db, "sim_bo2", "没指定", 0, config=bo_config())
            add_task(db, "sim_bo3", "最小化目标", 0, config={"algo": {"type": "BO-COLD", "nGen": 10, "bo": {"objective": "频率偏差 (GHz)"}},
                                                             "targetsList": [{"name": "频率偏差 (GHz)", "mode": "minimize"}]})
            db.add(Generation(task_id="sim_bo", gen_index=4, best_score=2.25))
        rows = {t["id"]: t for t in home_summary.recent_tasks(self.session())["tasks"]}
        self.assertEqual((rows["sim_bo"]["objective"], rows["sim_bo"]["objectiveMinimize"], rows["sim_bo"]["bestEff"]),
                         ("功率 (GW)", False, "Score: 2.25e+00"))           # the string itself is left as it was
        self.assertEqual((rows["sim_bo2"]["objective"], rows["sim_bo2"]["objectiveMinimize"]), ("效率 (%)", False))
        self.assertEqual((rows["sim_bo3"]["objective"], rows["sim_bo3"]["objectiveMinimize"]), ("频率偏差 (GHz)", True))
        self.assertEqual((rows["sim_new"]["objective"], rows["sim_new"]["objectiveMinimize"]), (None, False))   # another algorithm: a score


class TubeRecordTests(unittest.TestCase):
    def setUp(self):
        self.session = memory_session(self)

    def test_the_record_of_the_tube_of_the_latest_task(self):
        with self.session.begin() as db:
            first = add_task(db, "sim_a", "三臂 A", 9, config=bo_config())
            second = add_task(db, "sim_b", "接力 C", 3, config=bo_config())
            add_task(db, "sim_ga", "遗传算法对照", 5, tube=TUBE,
                     config={"algo": {"type": "SAEA-GA", "nGen": 15}, "targetsList": bo_config()["targetsList"]})
            add_task(db, "sim_other", "别的管子", 1, tube=OTHER, config=bo_config())
            # 盘符大小写不同，也是同一个工程文件
            add_task(db, "sim_same", "同一个工程的另一种写法", 0.5, tube=TUBE.replace("F:", "f:"), config=bo_config())
            add_point(db, "sim_a", 3, 40.0, 1.6, 5.81)
            add_point(db, "sim_a", 5, 44.0, 1.98, 5.79)
            add_point(db, "sim_a", 6, 70.0, 2.9, 5.60, feasible=False)          # 效率更高，但没达标
            add_point(db, "sim_b", 2, 39.0, 2.06, 5.80)
            add_point(db, "sim_b", 4, 52.25, 1.975, 5.812)
            add_point(db, "sim_ga", 1, 80.0, 3.5, 5.8)                          # 遗传算法的点不算
            add_point(db, "sim_other", 1, 55.8, 0.9, 2.54)
            add_point(db, "sim_same", 1, 10.0, "坏数据", 5.8)
        result = home_summary.tube_records(self.session())
        self.assertEqual((result["tube"], result["tasks"], result["points"]), ("5.8-12cavity_with cold.cst", 3, 5))
        efficiency, power = result["records"]
        self.assertEqual((efficiency["kind"], efficiency["label"], efficiency["unit"], efficiency["value"]),
                         ("efficiency", "效率", "%", 52.25))
        self.assertEqual((efficiency["task_id"], efficiency["task_name"], efficiency["index"]), ("sim_b", "接力 C", 4))
        self.assertEqual({k: (v["label"], v["unit"], v["value"]) for k, v in efficiency["with"].items()},
                         {"power": ("功率", "GW", 1.975), "frequency": ("频率", "GHz", 5.812)})
        self.assertEqual((power["kind"], power["value"], power["task_id"]), ("power", 2.06, "sim_b"))

    def test_convert_explicit_units_and_keep_winners_own_companion_units(self):
        with self.session.begin() as db:
            for name, days, metric, power, efficiency in [
                ("old", 3, "功率 (MW)", 1200, 40), ("new", 2, "功率 (GW)", 1, 50),
                ("raw", 1, "Power", 2000, 42),
            ]:
                add_task(db, name, name, days, config=bo_config(metric))
                add_point(db, name, 1, efficiency, power, 2, power_name=metric)
        with self.session() as db:
            records = home_summary.tube_records(db)["records"]
        self.assertEqual([(r["task_id"], r["value"], r["unit"]) for r in records if r["kind"] == "power"],
                         [("raw", 2000, ""), ("old", 1200, "MW")])
        self.assertEqual(records[0]["with"]["power"], {"unit": "GW", "label": "功率", "value": 1})

    def test_declared_units_compare_ratios_and_percentages_but_keep_recorded_values(self):
        from engine.chat_context import task_summary
        with self.session.begin() as db:
            for days, eff_unit, out_unit, efficiency, power in [
                (1, "%", "MW", 41, 1250), (0, "1", "GW", .52, .95),
            ]:
                cfg = bo_config()
                cfg["targetsList"] = [
                    {"name": "R (port 1)", "path": "p", "mode": "maximize", "quantity": "power",
                     "sourceUnit": "W", "outputUnit": out_unit, "multiplier": 1e-9 if out_unit == "GW" else 1e-6},
                    {"name": "eta1", "path": "e", "mode": "maximize", "quantity": "efficiency",
                     "sourceUnit": "1", "outputUnit": eff_unit, "multiplier": 1 if eff_unit == "1" else 100},
                    {"name": "center", "path": "f", "mode": "target", "quantity": "frequency",
                     "extractMethod": "freq_peak", "sourceUnit": "GHz", "outputUnit": "MHz",
                     "sourceFrequencyUnit": "GHz", "target_val": 2330, "tolerance": 10, "multiplier": 1000}]
                tid = f"sim_{days}"
                add_task(db, tid, tid, days, config=cfg)
                db.add(Individual(task_id=tid, gen_index=1, ind_index=1, params_json={}, is_valid=True,
                                  metrics_json={"eta1": efficiency, "R (port 1)": power, "center": 2328,
                                                "_bo": {"status": "feasible"}}))
        with self.session() as db:
            eff, pw = home_summary.tube_records(db)["records"]
            chat = task_summary(db, db.get(Task, "sim_0"), 1)
        self.assertEqual((eff["label"], eff["value"], eff["unit"]), ("eta1", .52, "比值"))
        self.assertEqual((pw["label"], pw["value"], pw["unit"]), ("R (port 1)", 1250, "MW"))
        self.assertEqual(eff["with"]["power"]["unit"], "GW")
        self.assertEqual(eff["with"]["frequency"]["unit"], "MHz")
        self.assertEqual(chat["最佳点"]["主目标"], "eta1")
        self.assertEqual(chat["最佳点"]["效率"], .52)
        self.assertEqual(chat["频率目标"], "2330 ± 10 MHz")
        self.assertEqual(chat["指标单位"], {"主目标": "1", "效率": "1", "频率": "MHz", "功率": "GW"})

    def test_quantity_prevents_legacy_label_fallback_or_ambiguous_sweep_ranking(self):
        from engine.chat_context import rank_samples
        cfg = bo_config()
        cfg["targetsList"] = [{"name": "效率", "quantity": "power", "path": "p", "outputUnit": "MW"}]
        self.assertEqual(home_summary._metric_name(cfg, "power"), "效率")
        self.assertIsNone(home_summary._metric_name(cfg, "efficiency"))
        cfg["targetsList"].extend([{"name": n, "path": n, "quantity": "efficiency", "outputUnit": "%"}
                                   for n in ("A", "B")])
        task = Task(id="sweep_example", config_json=cfg)
        row = Individual(is_valid=True, metrics_json={"效率": 8, "A": 2, "B": 3})
        self.assertEqual(rank_samples(task, [row])[0], [])
        cfg["algo"]["bo"]["objective"] = "B"
        self.assertEqual(home_summary._metric_name(cfg, "efficiency"), "B")

    def test_small_power_in_large_display_units_is_not_rounded_to_zero_in_chat(self):
        from engine.chat_context import task_summary
        cfg = bo_config()
        cfg["targetsList"] = [
            {"name": name, "quantity": "power", "sourceUnit": "W", "outputUnit": "GW", "multiplier": 1e-9,
             "path": name, "mode": "maximize"}
            for name in ("first", "second")]
        with self.session.begin() as db:
            task = add_task(db, "sim_tiny", "tiny", 0, config=cfg)
            db.add(Individual(task_id=task.id, gen_index=1, ind_index=1, params_json={}, is_valid=True,
                              metrics_json={"first": 1.5e-8, "second": 5, "_bo": {"status": "feasible"}}))
            summary = task_summary(db, task, 1)
        self.assertEqual(summary["最佳点"]["值"], 1.5e-8)
        self.assertEqual(summary["最佳点"]["功率"], 1.5e-8)
        self.assertEqual(summary["指标单位"]["功率"], "GW")

    def test_replacing_a_project_in_place_isolates_the_home_records(self):
        with self.session.begin() as db:
            for days, revision in enumerate(("current", "old", None)):
                add_task(db, str(days), "same path", days, config={**bo_config(), "projectRevision": revision})
                add_point(db, str(days), 1, 30 + days, 1.5 + days, 5.8)
        with self.session() as db:
            result = home_summary.tube_records(db)
        self.assertEqual((result["tasks"], result["points"]), (1, 1))
        self.assertEqual([r["task_id"] for r in result["records"]], ["0", "0"])

    def test_confirmation_cannot_set_a_new_design_record(self):
        with self.session.begin() as db:
            add_task(db, "sim_x", "result", 0, config=bo_config())
            add_point(db, "sim_x", 1, 35, 1.5, 5.8)
            add_point(db, "sim_x", 2, 58, 2.5, 5.8)
            row = db.query(Individual).filter_by(gen_index=2).one()
            row.metrics_json = {**row.metrics_json, "_bo": {"phase": "confirmation"}}
        with self.session() as db:
            result = home_summary.tube_records(db)
        self.assertEqual(result["points"], 1)
        self.assertEqual([r["index"] for r in result["records"]], [1, 1])

    def test_metric_selection_uses_carrier_and_avoids_partial_name_matches(self):
        from engine.chat_context import _frequency_target
        cfg = bo_config()
        cfg["targetsList"] = [{"name": n, "path": n} for n in ("功率损耗", "effective radius", "频率偏差")]
        for kind in home_summary.METRIC_KEYWORDS:
            self.assertIsNone(home_summary._metric_name(cfg, kind))
        cfg["targetsList"].extend([{"name": n, "path": n, "mode": "target", "extractMethod": "time_fft",
                                    "target_val": f} for n, f in [("A", 1), ("B", 2)]])
        cfg["algo"]["bo"]["frequencyMetric"] = "B"
        self.assertEqual(home_summary._metric_name(cfg, "frequency"), "B")
        self.assertEqual(_frequency_target(cfg), "2")

    def test_unlabelled_metrics_separate_scales_but_normalize_numeric_formats(self):
        with self.session.begin() as db:
            for i, scale in enumerate((1, 1.0, "1", 0, 100)):
                task_id = f"sim_scale{i}"
                config = bo_config("Power")
                config["targetsList"][1]["multiplier"] = scale
                add_task(db, task_id, task_id, i, config=config)
                add_point(db, task_id, 1, 30, i + 1, 2, power_name="Power")
        with self.session() as db:
            records = home_summary.tube_records(db)["records"]
        self.assertEqual([r["value"] for r in records if r["kind"] == "power"], [3, 4, 5])

    def test_the_latest_task_decides_which_tube_and_its_naming(self):
        with self.session.begin() as db:
            add_task(db, "sim_old", "旧任务", 8, config=bo_config())
            add_task(db, "sim_new", "新任务", 0, tube=OTHER,
                     config=bo_config(objective="Power"))                    # 这个任务把功率写成 Power
            add_point(db, "sim_old", 1, 60.0, 2.5, 5.8)
            add_point(db, "sim_new", 1, 33.0, 450.0, 2.5, power_name="Power")
        result = home_summary.tube_records(self.session())
        self.assertEqual(os.path.basename(result["cst_path"]), "C_260515.cst")
        self.assertEqual([(r["kind"], r["label"], r["unit"], r["value"]) for r in result["records"]],
                         [("efficiency", "效率", "%", 33.0), ("power", "Power", "", 450.0)])

    def test_nothing_to_show(self):
        self.assertEqual(home_summary.tube_records(self.session()),
                         {"cst_path": None, "tube": "", "tasks": 0, "points": 0, "records": []})
        with self.session.begin() as db:
            add_task(db, "sweep_1", "只有扫参", 0, kind="sweep", config={"paramsList": []})
        result = home_summary.tube_records(self.session())
        self.assertEqual((result["tasks"], result["records"]), (0, []))


class EndpointTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        patcher = patch.object(main, "SessionLocal", self.session)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_home_page_gets_the_week_and_other_callers_keep_the_latest_five(self):
        week = self.client.get("/api/recent_tasks?task_type=all&days=7&limit=0").json()
        self.assertEqual((week["total"], week["days"], week["fallback"]), (4, 7, False))
        sweep = self.client.get("/api/recent_tasks?task_type=sweep").json()
        self.assertEqual([t["id"] for t in sweep["tasks"]], ["sweep_1"])
        records = self.client.get("/api/tube_records").json()
        self.assertEqual((records["status"], records["tube"], records["records"]), ("success", "5.8-12cavity_with cold.cst", []))


class RunningTaskEndpointTests(Sandbox):
    """12-08：当前运行任务接口给顶栏胶囊的东西（任务名、工程路径、已完成和总步数）。
    任务自己的页面不在前台时，顶栏靠这个更新胶囊。"""

    def setUp(self):
        super().setUp()
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        self.running = None
        for patcher in (patch.object(main, "SessionLocal", self.session),
                        patch.object(main, "get_running_task_id", lambda **kwargs: self.running)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_pill_gets_the_task_name_the_project_and_the_progress(self):
        with self.session.begin() as db:
            add_task(db, "sim_live", "三臂C", 0, config=bo_config(), status="running")
            db.add(Generation(task_id="sim_live", gen_index=4, best_score=1.5, best_metrics_json={}))
        self.running = "sim_live"
        result = self.client.get("/api/get_running_task").json()
        self.assertEqual((result["status"], result["task_id"]), ("success", "sim_live"))
        self.assertEqual({key: result[key] for key in ("task_name", "cst_path", "currentGen", "totalGen")},
                         {"task_name": "三臂C", "cst_path": TUBE, "currentGen": 4, "totalGen": 13})   # 13 = bo_total_calls

    def test_a_sweep_counts_finished_points_out_of_the_whole_grid(self):
        self.running = "sweep_1"                                # 4 个格点，库里记到第 6 号个体
        result = self.client.get("/api/get_running_task").json()
        self.assertEqual((result["task_name"], result["cst_path"], result["currentGen"], result["totalGen"]), ("扫参", TUBE, 6, 4))

    def test_without_a_task_record_the_rest_of_the_answer_still_comes(self):
        self.running = "sim_ghost"
        result = self.client.get("/api/get_running_task").json()
        self.assertEqual((result["status"], result["task_id"]), ("success", "sim_ghost"))
        self.assertEqual({"task_name", "cst_path", "currentGen", "totalGen"} & set(result), set())

    def test_a_broken_database_does_not_break_the_answer(self):
        self.running = "sweep_1"

        class Broken:
            def query(self, *args):
                raise RuntimeError("database is locked")

            def close(self):
                pass

        with patch.object(main, "SessionLocal", Broken):
            result = self.client.get("/api/get_running_task").json()
        self.assertEqual((result["status"], result["task_id"]), ("success", "sweep_1"))
        self.assertEqual({"task_name", "cst_path", "currentGen", "totalGen"} & set(result), set())

    def test_nothing_running(self):
        self.assertEqual(self.client.get("/api/get_running_task").json(), {"status": "none"})


class HealthProbeTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        patcher = patch.dict(main._cst_probe, {"checked_at": -1e9, "alive": None, "detail": "还没检测"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cst_is_online_when_the_import_the_task_needs_works(self):
        with patch.object(main, "_probe_cst", return_value=(True, "能调用")) as probe:
            first = self.client.get("/api/health").json()
            second = self.client.get("/api/health").json()
        self.assertEqual((first["status"], first["cst_alive"], first["cst_detail"]), ("ok", True, "能调用"))
        self.assertEqual(probe.call_count, 1)                  # 结论缓存着，不是每次轮询都试
        self.assertEqual(second["cst_alive"], True)

    def test_a_failed_import_says_offline_with_the_reason(self):
        with patch.object(main, "_probe_cst", return_value=(False, "导入 cst.interface 失败（ModuleNotFoundError）")):
            health = self.client.get("/api/health").json()
        self.assertEqual((health["cst_alive"], health["cst_detail"]), (False, "导入 cst.interface 失败（ModuleNotFoundError）"))

    def test_a_probe_that_did_not_finish_keeps_the_previous_answer(self):
        with patch.object(main, "_probe_cst", side_effect=RuntimeError("线程池出问题了")):
            first = self.client.get("/api/health").json()
            self.assertIsNone(first["cst_alive"])               # 还没有结论：是 null，不是离线
        main._cst_probe.update(alive=True, detail="上一次的结论")
        with patch.object(main, "_probe_cst", side_effect=RuntimeError("线程池出问题了")):
            again = self.client.get("/api/health").json()
        self.assertEqual((again["cst_alive"], again["cst_detail"]), (True, "上一次的结论"))

    def test_recheck_probes_now_and_waits_for_an_import_that_is_slower_than_a_poll(self):
        # 头一次导入 cst.interface 常常超过轮询时等的 2 秒：轮询沿用旧结论，点了“重新检测”才等到新结论
        def slow_probe():
            time.sleep(0.2)
            return True, "能调用"

        with patch.object(main, "CST_PROBE_TIMEOUT", 0.05), patch.object(main, "CST_RECHECK_TIMEOUT", 5.0), \
                patch.object(main, "_probe_cst", side_effect=slow_probe) as probe:
            first = self.client.get("/api/health").json()
            polled = self.client.get("/api/health").json()
            rechecked = self.client.get("/api/health?force=1").json()
            again = self.client.get("/api/health").json()
        self.assertEqual((first["cst_alive"], first["cst_detail"]), (None, "还没检测"))
        self.assertEqual(polled["cst_alive"], None)                         # 还在 5 秒的缓存期里，没有再试
        self.assertEqual((rechecked["cst_alive"], rechecked["cst_detail"]), (True, "能调用"))
        self.assertEqual(again["cst_alive"], True)
        self.assertEqual(probe.call_count, 2)                               # 轮询试了一次、重新检测试了一次

    def test_the_real_import_on_this_machine(self):
        alive, detail = main._probe_cst()
        self.assertIs(type(alive), bool)
        self.assertTrue(detail)


if __name__ == "__main__":
    unittest.main()
