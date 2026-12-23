"""同一工程改了目标之后，把先前任务里可用的原始观测按当前口径重判一遍。

三档口径（engine/task_reuse.py）：
  只读重判  候选点 = 按当前目标方向、约束、单位与容差重新判定后仍可用的观测；不仿真、不改旧任务的记录，
            旧判定原样留在 previous 里。
  模型可用  observations() 把候选点变成记录形状，交给逐模型准入（bo_cold）与拟合；点号写成 H<源任务点号>。
  真正新增  verify 个点排进本次开局之前复验，跑一次真实仿真才成为本次的记录。

工程身份、变量与边界、指标单位与提取口径、工况（稳态窗口）和评价配置由既有判据决定兼容性；
不兼容的点或任务隔离掉，只留排除理由。
"""

from contextlib import ExitStack
from datetime import datetime
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import database
from database import Base, Individual, Task, Waveform
from engine import task_bo, task_reuse
from engine.bo_cold import ColdBO


SOURCE = "tube.cst"


def variable(name="Va", low=400000, base=500000, high=600000, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def power_target(mode="maximize"):
    """功率是主目标：读数原单位 mW、结果单位 GW，倍率与单位换算一致（v0.7.5 起的 typed quantity）。"""
    return {"name": "功率", "path": "power", "mode": mode, "quantity": "power",
            "sourceUnit": "mW", "outputUnit": "GW", "multiplier": 1e-12,
            "constraints": {"enable": True, "max_fluc": 10}}


def frequency_target(center=5.8, tol=0.1):
    return {"name": "频率", "path": "sig", "mode": "target", "extractMethod": "freq_peak",
            "quantity": "frequency", "sourceUnit": "GHz", "outputUnit": "GHz",
            "sourceFrequencyUnit": "GHz", "target_val": center, "tolerance": tol,
            "constraints": {"enable": True, "max_side_ratio": 80}}


def old_config(**switches):
    """先前任务：同一份工程、同一个优化变量，取值范围比现在宽（旧任务里 700000 是合法的）。"""
    return {"cstPath": SOURCE, "projectRevision": "rev-1", "taskName": "旧目标",
            "env": {"stableTime": 20},
            "paramsList": [variable(low=0, high=1000000)],
            "targetsList": [power_target(), frequency_target()],
            "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 3,
                     "bo": {"confirmationCount": 0, "band": {"enabled": False}, "lock": {"enabled": False},
                            "trust": {"challengers": False}, "hybridRandom": 3, **switches}}}


def current_config(mode="maximize", tol=0.05, **switches):
    """现在的任务：同一份工程，容差收紧到 5.8±0.05，取值范围收窄到 400000–600000。"""
    return {**old_config(**switches), "taskName": "新目标",
            "paramsList": [variable()],
            "targetsList": [power_target(mode), frequency_target(tol=tol)]}


def point(index, va, power, frequency, *, error=None, status="feasible", waveform=True):
    """旧任务里的一次尝试：params_json 是当时的参数，metrics_json 带当时的约束判定与状态。"""
    constraints = {"功率_fluc_rel": 0.02, "频率": frequency, "频率_side_ratio": 0.03}
    metrics = {"功率": power, "频率": frequency, "功率_fluc_rel": 0.02, "频率_side_ratio": 0.03}
    if error is not None:
        metrics = {"error": error}
        constraints = {}
    if frequency is None:
        metrics.pop("频率", None)
        constraints.pop("频率", None)
    return {"gen_index": index, "ind_index": 1, "params_json": {"Va": float(va)},
            "metrics_json": {**metrics, "_bo": {"phase": "search", "label": "测试点", "status": status,
                                                "error": error, "constraints": constraints,
                                                "feasible": status == "feasible"}},
            "waveform": waveform}


def curves_for(item):
    curves = {"功率_curve": {"x": [0, 1], "y": [1, 2]}}
    f = item["metrics_json"].get("频率")
    if f:
        curves["频率_curve"] = {"x": [f - 0.01, f, f + 0.01], "y": [0, 1, 0]}
    return curves


def task_row(task_id, name, config, points, created):
    return {"id": task_id, "name": name, "cst_path": config["cstPath"], "status": "completed",
            "config_json": config, "created_at": created, "points": points}


TASKS = [
    # 同一份工程（同一个摘要），改过目标之前跑的那一轮
    task_row("old", "旧目标", old_config(), [
        point(1, 450000, 1.0, 5.75),                                   # 旧口径达标
        point(2, 500000, 2.0, 6.05),                                   # 频率在带外
        point(3, 550000, 1.5, None, status="unavailable"),             # 载频没检出
        point(4, 480000, None, None, error="No valid mesh available", status="solve_error"),
        point(5, 700000, 1.2, 5.8),                                    # 现在超出取值范围
        point(6, 450000, 1.05, 5.76),                                  # 与第 1 点是同一个设计
    ], datetime(2026, 11, 1)),
    # 同名不同工程：同一根管子的另一份文件（摘要不同）
    task_row("other", "同名另一份", {**old_config(), "projectRevision": "rev-2"},
             [point(1, 450000, 3.0, 5.8)], datetime(2026, 12, 2)),
]


class ReusePlanTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        from database import Base
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        with self.sessions.begin() as db:
            for spec in TASKS:
                db.add(Task(id=spec["id"], name=spec["name"], cst_path=spec["cst_path"],
                            config_json=spec["config_json"], status=spec["status"],
                            created_at=spec["created_at"]))
                for item in spec["points"]:
                    individual = Individual(task_id=spec["id"], gen_index=item["gen_index"], ind_index=1,
                                            params_json=item["params_json"], metrics_json=item["metrics_json"],
                                            is_valid=item["metrics_json"]["_bo"]["feasible"])
                    db.add(individual)
                    db.flush()
                    if item["waveform"]:
                        db.add(Waveform(individual_id=individual.id, task_id=spec["id"],
                                        gen_index=item["gen_index"], ind_index=1,
                                        waves_json=curves_for(item)))
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(database, "SessionLocal", self.sessions))
        self.policy = ColdBO(current_config())

    def plan(self, **kwargs):
        return task_reuse.plan(self.policy, **kwargs)

    def test_a_changed_objective_rejudges_the_observations_and_keeps_the_old_verdict(self):
        report = self.plan()
        self.assertIsNone(report["reason"])
        self.assertEqual([(item["task"], item["reason"]) for item in report["tasks"]],
                         [("other", "工程文件摘要不同，是同一根管子的另一份工程"), ("old", None)])
        designs = {tuple(item["x"]): item for item in report["candidates"]}
        self.assertEqual(sorted(designs), [(0.25,), (0.5,)])          # 450000 与 500000 归一化后的两个设计
        kept = designs[(0.25,)]
        self.assertEqual((kept["source"], kept["source_index"]), ("old", 6))   # 同一设计取较新的那次读数
        self.assertTrue(kept["feasible"])
        self.assertAlmostEqual(kept["objective"], 1.05, places=9)
        self.assertEqual(kept["previous"]["status"], "feasible")     # 旧判定留着，不覆盖
        blocked = designs[(0.5,)]
        self.assertFalse(blocked["feasible"])
        self.assertEqual(blocked["status"], "infeasible")
        self.assertIn("频率", blocked["reason"])

    def test_incompatible_and_insufficient_points_are_isolated_with_a_reason(self):
        report = self.plan()
        causes = {(item["source"], item["source_index"]): item["cause"] for item in report["excluded"]}
        self.assertEqual(causes[("old", 3)], "data")                  # 载频没检出，主目标没有读数
        self.assertEqual(causes[("old", 4)], "failed")                # 那次求解没跑完
        self.assertEqual(causes[("old", 5)], "variables")             # 700000 超出当前的取值范围
        self.assertIn("700000", next(item["reason"] for item in report["excluded"]
                                     if item["source_index"] == 5))
        self.assertEqual(causes[("old", 1)], "duplicate")             # 与第 6 点是同一个设计
        self.assertEqual(report["duplicates"], 1)

    def test_a_different_unit_convention_is_isolated_with_the_metric_named(self):
        # 同一根管子、同一个结果路径，但那次把功率按 W 记（倍率 1）：数值搬不过来，隔离并点名是哪条指标
        watts = {**old_config(), "targetsList": [{**power_target(), "sourceUnit": "W", "outputUnit": "W",
                                                  "multiplier": 1}, frequency_target()]}
        with self.sessions.begin() as db:
            db.add(Task(id="watts", name="按瓦记的", cst_path=SOURCE, status="completed",
                        config_json=watts, created_at=datetime(2026, 12, 3)))
            db.add(Individual(task_id="watts", gen_index=1, ind_index=1, params_json={"Va": 450000.0},
                              metrics_json=point(1, 450000, 1.0, 5.75)["metrics_json"], is_valid=True))
            # 另一个任务连功率这个目标都没有：主目标不可重算
            db.add(Task(id="plain", name="没有功率目标", cst_path=SOURCE, status="completed",
                        config_json={**old_config(), "targetsList": [frequency_target()]},
                        created_at=datetime(2026, 12, 4)))
            db.add(Individual(task_id="plain", gen_index=1, ind_index=1, params_json={"Va": 500000.0},
                              metrics_json=point(1, 500000, 2.0, 5.8)["metrics_json"], is_valid=True))
        report = self.plan()
        screened = {item["task"]: item for item in report["tasks"]}
        self.assertEqual((screened["watts"]["points"], screened["watts"]["reason"]), (1, None))
        self.assertEqual((screened["plain"]["points"], screened["plain"]["reused"]), (1, 0))
        causes = {(item["source"], item["source_index"]): (item["cause"], item["reason"])
                  for item in report["excluded"]}
        self.assertEqual(causes[("watts", 1)],
                         ("units", "功率 的结果路径、提取方式或单位与这次不同"))
        self.assertEqual(causes[("plain", 1)],
                         ("objective", "功率 在那次任务里不是带结果路径的目标"))
        # 单位口径相同的那些照旧可用
        self.assertEqual(sorted({item["source"] for item in report["candidates"]}), ["old"])

    def test_a_tighter_tolerance_moves_a_design_from_feasible_to_infeasible(self):
        wide = self.plan(verify=None)
        self.policy = ColdBO(current_config(tol=0.3))                 # 5.5–6.1：6.05 也进带
        loose = self.plan()
        self.assertTrue(next(item for item in wide["candidates"] if item["source_index"] == 2)["feasible"] is False)
        self.assertTrue(next(item for item in loose["candidates"] if item["source_index"] == 2)["feasible"])

    def test_the_direction_of_the_objective_is_the_current_one(self):
        self.policy = ColdBO(current_config(mode="minimize"))         # 主目标改成越小越好
        report = self.plan()
        kept = next(item for item in report["candidates"] if item["source_index"] == 6)
        self.assertEqual(kept["objective"], 1.05)                     # 读数还是原量纲的读数
        self.assertTrue(kept["feasible"])
        # 排序按当前方向：越小越好时 1.05 排在 2.0 前面
        report = self.plan(verify=2)
        self.assertEqual([item["source_index"] for item in report["verify"]], [6, 2])

    def test_no_usable_data_leaves_the_reason_and_the_original_startup_alone(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        stack = ExitStack()
        stack.enter_context(patch.object(database, "SessionLocal", sessionmaker(bind=engine)))
        report = task_reuse.plan(ColdBO(current_config()), verify=1)
        self.assertEqual(report["reason"], task_reuse.NO_HISTORY)
        self.assertEqual(report["tasks"], [])
        self.assertEqual((report["candidates"], report["verify"]), ([], []))
        self.assertEqual(task_reuse.message(report), None)


if __name__ == "__main__":
    unittest.main()

    def test_reverification_is_bounded_by_the_authorized_budget(self):
        report = self.plan(verify=1)
        self.assertEqual(len(report["verify"]), 1)
        self.assertEqual(report["budget"]["verify"], 1)
        self.assertEqual(report["budget"]["verify_used"], 1)
        self.assertEqual(report["budget"]["search"], self.policy.search_calls)
        off = self.plan(verify=0)
        self.assertEqual((off["verify"], off["budget"]["verify_used"]), ([], 0))


class ReuseAdoptionTests(unittest.TestCase):
    """复验点怎么排进本次开局、怎么进逐模型准入：bo_cold.adopt_reuse 与任务运行器的接线。"""

    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        with self.sessions.begin() as db:
            for spec in TASKS:
                db.add(Task(id=spec["id"], name=spec["name"], cst_path=spec["cst_path"],
                            config_json=spec["config_json"], status=spec["status"],
                            created_at=spec["created_at"]))
                for item in spec["points"]:
                    individual = Individual(task_id=spec["id"], gen_index=item["gen_index"], ind_index=1,
                                            params_json=item["params_json"], metrics_json=item["metrics_json"],
                                            is_valid=item["metrics_json"]["_bo"]["feasible"],
                                            score=1.05 if item["gen_index"] == 6 else None)
                    db.add(individual)
                    db.flush()
                    if item["waveform"]:
                        db.add(Waveform(individual_id=individual.id, task_id=spec["id"],
                                        gen_index=item["gen_index"], ind_index=1,
                                        waves_json=curves_for(item)))
        stack = ExitStack()
        self.addCleanup(stack.close)
        for module in (database, task_bo):
            stack.enter_context(patch.object(module, "SessionLocal", self.sessions))
        self.policy = ColdBO({**current_config(reuse={"verify": 1}), "taskName": "新目标"})

    def test_rebuild_keeps_unusable_objectives_out_and_preserves_reuse(self):
        p = self.policy
        state = p.new_state()
        task_bo.prepare_reuse("rebuilt", p, state, lambda _: None)
        valid = {"功率": 1, "功率_fluc_rel": .02, "频率": 5.8, "频率_side_ratio": 0}
        for data in (valid, {**valid, "功率_fluc_rel": .20}, {**valid, "频率": None}, {"error": "timeout"}):
            task_bo._record_attempt("rebuilt", p, state, p.propose(state), data, 1)
        saved = state["records"]
        rebuilt = task_bo._rebuild_state("rebuilt", p)["records"]
        self.assertEqual([r["objective"] for r in rebuilt], [1, None, None, None])
        for key in ("status", "objective", "constraints", "feasible", "origin", "source", "source_index",
                    "failure_kind", "previous"):
            self.assertEqual([r.get(key) for r in rebuilt], [r.get(key) for r in saved], key)
        self.assertEqual(p.admission(rebuilt), p.admission(saved))

    def test_reuse_prefix_does_not_change_baseline_or_jump_step(self):
        p = self.policy
        def row(value, phase, index, x, **attrs):
            metrics = {"功率": value, "功率_fluc_rel": .01, "频率": 5.8, "频率_side_ratio": 0}
            return dict(p.assess(metrics), phase=phase, metrics=metrics, x=[x], index=index, **attrs)
        own = [row(1, "baseline", 3, .5), row(2, "sensitivity", 4, .6, pair=[0, 0]),
               row(1, "search", 5, .3), row(1, "search", 6, .1)]
        full = [row(3, "reuse", 1, .85, origin="reuse"), row(2, "reuse", 2, .8, origin="reuse"), *own]
        self.assertEqual([d.tolist() for d in p._directions(full)], [[1.]])
        p.trust["challengers"] = True
        with patch.object(p, "blocked_high_value", return_value=[]), patch.object(p, "band_ready", return_value=False):
            for records in (own, full):
                state = {**p.new_state(), "records": records, "failures": p.challenger["stall"]}
                self.assertTrue(p.jump_wanted(state))

    def test_reverification_points_come_first_and_cost_budget(self):
        state = self.policy.new_state()
        task_bo.prepare_reuse("new", self.policy, state, lambda payload: None)
        report = self.policy.reuse_report
        self.assertEqual(report["budget"]["verify_used"], 1)
        self.assertEqual([item["phase"] for item in self.policy.reuse_points], ["reuse"])
        self.assertEqual([item["source_index"] for item in self.policy.reuse_points], [6])
        opening = len(self.policy.initial)
        self.assertEqual(self.policy.max_calls, 1 + opening + self.policy.search_calls + self.policy.confirm_calls)
        # 复验点先跑，复验完才走原来的开局点表；本次自己的记录数不把复验点算进去
        first = self.policy.propose(state)
        self.assertEqual((first["phase"], first["source_index"]), ("reuse", 6))
        self.assertEqual(self.policy.reuse_evaluated(state), 0)
        self.assertEqual(self.policy.own_records(state), [])
        self.policy.observe(state, first, {"功率": 1.06, "频率": 5.76}, 3.0)
        self.assertEqual(self.policy.reuse_evaluated(state), 1)
        second = self.policy.propose(state)
        self.assertEqual(second["phase"], "baseline")
        self.assertEqual(len(self.policy.own_records(state)), 0)

    def test_a_reverified_design_is_not_repeated_in_the_opening(self):
        # 复验点与开局点表里的设计重了就不再复验（同一个设计不重测），少掉的数量照实记进结论
        report = task_reuse.plan(self.policy, verify=2)
        self.assertEqual([item["source_index"] for item in report["verify"]], [6, 2])
        policy = ColdBO({**current_config(reuse={"verify": 2}), "taskName": "新目标"})
        points = policy.adopt_reuse(report)
        self.assertEqual([item["source_index"] for item in points], [6])   # 500000 就是基准点，不再复验
        self.assertEqual(policy.reuse_report["verify_dropped"], 1)
        self.assertEqual(policy.reuse_report["budget"]["verify_used"], 1)
        self.assertEqual(policy.max_calls, 1 + len(policy.initial) + policy.search_calls
                         + policy.confirm_calls)

    def test_reused_observations_join_the_model_admission_with_their_own_numbers(self):
        report = task_reuse.plan(self.policy, verify=0)
        self.policy.adopt_reuse(report)
        records = self.policy.admission([])
        objective = next(item for item in records if item["kind"] == "objective")
        self.assertEqual(objective["total"], 2)
        self.assertEqual(objective["training"], ["H6", "H2"])
        self.assertEqual(objective["values"], [["H6", 1.05], ["H2", 2.0]])
        frequency = next(item for item in records
                         if item["kind"] == "constraint" and item["metric"] == "频率")
        self.assertEqual(frequency["training"], ["H6", "H2"])
        # 预测也用得上这些观测：没有任何本次记录的新点上照样给得出原量纲预测
        predicted = self.policy.predict_point([], [0.3])
        self.assertTrue(all(item.get("predicted") is not None for item in predicted))

    def test_the_run_records_the_origin_and_the_summary_keeps_the_plan(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(TemporaryDirectory()))
        state = self.policy.new_state()
        task_bo.prepare_reuse("new", self.policy, state, lambda payload: None)
        proposal = self.policy.propose(state)
        payload = task_bo._record_attempt("new", self.policy, state, proposal,
                                          {"功率": 1060000.0, "频率": 5.76}, 12.5)
        row = metrics_of(self.sessions, "new")
        self.assertEqual(row["_bo"]["phase"], "reuse")
        self.assertEqual(row["_bo"]["reuse"]["source"], "old")
        self.assertEqual(row["_bo"]["reuse"]["source_index"], 6)
        self.assertTrue(row["_bo"]["reuse"]["previous"]["feasible"])
        self.assertEqual(payload["telemetry"]["阶段"], "历史复验")
        self.assertEqual(payload["telemetry"]["历史来源"], "old 第 6 点的原始观测")
        self.assertEqual(payload["total_gen"], self.policy.max_calls)
        # 旧任务的记录一个字节都没动；本次的结论与来源进 summary.json
        task_bo._write_summary(folder, self.policy, state, "stopped")
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["reuse"]["budget"]["verify_used"], 1)
        self.assertEqual([item["task"] for item in summary["reuse"]["tasks"]], ["other", "old"])
        self.assertNotIn("metrics", summary["reuse"]["candidates"][0])
        self.assertEqual(summary["records"][0]["origin"], "reuse")
        self.assertEqual(summary["records"][0]["source_index"], 6)
        # 旧任务的记录一个字节都没动：参数、读数与当时的判定都还在
        with self.sessions() as db:
            old = {row.gen_index: row for row in db.query(Individual).filter(Individual.task_id == "old").all()}
        self.assertEqual(sorted(old), [1, 2, 3, 4, 5, 6])
        self.assertEqual(old[6].params_json, {"Va": 450000.0})
        self.assertEqual(old[6].metrics_json["_bo"]["status"], "feasible")
        self.assertNotIn("reuse", old[6].metrics_json["_bo"])
        task_bo.validate_resume(self.policy, {"algo_type": "BO-COLD", "gen": len(state["records"]),
                                              "bo_binding": task_bo._bo_binding(self.policy),
                                              "bo_state": state})


    def test_a_resume_from_before_the_reuse_setting_still_validates(self):
        # 旧断点的 bo_binding 里没有 reuse 这一节：没配历史复用时不能因为它对不上而拒绝续跑
        plain = ColdBO(current_config())
        self.assertNotIn("reuse", task_bo._bo_binding(plain)["options"])
        state = self.policy.new_state()
        task_bo.prepare_reuse("new", self.policy, state, lambda payload: None)
        self.assertEqual(task_bo._bo_binding(self.policy)["options"]["reuse"], {"verify": 1})
        proposal = self.policy.propose(state)
        self.policy.observe(state, proposal, {"功率": 1.06, "频率": 5.76}, 3.0)
        envelope = {"algo_type": "BO-COLD", "gen": len(state["records"]),
                    "bo_binding": task_bo._bo_binding(self.policy), "bo_state": state}
        task_bo.validate_resume(self.policy, envelope)
        # 换了复用设置（多复验一个点）就当作另一份工程定义，断点照旧保留
        other = ColdBO({**current_config(reuse={"verify": 2}), "taskName": "新目标"})
        with self.assertRaises(ValueError):
            task_bo.validate_resume(other, envelope)


def metrics_of(sessions, task_id):
    with sessions() as db:
        rows = db.query(Individual).filter(Individual.task_id == task_id).all()
        return rows[-1].metrics_json


if __name__ == "__main__":
    unittest.main()
