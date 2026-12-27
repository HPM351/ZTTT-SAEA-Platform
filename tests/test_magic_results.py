"""MAGIC ASCII fixtures with known units, orientation and sampling. No external files."""
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from engine import magic_frames as frames, magic_results as results, magic_table as tables


def block(kind, name, shape, body, ns=1., plane="X1_AND_X2_AT_X3"):
    h = [" $DMP$DMP$DMP$DMPSTARTBLOCK 0", f"{kind} {ns*1e-9:.12E} 1 42",
         f"{name}-#1 $$$PLANE_{plane}= 0.01", "33", "MAGIC3D", "2",
         "$$$ARRAY_ "+shape, "1", "R (m) $$$RANGE(0.0,0.3,0.1)", "1",
         "Phi (rad) $$$RANGE(-1.,1.,2.)", "1", "Time 1 ns: Erho (V/m) at FACE",
         "1", "Plane FACE", "1", "0", "1", "0"]
    return "\n".join([*h, body, ""])


class NativeFormatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.deck = Path(temp.name)/"probe.m3d"
        self.deck.write_text("SYSTEM POLAR;\nDURATION 4.ns;\n"
                             "OBSERVE FIELD E1 rfout SUFFIX oute1 DUMP WRITE_TABLE;\n"
                             "OBSERVE EMITTED emitter ELECTRON CURRENT SUFFIX emitamps DUMP WRITE_TABLE;\n"
                             "OBSERVE FIELD_POWER S.DA exitarea SUFFIX netflux DUMP WRITE_TABLE;\n",
                             encoding="ascii")
        self.deck.with_suffix(".log").write_text(
            "Input File: probe.m3d\nEM Time step = 1.0D-9\nEM run time = 4.0D-9\n"
            "Number of time steps = 4\n*** Simulation completed successfully. ***\n", encoding="ascii")

    def test_offline_signal_reader_has_no_database_dependency_and_guards_paths(self):
        # A native-file audit must work before an application database exists.
        raw = self.deck.with_suffix(".grd")
        raw.write_bytes(b"fixture")
        item = {"loc": 1}
        pair = (np.array([.1, .2]), np.array([1., -2.]))
        with patch.dict("sys.modules", {"engine.magic_store": None, "database": None}), \
                patch.object(results, "read_block", return_value=b"fixture") as read, \
                patch.object(results, "_series", return_value=(*pair, None, None)):
            x, y = results.select_trace(self.deck, item)
            np.testing.assert_array_equal(x, pair[0])
            np.testing.assert_array_equal(y, pair[1])
            read.assert_called_once_with(raw, 1)
            with self.assertRaisesRegex(ValueError, "本机绝对路径"):
                results.select_trace(Path("probe.m3d"), item)
            raw.unlink()
            with self.assertRaisesRegex(ValueError, "文件不存在"):
                results.select_trace(self.deck, item)
            self.assertEqual(read.call_count, 1)

    def test_point_labels_are_read_from_verified_headers_and_not_invented(self):
        block = [""]*19
        block[2] = "FIELD E1 @PR0-#11.1"
        block[15] = "At (5.809cm, 0.000rad, -17.98cm)"
        self.assertEqual(results._grd_point(block), "5.809cm, 0.000rad, -17.98cm")
        self.assertIsNone(results._grd_point(block[:13]))
        block[2] = "FIELD_INTEGRAL E.DL @GAPREF-#4.1"
        self.assertIsNone(results._grd_point(block))
        block[2] = "FIELD E3 @PR0-#11.1"
        for text in ("At (1cm, 3.14rad)", "At (1, 2, 3)", "At (x, y, z)", "<b>At (1m, 2m, 3m)</b>"):
            block[15] = text
            self.assertIsNone(results._grd_point(block))
        self.assertEqual(tables._key("FIELD_INTEGRAL H.DL @RING"), tables._key("H.DL on RING"))

    def test_native_charge_current_and_power_are_distinct_observables(self):
        for quantity, raw, unit in [("CURRENT", "Amps", "A"), ("CHARGE", "Coul", "C"),
                                    ("ENERGY", "Joules", "J"), ("POWER", "watts", "W")]:
            cmd = f"OBSERVE EMITTED emitter ELECTRON {quantity} SUFFIX trace DUMP NOPLOT WRITE_TABLE;"
            item = results._metadata(f"EMITTED ELECTRON {quantity} @EMITTER-#1.1", [cmd], "ns", raw)
            self.assertEqual((item["key"], item["unit"], item["mode"]), ("trace", unit, "原始"))
            self.assertEqual(tables._key(item["observable"]), tables._key(f"EMITTED {quantity} on EMITTER"))
            if quantity != "CURRENT":
                with self.assertRaises(ValueError):
                    results._metadata("EMITTED ELECTRON CURRENT @EMITTER-#1.1", [cmd], "ns", "Amps")
        b = results._metadata("FIELD B3ST @P-#1.1", ["OBSERVE FIELD B3ST p SUFFIX check;"], "ns", "tesla")
        self.assertEqual((b["group"], b["unit"]), ("探针磁场", "T"))
        integral = results._metadata("FIELD_INTEGRAL E.DL @GAPREF-#1.1",
                                     ["OBSERVE FIELD_INTEGRAL E.DL gapref SUFFIX refvolts INTEGRATE;"], "ns", "volts")
        self.assertEqual(integral["mode"], "变换")
        wrong = results._metadata("EMITTED ELECTRON CHARGE @EMITTER-#1.1",
                                  ["OBSERVE EMITTED emitter ELECTRON CHARGE SUFFIX emitamps;"], "ns", "Coul")
        self.assertNotEqual(results._channel_label(wrong), "发射电流")

    def test_energy_channels_validate_native_object_and_never_become_power(self):
        cmds = ["OBSERVE FIELD_ENERGY EM OSYS$VOLUME SUFFIX esum DUMP NOPLOT WRITE_TABLE;"]
        original = "FIELD_ENERGY EM @OSYS$VOLUME-#1.1"
        r = results._metadata(original, cmds, "ns", "joules")
        self.assertEqual((r["key"], r["unit"], r["mode"]), ("esum", "J", "原始"))
        self.assertIn("电磁场储能", r["label"])
        self.assertNotEqual(r["group"], "功率与效率")
        self.assertNotIn("储能", results._metadata(original, cmds, "ns", "T")["label"])
        for wrong in (original.replace("OSYS$VOLUME", "LINE1"), original.replace(" EM ", " ELECTRIC ")):
            with self.assertRaisesRegex(ValueError, "观测对象"):
                results._metadata(wrong, cmds, "ns", "joules")

    def test_generated_traces_require_one_raw_reading_on_the_expected_object(self):
        rows = [dict(key=key, observable=name, label=key, unit=unit, axis="ns", mode="原始", count=5)
                for key, (name, unit) in results.GENERATED_TARGETS.items()]
        cat = {"log": {"steps": 5}, "channels": rows, "warnings": [], "sequences": [{"frames": []}]}
        self.assertEqual(results.invalid_generated_traces(cat), [])
        for key, operand in (("refvolts", "FIELD_INTEGRAL E.DL @GAPLINE"),
                             ("driveamps", "FIELD_INTEGRAL J_DRIVER.DA @GAPREF")):
            wrong = [dict(c, observable=operand) if c["key"] == key else c for c in rows]
            self.assertEqual(results.invalid_generated_traces(dict(cat, channels=wrong)), [key])
            missing = [c for c in rows if c["key"] != key]
            self.assertEqual(results.invalid_generated_traces(dict(cat, channels=missing)), [key])
        source = next(c for c in rows if c["key"] == "sourcework")
        for diff in [dict(mode="滤波"), dict(unit="V"), dict(count=4),
                     dict(observable="FIELD_POWER E.J_DRIVER.DV @OSYS$VOLUME")]:
            changed = dict(cat, channels=[dict(c, **diff) if c is source else c for c in rows])
            self.assertEqual(results.invalid_generated_traces(changed), ["sourcework"])
        self.assertEqual(results.invalid_generated_traces(dict(cat, channels=rows+[source])), ["sourcework"])
        view = results.public_catalog(changed)
        check = {"metrics": [dict(keys=["sourcework"], status="独立观测")]}
        annotated = results.review_with_results(check, changed)["metrics"][0]
        self.assertEqual(annotated["missing"], ["sourcework"])
        self.assertEqual(annotated["status"], "通道缺失或未核实")
        self.assertEqual(check["metrics"][0]["status"], "独立观测")
        self.assertIn("未核实", next(c["label"] for c in view["channels"] if c["key"] == "sourcework"))
        self.assertIn("旧索引", str(view["warnings"]))
        self.assertIn("gapline", str(view["warnings"]))
        self.assertEqual(changed["warnings"], [])
        self.assertEqual(source["label"], "sourcework")

    def test_si_duration_and_recording_commands_do_not_change_channel_indices(self):
        for value in ("4.0D-09", "4e-9", "0.000000004", "4.ns", "4000 ps", "4e-9second"):
            info = results._log(self.deck, "DURATION " + value + " ;", None)
            self.assertTrue(info["complete"], value)
        for value in ("4 unknown", "bad", "0", "4.E-6"):
            self.assertFalse(results._log(self.deck, "DURATION "+value+";", None)["complete"])
        with self.assertRaisesRegex(ValueError, "不符"):
            results._log(self.deck, "DURATION 5E-9;", 4.)
        cmds = results._commands("OBSERVE   INTERVAL 10 DUMP NOPLOT WRITE_TABLE ;\n"
                                 "OBSERVE FILE DELETE;\nOBSERVE SET_OPTION NOPLOT;\n" + self.deck.read_text())
        self.assertEqual(len(cmds), 3)
        self.assertEqual(results._metadata("FIELD E1 @RFOUT-#1.1",cmds,"ns","V/m")["key"],"oute1")

    def test_external_abort_reports_reason_without_hiding_usable_partial_traces(self):
        with self.deck.with_suffix(".log").open("a", encoding="ascii") as f:
            f.write("*** Error in routine Expand_Groups\nExecution terminated by abort.\n")
        with self.assertRaisesRegex(ValueError, "Expand_Groups.*观测文件读取失败.*GRD"):
            results.build_catalog(self.deck)
        table = ("Time\tE1 at RFOUT\tEMITTED CURRENT on EMITTER\tS.DA at EXITAREA\n"
                 "TIME (SEC)\tvolts/m\tamps\twatts\n1.0E-9\t1\t1\t2\n2.0E-9\t2\t1\t2\n")
        (self.deck.parent/"Observe_Table.txt").write_text(table, encoding="ascii")
        partial = results.build_catalog(self.deck)
        self.assertFalse(partial["log"]["complete"])
        self.assertEqual(len(partial["channels"]), 3)
        self.assertIn("Expand_Groups", partial["warnings"][0])
        with self.assertRaisesRegex(ValueError, "Expand_Groups"):
            results.build_catalog(self.deck, 4., submitted=True)

    def test_attachment_matching_requires_timestamp_title_plane_count_and_log(self):
        from engine.magic_store import _set_import_catalog
        table = ("Time\tE1 at RFOUT\tEMITTED CURRENT on EMITTER\tS.DA at EXITAREA\n"
                 "TIME (SEC)\tvolts/m\tamps\twatts\n1.0E-9\t1\t1\t2\n4.0E-9\t2\t1\t2\n")
        (self.deck.parent/"Observe_Table.txt").write_text(table)
        path = self.deck.with_suffix(".par")
        data = "!DMP FORMAT: ASCII PRECISION:DOUBLE TYPE:PAR\n"
        data += block("PHASESPACE","ELECTRON AXES(X1,X2)","1_BY_ 1_BY_ 1","1\n0.2 0.3",3)
        path.write_text(data)
        toc = self.deck.with_suffix(".toc")
        record = ' DRAW \'AFILE\' PHASESPACE 3D-9 "ELECTRON AXES(X1,X2)-#1 $$$PLANE_X1_AND_X2_AT_X3= 0.01" ;\n'
        toc.write_text(' AFILE = "probe." ;\n'+record)
        cat = results.build_catalog(self.deck)
        self.assertEqual((cat["counts"]["particles"],cat["frame_conflicts"]), (1, []))
        for altered in [record.replace("3D-9", "2D-9"), record.replace("X3=", "X1="),
                        record.replace("ELECTRON", "IONS"), record*2, ""]:
            toc.write_text(altered)
            cat = results.build_catalog(self.deck)
            self.assertEqual((cat["counts"]["particles"], cat["frame_conflicts"]), (0, [".par"]))
            self.assertTrue(cat["log"]["complete"])
            row = SimpleNamespace(detail={})
            _set_import_catalog(row, cat)
            self.assertEqual(row.status, "incomplete")
            self.assertEqual(cat["counts"]["time"], 3)
        toc.write_text(' AFILE = "other." ;\n'+record)
        with self.assertRaisesRegex(ValueError,"所属文件"):
            results.build_catalog(self.deck)
        toc.unlink()
        self.assertTrue(any("缺少 TOC" in msg for msg in results.build_catalog(self.deck)["warnings"]))
        path.write_text(data.replace("3.000000000000E-09","6.000000000000E-08"))
        self.assertIn(".par",results.build_catalog(self.deck)["frame_conflicts"])

    def test_fld_grid_orientation_seam_order_and_corruption(self):
        path = self.deck.with_suffix(".fld")
        body = "2\n0.01 0.03\n3\n-1.0 0.0 1.0\n1.0 2.0\n3.0 4.0\n5.0 6.0"
        first = block("SOLIDFILL","FIELD ERHO @FACE,SHADE","2_BY_ 3_BY_ 1",body,3)
        second = block("SOLIDFILL","FIELD ERHO @FACE,SHADE","2_BY_ 3_BY_ 1",body,1)
        path.write_text("!DMP FORMAT: ASCII PRECISION:DOUBLE TYPE:FLD\n"+first+second,encoding="ascii")
        seq, = frames.index_frames(path, True)
        self.assertEqual(seq["count"],2)
        self.assertAlmostEqual(seq["start_ns"],1.)
        self.assertTrue(seq["polar"])
        self.assertEqual(seq["unit"],"V/m")
        image = frames.frame(path,seq,0)
        self.assertEqual(image["x"],[.01,.03])
        self.assertEqual(image["y"],[-1.,0.,1.])
        self.assertEqual(image["z"],[1,2,3,4,5,6])
        with self.assertRaises(ValueError):
            frames.frame(path,seq,-1)
        path.write_bytes(path.read_bytes().replace(b"5.0 6.0",b"5.0 9.0"))
        with self.assertRaisesRegex(ValueError,"改变"):
            frames.frame(path,seq,0)

    def test_field_index_detects_inconsistent_spacing_with_same_dimensions(self):
        path = self.deck.with_suffix(".fld")
        header = "!DMP FORMAT: ASCII PRECISION:DOUBLE TYPE:FLD\n"
        body = "2\n0.01 0.03\n3\n-1.0 0.0 1.0\n1.0 2.0\n3.0 4.0\n5.0 6.0"
        def snapshot(raw, ns):
            return block("SOLIDFILL", "FIELD ERHO @FACE,SHADE", "2_BY_ 3_BY_ 1", raw, ns)
        path.write_text(header + snapshot(body, 1) + snapshot(body.replace("0.03", "0.04"), 2))
        with self.assertRaisesRegex(ValueError, "网格或单位"):
            frames.index_frames(path, True)
        path.write_text(header + snapshot(body.replace("0.03", "0.005"), 1))
        with self.assertRaisesRegex(ValueError, "非递增网格"):
            frames.index_frames(path, True)
        path.write_text(header + snapshot(body, 1) + snapshot(body.replace("3.0 4.0", "5.0 6.0"), 2))
        series, = frames.index_frames(path, True)
        self.assertEqual(series["shape"], [2, 3])
        self.assertEqual(series["count"], 2)

    def test_par_empty_and_decimated(self):
        path = self.deck.with_suffix(".par")
        data = "!DMP FORMAT: ASCII PRECISION:DOUBLE TYPE:PAR\n"
        for count in [0, 4]:
            data += block("PHASESPACE","ELECTRON AXES(X1,X2)",f"{count}_BY_ 1_BY_ 1",
                          str(count)+"\n"+"\n".join(f"{i}.0 {i*2}.0" for i in range(count)), count)
        path.write_text(data,encoding="ascii")
        seq, = frames.index_frames(path, True)
        self.assertFalse(seq["polar"])
        self.assertEqual(frames.frame(path,seq,0)["count"],0)
        packet = frames.frame(path,seq,1,limit=2)
        self.assertEqual((packet["x"],packet["y"],packet["shown"],packet["count"]), ([0,3],[0,6],2,4))
        path.write_bytes(path.read_bytes().replace(b"4_BY_", b"5_BY_"))
        with self.assertRaisesRegex(ValueError, "计数"):
            frames.frame(path,frames.index_frames(path,True)[0],1)

    def test_missing_exponent_and_unreadable_values(self):
        raw=b"0.413631282-104 2.0D+02 -1.3e-1"
        self.assertEqual(frames.values(raw,3).tolist(),[.413631282e-104,200.,-.13])
        for data in [b"nan",b"inf",b"99.9 xx", b"3.0000000+400",b""]:
            with self.assertRaises(ValueError):
                frames.values(data,1)

    def test_txt_only_bind_by_object_not_suffix(self):
        path = self.deck.parent/"Observe_Table.txt"
        source=("Time\tE1 at RFOUT\tEMITTED CURRENT on EMITTER\tS.DA at EXITAREA\n"
                "TIME (SEC)\tvolts/m\tamps\twatts\n"
                "1.0E-9\t0.4000000-101\t0.0\t-2.5\n"
                "2.0E-9\t0.2000000-103\t2.0\t-1.5\n"
                "3.0E-9\t5.0\t3.0\t2.0\n4.0E-9\t7.0\t3.0\t3.0\n")
        path.write_text(source,encoding="ascii")
        cat = results.build_catalog(self.deck)
        self.assertTrue(cat["log"]["complete"])
        self.assertEqual([c["key"] for c in cat["channels"]],["oute1","emitamps","netflux"])
        self.assertEqual([c["unit"] for c in cat["channels"]],["V/m","A","W"])
        x,y = results.select_trace(self.deck,cat["channels"][0])
        self.assertEqual(y[0],.4e-101)
        self.assertAlmostEqual(x[-1],4.)
        self.assertFalse({"min", "max", "mean"} & cat["channels"][0].keys())
        stats = results.window_statistics(self.deck, cat, 1., 4.)
        self.assertIsNone(stats["port_ratio"])
        path.write_text(source.replace("RFOUT","ANOTHER"),encoding="ascii")
        with self.assertRaisesRegex(ValueError, "改变|变化"):
            results.select_trace(self.deck,cat["channels"][0])
        with self.assertRaisesRegex(ValueError, "不符"):
            results.build_catalog(self.deck)

    def test_agreement_checks_all_channels_and_timestamps(self):
        signal = np.arange(10,dtype=float)
        matrix = np.stack([signal,signal*2],axis=1)
        meta=[dict(key="k",title="t",table_column=1)]
        tables.corroborate(meta,matrix,{"t":(signal,signal*2)})
        for pair in [(signal+.1,signal*2),(signal,signal*2+1),(signal[1:],signal[1:]*2)]:
            with self.assertRaisesRegex(ValueError, "不符"):
                tables.corroborate(meta,matrix,{"t":pair})

    def test_diagnostic_fft_uniform_probe_only(self):
        item=dict(axis="ns", unit="V/m", observable="FIELD E1 @RFOUT", mode="原始")
        for count in (1000,1001):
            x=np.arange(count)*10./count
            y=3 + 5*np.sin(2*math.pi*2.5*x)
            with patch.object(results,"select_trace",return_value=(x,y)):
                a=results.field_spectrum(self.deck,item,0,10,limit=100)
                self.assertAlmostEqual(a["peak_ghz"],2.5,places=7)
                self.assertAlmostEqual(a["amplitude"],5.,places=4)
                self.assertLessEqual(len(a["x"]),100)
                with self.assertRaises(ValueError):
                    results.field_spectrum(self.deck,{**item,"unit":"W"},0,10)
                with self.assertRaises(ValueError):
                    results.field_spectrum(self.deck,item,0,15)
        for tx,ty in ((x*x,y), (x,y*0), (x[:5],y[:5])):
            with patch.object(results,"select_trace",return_value=(tx,ty)), self.assertRaises(ValueError):
                results.field_spectrum(self.deck,item,0,10)

    def test_no_implicit_window_and_no_silent_shortening(self):
        signal = dict(axis="ns", unit="V/m", observable="FIELD E1 @RFOUT", mode="原始", id="t1")
        x = np.arange(500) * .01
        y = x * 2
        with patch.object(results, "select_trace", return_value=(x, y)), \
                patch.object(results, "summary", side_effect=AssertionError("unrequested statistics")):
            for left, right in [(None, None), (0, None), (None, 50), (-1, 5), (1, 1),
                                (9, 7), (float("nan"), 3), (0, float("inf"))]:
                for fn, inp in [(results.field_spectrum, signal), (results.window_statistics, {})]:
                    with self.assertRaisesRegex(ValueError, "手动选择"):
                        fn(self.deck, inp, left, right)
                if left is not None or right is not None:
                    with self.assertRaisesRegex(ValueError, "手动选择"):
                        results.curve(self.deck, signal, 64, left, right)
            raw = results.curve(self.deck, signal, 64)
            self.assertEqual(raw["count"], len(x))
            self.assertLessEqual(len(raw["x"]), 64)
            self.assertFalse({"min", "max", "mean"} & raw.keys())
            uncovered = results.curve(self.deck, signal, 64, 0, 6)
            self.assertFalse(uncovered["covered"])
            self.assertFalse({"min", "max", "mean"} & uncovered.keys())
        with patch.object(results, "select_trace", return_value=(x, y)):
            freq = results.curve(self.deck, {"id": "f", "axis": "GHz"}, 64)
            self.assertEqual(freq["peak_ghz"], x[-1])
            chosen = results.curve(self.deck, signal, 64, 0, 5)
            self.assertTrue(chosen["covered"])
            self.assertAlmostEqual(chosen["mean"], 4.99)

    def test_signed_statistics_never_add_duplicate_outputs(self):
        x = np.arange(20,dtype=float)
        source=np.ones(20)*10
        target=np.full(20,2.)
        def ch(key, pos, pole):
            return dict(id=key,key=key,label=key,axis="ns",unit="W",group="功率与效率",
                        observable="FIELD_POWER S.DA @"+pos,xmin=0,xmax=19,mode="滤波",
                        command="OBSERVE FIELD_POWER S.DA "+pos+" FILTER STEP rf_period SUFFIX "+key,
                        grid=pole)
        incoming=ch("InputPower","LEFTPORT",(x,source))
        outgoing=ch("OutputPower","OUTPUT_PLANE",(x,target))
        extra=ch("MeanOutputPower","OUTPUT_PLANE",(x,target))
        info=dict(channels=[incoming,outgoing,extra],log={"complete":True})
        with patch.object(results, "select_trace", side_effect=lambda d,i,a,b,**kw:i["grid"]):
            def selected():
                return results.window_statistics(self.deck, info, 0, 19)
            stats=selected()
            self.assertAlmostEqual(stats["port_ratio"]["percent"],20.)
            self.assertEqual(stats["rows"][0]["fluc_rel"],0)
            source[:10]=-10
            stats=selected()
            self.assertIsNone(stats["port_ratio"])
            self.assertIsNone(stats["rows"][0]["fluc_rel"])
            source[:]=1e-18
            target[:]=2e-19
            self.assertAlmostEqual(selected()["port_ratio"]["percent"],20.)
            info["log"]["complete"] = False
            self.assertIsNone(selected()["port_ratio"])
            info["log"]["complete"] = True
            source[:]=10
            target[:]=2
            for changes in [dict(grid=(x+.01,target)), dict(command="FILTER STEP different"),
                            dict(observable="FIELD_POWER E.J_DRIVER.DV @OSYS$VOLUME")]:
                info["channels"]=[{**incoming,**changes},outgoing]
                self.assertIsNone(selected()["port_ratio"])
            info["channels"]=[incoming,outgoing,outgoing]
            self.assertIsNone(selected()["port_ratio"])
            uncovered = results.window_statistics(self.deck, info, 0, 25)
            self.assertIsNone(uncovered["port_ratio"])
            self.assertTrue(all(not r["covered"] and "mean" not in r for r in uncovered["rows"]))
