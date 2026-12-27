"""多处读同一份归档时的回归验证。仅在临时 SQLite 中构造记录。"""
import asyncio
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import main
from database import Base, Task, Generation, Individual
from engine import api_data_center as dc, chat_context, home_summary, wechat_results


class ResultConsistency(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.engine = create_engine("sqlite:///" + (Path(folder.name) / "results.db").as_posix())
        self.addCleanup(self.engine.dispose)
        with self.engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = self.factory()
        self.addCleanup(self.db.close)

    def task(self, tid="sim_a", **cfg):
        task = Task(id=tid, name="同名", status="completed", cst_path="synthetic/test.cst", config_json=cfg)
        self.db.add(task)
        self.db.commit()
        return task

    def add(self, task, gen, metrics, score=0, valid=True, ind=1, **params):
        row = Individual(task_id=task.id, gen_index=gen, ind_index=ind, metrics_json=metrics, score=score,
                         is_valid=valid, params_json=params)
        self.db.add(row)
        self.db.commit()
        return row

    def export(self, task):
        async def chunks():
            with self.factory() as db:
                stream = dc.export_to_excel(task.id, db)
            return b"".join([part async for part in stream.body_iterator])
        return pd.read_excel(io.BytesIO(asyncio.run(chunks())))

    def snapshot(self, *tasks):
        with self.factory() as db:
            return chat_context.build_tasks_snapshot(db, tasks, lambda t: main._build_task_chat_snapshot(db, t))

    def test_missing_frequency_does_not_suppress_a_real_negative_value_or_change_storage(self):
        task = self.task(algo={"type":"SAEA-GA"}, targetsList=[
            {"name": "频率", "extractMethod": "freq_peak"}, {"name": "电流", "extractMethod": "time_mean"}])
        row = self.add(task, 2, {"频率": -1, "电流": -12, "频率_signal": {"missing": True}}, 55)
        report = wechat_results.render_result(self.db, task, "best")
        self.assertNotIn("频率", report)
        self.assertIn("电流  -12", report)
        detail = self.snapshot(task)["任务详细快照"][0]["最优样本 Top 5"][0]
        self.assertIsNone(detail["metrics"]["频率"])
        self.assertEqual(detail["metrics"]["电流"], -12)
        data = self.export(task)
        self.assertTrue(pd.isna(data.loc[0, "指标_频率"]))
        self.assertEqual(data.loc[0, "指标_电流"], -12)
        self.assertIn("missing", data.loc[0, "诊断_频率"])
        self.assertEqual(row.metrics_json["频率"], -1)

    def test_project_roles_override_templates_and_sweep_is_not_scored(self):
        task = self.task("sweep_a", algo={"bo": {"roleMode": "project", "roles": {"cathode_radius":"Bz"}}},
                         paramsList=[{"name": k, "isSweep": True} for k in ("Bz", "Va")],
                         targetsList=[{"name": "转换效率"}])
        self.add(task, 1, {"转换效率": 80}, ind=1, Bz=3, Va=18)
        self.add(task, 1, {"转换效率": 10}, ind=2, Bz=4, Va=18)
        report = wechat_results.render_result(self.db, task, "params")
        self.assertIn("第 1 组", report)
        self.assertIn("阴极半径  3", report)
        self.assertIn("2. 变量  18", report)
        self.assertNotIn("磁场", report)
        export = self.export(task)
        self.assertNotIn("综合得分", export.columns)
        self.assertEqual(export["所需读数完整"].tolist(), [True, True])

    def test_partial_generation_rank_and_nn_fields(self):
        task = self.task(algo={"type":"PSO","nGen":3})
        self.db.add(Generation(task_id=task.id, gen_index=1, best_score=45))
        self.add(task, 1, {"效率":45}, 45)
        row = self.add(task, 2, {"效率":61}, 61, ind=4)
        self.add(task, 2, {}, 100, valid=False, ind=5)
        card = home_summary.recent_tasks(self.db)["tasks"][0]
        self.assertEqual((card["currentGen"], card["bestEff"]), (1, "Score: 6.10e+01"))
        nn = self.task("nn_1", param_names=["x"], bounds=[[1,4]], model_id="M7",
                       online={"enable": True, "targetsList": [{"name":"P", "outputUnit":"MW"}]})
        self.add(nn, 1, {"P":12}, 1, x=2)
        facts = self.snapshot(task, nn)
        best = facts["任务概览"][0]["最佳点"]
        self.assertEqual((best["代号"], best["个体号"], best["记录ID"]), (2,4,row.id))
        config = facts["任务详细快照"][1]["算法与配置摘要"]
        self.assertEqual(config["模型版本"], "M7")
        self.assertEqual(config["优化变量"][0]["max"], 4)
        self.assertEqual(config["目标指标"][0]["outputUnit"], "MW")

    def test_conflicting_objective_and_different_comparison_scopes(self):
        cfg = {"algo":{"type":"BO-ONLINE","bo":{"objective":"missing"}},
               "targetsList":[{"name":"效率","mode":"maximize"},
                              {"name":"频率","mode":"target","target_val":5.8,"tolerance":0.1,
                               "constraints":{"enable":True,"max_diff":0.05}}]}
        tasks = [self.task("sim_"+str(i), projectRevision=str(i), env={"stableTime":i}, **cfg) for i in (2,22)]
        self.add(tasks[0], 1, {"效率": 25, "_bo":{"status":"feasible"}}, -3)
        facts = self.snapshot(*tasks)
        a, b = facts["任务概览"]
        self.assertIsNone(a["最佳点"])
        self.assertNotIn("最优样本 Top 5", facts["任务详细快照"][0])
        self.assertEqual(a["工程组"], b["工程组"])
        self.assertNotEqual(a["工程版本组"], b["工程版本组"])
        self.assertEqual(b["统计起点(ns)"], 22)
        self.assertEqual(a["实际允许区间"]["频率"]["下限"], 5.75)
        self.assertNotIn("synthetic/", json.dumps(facts))
        self.assertIn("存档原分（主目标失配）", self.export(tasks[0]).columns)

    def test_confirmation_provenance_does_not_pool_rounds(self):
        task = self.task(algo={"type":"BO-COLD","bo":{"objective":"效率"}}, targetsList=[{"name":"效率","mode":"maximize"}],
                         bo_prior_confirmations=1, extend=[{"completed":3}])
        for i,(phase,x,value,candidate) in enumerate([("reuse",9,70,None),("search",1,40,None),("confirmation",1,41,2),
                                                       ("search",2,50,None),("confirmation",2,0,4)],1):
            audit = {"phase":phase,"candidate_index":candidate,"status":"feasible" if value else "solve_error"}
            if i==1:
                audit["reuse"] = {"source":"sim_old","source_index":"3-2"}
            self.add(task,i,{"_bo":audit,"效率":value},value,bool(value),x=x)
        report = wechat_results.render_result(self.db, task, "best")
        self.assertIn("本轮候选第 4 点", report)
        self.assertIn("同参数复核 1 点，达标 0 点", report)
        self.assertIn("此前复核 1 点", report)
        data = self.export(task)
        self.assertEqual(data.loc[0,"来源位置"], "3-2")
        self.assertEqual((data.loc[4,"复核轮次"],data.loc[4,"候选点号"]), (2,4))
        link = self.snapshot(task)["任务详细快照"][0]["复核与历史来源"][-1]
        self.assertTrue(link["同参数复核"])
        self.assertEqual(link["候选点号"], 4)

    def test_new_commit_cannot_split_the_same_read_and_task_list_is_batched(self):
        task = self.task(algo={"type":"PSO","nGen":2})
        self.add(task, 1, {"效率":10}, 10)
        self.db.add(Generation(task_id=task.id, gen_index=1, best_score=10))
        self.db.commit()
        triggered = []
        def inject(conn, cursor, sql, *args):
            if not triggered and "FROM individuals" in sql:
                triggered.append(True)
                with self.factory.begin() as writer:
                    writer.add(Generation(task_id=task.id, gen_index=2, best_score=99))
                    writer.add(Individual(task_id=task.id, gen_index=2, ind_index=1, score=99, metrics_json={"效率":99}))
        event.listen(self.engine, "after_cursor_execute", inject)
        with patch.object(main,"SessionLocal", self.factory):
            data = asyncio.run(main.get_task_data(task.id, False))
            self.assertTrue(triggered)
            self.assertEqual((len(data["scatter_data"]),data["trend_data"]["axis"]), (1,[1]))
            self.assertEqual(len(asyncio.run(main.get_task_data(task.id, False))["scatter_data"]),2)
        self.db.add_all(Task(id=f"sim_{i}",status="completed",config_json={"algo":{"type":"PSO","nGen":3}})
                        for i in range(250))
        self.db.commit()
        selects = []
        event.listen(self.engine,"before_cursor_execute",lambda c,u,s,*args: selects.append(s) if s.startswith("SELECT") else None)
        with self.factory() as db:
            self.assertEqual(len(dc.get_tasks(db)),251)
        self.assertLessEqual(len(selects),4)
