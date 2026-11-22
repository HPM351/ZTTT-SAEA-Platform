import asyncio
import json
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import main
from database import Base, Individual, Task, Waveform
from engine.api_data_center import get_individual_waveform, get_task_individuals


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
