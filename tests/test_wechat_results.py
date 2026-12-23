"""ClawBot best, parameter and trend queries, against an isolated in-memory archive."""
import sys
import unittest
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from database import Base, Individual, Task  # noqa: E402
from engine.wechat_results import render_result  # noqa: E402


class ResultTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = Session(engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.sql = []
        event.listen(engine, "before_cursor_execute", lambda conn, cur, sql, *args: self.sql.append(sql))

    def task(self, tid, **cfg):
        task = Task(id=tid, name="private", cst_path="/private", config_json=cfg)
        self.db.add(task)
        self.db.flush()
        return task

    def add(self, task, gen, metrics, *, ind=1, score=0, params=None, valid=True):
        self.db.add(Individual(task_id=task.id, gen_index=gen, ind_index=ind, metrics_json=metrics,
                               score=score, params_json=params, is_valid=valid))
        self.db.commit()

    def report(self, task, query="best"):
        self.sql.clear()
        reply = render_result(self.db, task, query)
        self.assertLess(len(reply), 600)
        self.assertNotIn("private", reply)
        for sql in self.sql:
            self.assertTrue(sql.lstrip().upper().startswith("SELECT"), sql)
            self.assertNotIn("waveforms", sql)
        return reply

    def test_bo_minimizes_actual_objective_not_predictions_or_confirmation(self):
        name = "频率偏差 (GHz)"
        task = self.task("sim_a", algo={"type": "BO-COLD", "bo": {"objective": name}},
                         targetsList=[{"name": "效率 (%)", "mode": "maximize"},
                                      {"name": name, "mode": "minimize"}])
        for index, value, status, phase in [(1, 0.2, "feasible", "baseline"),
                                             (2, 0.1, "feasible", "search"),
                                             (3, 0.03, "infeasible", "search"),
                                             (4, 0.01, "feasible", "confirmation")]:
            self.add(task, index, {name: value, "效率 (%)": 40 + index,
                                   "_bo": {"status": status, "phase": phase, "prediction": 9.53,
                                           "error": "private"}}, score=index)
        text = self.report(task)
        self.assertIn("第 2 点", text)
        self.assertIn("0.1 GHz（越小越好）", text)
        self.assertIn("42%", text)
        self.assertIn("可行 3 点", text)
        self.assertIn("复核 1 点 · 达标 1 点 · 频率偏差 0.01 GHz", text)
        self.assertNotIn("未标单位", text)
        self.assertNotIn("9.53", text)
        trend = self.report(task, "trend")
        self.assertIn("累计降低 0.1 GHz", trend)
        self.assertNotIn("第 4 点", trend)

    def test_never_promote_only_confirmation_or_infeasible_points(self):
        task = self.task("sim_bo", algo={"type": "BO-ONLINE"},
                         targetsList=[{"name": "效率", "mode": "maximize"}])
        self.add(task, 1, {"效率": 60, "_bo": {"phase": "confirmation", "status": "feasible"}})
        self.add(task, 2, {"效率": 80, "_bo": {"status": "feasible"}}, valid=False)
        self.add(task, 3, {"效率": 70, "_bo": {"status": "infeasible"}})
        for query in ("best", "trend", "params"):
            self.assertIn("暂无可排名", self.report(task, query))
        self.assertIn("复核 1 点 · 达标 1 点 · 效率 60", self.report(task))

    def test_confirmation_range_only_uses_valid_feasible_measurements(self):
        task = self.task("sim_confirm", algo={"type": "BO-COLD"},
                         targetsList=[{"name": "效率", "mode": "maximize", "multiplier": 100},
                                      {"name": "频率", "mode": "target", "target_val": 2.45},
                                      {"name": "功率"}])
        self.add(task, 1, {"效率": 37, "频率": 2.41, "功率": 1.9,
                           "_bo": {"phase": "search", "status": "feasible"}})
        for i, (value, valid, status) in enumerate([(40, True, "feasible"), (39, True, "feasible"),
                                                    (22, False, "feasible"), (66, True, "infeasible"),
                                                    (81, False, "solve_error")], 2):
            self.add(task, i, {"效率": value, "_bo": {"phase": "confirmation", "status": status}},
                     valid=valid, params={"private": i})
        best = self.report(task)
        self.assertIn("最优结果 · 第 1 点", best)
        self.assertIn("效率  37%", best)
        self.assertIn("复核 5 点 · 达标 2 点 · 效率 39%～40%", best.splitlines())
        self.assertEqual(best.count("未标单位"), 1)
        for text in ("GHz", "GW", "改善", "复测", "同一参数"):
            self.assertNotIn(text, best)
        for query in ("params", "trend"):
            self.assertNotIn("39%", self.report(task, query))

    def test_confirmation_missing_and_partial_readings(self):
        task = self.task("sim_missing", algo={"type": "BO-COLD"},
                         targetsList=[{"name": "功率 (MW)", "mode": "maximize"}])
        self.add(task, 1, {"功率 (MW)": 250, "_bo": {"status": "feasible"}})
        self.assertIn("复核 0 点 · 达标 0 点", self.report(task).splitlines())
        info = {"phase": "confirmation", "status": "feasible", "prediction": 287}
        self.add(task, 2, {"功率 (MW)": None, "_bo": info})
        self.assertIn("复核 1 点 · 达标 1 点 · 缺少主目标读数", self.report(task).splitlines())
        self.add(task, 3, {"功率 (MW)": 249, "_bo": info})
        self.assertIn("复核 2 点 · 达标 2 点 · 功率 249 MW（1 个读数）", self.report(task).splitlines())

    def test_multimetric_selects_by_score_and_uses_same_row_for_parameters(self):
        task = self.task("sim_ga", algo={"type": "SAEA-GA"},
                         paramsList=[{"name": "unused", "opt": False}, {"name": "private", "opt": True},
                                     {"name": "cathode_r", "opt": True}])
        self.add(task, 1, {"效率": 99}, ind=1, score=40, valid=False)
        self.add(task, 1, {"效率": 88}, ind=2, score=20, params={"private": 103})
        self.add(task, 2, {"效率": 20, "功率 (MW)": 88}, ind=5, score=26,
                 params={"private": 17, "cathode_r": 4.54, "unused": 999})
        self.add(self.task("sim_other"), 1, {"效率": 95}, score=200)
        result = self.report(task)
        self.assertIn("第 2 代 · 个体 5", result)
        self.assertIn("综合分  26", result)
        self.assertIn("88 MW", result)
        self.assertNotIn("20%", result)  # No unit information.
        params = self.report(task, "params")
        self.assertIn("1. 变量  17", params)
        self.assertIn("2. 阴极半径  4.54", params)
        self.assertNotIn("999", params)
        self.assertIn("累计提高 6", self.report(task, "trend"))

    def test_sweep_uses_efficiency_and_sweep_inputs_and_numeric_data(self):
        task = self.task("sweep_a", paramsList=[{"name": "slot_angle", "opt": True},
                                               {"name": "private", "isSweep": True, "opt": False}],
                         targetsList=[{"name": "Efficiency", "display": "效率(%)"},
                                      {"name": "Power", "display": "功率(MW)"}])
        for index, value in enumerate([20, 40, None, 100, False, 35], 1):
            self.add(task, 1, {"Efficiency": value, "Power": index * 10}, valid=index != 4,
                     ind=index, params={"private": index, "slot_angle": 7})
        best = self.report(task)
        self.assertIn("第 2 组", best)
        self.assertIn("40%", best)
        self.assertIn("20 MW", best)
        trend = self.report(task, "trend")
        self.assertIn("第 6 组  40%", trend)
        self.assertIn("累计提高 20 个百分点", trend)
        params = self.report(task, "params")
        self.assertNotIn("缝隙", params)
        self.assertIn("变量  2", params)

    def test_custom_quantity_uses_only_known_units_and_never_shares_custom_labels(self):
        task = self.task("sweep_labels", targetsList=[
            {"name": "private_eta", "quantity": "efficiency", "sourceUnit": "%", "outputUnit": "1"},
            {"name": "private_power", "quantity": "power", "sourceUnit": "W", "outputUnit": "mW"},
            {"name": "private_center", "quantity": "frequency", "outputUnit": "private_unit"},
        ])
        self.add(task, 1, {"private_eta": .42, "private_power": 850, "private_center": 12})
        text = self.report(task)
        self.assertIn("效率  0.42 比值", text)
        self.assertIn("功率  850 mW", text)
        self.assertIn("频率  12", text)

    def test_sweep_without_rankable_metric(self):
        task = self.task("sweep_b", targetsList=[{"name": "Power"}])
        self.assertIn("尚无", self.report(task))
        self.add(task, 1, {"Power": 8})
        self.add(task, 1, {"Power": 6}, ind=2)
        text = self.report(task)
        self.assertIn("无法判定", text)
        self.assertIn("最近有效记录 · 第 2 组", text)
        self.assertNotIn("MW", text)

    def test_sweep_efficiency_loss_is_not_an_efficiency_ranking(self):
        task = self.task("sweep_c", targetsList=[{"name": "效率损失"}])
        self.add(task, 1, {"效率损失": 8})
        self.assertIn("无法判定", self.report(task))

    def test_legacy_bo_batches_ties_and_target_readout(self):
        task = self.task("sim_old", algo={"type": "BO"},
                         targetsList=[{"name": "效率", "multiplier": 100},
                                      {"name": "频率 (GHz)", "mode": "target", "target_val": 2.45}])
        for gen in reversed(range(1, 8)):
            self.add(task, gen, {"效率": 40 + gen, "频率 (GHz)": 2.46}, score=5)
        result = self.report(task)
        self.assertIn("第 1 批", result)
        self.assertIn("41%", result)
        self.assertIn("2.46 GHz（目标 2.45 GHz）", result)
        trend = self.report(task, "trend")
        self.assertIn("尚未改善", trend)
        self.assertIn("第 3 批", trend)
        self.assertNotIn("第 2 批", trend)

    def test_missing_configured_objective_does_not_invent_another_one(self):
        task = self.task("sim_stale", algo={"type": "BO-COLD", "bo": {"objective": "private"}},
                         targetsList=[{"name": "效率", "mode": "maximize"}])
        self.add(task, 1, {"效率": 95, "_bo": {"status": "feasible"}})
        self.assertIn("未记录有效主目标", self.report(task))

    def test_broken_archive_and_extreme_numbers_do_not_escape(self):
        task = self.task("sim_bad", algo={"type": "BO-COLD"}, targetsList=[{"mode": "maximize"}])
        self.assertIn("暂无法比较", self.report(task))
        sweep = self.task("sweep_bad")
        self.add(sweep, 1, {"效率": 10**400})
        self.assertIn("暂无法比较", self.report(sweep))

    def test_nn_uses_validated_samples_only(self):
        offline = self.task("nn_a", online={"enable": False})
        self.add(offline, 1, {"效率": 96}, score=16)
        self.assertIn("预测值不参与", self.report(offline))
        online = self.task("nn_b", online={"enable": True, "targetsList": [{"name": "Power (GW)"}]},
                           param_names=["private"])
        self.add(online, 1, {"Power (GW)": 0.4, "prediction": 9.9}, score=15, params={"private": 20})
        self.assertIn("0.4 GW", self.report(online))
        self.assertNotIn("9.9", self.report(online))
        self.assertIn("排除模型预测", self.report(online, "params"))
        self.assertIn("仅有一个", self.report(online, "trend"))

    def test_arbitrary_titles_and_unit_strings_stay_private(self):
        key = "private (private)"
        task = self.task("sim_x", algo={"type": "BO-COLD", "bo": {"roles": {"voltage": "private"}}},
                         paramsList=[{"name": "private", "opt": True}],
                         targetsList=[{"name": key, "mode": "maximize"}])
        self.add(task, 1, {key: 37.92, "_bo": {"status": "feasible"}}, params={"private": 500})
        self.assertIn("指标 1", self.report(task))
        self.assertIn("电压", self.report(task, "params"))
        self.assertIn("37.92", self.report(task, "trend"))


if __name__ == "__main__":
    unittest.main()
