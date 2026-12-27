"""End-to-end BO tests in an isolated database. Both solvers are replaced."""
import io
import json
import math
import re
import threading
import sys
import time
from engine import magic_queue as mq, magic_results as mr, magic_store as ms
from engine.api_settings import get_session_token
from database import MagicRun
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import test_magic_rebuild as fixtures
import test_workflow_bo as workflow
from database import Task, Checkpoint
from engine import magic_source, magic_output, magic_bridge, magic_confirmation, task_runtime
from schemas import BoConfig


_real_launch = mq._launch


def log(ns=19, end=True):
    return ("EM Time step          =  1.00000000D-11\n"
            f"EM run time          =  {ns*1.e-9:.9E}\n"
            f"Number of time steps = {ns*100}\n" +
            ("*** Simulation completed successfully. ***\n" if end else ""))


def table(ns=19):
    s = ["Time\tS.DA at EXITAREA\tE.DL at GAPLINE\tE.J_DRIVER.DV at GAPLINE\t"
         "EMITTED CURRENT at EMITTER\tE1 at RFOUT\tE2 at RFOUT",
         "TIME (SEC)\twatts\tvolts\twatts\tamps\tV/m\tvolts/m"]
    for n in range(1, ns*100+1):
        s.append(f"{n*1.e-11:.10E}\t-123.5\t6D+05\t200\t-1\t{math.sin(2*math.pi*n*.03)}\t0")
    return "\n".join(s)+"\n"


def binary(path):
    data = bytearray(32768)
    data[:2] = b"MZ"
    data[60:64] = (128).to_bytes(4, "little")
    data[128:132] = b"PE\x00\x00"
    path.write_bytes(data)
    return path


class MagicReadoutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root/"verify.log"
        self.table = self.root/"Observe_Table.txt"
        self.log.write_text(log(), encoding="ascii")
        self.table.write_text(table(), encoding="ascii")

    def test_native_columns_units_signed_values_and_spectrum(self):
        res = magic_output.collect(self.root, 3., 19.)
        self.assertFalse(res["issues"], res)
        self.assertTrue(res["log"]["full_duration"])
        self.assertEqual(res["table"]["actual_window_ns"], [3., 19.])
        data = res["table"]["readings"]
        self.assertAlmostEqual(data["netflux"]["mean"], -123.5)
        self.assertAlmostEqual(data["gapvolts"]["mean"], 600000.)
        self.assertAlmostEqual(data["oute1"]["peak"]["GHz"], 3., delta=.01)
        self.assertIsNone(data["oute2"]["peak"])
        self.assertNotIn("efficiency", data)
        self.assertNotIn("agreement", res)

    def test_native_invalid_and_partial_do_not_succeed(self):
        for content in [table(4), table().replace("SEC", "cpu"), table().replace("watts", "GW", 1),
                        table().replace("6D+05", "nan", 1), table().replace("volts", "amps", 1),
                        table().replace("E2 at RFOUT", "E1 at RFOUT"),
                        table().replace("E.DL at GAPLINE", "unknown"),
                        table().replace("2.0000000000E-11", "1.0000000000E-11"),
                        table() + "2e-8\t3\n"]:
            self.table.write_text(content, encoding="ascii")
            self.assertTrue(magic_output.collect(self.root, 3., 19.)["issues"])
        self.table.write_text(table(), encoding="ascii")
        for content in (log(1), log(19, False), log()+"*** ERROR ***\n",
                        log().replace("= 1900", "= 1"), "Simulation completed successfully\n"):
            self.log.write_text(content, encoding="ascii")
            self.assertTrue(magic_output.collect(self.root, 3., 19.)["issues"])
        self.assertFalse(magic_output.table_summary(self.table, 19., 19.)["window_covered"])
        self.table.unlink()
        self.assertIsNone(magic_output.collect(self.root, 3., 19.)["table"])

    def test_abort_takes_precedence_over_success_banners_but_not_normal_statistics(self):
        valid = log()+"TERMINATE option = ERROR\nNo input errors.\nSTATISTICS INITIAL CREATED SYSTEM ERROR\n"
        self.log.write_text(valid, encoding="ascii")
        self.assertFalse(magic_output.log_summary(self.log, 19.)["error_marker"])
        for raw in ("*** ABORT *** CODE ERROR AT: Expand_Groups: code exit!; CONDITION: OKAY",
                    "*** Error in routine Expand_Groups", "*** Failure using Allocating groups",
                    "Execution terminated by abort."):
            self.log.write_text(valid+raw+"\n", encoding="ascii")
            info = magic_output.log_summary(self.log, 19.)
            self.assertTrue(info["error_marker"])
            self.assertIn("MAGIC", info["failure"])
            self.assertTrue(magic_output.collect(self.root, 3., 19.)["issues"])

    def test_boundary_diagnosis_survives_generic_native_abort(self):
        self.log.write_text(log()+"*** Contiguous perimeter violation!\n"
                            "*** ABORT *** CODE ERROR AT: See section 2.4 of the MAGIC Users Manual.\n"
                            "Execution terminated by abort.\n", encoding="ascii")
        item = magic_output.log_summary(self.log, 19.)
        self.assertTrue(item["error_marker"])
        self.assertIn("Contiguous perimeter violation", item["failure"])
        self.assertIn("外边界", item["failure"])

    def test_new_voltage_and_driver_columns_keep_signed_values_and_units(self):
        old = table().splitlines()
        new = [old[0]+"\tFIELD_INTEGRAL E.DL @GAPREF\tJ_DRIVER.DA at GAPLINE",
               old[1]+"\tvolts\tamps", *(line+"\t-600000\t-1.25" for line in old[2:])]
        self.table.write_text("\n".join(new), encoding="ascii")
        summary = magic_output.collect(self.root, 3., 19.)
        self.assertFalse(summary["issues"])
        readings = summary["table"]["readings"]
        self.assertAlmostEqual(readings["refvolts"]["mean"], -600000)
        self.assertAlmostEqual(readings["driveamps"]["mean"], -1.25)
        self.table.write_text("\n".join(new).replace("J_DRIVER.DA at GAPLINE", "J_DRIVER.DA at GAPREF"), encoding="ascii")
        self.assertTrue(magic_output.collect(self.root, 3., 19.)["issues"])

    def test_object_and_measurement_match_exactly(self):
        valid = table()
        for before, after in (("S.DA at EXITAREA", "S.DA at NOTEXITAREA"),
                              ("S.DA at EXITAREA", "S.DA at EXITAREA,FILTER"),
                              ("E1 at RFOUT", "E10 at RFOUT"), ("E1 at RFOUT", "E1 at RFOUT2"),
                              ("EMITTED CURRENT at EMITTER", "EMITTED CURRENT at EMITTER3"),
                              ("EMITTED CURRENT at EMITTER", "EMITTED ION CURRENT at EMITTER"),
                              ("E.J_DRIVER.DV at GAPLINE", "E.J_DRIVER.DV at OTHER"),
                              ("E.J_DRIVER.DV at GAPLINE", "E.J_DRIVER.DV at OSYS$VOLUME"),
                              ("E.DL at GAPLINE", "FFT E.DL at GAPLINE")):
            with self.subTest(title=after):
                self.table.write_text(valid.replace(before, after), encoding="ascii")
                res = magic_output.collect(self.root, 3., 19.)
                self.assertTrue(res["issues"])
                self.assertEqual(len(res["table"]["readings"]), 5)
                self.assertIn(after, res["table"]["ignored_columns"])
        original = valid.replace("S.DA at EXITAREA", "FIELD_POWER S.DA @EXITAREA-#4.1")
        original = original.replace("E1 at RFOUT", "Erho at RFOUT").replace("E2 at RFOUT", "OBS$oute2")
        original = original.replace("EMITTED CURRENT", "EMITTED ELECTRON CURRENT")
        self.table.write_text(original, encoding="ascii")
        self.assertFalse(magic_output.collect(self.root, 3., 19.)["issues"])

    def test_table_time_conflicts_with_log(self):
        self.log.write_text(log(1), encoding="ascii")
        res = magic_output.collect(self.root, 3., 19.)
        self.assertTrue(res["table"]["time_conflict"])
        self.assertFalse(res["table"]["window_covered"])
        self.assertFalse(res["table"]["readings"])
        self.assertEqual(res["table"]["end_ns"], 19)
        self.assertNotIn("actual_window_ns", res["table"])

    def test_local_path_only_and_freshness(self):
        deck = self.root/"verify.m3d"
        deck.write_bytes(b"fixture")
        exe = self.root/"magic3d_Dbl.exe"
        binary(exe)
        with patch.object(magic_bridge, "get_magic_config", return_value={"exe":str(exe)}), \
             patch.object(magic_bridge.subprocess, "Popen") as spawn, \
             patch.object(magic_bridge.subprocess, "run", return_value=Mock(returncode=0, stdout="")):
            self.assertFalse(magic_bridge.run_magic(deck, expected_sha256=magic_source.fingerprint(deck))["launched"])
            self.log.unlink()
            self.table.unlink()
            self.assertFalse(magic_bridge.run_magic(deck, expected_sha256="0"*64)["launched"])
            self.assertFalse(magic_bridge.run_magic(deck, expected_sha256=magic_source.fingerprint(deck),
                             before_launch=lambda: deck.write_bytes(b"changed"))["launched"])
            spawn.assert_not_called()

    def test_default_and_legacy_configs(self):
        for payload in ({}, {"confirmationMode": "magic"}, {"confirmationCount": 3},
                        {"confirmationMode": "magic", "confirmationCount": 2}):
            bo = BoConfig(**payload)
            self.assertEqual((bo.confirmationMode, bo.confirmationCount), ("off", 0))
        with self.assertRaises(ValueError):
            BoConfig(confirmationMode="cst")


class MagicWorkflowTests(unittest.TestCase):
    request = workflow.PointWorkflowTests.request
    start = workflow.PointWorkflowTests.start
    rows = workflow.PointWorkflowTests.rows
    variable = staticmethod(workflow.PointWorkflowTests.variable)
    copy_mode = workflow.PointWorkflowTests.copy_mode

    def setUp(self):
        workflow.PointWorkflowTests.setUp(self)
        entries = fixtures.fixture()
        self.source.write_bytes(fixtures.pack(entries))
        self.orig = magic_source.fingerprint(self.source)
        self.payload["paramsList"] = [{**self.variable("V"), "min":100, "max":110, "val":100}]
        del self.options["confirmationCount"]
        self.options.update(maxCalls=4, reuse={"enabled": False, "verify": 0})
        self.solver.side_effect = [{"cost": 5}, {"cost": 1}, {"cost": 2}]
        workflow.PointWorkflowTests.existing_results(self)
        self.exe = self.source.with_name("magic3d_Dbl.exe")
        binary(self.exe)
        self.config = {"exe": str(self.exe)}
        self.launch = Mock(side_effect=self.spawn)
        self.scenario = "ok"
        self.client.headers.update({"X-HPM-Token": get_session_token()})
        for replacement in [patch.dict(magic_source._PROFILES, {
                    magic_source.history_id(entries[1][1]["history"], "ctx12"): "ctx12"}),
                patch.object(magic_bridge, "get_magic_config", return_value=self.config),
                patch.object(ms, "get_data_dir", return_value=self.source.parent),
                patch.object(ms, "SessionLocal", self.sessions),
                patch.object(mq, "SessionLocal", self.sessions),
                patch.object(mq.dispatcher, "start"),
                patch.object(mq, "_launch", self.launch)]:
            replacement.start()
            self.addCleanup(replacement.stop)

    def spawn(self, row, here, exe):
        self.assertEqual(self.exe, exe)
        self.assertTrue(self.environment.close.called)
        self.assertEqual(here, ms.folder(row.id, row.attempt))
        self.write_outputs(here)
        process = Mock(returncode=2 if self.scenario == "error" else 0)
        process.poll.return_value = process.returncode
        return process, {"pid": 0}

    def write_outputs(self, here):
        text = (here/"verify.m3d").read_text("ascii")
        tag = re.search(r"HPM-[A-F0-9]{24}", text)[0]
        if self.scenario == "wrong":
            tag = "HPM-" + "0"*24
        if self.scenario == "tamper":
            (here/"verify.m3d").write_bytes(b"changed")
        n = 1 if self.scenario == "short" else 19
        (here/"verify.log").write_text("Input File: verify.m3d\n" + tag + "\n"+log(n), encoding="ascii")
        # Small genuine ASCII record layout. No solver or executable is started.
        raw = "!DMP FORMAT: ASCII PRECISION:DOUBLE TYPE:GRD\n File: verify.m3d\n" + tag + "\n"
        if self.scenario == "exit_zero_abort":
            (here/"verify.log").write_text("Input File: verify.m3d\n"+tag+"\nNo input errors.\n"
                "*** Error in routine Expand_Groups\n*** Failure using Allocating groups\n"
                "*** Error is The dynamic area cannot be reserved because of insufficient area.\n"
                "*** ABORT *** CODE ERROR AT: Expand_Groups: code exit!; CONDITION: OKAY\n"
                "Execution terminated by abort.\n", encoding="ascii")
            (here/"verify.grd").write_text(raw, encoding="ascii")
            return
        units = {"gapvolts": "Volts", "refvolts": "Volts", "driveamps": "amps", "emitamps": "amps",
                 "sourcework": "Watts", "netflux": "Watts"}
        for i, cmd in enumerate(mr._commands(text), 1):
            if "NODUMP" in cmd:
                continue
            key = re.search(r"SUFFIX\s+(\S+)", cmd)[1]
            title = mr._command_name(cmd) + f"-#{i}.1"
            unit = units.get(key, "V/m")
            raw += (" $DMP$DMP$DMP$DMPSTARTBLOCK 0\n OBSERVE 1.9E-08 1 42\n "+title+
                    "\n 1\n MAGIC3D\n 1\n $$$ARRAY_ "+str(n*100)+"_BY_ 1_BY_ 1\n 1\n Time  (sec) $$$RANGE\n"
                    " 1\n "+unit+" $$$RANGE\n 1\n Time 19 ns\n "+str(n*100)+"\n")
            raw += "".join(f" {t*1e-11:.12E} {t*1.25:.9E}\n" for t in range(1, n*100+1))
        (here/"verify.grd").write_text(raw+" $DMP$DMP$DMP", encoding="ascii")

    def enqueue(self, task, indices=None, batch="f"*32):
        preview = self.request("POST", f"magic/tasks/{task}/inspect", json={"indices":indices or []})
        return self.request("POST", f"magic/tasks/{task}/runs",
                            json=dict(indices=indices or [], batch=batch, parallel=2,
                                      digests=[r["digest"] for r in preview]))["runs"]

    def run_one(self, row):
        mq._run(row["id"], threading.Event())
        return self.request("GET", "magic/runs/"+row["id"])

    def test_workbench_reads_original_and_exports_all_samples(self):
        task = self.start()
        tasks = self.request("GET", "magic/tasks")
        self.assertIn(task, {item["id"] for item in tasks})
        point = self.request("GET", f"magic/tasks/{task}/cst/2")
        self.assertEqual(point["index"], 2)
        self.assertEqual({i["name"]: i["value"] for i in point["targets"]}["cost"], 1)
        row = self.enqueue(task)[0]
        item = self.run_one(row)
        key = next(ch["id"] for ch in item["catalog"]["channels"] if ch["key"].lower() == "oute1")
        response = self.client.get("/api/magic/runs/" + row["id"] + "/export/" + key)
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.headers["content-type"])
        lines = response.content.decode("utf-8-sig").splitlines()
        self.assertEqual(len(lines), 1901)
        self.assertEqual(lines[0].split(",")[0], "ns")
        self.assertAlmostEqual(float(lines[1].split(",")[0]), 0.01)
        self.assertAlmostEqual(float(lines[-1].split(",")[1]), 2375.)
        self.assertEqual(len(self.rows(task)), 3)

    def test_imported_frame_http_matches_raw_grid(self):
        from test_magic_results import block
        folder = self.source.parent / "frames"
        folder.mkdir()
        deck = folder / "probe.m3d"
        deck.write_text("SYSTEM POLAR;\nDURATION 4.ns;\n"
                        "OBSERVE FIELD E1 rfout SUFFIX oute1 DUMP WRITE_TABLE;\n", encoding="ascii")
        deck.with_suffix(".log").write_text(
            "Input File: probe.m3d\nEM Time step = 1.0D-9\nEM run time = 4.0D-9\n"
            "Number of time steps = 4\n*** Simulation completed successfully. ***\n", encoding="ascii")
        (folder / "Observe_Table.txt").write_text("Time\tE1 at RFOUT\nTIME (SEC)\tvolts/m\n"
                                                  "1.0E-9\t1\n4.0E-9\t2\n", encoding="ascii")
        body = "2\n0.01 0.03\n3\n-1.0 0.0 1.0\n1.0 2.0\n3.0 4.0\n5.0 6.0"
        grid = block("SOLIDFILL", "FIELD ERHO @FACE,SHADE", "2_BY_ 3_BY_ 1", body, 3)
        deck.with_suffix(".fld").write_text("!DMP FORMAT: ASCII PRECISION:DOUBLE TYPE:FLD\n"+grid,
                                            encoding="ascii")
        item = self.request("POST", "magic/import", json={"path": str(deck)})
        info = self.request("GET", "magic/runs/" + item["id"])
        seq, = info["catalog"]["sequences"]
        image = self.request("GET", "magic/runs/" + item["id"] + "/frame/" + seq["id"] + "/0")
        self.assertEqual((image["count"], image["z"]), (6, [1, 2, 3, 4, 5, 6]))
        self.assertAlmostEqual(image["time_ns"], 3.)
        self.launch.assert_not_called()

    def test_old_report_url_serves_matching_persisted_report(self):
        task = self.start()
        with self.sessions.begin() as db:
            obj = db.get(Task, task)
            cfg = obj.config_json
            algo = cfg["algo"]
            obj.config_json = {**cfg, "algo": {**algo, "bo": {**algo["bo"], "confirmationMode": "magic"}}}
            checkpoint = db.get(Checkpoint, task)
            old = checkpoint.state_json
            state = old["bo_state"]
            report = dict(format=magic_confirmation.FORMAT, task_id=task, run_id="1"*32, status="skipped",
                          search_calls=algo["nGen"], project_revision=cfg["projectRevision"],
                          record_count=len(state["records"]), message="legacy export", note="fixture")
            checkpoint.state_json = {**old, "bo_state": {**state, "magic_review": report}}
        response = self.client.get(f"/api/tasks/{task}/magic-report")
        self.assertEqual(response.status_code, 200)
        with ZipFile(io.BytesIO(response.content)) as archive:
            self.assertEqual(json.loads(archive.read("comparison.json")), report)
            self.assertIn(b"legacy export", archive.read("comparison.html"))
        self.launch.assert_not_called()

    def test_search_stops_no_reservation_and_no_solver_before_explicit_submit(self):
        self.options.update(confirmationMode="magic")
        preview = self.request("POST", "bo/preview", json={"config": self.payload, "maxCalls": 4})
        self.assertEqual((preview["budget"]["search"], preview["budget"]["confirmation"]), (2, 0))
        self.assertNotIn("magic", preview)
        task = self.start()
        self.assertEqual(self.solver.call_count, 3)
        self.assertIsNone(self.request("GET", f"tasks/{task}/individuals")["magic_review"])
        self.assertFalse(list(self.archive.rglob("verify.m3d")))
        self.assertEqual(self.request("GET", "magic/runs")["runs"], [])
        self.launch.assert_not_called()
        self.assertEqual(self.client.get(f"/api/tasks/{task}/magic-report").status_code, 404)
        winner = self.request("GET", f"magic/tasks/{task}")
        self.assertEqual(winner["best"], 2)
        self.assertTrue(winner["pinned"])

    def test_archive_is_deterministic_and_no_display_numbers_reserved(self):
        task = self.start()
        address = f"/api/magic/tasks/{task}/inputs"
        one, two = [self.client.post(address, json={"indices": [3, 1]}) for _ in range(2)]
        self.assertEqual(one.status_code, 200, one.content[:180])
        self.assertEqual(one.content, two.content)
        export = self.request("POST", f"magic/tasks/{task}/export", json={"indices": [3, 1]})
        self.assertEqual(Path(export["path"]).parent, ms.root() / "exports")
        self.assertEqual(Path(export["path"]).read_bytes(), one.content)
        self.assertEqual(export["size"], len(one.content))
        self.assertEqual(self.request("GET", "magic/runs")["runs"], [])
        with ZipFile(io.BytesIO(one.content)) as z:
            self.assertEqual(len(z.namelist()), 10)
            for prefix, idx in (("01-CST-3/", 3), ("02-CST-1/", 1)):
                mapping = json.loads(z.read(prefix+"mapping.json"))
                self.assertTrue(mapping["readback"]["passed"])
                self.assertEqual(mapping["candidate"]["index"], idx)
                self.assertEqual(mapping["source"]["sha256"], self.orig)
                self.assertIn(b"PHASESPACE AXES", z.read(prefix+"verify.m3d"))
        self.assertEqual(self.request("GET", f"magic/tasks/{task}")["next_no"], 4)
        self.launch.assert_not_called()
        for invalid in ([1, 1], [4], [1, 2, 3, 4, 5, 6], [True]):
            self.assertEqual(self.client.post(address, json={"indices": invalid}).status_code, 422)

    def test_checked_inputs_and_order_idempotency_and_no_training_write(self):
        task = self.start()
        before = self.rows(task)
        with self.sessions() as db:
            state = db.get(Checkpoint, task).state_json
        checks = self.request("POST", f"magic/tasks/{task}/inspect", json={"indices": [3, 1]})
        self.assertIn("模型截面核对", checks[0]["sections"])
        self.assertGreater(checks[0]["review"]["angular_checks"], 0)
        self.assertFalse(checks[0]["review"]["native_grid_verified"])
        self.assertEqual(checks[0]["review"]["metrics"][-1]["status"], "无同口径结果")
        no_preview = {"batch":"a"*32, "indices":[3, 1]}
        self.assertEqual(self.client.post(f"/api/magic/tasks/{task}/runs", json=no_preview).status_code, 422)
        reversed_order = dict(no_preview, digests=[r["digest"] for r in reversed(checks)])
        self.assertEqual(self.client.post(f"/api/magic/tasks/{task}/runs", json=reversed_order).status_code, 422)
        invalid = {"batch": "a"*32, "indices": [3, 1], "digests": ["changed"]}
        self.assertEqual(self.client.post(f"/api/magic/tasks/{task}/runs", json=invalid).status_code, 422)
        rows = self.enqueue(task, [3, 1])
        self.assertEqual([(r["source_index"], r["display_no"]) for r in rows], [(3, 4), (1, 5)])
        self.assertEqual(rows, self.enqueue(task, [3, 1]))
        self.assertEqual(self.client.delete("/api/tasks/"+task).status_code, 409)
        self.assertFalse(self.request("GET", f"extend_optimization/{task}")["extendable"])
        duplicate = self.client.post(f"/api/magic/tasks/{task}/runs", json={
            "indices": [3], "batch": "b"*32, "digests": [checks[0]["digest"]]})
        self.assertEqual(duplicate.status_code, 422)
        self.assertIn("已有复核在进行", duplicate.text)
        for row in reversed(rows):
            result = self.run_one(row)
            self.assertEqual(result["status"], "completed", result["message"])
            self.assertEqual(result["log"]["steps"], 1900)
            self.assertEqual(result["display_no"], row["display_no"])
            self.assertEqual(result["candidate"]["parameters"], before[row["source_index"]-1]["params_json"])
            response = self.client.get("/api/magic/runs/"+row["id"]+"/download")
            self.assertEqual(response.status_code, 200)
            with ZipFile(io.BytesIO(response.content)) as z:
                self.assertIn("verify.grd", z.namelist())
                self.assertFalse(json.loads(z.read("report.json"))["physical_equivalence_verified"])
        self.assertEqual(self.rows(task), before)
        with self.sessions() as db:
            self.assertEqual(db.get(Checkpoint, task).state_json, state)
        self.assertEqual(self.enqueue(task, batch="a"*32)[0]["display_no"], 6)
        self.assertEqual(self.solver.call_count, 3)

    def test_no_feasible_allows_measured_contrast_but_no_best(self):
        self.payload["targetsList"][0]["constraints"] = {"enable": True, "max": .01}
        task = self.start()
        info = self.request("GET", f"magic/tasks/{task}")
        self.assertIsNone(info["best"])
        self.assertTrue(all(q["selectable"] and not q["feasible"] for q in info["candidates"]))
        path = f"/api/magic/tasks/{task}/inputs"
        self.assertEqual(self.client.post(path, json={}).status_code, 422)
        self.assertEqual(self.client.post(path, json={"indices": [2]}).status_code, 200)

    def test_source_lost_or_changed_no_silent_fallback(self):
        task = self.start()
        self.source.write_bytes(b"other project")
        path = f"/api/magic/tasks/{task}/inputs"
        self.assertEqual(self.client.post(path, json={}).status_code, 200)
        self.assertEqual(self.client.post(path, json={"project": str(self.source)}).status_code, 422)
        next(self.archive.glob("*/magic_review/origin-*.json")).write_bytes(b"modified")
        self.assertEqual(self.client.post(path, json={}).status_code, 422)
        self.launch.assert_not_called()

    def test_unsupported_source_can_still_optimize(self):
        self.source.write_bytes(b"other project")
        task = self.start()
        self.assertEqual(self.solver.call_count, 3)
        self.assertEqual(self.client.post(f"/api/magic/tasks/{task}/inputs", json={}).status_code, 422)
        self.launch.assert_not_called()

    def test_missing_solver_can_still_export(self):
        self.config["exe"] = ""
        task = self.start()
        self.assertEqual(self.client.post(f"/api/magic/tasks/{task}/inputs", json={}).status_code, 200)
        checks = self.request("POST", f"magic/tasks/{task}/inspect", json={})
        missing = self.client.post(f"/api/magic/tasks/{task}/runs",
                                   json={"batch":"b"*32, "digests": [checks[0]["digest"]]})
        self.assertEqual(missing.status_code, 422)
        self.assertIn("可执行文件", missing.text)
        self.launch.assert_not_called()

    def test_cancel_retry_keeps_number_and_preserves_previous_attempt(self):
        task = self.start()
        first, second = self.enqueue(task, [1, 2])
        api = "magic/runs/"+first["id"]
        self.request("POST", api+"/cancel")
        self.assertEqual(self.run_one(first)["status"], "cancelled")
        self.assertEqual(self.run_one(second)["status"], "completed")
        with patch.object(ms.magic_source, "GENERATOR_VERSION", "test-next-version"):
            self.assertFalse(self.request("GET", api)["inputs_current"])
            self.assertEqual(self.client.get("/api/"+api+"/download").status_code, 200)
            stale = self.client.post("/api/"+api+"/retry")
            self.assertEqual(stale.status_code, 422)
            self.assertIn("重新预览", stale.text)
            self.assertFalse(ms.folder(first["id"], 2).exists())
        retry = self.request("POST", api+"/retry")
        self.assertEqual((retry["attempt"], retry["display_no"]), (2, 4))
        self.scenario = "error"
        self.assertEqual(self.run_one(first)["status"], "failed")
        self.scenario = "ok"
        self.request("POST", api+"/retry")
        done = self.run_one(first)
        self.assertEqual((done["status"], done["attempt"], done["display_no"]), ("completed", 3, 4))
        self.assertEqual([r["status"] for r in done["attempts"]], ["cancelled", "failed"])
        self.assertTrue((ms.folder(first["id"], 2)/"verify.grd").exists())
        self.assertEqual(len(self.rows(task)), 3)

    def test_exit_zero_with_particle_allocation_abort_fails_before_empty_grd(self):
        task = self.start()
        self.scenario = "exit_zero_abort"
        result = self.run_one(self.enqueue(task, [1])[0])
        self.assertEqual(result["status"], "failed")
        self.assertIn("Expand_Groups", result["message"])
        self.assertIsNone(result["catalog"])
        self.assertEqual(len(self.rows(task)), 3)

    def test_bad_outputs_quarantine_and_block_new_launch(self):
        task = self.start()
        rows = self.enqueue(task, [1,2,3])
        self.scenario = "wrong"
        bad = self.run_one(rows[0])
        self.assertEqual(bad["status"], "quarantined", bad)
        self.assertIsNone(bad["catalog"])
        queue = mq.Dispatcher()
        with patch.object(queue, "_spawn") as spawn:
            self.assertTrue(queue._dispatch())
            spawn.assert_not_called()
        self.request("POST", "magic/runs/"+bad["id"]+"/acknowledge")
        self.scenario = "short"
        self.assertEqual(self.run_one(rows[1])["status"], "incomplete")
        self.scenario = "tamper"
        self.assertEqual(self.run_one(rows[2])["status"], "quarantined")
        self.assertEqual(len(self.rows(task)), 3)

    def test_five_slots_in_click_order_and_stale_form(self):
        self.payload["algo"]["nGen"] = 3
        self.options["maxCalls"] = 6
        self.solver.side_effect = [{"cost": x} for x in (5,1,2,3,4)]
        task = self.start(5)
        path = f"magic/tasks/{task}"
        old = self.request("GET",path)
        order = [5,3,1,4,2]
        checks = self.request("POST", path+"/inspect", json=dict(indices=order, view_id=old["view_id"]))
        req = dict(indices=order, batch="b"*32, parallel=5, view_id=old["view_id"],
                   digests=[c["digest"] for c in checks])
        rows = self.request("POST",path+"/runs",json=req)["runs"]
        self.assertEqual([r["source_index"] for r in rows],order)
        self.assertEqual([r["display_no"] for r in rows],[6,7,8,9,10])
        self.assertEqual(self.request("POST",path+"/runs",json=req)["runs"],rows)
        self.assertEqual(self.client.post("/api/"+path+"/inputs",json={"view_id":old["view_id"]}).status_code,422)
        queue = mq.Dispatcher()
        with patch.object(queue, "_spawn") as start, patch.object(mq,"_constraints",return_value=""):
            self.assertTrue(queue._dispatch())
            self.assertEqual(start.call_count,5)
        self.launch.assert_not_called()

    def test_manual_reports_and_excel_separate_from_optimization(self):
        from openpyxl import load_workbook
        task = self.start()
        row = self.enqueue(task,[1])[0]
        result = self.run_one(row)
        rid = row["id"]
        self.assertEqual(result["status"], "completed")
        root = ms.folder(rid, 1)
        response = self.client.get("/api/magic/runs/"+rid+"/report")
        self.assertEqual(response.status_code, 200)
        with ZipFile(io.BytesIO(response.content)) as z:
            rendered = z.read("comparison.html")
            self.assertEqual(rendered,(root/"comparison.html").read_bytes())
            self.assertIn("手动选取".encode(),rendered)
            self.assertNotIn(b"<script",rendered)
            report = json.loads(z.read("report.json"))
        self.assertEqual(report["mode"], "manual")
        self.assertIn("观测与比较口径".encode(), rendered)
        self.assertTrue(all(not m["missing"] for m in report["input"]["review"]["metrics"]))
        self.assertEqual(report["cst"]["index"],1)
        self.assertEqual(report["display_no"],4)
        self.assertFalse(report["physical_equivalence_verified"])
        self.assertEqual(report["cst"]["recorded_window_start_ns"], 3)
        self.assertFalse(report["magic"]["table"]["readings"])
        self.assertIsNone(report["magic"]["table"]["requested_window_ns"])
        self.assertIn("未手动选择".encode(), rendered)
        self.assertFalse(any("mean" in c for c in report["native"]["channels"]))
        # Simulate a previous database with automatically calculated CST-based values.
        old = dict(actual_window_ns=[3, 19], samples=1600, readings={
            "netflux": dict(label="旧统计", unit="W", mean=999, mode="原始", column="netflux")})
        with self.sessions.begin() as db:
            record = db.get(MagicRun, rid)
            self.assertNotIn("observations", record.detail)
            record.detail = {**record.detail, "observations": old}
            record.catalog = {**record.catalog, "channels": [
                {**c, "min": -99, "max": 99, "mean": 999} for c in record.catalog["channels"]]}
        base = "/api/magic/runs/"+rid
        detail = self.client.get(base).json()
        for c in detail["catalog"]["channels"]:
            self.assertFalse({"min","max","mean"} & c.keys())
        with ZipFile(io.BytesIO(self.client.get(base+"/report").content)) as z:
            self.assertEqual(z.read("comparison.html"), rendered)
            self.assertEqual(json.loads(z.read("report.json")), report)
        with ZipFile(io.BytesIO(self.client.get(base+"/report?left=1&right=2").content)) as z:
            manual = json.loads(z.read("report.json"))["magic"]["table"]
            self.assertIn("MAGIC 手选区间".encode(), z.read("comparison.html"))
        self.assertEqual(set(manual["readings"]), set(mr.GENERATED_TARGETS))
        self.assertEqual(manual["requested_window_ns"], [1,2])
        self.assertEqual(manual["actual_window_ns"], [1,2])
        self.assertAlmostEqual(manual["readings"]["netflux"]["mean"], 187.5)
        self.assertFalse(manual["issues"])
        self.assertEqual((root/"comparison.html").read_bytes(), rendered)
        with self.sessions() as db:
            record = db.get(MagicRun, rid)
            self.assertEqual(record.detail["observations"], old)
            self.assertEqual(record.catalog["channels"][0]["mean"], 999)
        with io.BytesIO(self.client.get(f"/api/tasks/{task}/export").content) as buf:
            wb=load_workbook(buf)
            self.assertEqual(wb["CST_Opt_Data"].max_row,4)
            self.assertIn("MAGIC复核记录",wb.sheetnames)
            cells=[cell for record in wb["MAGIC复核记录"].iter_rows() for cell in record]
            self.assertTrue(any(c.value=="MAGIC" for c in cells))
            self.assertTrue(any(c.value=="CST" for c in cells))
            self.assertFalse(any("旧统计" in str(c.value) for c in cells))
            self.assertTrue(any("未手动选择" in str(c.value) for c in cells))
            self.assertFalse(any(c.data_type=="f" for c in cells))
            wb.close()
        info=self.request("POST","magic/preview",json={"path":str(root)})
        with (root/"verify.log").open("ab") as f:
            f.write(b"more")
        self.assertEqual(self.client.post("/api/magic/import",json={
            "path":str(root), "preview_id": info["preview_id"]}).status_code,422)
        external = self.request("POST", "magic/import",json={"path":str(root),"name":"<unsafe>"})
        with self.sessions() as db:
            self.assertNotIn("observations", db.get(MagicRun, external["id"]).detail)
        with ZipFile(io.BytesIO(self.client.get("/api/magic/runs/"+external["id"]+"/report").content)) as z:
            html=z.read("comparison.html")
            self.assertIn(b"&lt;unsafe&gt;",html)
            self.assertNotIn(b"<unsafe>",html)
            self.assertIsNone(json.loads(z.read("report.json"))["cst"])

    def test_statistics_require_two_endpoints_and_allow_selection_before_cst_reference(self):
        task = self.start()
        row = self.enqueue(task, [1])[0]
        with patch.object(mr, "summary", side_effect=AssertionError("automatic time-domain summary")):
            result = self.run_one(row)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["candidate"]["recorded_window_start_ns"], 3)
        key = next(c["id"] for c in result["catalog"]["channels"] if c["key"].lower()=="oute1")
        base = "/api/magic/runs/"+row["id"]
        for path in ("/stats", "/spectrum/"+key, "/report", "/curve/"+key):
            for query in ("?left=1", "?right=2", "?left=2&right=2", "?left=5&right=2",
                          "?left=-1&right=10", "?left=0&right=Inf"):
                self.assertEqual(self.client.get(base+path+query).status_code, 422, path+query)
        for path in ("/stats", "/spectrum/"+key):
            self.assertEqual(self.client.get(base+path).status_code,422)
        raw = self.client.get(base+"/curve/"+key).json()
        self.assertLess(raw["xmin"],1.)
        self.assertEqual(raw["count"], 1900)
        self.assertFalse({"min","max","mean"} & raw.keys())
        query = "?left=1&right=2"
        trace = self.client.get(base+"/curve/"+key+query).json()
        self.assertTrue(trace["covered"])
        self.assertEqual([trace["xmin"], trace["xmax"], trace["count"]], [1,2,101])
        self.assertAlmostEqual(trace["mean"],187.5)
        power = self.client.get(base+"/stats"+query).json()
        self.assertEqual(power["requested_window_ns"], [1,2])
        self.assertTrue(all(r["count"] == 101 for r in power["rows"]))
        fft = self.client.get(base+"/spectrum/"+key+query).json()
        self.assertEqual([fft["start_ns"],fft["end_ns"],fft["samples"]], [1,2,101])

    def test_dispatch_concurrency_and_cancel_real_child_without_solver(self):
        """Run the real launcher with small, bounded Python stand-ins for MAGIC."""
        task = self.start()
        rows = self.enqueue(task, [3, 1, 2])
        dispatcher = mq.Dispatcher()
        dirs = [ms.folder(r["id"], 1) for r in rows]
        children = {}
        script = ("import os,time,pathlib; p=pathlib.Path; "
                  "p('ready').write_text(os.environ['TMP']+'|'+os.environ['TEMP']); "
                  "deadline=time.monotonic()+14\n"
                  "while time.monotonic() < deadline and not p('finish').exists(): time.sleep(.04)")

        def fake_solver(command, **kw):
            self.assertEqual(command, [str(self.exe), "verify.m3d"])
            path = Path(kw["cwd"])
            self.write_outputs(path)
            child = subprocess.Popen([sys.executable, "-I", "-c", script], **kw)
            children[path] = child
            return child

        def advance_until(expected):
            timeout = time.monotonic()+9
            while time.monotonic() < timeout:
                dispatcher._dispatch()
                with self.sessions() as db:
                    statuses = [db.get(MagicRun, row["id"]).status for row in rows]
                if statuses == expected and all((d/"ready").exists() for d, state in zip(dirs, expected)
                                                 if state == "running"):
                    return
                time.sleep(.08)
            self.fail(f"worker states: {statuses}, expected {expected}")

        fake = SimpleNamespace(Popen=fake_solver, DEVNULL=subprocess.DEVNULL, STDOUT=subprocess.STDOUT,
                               CREATE_NO_WINDOW=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.launch.side_effect = _real_launch
        with patch.object(mq, "subprocess", fake), patch.object(mq, "_constraints", return_value="busy") as gate:
            try:
                dispatcher._dispatch()
                self.assertFalse(children)
                gate.return_value = ""
                advance_until(["running", "running", "queued"])
                self.assertEqual(len(children), 2)
                self.request("POST", "magic/runs/"+rows[0]["id"]+"/cancel")
                advance_until(["cancelled", "running", "running"])
                self.assertIsNotNone(children[dirs[0]].poll())
                self.assertIsNone(children[dirs[1]].poll())
                self.assertEqual(len({p.pid for p in children.values()}), 3)
                for d in dirs:
                    self.assertEqual((d/"ready").read_text().split("|"), [str(d/"tmp")]*2)
                    self.assertEqual(json.loads((d/"process.json").read_text())["pid"], children[d].pid)
                (dirs[2]/"finish").touch()
                advance_until(["cancelled", "running", "completed"])
                (dirs[1]/"finish").touch()
                advance_until(["cancelled", "completed", "completed"])
                self.assertEqual([r["display_no"] for r in self.request("GET", "magic/runs",
                    params={"task_id": task})["runs"]], [4, 5, 6])
            finally:
                for d in dirs:
                    (d/"finish").touch()
                dispatcher.stop_event.set()
                for t in dispatcher.workers.values():
                    t.join(4)
                for p in children.values():
                    p.wait(timeout=16)
        self.assertEqual(len(self.rows(task)), 3)

    def test_preserve_pristine_inputs_retry_and_log_revision(self):
        task = self.start()
        row = self.enqueue(task)[0]
        root = ms.folder(row["id"], 1)
        original = (root/"verify.m3d").read_bytes()
        url = "magic/runs/"+row["id"]
        self.scenario = "tamper"
        self.assertEqual(self.run_one(row)["status"], "quarantined")
        with ZipFile(io.BytesIO(self.client.get("/api/"+url+"/download").content)) as z:
            self.assertEqual(z.read("verify.m3d"), original)
            self.assertEqual(z.read("changed/verify.m3d"), b"changed")
        self.request("POST", url+"/acknowledge")
        self.request("POST", url+"/retry")
        self.scenario = "ok"
        self.assertEqual(self.run_one(row)["status"], "completed")
        here = ms.folder(row["id"], 2)
        self.assertEqual((here/"verify.m3d").read_bytes(), original)
        first = self.request("POST", "magic/import", json={"path":str(here)})
        log_file = here/"verify.log"
        log_file.write_bytes(log_file.read_bytes().replace(b"*** Simulation completed successfully. ***", b""))
        second = self.request("POST", "magic/import", json={"path":str(here)})
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["status"], "incomplete")
        external = ms.folder(first["id"], 1)
        (external/"verify.log").write_text("changed")
        self.assertEqual(self.client.get("/api/magic/runs/"+first["id"]+"/download").status_code, 422)
        (root/"submitted"/"verify.m3d").write_bytes(b"changed")
        self.assertEqual(self.client.get("/api/"+url+"/download?inputs=true&attempt=1").status_code, 422)

    def test_import_rejects_change_after_earlier_file_was_copied(self):
        row = self.enqueue(self.start())[0]
        self.run_one(row)
        here = ms.folder(row["id"], 1)
        copy = ms._copy_result
        def change(p, dest):
            digest = copy(p, dest)
            if p.suffix == ".grd":
                with (p.parent/"verify.log").open("ab") as f:
                    f.write(b"new tail")
            return digest
        with patch.object(ms, "_copy_result", side_effect=change):
            res = self.client.post("/api/magic/import", json={"path":str(here)})
            self.assertEqual(res.status_code, 422)
        self.assertEqual(len(self.request("GET", "magic/runs")["runs"]),1)

    def test_tamper_before_launch_and_auth(self):
        task = self.start()
        row = self.enqueue(task)[0]
        (ms.folder(row["id"], 1)/"verify.m3d").write_bytes(b"not trusted")
        self.assertEqual(self.run_one(row)["status"], "failed")
        self.launch.assert_not_called()
        self.assertEqual(self.client.get("/api/magic/runs", headers={"X-HPM-Token":""}).status_code, 403)
        self.assertEqual(self.client.post(f"/api/magic/tasks/{task}/runs",
                         json={"batch":"e"*32,"exe":"other.exe"}).status_code, 422)

    def test_restart_does_not_submit_twice_or_adopt_another_process(self):
        task = self.start()
        rows = self.enqueue(task, [3, 2, 1])
        for row in rows:
            with self.sessions.begin() as db:
                db.get(MagicRun, row["id"]).status = "starting"
        self.assertEqual(self.run_one(rows[0])["status"], "interrupted")
        for row in rows[1:]:
            here = ms.folder(row["id"], 1)
            (here/"process.json").write_text(json.dumps(dict(run=row["id"], attempt=1, exe=str(self.exe),
                directory=str(here), pid=6000, created=248.)), encoding="utf8")
        with patch.object(mq.psutil, "Process") as process:
            process.return_value.create_time.return_value = 249.
            self.assertEqual(self.run_one(rows[1])["status"], "interrupted")
            process.return_value.kill.assert_not_called()
        self.write_outputs(ms.folder(rows[2]["id"], 1))
        with patch.object(mq.psutil, "Process", side_effect=mq.psutil.NoSuchProcess(6000)):
            self.assertEqual(self.run_one(rows[2])["status"], "completed")
        self.launch.assert_not_called()

    def test_extension_new_winner_preserves_records_and_timeline(self):
        task = self.start()
        winner = self.enqueue(task)[0]
        self.assertEqual(winner["source_index"], 2)
        first = self.run_one(winner)
        self.solver.side_effect = [{"cost": .25}, {"cost": 8}]
        plan = self.request("GET", f"extend_optimization/{task}")
        self.assertEqual(plan["new_magic_limit"], 0)
        self.assertEqual(plan["new_confirmation_limit"], 0)
        self.request("POST", f"extend_optimization/{task}", json={"extra": 2})
        info = self.request("GET", f"magic/tasks/{task}")
        self.assertEqual([p["no"] for p in info["candidates"]], [1, 2, 3, 5, 6])
        self.assertEqual(info["best"], 4)
        next_run = self.enqueue(task, batch="c"*32)[0]
        self.assertEqual((next_run["display_no"], next_run["source_no"], next_run["source_index"]), (7,5,4))
        self.assertEqual(self.request("GET", "magic/runs/"+winner["id"]), first)
        self.assertEqual(len(self.rows(task)), 5)
        with self.sessions() as db:
            self.assertEqual(db.get(Task, task).config_json["algo"]["bo"]["maxCalls"], 5)

    def test_external_archive_deduplicates_and_only_links_on_request(self):
        task = self.start()
        row = self.enqueue(task)[0]
        self.run_one(row)
        path = str(ms.folder(row["id"], 1))
        isolated = self.request("POST", "magic/import", json={"path":path})
        self.assertIsNone(isolated["task_id"])
        self.assertTrue(self.request("POST", "magic/import", json={"path":path})["duplicate"])
        with self.sessions.begin() as db:
            previous = db.get(MagicRun, isolated["id"])
            hashes = previous.detail["hashes"]
            previous.catalog = dict(previous.catalog, version=1, warnings=["old unverified record"])
            previous.import_key = ms.signature([None, None, hashes["verify.m3d"], hashes["verify.grd"], None, None])
        same = self.request("POST", "magic/import", json={"path":path})
        self.assertEqual(same["id"], isolated["id"])
        self.assertTrue(same["duplicate"])
        with self.sessions() as db:
            upgraded = db.get(MagicRun, isolated["id"])
            self.assertEqual(upgraded.catalog["version"], mr.CATALOG_VERSION)
            self.assertNotIn("old unverified record", upgraded.catalog["warnings"])
            self.assertEqual(upgraded.detail["hashes"], hashes)
        linked = self.request("POST", "magic/import", json={"path":path, "task_id":task, "index":2})
        self.assertEqual((linked["display_no"],linked["origin"]), (5,"external"))
        self.assertEqual(len(self.rows(task)), 3)
        self.assertEqual(self.launch.call_count, 1)
        self.assertEqual(self.client.post("/api/magic/runs/"+linked["id"]+"/retry").status_code, 422)
        self.assertEqual(self.client.delete("/api/tasks/"+task).status_code, 200)
        for result in self.request("GET", "magic/runs")["runs"]:
            self.assertIsNone(result["task_id"])
        self.assertEqual(self.client.get("/api/magic/runs/"+linked["id"]+"/curve/c0").status_code, 200)
