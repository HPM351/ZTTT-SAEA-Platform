"""Offline, in-memory checks for the WeChat desktop summaries."""
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from database import Base, Checkpoint, Generation, Individual, Task  # noqa: E402
from engine import task_runtime, wechat_reports as reports  # noqa: E402


class WechatReports(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)
        self._enter(patch.object(reports, "SessionLocal", self.session))
        self._enter(patch.dict(task_runtime.task_status_flags, {}, clear=True))
        self.archive = self._enter(patch.object(reports, "get_bo_runs_dir")).return_value
        self.marker = self.archive.__truediv__.return_value.__truediv__.return_value.is_file
        self.marker.return_value = False
        self.now = datetime(2026, 12, 22, 11, 45, 0)
        self._enter(patch.object(reports, "datetime")).now.return_value = self.now

    def _enter(self, patcher):
        obj = patcher.start()
        self.addCleanup(patcher.stop)
        return obj

    def task(self, db, key, status="completed", config=None, age=10):
        db.add(Task(id=key, status=status, config_json=config, name="PRIVATE-NAME", cst_path="PRIVATE-PATH",
                    created_at=self.now - timedelta(minutes=age)))

    def bo(self, status="running", total=10, times=(36.0, 24.0, None)):
        config = {"algo": {"type": "BO-COLD", "nGen": 5}, "bo_total_calls": total,
                  "targetsList": [{"name": "效率 (%)", "mode": "maximize"}],
                  "paramsList": [{"name": "PRIVATE-PARAM", "opt": True}]}
        with self.session.begin() as db:
            self.task(db, "sim_bo", status, config, 70)
            for i, seconds in enumerate(times, 1):
                db.add(Generation(task_id="sim_bo", gen_index=i))
                audit = {"status": "feasible" if seconds is not None else "solve_error", "phase": "search",
                         "seconds": seconds, "error": "PRIVATE-SOLVER-LOG"}
                db.add(Individual(task_id="sim_bo", gen_index=i, ind_index=1,
                                  params_json={"PRIVATE-PARAM": 11 + i},
                                  metrics_json={"_bo": audit, "效率 (%)": 30 + i}, is_valid=seconds is not None))
        if status == "running":
            task_runtime.task_status_flags["sim_bo"] = status

    def test_bo_progress_actual_timing_and_read_only(self):
        self.bo()
        with self.session.begin() as db:
            db.add(Checkpoint(task_id="sim_bo", algo_type="BO-COLD", gen=3, state_json={"log": "PRIVATE"},
                              updated_at=self.now - timedelta(minutes=5)))
        statements = []
        event.listen(self.engine, "before_cursor_execute", lambda c, u, sql, *rest: statements.append(sql))
        text = reports.render("progress")
        for phrase in ["当前任务 · BO-COLD · 运行中", "3/10 点（30.0%）", "达标 2 条", "求解失败",
                       "BO 选点", "1 小时 10 分", "含暂停与续跑", "最近断点 2026-12-22 11:40:00"]:
            self.assertIn(phrase, text)
        timing = reports.render("time")
        self.assertIn("2 次尝试共用 1 分 0 秒", timing)
        self.assertIn("平均 30 秒", timing)
        self.assertNotIn("粗估", timing)
        self.assertNotIn("PRIVATE", text + timing)
        self.assertTrue(statements)
        self.assertTrue(all(s.strip().upper() == "BEGIN" or s.lstrip().upper().startswith("SELECT") for s in statements))
        self.assertEqual(sum(s.strip().upper() == "BEGIN" for s in statements), 2)

    def test_pause_request_worker_and_stopping(self):
        self.bo(times=(10, 20, 30))
        self.assertIn("仿真还需约 2 分 20 秒", reports.render("time"))
        self.marker.return_value = True
        self.assertIn("已申请暂停", reports.render("progress"))
        self.assertNotIn("粗估", reports.render("time"))
        with task_runtime.waiting_at_pause("sim_bo"):
            self.assertIn("已暂停", reports.render("progress"))
            self.assertNotIn("粗估", reports.render("time"))
            self.marker.return_value = False
            self.assertIn("恢复中", reports.render("progress"))
            self.assertNotIn("粗估", reports.render("time"))
        task_runtime.task_status_flags["sim_bo"] = "stopping"
        self.assertIn("停止中", reports.render("recent"))
        self.assertNotIn("粗估", reports.render("time"))

    def test_estimate_uses_at_most_five_latest_complete_points(self):
        self.bo(times=(800, 10, 20, 30, 40, 50))
        text = reports.render("time", 1)
        for phrase in ["最近 5 个完整点平均 30 秒", "预算还剩 4 点", "粗估", "还需约 2 分 0 秒",
                       "未扣除当前点已用时间", "未计入暂停和其他开销"]:
            self.assertIn(phrase, text)
        self.assertNotIn("粗估", reports.render("progress"))
        task_runtime.task_status_flags.clear()
        self.assertNotIn("粗估", reports.render("time"))

    def test_estimate_requires_reliable_recent_points_and_remaining_budget(self):
        self.bo(times=(10, 20, 30, 40))
        for status, phase, duration in [
            ("solve_error", "search", 10), ("interrupted", "search", 10), ("unavailable", "search", 10),
            ("feasible", "confirmation", 10),
            *(("feasible", "search", d) for d in (None, 0, -1, 5000, True, "30")),
        ]:
            with self.subTest(status=status, phase=phase, duration=duration):
                with self.session.begin() as db:
                    row = db.query(Individual).filter_by(task_id="sim_bo", gen_index=4).one()
                    row.metrics_json = {"_bo": {"status": status, "phase": phase, "seconds": duration}}
                text = reports.render("time")
                self.assertIn("4/10 点", text)
                self.assertNotIn("粗估", text)
        for budget, status in [(10, "stopped"), (10, "completed"), (4, "running"), (None, "running")]:
            with self.subTest(budget=budget, status=status):
                with self.session.begin() as db:
                    row = db.query(Individual).filter_by(task_id="sim_bo", gen_index=4).one()
                    row.metrics_json = {"_bo": {"status": "infeasible", "phase": "search", "seconds": 10}}
                    task = db.get(Task, "sim_bo")
                    task.status = status
                    task.config_json = {**task.config_json, "bo_total_calls": budget}
                self.assertNotIn("粗估", reports.render("time"))

    def test_finished_has_no_fabricated_elapsed_or_remaining_budget(self):
        self.bo(status="completed", total=30)
        detail = reports.render("time")
        self.assertIn("当前无运行任务", detail)
        self.assertIn("3/3 点", detail)
        self.assertIn("无法核实运行总时长", detail)
        self.assertNotIn("自创建", detail)
        self.assertIn("最近已结束任务", reports.render("last"))

    def test_recent_order_history_indices_and_kinds(self):
        with self.session.begin() as db:
            self.task(db, "internal", "archived_logs", age=0)
            self.task(db, "sim_new", "running", {"algo": {"type": "BO", "nGen": 9}}, 1)
            self.task(db, "sweep_1", "stopped", {"paramsList": [
                {"isSweep": True, "points": 2}, {"isSweep": True, "points": 4}]}, 2)
            self.task(db, "nn_1", "completed", {"n_gen": 45}, 3)
            self.task(db, "sim_parent", "error", {"algo": {"type": "SAEA-GA", "nGen": 40}}, 4)
            self.task(db, "sim_malformed", "completed", {"algo": {"type": "PRIVATE-ALGORITHM"}}, 5)
            self.task(db, "sim_old", "completed", {"algo": {"type": "PSO"}}, 6)
            db.add(Generation(task_id="sim_new", gen_index=2))
            db.add(Individual(task_id="sweep_1", ind_index=4))
            db.add(Generation(task_id="sim_parent", gen_index=13))
        task_runtime.task_status_flags["sim_new"] = "running"
        text = reports.render("recent")
        for phrase in ("1. BO", "2/9 批", "2. 扫参", "4/8 组", "45/45 代", "13/40 代",
                       "5. 优化", "最优结果 2"):
            self.assertIn(phrase, text)
        for phrase in ("PRIVATE", "PSO", "/50", "6. "):
            self.assertNotIn(phrase, text)
        self.assertIn("2/9 批", reports.render("progress"))
        self.assertIn("4/8 组", reports.render("progress", 2))
        self.assertIn("4/8 组", reports.render("last"))
        self.assertIn("任务日志", reports.render("progress", 4))
        self.assertIn("最近任务", reports.render("progress", 6))
        self.assertIn("最近任务", reports.render("time", -1))

    def test_routes_results_to_selected_task_not_most_recent_by_default(self):
        self.bo()
        with self.session.begin() as db:
            self.task(db, "sweep_new", "completed", age=1)
        for q, phrase in (("best", "32%"), ("trend", "31% → 当前最优 32%"), ("params", "变量  13")):
            text = reports.render(q)
            self.assertIn("当前任务 · BO-COLD", text)
            self.assertIn(phrase, text)
            self.assertNotIn("PRIVATE", text)
            self.assertLess(len(text), 800)
            self.assertNotIn(phrase, reports.render(q, 1))
            self.assertIn(phrase, reports.render(q, 2))
        task_runtime.task_status_flags.clear()
        self.assertIn("最近记录 · 扫参", reports.render("best"))
        self.assertIn("没有编号 3", reports.render("trend", 3))

    def test_nn_worker_only_never_falls_back_to_another_task(self):
        self.bo(status="completed")
        task_runtime.task_status_flags["nn_live"] = "running"
        with patch.object(reports, "_nn_live", return_value={"currentGen": 2, "totalGen": 15, "model_id": "PRIVATE"}):
            for q in ("progress", "time", "best"):
                text = reports.render(q)
                self.assertIn("2/15 代", text)
                self.assertNotIn("PRIVATE", text)
                self.assertNotIn("BO-COLD", text)

    def test_no_tasks_and_unsupported_inputs(self):
        self.assertIn("暂无", reports.render("recent"))
        self.assertIn("没有可查", reports.render("progress"))
        self.assertIn("暂无已结束", reports.render("last"))
        self.assertIn("帮助", reports.render("stop"))
        self.assertIn("没有编号", reports.render("best", 1))
        task_runtime.task_status_flags["sim_wait"] = "running"
        self.assertIn("初始化", reports.render("progress"))

    def test_system_data_and_process_names_not_forwarded(self):
        vm = SimpleNamespace(percent=25, available=12*1024**3, total=16*1024**3)
        self._enter(patch.object(reports.psutil, "cpu_percent", return_value=12.5))
        self._enter(patch.object(reports.psutil, "virtual_memory", return_value=vm))
        self._enter(patch.object(reports.psutil, "process_iter", return_value=[
            SimpleNamespace(info={"name": "CST DESIGN ENVIRONMENT_AMD64.exe"}),
            SimpleNamespace(info={"name": "PRIVATE.exe"})]))
        text = reports.render("system")
        for phrase in ("12.5%", "25.0%", "12.0 / 16.0 GiB", "1 个 CST 主进程", "求解状态以任务为准"):
            self.assertIn(phrase, text)
        self.assertNotIn("PRIVATE", text)

    def test_changed_task_or_backend_error_does_not_expose_stale_data(self):
        self.bo()
        with patch.object(task_runtime, "get_running_task_id", side_effect=["sim_bo", None]):
            self.assertIn("刚刚切换", reports.render("progress"))
        with patch.object(reports, "SessionLocal", side_effect=RuntimeError("PRIVATE")):
            self.assertNotIn("PRIVATE", reports.render("progress"))


if __name__ == "__main__":
    unittest.main()
