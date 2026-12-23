import asyncio
import io
import json
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import main
from database import Base, Individual, Task, Waveform
from engine.api_data_center import export_to_excel, get_individual_waveform, get_task_individuals


class HistoryWaveformTests(unittest.TestCase):
    def setUp(self):
        self.allow_payload = True
        def decode(value):
            if not self.allow_payload and "waveform_sentinel" in value:
                self.fail("Lightweight history loaded the waveform payload")
            return json.loads(value)
        engine = create_engine("sqlite://", json_deserializer=decode)
        self.addCleanup(engine.dispose)
        self.sessions = sessionmaker(bind=engine)
        Base.metadata.create_all(engine)
        self.ids = []
        with self.sessions.begin() as db:
            db.add(Task(id="demo", config_json={}))
            for position in [1, 2, 3, 4, 4, 5, 6]:
                sample = Individual(task_id="demo", gen_index=1, ind_index=position, params_json={"p": position})
                db.add(sample)
                db.flush()
                self.ids.append(sample.id)
            for index, owner, payload in [
                (1, self.ids[0], {}), (2, self.ids[1], None), (3, None, {"waveform_sentinel": [3]}),
                (4, self.ids[4], {"waveform_sentinel": [4]}), (4, None, {"waveform_sentinel": [40]}),
                (5, None, {"waveform_sentinel": [5]}), (5, None, {"waveform_sentinel": [50]}),
                (6, self.ids[6], {}),
            ]:
                db.add(Waveform(task_id="demo", individual_id=owner, gen_index=1,
                                ind_index=index, waves_json=payload))
            db.flush()
            db.execute(text("UPDATE waveforms SET waves_json = ' {  } ' WHERE ind_index=1"))
            db.execute(text("UPDATE waveforms SET waves_json = ' ' || waves_json WHERE ind_index=3"))
            db.execute(text("UPDATE waveforms SET waves_json = NULL WHERE ind_index=6"))

    def history(self, include):
        with patch.object(main, "SessionLocal", self.sessions):
            result = asyncio.run(main.get_task_data("demo", include))
        self.assertEqual(result["status"], "success", result)
        return result

    def test_light_history_and_listing_agree_without_loading_payload(self):
        self.allow_payload = False
        history = self.history(False)
        self.assertEqual(history["all_data_pool"], {})
        with self.sessions() as db:
            listing = get_task_individuals("demo", db)
        expected = dict(zip(self.ids, [False, False, True, False, True, False, False]))
        for rows in (listing["individuals"], history["scatter_data"]):
            self.assertEqual({i["id"]: i["has_waveform"] for i in rows}, expected)

    def test_full_history_keeps_unambiguous_legacy_shape_and_params(self):
        history = self.history(True)
        self.assertEqual(history["all_data_pool"], {
            "1": {"1": {"params": {"p": 1}}, "2": {"params": {"p": 2}},
                  "3": {"waveform_sentinel": [3], "params": {"p": 3}},
                  "5": {"params": {"p": 5}}, "6": {"params": {"p": 6}}},
        })

    def test_detail_accepts_unique_legacy_reference_and_prefers_explicit_id(self):
        with self.sessions() as db:
            self.assertEqual(get_individual_waveform(self.ids[2], db)["waveforms"], {"waveform_sentinel": [3]})
            self.assertEqual(get_individual_waveform(self.ids[4], db)["waveforms"], {"waveform_sentinel": [4]})
            for individual in [self.ids[0], self.ids[1], self.ids[3], self.ids[5], self.ids[6], -1]:
                with self.subTest(individual=individual), self.assertRaises(HTTPException) as caught:
                    get_individual_waveform(individual, db)
                self.assertEqual(caught.exception.status_code, 404)

    def export(self, task_id):
        """直接调导出函数，把流式响应的正文收下来读成表（不起应用，不碰真库）。"""
        with self.sessions() as db:
            response = export_to_excel(task_id, db)
        events = []

        async def run():
            async def receive():                 # 客户端没有断开：一直等到正文发完、响应把这一路取消
                await asyncio.Event().wait()

            async def send(event):
                events.append(event)

            await response({"type": "http", "method": "GET", "headers": []}, receive, send)

        asyncio.run(run())
        body = b"".join(event.get("body", b"") for event in events if event["type"] == "http.response.body")
        return pd.read_excel(io.BytesIO(body))

    def test_export_carries_the_per_model_admission_summary(self):
        models = [{"key": "objective:功率", "role": "主目标", "metric": "功率", "count": 3, "total": 4,
                   "excluded": [{"cause": "unreliable"}, {"cause": "unreliable"}]},
                  {"key": "constraint:频率", "role": "约束", "metric": "频率", "count": 2, "total": 4,
                   "excluded": []}]
        with self.sessions.begin() as db:
            db.add(Task(id="models", config_json={"algo": {"type": "BO-COLD"}, "targetsList": []}))
            db.add(Individual(task_id="models", gen_index=1, ind_index=1, score=1.0,
                              metrics_json={"_bo": {"phase": "search", "selection_audit": {"models": models}}}))
        exported = self.export("models")
        self.assertEqual(exported["逐模型准入"].tolist(),
                         ["功率 3/4 点（信号不可信 2）；频率 2/4 点"])

    def test_export_names_the_score_column_after_what_it_is_for_this_algorithm(self):
        targets = [{"name": "频率偏差 (GHz)", "mode": "minimize"}, {"name": "功率 (GW)", "mode": "maximize"}]
        configs = {
            "bo": {"algo": {"type": "BO-COLD", "bo": {"objective": "频率偏差 (GHz)"}}, "targetsList": targets},
            "ga": {"algo": {"type": "SAEA-GA"}, "targetsList": targets},
        }
        with self.sessions.begin() as db:
            for task_id, config in configs.items():
                db.add(Task(id=task_id, config_json=config))
                for index, score in enumerate([-0.30, None], 1):
                    db.add(Individual(task_id=task_id, gen_index=index, ind_index=index, score=score))
        bo = self.export("bo")
        self.assertEqual(list(bo.columns)[:4], ["代数(Gen)", "个体编号(No.)", "可行点的频率偏差 (GHz)", "是否有效(起振)"])
        # 混合 BO 的最小化目标在库里是相反数：导出的是真实值
        self.assertEqual(bo["可行点的频率偏差 (GHz)"].notna().tolist(), [True, False])
        self.assertAlmostEqual(bo["可行点的频率偏差 (GHz)"].dropna().tolist()[0], 0.30)
        ga = self.export("ga")
        self.assertEqual(list(ga.columns)[:4], ["代数(Gen)", "个体编号(No.)", "综合得分", "是否有效(起振)"])
        self.assertEqual(ga["综合得分"].dropna().tolist(), [-0.30])
