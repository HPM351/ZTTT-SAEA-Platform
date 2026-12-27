"""Pure offline reconstruction tests. The compressed source blocks are synthetic.

No CAD, optimizer, external service, solver, real task store or vendor example is run.
"""
import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
import zlib
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from engine import magic_source as ms
from engine.magic_geometry import assembly
from engine.magic_deck import prepare, render
from engine.magic_readback import verify
from engine.magic_rebuild import build_bundle, export_project, export_task, zipped
from engine.tube_describe import PACKED_SIGNATURE, PACKED_HEADER, PROJECT_FILES
from tools.magic_export import saved_task, save_new


def pack(entries):
    pieces = []
    for name, data in entries:
        name = name.encode()
        text = json.dumps(data).encode()
        c = zlib.compressobj(wbits=-15)
        payload = c.compress(text) + c.flush()
        pieces.extend([PACKED_SIGNATURE, PACKED_HEADER.pack(
            20, 0, 8, 0, 0, 0, zlib.crc32(text), len(payload), len(text), len(name), 0), name, payload])
    return b"".join(pieces)


def fixture(family="a12"):
    a8 = family == "a8"
    history = [{"hidden": False, "type": "vba", "code": [], "caption": str(i)} for i in range(160 if a8 else 70)]

    def set_at(i, **fields):
        for name, vals in fields.items():
            if not isinstance(vals, tuple):
                vals = (vals,)
            history[i]["code"].append("."+name+" "+", ".join('"'+str(x)+'"' for x in vals))

    def cyl(i, r, R, z, Z):
        set_at(i, InnerRadius=r, OuterRadius=R, Zrange=(z, Z))

    def poly(i, pts, start=0, width=360, turn=None, reps=None):
        set_at(i, Angle=width, StartAngle=start, Point=pts[0])
        for p in pts[1:]:
            set_at(i, LineTo=p)
        if turn is not None:
            set_at(i, Origin=(0,0,0), Rvector=(1,0,0), Zvector=(0,0,1))
            set_at(turn, Angle=(0, 0, 360/reps+(7200 if reps == 6 else 0)), Repetitions=reps, Center=(0,0,0))

    def array(i, r, R, z, Z, start, width, j, n):
        poly(i, [(r,z), (r,Z), (R,Z), (R,z)], start, width, j, n)

    set_at(0, Zmin="electric", Zmax="electric")
    values = {"V": 100, "field": 0.11, "h": 48}
    if a8:
        values.update(p=6, L=2, phi_r=4, z_sector_end=100, r_cav=36, r_slot=4)
        cyl(3, 22, 36, 0, "h")
        array(4, 22, 36, 0, "h", 11, 23, 5, 8)
        poly(7, [(36,14), (36,"34+p+L"), (40,"34+p+L"), (40,"14+p")], 16, "13+phi_r", 8, 8)
        cyl(9, 36, 40, -70, 125)
        array(10, 36, 61, -22, 100, -39, 78, 12, 4)
        array(11, 40, 58, -19, 100, -37, 74, 14, 4)
        cyl(13, 0, 36, 122, 125)
        cyl(27, 0, 17, -60, -16)
        cyl(28, 0, 3, -60, 64)
        cyl(29, 0, 3, "h", 64)
        cyl(30, 0, 17, 64, 76)
        cyl(31, 0, 40, -70, 175)
        for i in (37,38,39,40):
            set_at(i, Xpos=60 if i < 39 else 50, Ypos=0, Zpos=148)
        set_at(46, Name="circle1", Curve="curve1", Radius=14, Xcenter=0, Ycenter=0)
        set_at(47, Name="curve1:circle1", Vector=(0, 0, -47))
        set_at(48, Name="current1", Curve="curve1:circle1", InvertOrientation="False")
        poly(114, [(36,0),(22,0),(20,-2),(20,-4),(36,-4)], -11, 22, 116, 8)
        set_at(117, Center=(0,0,"h/2"), PlaneNormal=(0,0,"h/2"))
        cyl(124, 0, 9, 6, 42)
        set_at(129, **{"Solid.BlendEdge": 3})
        set_at(131, **{"Solid.BlendEdge": 2})
        cyl(134, 40, 58, 100, 171)
        cyl(136, 36, 61, 100, 171)
        poly(144, [(36,171),(40,171),(15,224),(9,224),(9,222),(13,222)])
        cyl(145, 0, 58, 171, 285)
        cyl(146, 58, 61, 171, 285)
    else:
        values.update(slot_z1=14, slot_z2=34, mode_converter_h=53, trik=5)
        array(3, 22, 30, 0, "h", -8, 16, 4, 12)
        array(5, 30, 34, "slot_z1", "slot_z2", -4, 8, 6, 12)
        cyl(7, 22, 34, 0, "h")
        cyl(10, 34, 43, 0, 7)
        cyl(11, 32, 40, 42, 51)
        array(12, 34, 45, 0, "h", 6, 18, 13, 6)
        cyl(14, 30, 34, "h", "out")
        cyl(15, 45, 50, 0, 280)
        poly(16, [(34,"out"),(15,"out+53"),(0,"out+53"),(0,"out+48"),(11,"out+48"),(30,"out")])
        cyl(17, 47, 50, -70, 0)
        cyl(19, 0, 3, -60, 64)
        cyl(20, 0, 17, -20, -16)
        cyl(21, 0, 17, 64, 70)
        cyl(22, 0, 9, 6, "h-6")
        cyl(24, 0, 48, -70, 280)
        set_at(42, Kappa="5.5e7")
    k = ms._ROLES[family]
    set_at(k["port"], SetP1=("False",0,0,-70), SetP2=("False",0,0,-60), Voltage="v",
           PortNumber=2, Type="Voltage", InvertDirection="False", Radius=0)
    set_at(k["signal"], Name="sig", SignalType="Rectangular", Periodic="False",
           Trise=1, Thold=16, Tfall=3, Ttotal=20)
    set_at(k["excitation"], ExcitationPortMode=(2,1,"1.0","0.0","sig","True"))
    set_at(k["magnetic"], BFieldVector=(0,0,"field"), FieldType="Bconst")
    set_at(k["solver"], AnalyticPredefinedFactor=2, SimulationTime=19, ConsiderAnalyticPredefinedField="True")
    set_at(k["source"], AddFace=("tiny",2), ParticleType="electron", PICEmissionModel="Explosive",
           PICRiseTimeExplosive=.3, PICThresholdFieldExplosive=45, PICResidualFieldExplosive=1,
           PICCutoffFactorExplosive=2)
    set_at(k["output"], NumberOfModes=2, Orientation="zmax", PortOnBound="True", Zrange=(400,400),
           ReferencePlaneDistance=0, **{("LoadContentForModify" if a8 else "PortNumber"): 1})
    pars = [{"name": n, "expr": str(v), "value": str(v)} for n, v in values.items()]
    if not a8:
        pars.insert(0, {"name": "out", "expr": "H+64", "value": 112})
    general = {"length": "mm", "time": "ns", "frequency": {"unit": "GHz"}}
    return [(PROJECT_FILES[0], {"parameters": pars}), (PROJECT_FILES[1], {"general": general, "history": history})]


def records(path, mode="minimize"):
    cfg = {"cstPath": str(path), "env": {"stableTime": 1}, "projectRevision": ms.fingerprint(path),
           "paramsList": [{"name": "V", "min": 100, "max": 110, "val": 100, "opt": True}],
           "algo": {"type": "BO-COLD", "nGen": 1, "bo": {
               "hybridRandom": 1, "jointPerturbation": False, "confirmationCount": 1, "objective": "cost",
               "band": {"enabled": False}, "lock": {"enabled": False},
               "physics": {"workingRatio": False}, "trust": {"challengers": False}}},
           "targetsList": [{"name": "cost", "mode": mode, "path": "synthetic"}]}
    binding = {"source": str(path), "parameters": cfg["paramsList"], "objective": "cost",
               "env": cfg["env"], "targets": cfg["targetsList"], "projectRevision": cfg["projectRevision"]}
    records, rows = [], []
    for i, (phase, obj, x) in enumerate([("baseline", 4, 0.), ("search", 2, .52345678912345),
                                         ("confirmation", 1, .63)], 1):
        item = {"phase": phase, "status": "feasible"}
        records.append(dict(item, x=[x], objective=obj, feasible=True, constraints={}, metrics={"cost": obj}, index=i))
        rows.append(dict(task_id="sim_verify", gen_index=i, ind_index=1, is_valid=True,
                         score=-obj if mode == "minimize" else obj, params_json={"V": 100+x*10},
                         metrics_json={"cost": obj, "_bo": item}))
    state = {"algo_type": "BO-COLD", "bo_binding": binding, "gen": len(rows),
             "bo_state": {"records": records, "pending": None}}
    checkpoint = dict(task_id="sim_verify", finished=True, algo_type="BO-COLD", state_json=state, gen=len(rows))
    return (dict(id="sim_verify", name="test", status="completed", config_json=cfg, cst_path=str(path)),
            checkpoint, rows)


class MagicExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"synthetic.cst"
        self.entries = fixture()
        self.path.write_bytes(pack(self.entries))
        self.profiles = patch.dict(ms._PROFILES, {ms.history_id(fixture(fam)[1][1]["history"], fam): fam
                                                for fam in ("a8", "a12")})
        self.profiles.start()
        self.addCleanup(self.profiles.stop)

    def test_a12_identifies_the_same_history_and_keeps_existing_evidence_readable(self):
        history = self.entries[1][1]["history"]
        self.assertEqual(ms.history_id(history, "ctx12"), ms.history_id(history, "a12"))
        self.assertEqual(ms.family_label("ctx12"), "A12")
        bundle = export_project(self.path)
        self.assertIn("模型族 A12", bundle["README.md"].decode("utf-8"))
        self.assertEqual(json.loads(bundle["source.json"])["family"], "a12")

    def test_both_profiles_are_parametric(self):
        for family, copies in [("a12", 12), ("a8", 8)]:
            self.path.write_bytes(pack(fixture(family)))
            before = ms.fingerprint(self.path)
            bundle = export_project(self.path)
            data = json.loads(bundle["mapping.json"])
            self.assertTrue(data["readback"]["passed"])
            self.assertFalse(data["readback"]["solver_started"])
            self.assertFalse(data["physical_equivalence_verified"])
            self.assertEqual(data["source"]["family"], family)
            self.assertIn(b'CST A12 HPM-' if copies == 12 else b'CST a8 HPM-', bundle["verify.m3d"])
            self.assertEqual(data["geometry"]["copies"]["slot"], copies)
            self.assertEqual(data["geometry"]["emitter"]["z_mm"], [6, 42])
            self.assertEqual(data["physics"]["magnetic_T"], [0, 0, .22])
            self.assertEqual(data["geometry"]["domain_mm"]["z_max"], 285 if family == "a8" else 280)
            self.assertEqual(before, ms.fingerprint(self.path))
            self.assertEqual(zipped(bundle), zipped(export_project(self.path)))
            self.assertIn(b"DRIVER J3", bundle["verify.m3d"])
            self.assertIn(b"E.J_DRIVER.DV gapline SUFFIX sourcework", bundle["verify.m3d"])
            self.assertIn(b"LINE gapref CONFORMAL gaphi gaplo;", bundle["verify.m3d"])
            self.assertIn(b"E.DL gapref SUFFIX feederr TRANSFORM eport NOPLOT NODUMP", bundle["verify.m3d"])
            self.assertIn(b"E.DL gapref SUFFIX feedint TRANSFORM eport INTEGRATE", bundle["verify.m3d"])
            self.assertIn(b"FUNCTION eport(y,t) = y-vrequest(t);", bundle["verify.m3d"])
            self.assertIn(b"OBS$feederr+OBS$feedint/", bundle["verify.m3d"])
            self.assertNotIn(b"CIRCUIT ", bundle["verify.m3d"])
            self.assertIn(b"E.DL gapline SUFFIX gapvolts", bundle["verify.m3d"])
            self.assertIn(b"E.DL gapref SUFFIX refvolts", bundle["verify.m3d"])
            self.assertIn(b"J_DRIVER.DA gapline SUFFIX driveamps", bundle["verify.m3d"])
            sample = data["review"]["particle_sampling"]
            self.assertEqual(sample["timing"], 30 if family == "a8" else 1)
            self.assertGreater(sample["side_cells"], 0)
            self.assertFalse(sample["convergence_verified"])
            count = bundle["verify.m3d"].count(b"WRITE_TABLE;")
            self.assertEqual(count, data["review"]["expected_tables"])
            self.assertEqual(count, 8+3*sum(p["status"] == "field" for p in data["numerics"]["probes"]))
            cone = data["review"]["converter"]
            self.assertGreaterEqual(cone["min_layers"], 2)
            self.assertGreaterEqual(cone["min_shared"], 1)
            self.assertEqual(cone["open_interfaces"], 0)
            self.assertFalse(cone["native_verified"])
            driver = data["numerics"]["driver"]
            first_mm = data["numerics"]["mesh"]["axes"][0]["segments"][0]["spacing"]
            self.assertAlmostEqual(driver["effective_radius_mm"]/first_mm, .6180340051651, places=12)
            self.assertEqual(driver["kind"], "axial_gap_voltage_pi")
            self.assertEqual(driver["integral_steps"], 4)
            self.assertEqual(data["review"]["voltage_control"],
                             {"kind": "axial_gap_voltage_pi", "steps": 4, "trace": "refvolts"})
            self.assertAlmostEqual(driver["capacitance_per_area_F_m2"]*driver["gap_mm"]*1e9,
                                   8.8541878128, places=11)
            self.assertFalse(driver["ideal_voltage_source_matched"])
            self.assertEqual(len(data["review"]["end_cut_layers"]), 2 if family == "a8" else 0)
            self.assertTrue(all(n >= 5 for n in data["review"]["end_cut_layers"]))
            self.assertTrue(data["readback"]["zmin_face_checked"])
            self.assertTrue(data["readback"]["directions"])
            self.assertFalse(data["numerics"]["zmin_wall"]["native_boundary_verified"])
            wall = next(p for p in data["operations"] if p["name"] == "entrywall")
            self.assertEqual(wall["hi"][2], data["physics"]["port_start_mm"][2])
            self.assertLess(wall["lo"][2], wall["hi"][2])
            self.assertEqual(wall["hi"][0], data["geometry"]["domain_mm"]["radius"])
            self.assertIn(data["evaluated_parameter_sha256"].encode(), bundle["verify.m3d"])
            self.assertNotIn(b"SMOOTH_RAMP", bundle["verify.m3d"])
            self.assertNotIn(b"<script src", bundle["sections.html"])
            if family == "a8":
                self.assertEqual(len(data["geometry"]["cst_object_volumes_mm3"]), 9)
                self.assertEqual(len([p for p in data["numerics"]["probes"] if p["status"] == "field"]), 2)
                self.assertEqual(data["review"]["cst_current_loop"]["status"], "inside_pec")
                self.assertFalse(data["review"]["cst_current_loop"]["substituted"])
                self.assertIn("current1", bundle["README.md"].decode())
            else:
                self.assertIsNone(data["review"]["cst_current_loop"])
                self.assertIsNone(data["review"]["taper_estimate"])
                self.assertEqual(data["geometry"]["copies"]["plug"], 6)
                self.assertIn(b"CONDUCTOR channel2 MATERIAL cuwire", bundle["verify.m3d"])

    def test_unsupported_formulas_and_mismatched_sources_are_rejected(self):
        cases = ([{"name":"a","expr": expr}] for expr in ("a+1","__import__('os')","x/2","1/0","1e999"))
        for rows in cases:
            with self.assertRaises(ms.Unsupported):
                ms.resolve(rows, {})
        with self.assertRaises(ms.Unsupported):
            ms.resolve([{"name": "x", "expr": 1}, {"name": "X", "expr": 2}], {})
        with self.assertRaises(ms.Unsupported):
            ms.source_model(self.path, {"out": 1})
        with self.assertRaises(ms.Unsupported):
            ms.source_model(self.path, {"V": True})
        with self.assertRaises(ms.Unsupported):
            ms.source_model(self.path, {"V": 1, "v": 1})
        with self.assertRaises(ms.Unsupported):
            ms.source_model(self.path, {"missing": 1})
        with self.assertRaises(ms.Unsupported):
            ms.source_model(self.path, expected_revision="0"*64)
        target = self.path.with_suffix("")/PROJECT_FILES[0]
        target.parent.mkdir(parents=True)
        target.write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ms.Unsupported, "展开目录"):
            export_project(self.path)

    def test_does_not_silently_accept_changed_history_or_damaged_entries(self):
        for change in ("face", "hidden", "unit", "cached", "macro", "tilted", "periodic", "malformed"):
            data = fixture()
            h = data[1][1]["history"]
            if change == "face":
                h[28]["code"][0] = '.AddFace "other", "45"'
            elif change == "hidden":
                h[10]["hidden"] = True
            elif change == "unit":
                data[1][1]["general"]["length"] = "cm"
            elif change == "cached":
                data[0][1]["parameters"][0]["value"] = "9"
            elif change == "macro":
                h.append({"type":"vba", "code":['Solid.Delete "something"']})
            elif change == "tilted":
                h[35]["code"][0] = '.BFieldVector "1", "0", "2"'
            elif change == "periodic":
                h[26]["code"][2] = '.Periodic "True"'
            else:
                h[35]["code"][0] = '.BFieldVector "0", "0", "1+unknown"'
            self.path.write_bytes(pack(data))
            with self.subTest(change=change), self.assertRaises(ms.Unsupported):
                export_project(self.path)
        raw = bytearray(pack(self.entries))
        raw[18] ^= 1  # CRC
        for broken in (raw, pack(self.entries*2), pack(self.entries[:1])):
            self.path.write_bytes(broken)
            with self.assertRaises(ms.Unsupported):
                export_project(self.path)

    def test_expressions_recomputed_and_inactive_optimization_rejected(self):
        m = ms.source_model(self.path, {"h": 50})
        self.assertEqual(m.values["out"], 114)
        self.assertEqual(m.physics()["requested_V"], 100)
        self.entries[1][1]["history"][25]["code"][2] = '.Voltage "98"'
        self.path.write_bytes(pack(self.entries))
        with self.assertRaisesRegex(ms.Unsupported, "优化变量"):
            export_task(*records(self.path))

    def test_slot_drives_grid_and_curved_profile_and_cannot_invert(self):
        self.path.write_bytes(pack(fixture("a8")))
        m = ms.source_model(self.path, {"phi_r": 6, "p": 2, "l": 5})
        parts, g = assembly(m, m.physics())
        slot = next(s for s in parts if s.name == "slot00")
        self.assertEqual(slot.shape, (14, 16))
        self.assertEqual(slot.hi, (40, 35, 41))
        _, info = prepare(m, parts, g, m.physics())
        for axis, v in enumerate((40, 35, 41)):
            self.assertIn(v, [s["stop"] for s in info["mesh"]["axes"][axis]["segments"]])
        for changes in ({"p": -3, "l": -30}, {"phi_r": 50}, {"h": 20}):
            m = ms.source_model(self.path, changes)
            with self.assertRaises(ms.Unsupported):
                assembly(m, m.physics())

    def test_a8_slot_equal_volume_projection_preserves_original_breaks_and_slices(self):
        from engine.magic_deck import grid
        self.path.write_bytes(pack(fixture("a8")))
        m = ms.source_model(self.path, {"p": 30.5})
        parts, g = assembly(m, m.physics())
        whole, setup = prepare(m, parts, g, m.physics())
        original = grid([q for q in whole if q.name != "sideband"], g, 60.)
        mesh = setup["mesh"]
        slot = next(p for p in parts if p.name == "slot00")
        projection = mesh["slot_projection"]
        self.assertFalse(projection["native_verified"])
        self.assertEqual(projection["through_z_mm"], [44.5, 48.])
        self.assertEqual(projection["through_layers"], 4)
        for before, after in zip(original["axes"], mesh["axes"]):
            self.assertLessEqual({s["stop"] for s in before["segments"]}, {s["stop"] for s in after["segments"]})
            self.assertEqual(after["cells"], sum(s["cells"] for s in after["segments"]))
        self.assertEqual(mesh["axes"][1], original["axes"][1])
        a, b = slot.lo[0], slot.hi[0]
        u, v = slot.shape
        stops = [s["stop"] for s in mesh["axes"][0]["segments"] if a < s["stop"] < b]
        edges = [s["start"]+i*s["spacing"] for s in mesh["axes"][2]["segments"]
                 if u <= s["start"] < v for i in range(s["cells"])] + [v]
        self.assertEqual(len(stops), len(edges)-1)
        physical = [a+(b-a)*(zz-u)/(v-u) for zz in edges]
        for r, x, y in zip(stops, physical, physical[1:]):
            self.assertAlmostEqual(r*r, (x*x+x*y+y*y)/3, places=9)
        self.assertEqual(json.loads(build_bundle(m)["mapping.json"])["review"]["slot_projection"], projection)

    def test_slot_refinement_flags_unresolved_mouth_without_moving_edges(self):
        self.path.write_bytes(pack(fixture("a8")))
        for height, reason in [(2, "原分段"), (28.01, "原分段"), (33, "不足 4"), (35, "没有共同")]:
            m = ms.source_model(self.path, {"p": height})
            mapping = json.loads(build_bundle(m)["mapping.json"])
            self.assertTrue(any(reason in s for s in mapping["review"]["alerts"]))
            slope = next(s for s in mapping["operations"] if s["name"] == "slot00")
            self.assertEqual(slope["shape"], [14, 14+height])
        split = json.loads(build_bundle(ms.source_model(self.path, {"p": 31}))["mapping.json"])
        self.assertEqual(split["review"]["slot_projection"]["through_z_mm"], [45, 48])

    def test_a8_loop_outside_conductor_is_not_classed_as_pec_or_substituted(self):
        from engine.magic_deck import _current_loop
        self.path.write_bytes(pack(fixture("a8")))
        m = ms.source_model(self.path)
        parts, _ = assembly(m, m.physics())
        m.history[46]["code"][2] = '.Radius "22"'
        loop = _current_loop(m, parts)
        self.assertEqual(loop["status"], "not_mapped")
        self.assertEqual(loop["center_mm"], [0, 0, -47])
        self.assertFalse(loop["substituted"])
        m.history[47]["code"][0] = '.Name "different"'
        with self.assertRaises(ms.Unsupported):
            _current_loop(m, parts)

    def test_only_regenerated_a8_input_can_be_shortened_into_a_new_directory(self):
        from engine.magic_readback import Reader
        from tools.magic_native_smoke import _cap, prepare as make_copy
        self.path.write_bytes(pack(fixture("a8")))
        point = dict(task_id="sim_test", index=3, parameters={"p": 3}, readouts=[], recorded_window_start_ns=None)
        m = ms.source_model(self.path, point["parameters"], active=["p"])
        bundle = build_bundle(m, point)
        base = bundle["verify.m3d"]
        for name, limit in (("grid", .00025), ("rise", .5001)):
            dest = self.path.parent/name
            plan = make_copy(self.path, bundle, dest, name)
            deck = (dest/"verify.m3d").read_bytes()
            self.assertEqual(plan["smoke"], ms.sha(deck))
            self.assertEqual(plan["reference"], ms.sha(base))
            self.assertFalse(plan["eligible_for_optimization"])
            self.assertAlmostEqual(float(Reader(deck).one("DURATION")[1])*1.e9, limit)
            self.assertEqual(Reader(deck).cmds[:-3], Reader(base).cmds[:-3])
            self.assertEqual(Reader(deck).cmds[-2:], ["START", "STOP"])
            with self.assertRaises(FileExistsError):
                make_copy(self.path, bundle, dest, name)
        for bad in (base+b"START;", b"DURATION 1.; "+base, b"RESUME; "+base):
            with self.assertRaises(ms.Unsupported):
                _cap(bad, .00025)
        for dt in (.6, 0, float("nan")):
            with self.assertRaises(ms.Unsupported):
                _cap(base, dt)
        dest = self.path.parent/"not-created"
        with self.assertRaises(ms.Unsupported):
            make_copy(self.path, bundle, dest, "full")
        with self.assertRaises(ms.Unsupported):
            make_copy(self.path, {**bundle, "verify.m3d": base+b" "}, dest)
        self.assertFalse(dest.exists())

    def test_taper_grid_changes_counts_only_and_handles_ambiguous_surface(self):
        from engine.magic_deck import _taper_measure, grid
        self.path.write_bytes(pack(fixture("a8")))
        m = ms.source_model(self.path)
        parts, g = assembly(m, m.physics())
        whole, setup = prepare(m, parts, g, m.physics())
        before = grid([q for q in whole if q.name != "sideband"], g, 60.)
        after = setup["mesh"]
        self.assertEqual(before["axes"][:2], after["axes"][:2])
        self.assertLessEqual(after["cells"], 1.08*before["cells"])
        taper = next(q for q in parts if q.name == "taper")
        a, b = (data["axes"][2]["segments"] for data in (before, after))
        self.assertEqual(len(a), len(b))
        for x, y in zip(a, b):
            for key in ("start", "stop"):
                self.assertEqual(x[key], y[key])
            if x != y:
                self.assertGreaterEqual(x["start"], taper.lo[2])
                self.assertLessEqual(x["stop"], taper.hi[2])
                self.assertGreater(y["cells"], x["cells"])
        estimate = after["taper_estimate"]
        for key in ("relative_net", "relative_symmetric_diff", "max_radial_offset_mm"):
            self.assertLessEqual(abs(estimate["after"][key]), abs(estimate["before"][key]))
        self.assertFalse(estimate["native_verified"])
        synthetic = replace(taper, lo=(1., *taper.lo[1:]), hi=(3., *taper.hi[1:]), shape=(1., 1., 3., 3.))
        seg = [dict(start=taper.lo[2], cells=1, spacing=1.)]
        self.assertEqual(_taper_measure(synthetic, [0., 1., 2., 3., 4.], seg)["relative_symmetric_diff"], 0.)
        self.assertIsNone(_taper_measure(synthetic, [0., 4.], seg))
        ambiguous = replace(synthetic, lo=(.61803398875, *synthetic.lo[1:]),
                            shape=(.61803398875, .61803398875, 3., 3.))
        self.assertIsNone(_taper_measure(ambiguous, [0., 1., 2., 3., 4.], seg))

    def test_same_grid_count_can_hide_tiny_angular_intervals(self):
        self.path.write_bytes(pack(fixture("a8")))

        def inspect(phi):
            model = ms.source_model(self.path, {"phi_r": phi})
            return json.loads(build_bundle(model)["mapping.json"])

        nominal, narrow = inspect(4), inspect(5.0001)
        self.assertEqual(nominal["readback"]["cells"], narrow["readback"]["cells"])
        self.assertFalse(any("X2" in v for v in nominal["review"]["alerts"]))
        self.assertTrue(any("X2" in v and "时间步长" in v for v in narrow["review"]["alerts"]))
        axis = narrow["review"]["axes"][1]
        self.assertEqual((axis["axis"], axis["unit"]), ("X2", "°"))
        self.assertAlmostEqual(axis["minimum"], .0001, places=9)
        self.assertFalse(narrow["review"]["native_grid_verified"])

    def test_readback_catches_changes_in_si_coordinates_materials_and_sources(self):
        self.path.write_bytes(pack(fixture("a8")))
        m = ms.source_model(self.path)
        p = m.physics()
        shapes, g = assembly(m, p)
        parts, settings = prepare(m, shapes, g, p)
        deck = render(m, parts, g, p, settings)
        for original, wrong in ((b"VOID slot00;", b"CONDUCTOR slot00;"),
                                (b"MAXWELL BIASED;", b"MAXWELL FIXED;"),
                                (b"MAXWELL BIASED;", b""),
                                (b"TERMINATE ERROR;", b""),
                                (b"GRAPHICS NOWINDOW;", b"UNKNOWN TEST; GRAPHICS NOWINDOW;"),
                                (b"GRAPHICS NOWINDOW;", b"GRAPHICS NOWINDOW; GRAPHICS NOWINDOW;"),
                                (b"GRAPHICS NOPAUSE;\r\nGRAPHICS NOWINDOW;", b"GRAPHICS NOWINDOW; GRAPHICS NOPAUSE;"),
                                (b"CONDUCTOR entrywall;", b"VOID entrywall;"),
                                (b"FREESPACE absorb NEGATIVE X3 ALL;", b"FREESPACE absorb NEGATIVE X3 ALL BAD;"),
                                (b"FUNCTION bzref(r,phi,z) = ", b"FUNCTION bzref(r,phi,z) = (1+r)*"),
                                (b"E.J_DRIVER.DV gapline", b"E.J_DRIVER.DV OSYS$VOLUME"),
                                (b"gapref CONFORMAL gaphi gaplo", b"gapref CONFORMAL gaplo gaphi"),
                                (b"gapref SUFFIX feederr", b"gapline SUFFIX feederr"),
                                (b"eport INTEGRATE", b"eport DIFFERENTIATE"),
                                (b"OBS$feederr+", b"OBS$feedint+"),
                                (b"OBS$feedint/", b"OBS$feederr/"),
                                (b"4.0000000000000000E+00*SYS$DTIME", b"8.*SYS$DTIME"),
                                (b"y-vrequest(t)", b"vrequest(t)-y"),
                                (b"/SYS$DTIME", b"/SYS$TIME"),
                                (b"gapref SUFFIX refvolts", b"gapline SUFFIX refvolts"),
                                (b"J_DRIVER.DA gapline", b"J_DRIVER.DA gapref"),
                                (b"TIMING 30;", b"TIMING 1;"),
                                (b'CST a8 HPM-', b'CST A12 HPM-'),
                                (settings["identity"]["tag"].encode(), b"0"*24),
                                (b")-z;", b")+z;"), (b"1.0000000000000000E+02*pulsen", b"1.*pulsen"),
                                (b"DRIVER J3", b"DRIVER J2"), (b"INCLUDE sideband", b"INCLUDE world"),
                                (b"GRID ORIGIN X1 0.", b"GRID ORIGIN X1 1."), (b"DURATION ", b"DURATION 2.")):
            damaged = deck.replace(original, wrong, 1)
            self.assertNotEqual(damaged, deck)
            with self.subTest(source=original), self.assertRaises(ValueError):
                verify(damaged, parts, g, p, settings)

    def test_deposition_area_cannot_be_replaced_by_a_half_spacing_even_if_writer_agrees(self):
        self.path.write_bytes(pack(fixture("a8")))
        model = ms.source_model(self.path)
        physics = model.physics()
        shapes, geo = assembly(model, physics)
        parts, setup = prepare(model, shapes, geo, physics)
        driver = setup["driver"]
        driver["effective_radius_mm"] = driver["first_cell_mm"] / 2
        with self.assertRaisesRegex(ms.Unsupported, "驱动半径"):
            verify(render(model, parts, geo, physics, setup), parts, geo, physics, setup)

    def test_feedback_cannot_be_self_certified_by_changing_metadata_and_deck_together(self):
        self.path.write_bytes(pack(fixture("a8")))
        model = ms.source_model(self.path)
        physics = model.physics()
        shapes, geo = assembly(model, physics)
        for field, bad in (("integral_steps", 8), ("capacitance_per_area_F_m2", 2e-11),
                           ("gap_mm", 0), ("error_sign", "vrequest - refvolts")):
            parts, setup = prepare(model, shapes, geo, physics)
            setup["driver"][field] = bad
            with self.subTest(field=field), self.assertRaises(ms.Unsupported):
                verify(render(model, parts, geo, physics, setup), parts, geo, physics, setup)

    def test_inconsistent_sampling_cannot_be_self_certified_by_the_writer(self):
        self.path.write_bytes(pack(fixture("a8")))
        model = ms.source_model(self.path)
        physics = model.physics()
        shapes, geo = assembly(model, physics)
        parts, setup = prepare(model, shapes, geo, physics)
        setup["particle_sampling"]["timing"] = 1
        with self.assertRaises(ms.Unsupported):
            verify(render(model, parts, geo, physics, setup), parts, geo, physics, setup)

    def test_directional_check_rejects_a_shared_mirror_bug_before_rendering(self):
        self.path.write_bytes(pack(fixture("a8")))
        m = ms.source_model(self.path)
        physics = m.physics()
        shapes, g = assembly(m, physics)
        wrong = [replace(q, lo=(q.lo[0], 360-q.hi[1], q.lo[2]), hi=(q.hi[0], 360-q.lo[1], q.hi[2]))
                 if q.name.startswith("slot") else q for q in shapes]
        self.assertAlmostEqual(sum(p.volume() for p in shapes), sum(p.volume() for p in wrong))
        parts, cfg = prepare(m, wrong, g, physics)
        with self.assertRaisesRegex(ms.Unsupported, "slot.*方向"):
            verify(render(m, parts, g, physics, cfg), parts, g, physics, cfg)

    def test_changed_source_boundary_is_not_assumed_electric(self):
        m = ms.source_model(self.path)
        m.history[0]["code"][0] = '.Zmin "open"'
        with self.assertRaisesRegex(ms.Unsupported, "电壁"):
            m.physics()

    def test_best_min_max_and_wrong_task_rejection(self):
        for mode, expected in (("minimize", 2), ("maximize", 1)):
            t, k, rows = records(self.path, mode)
            result = json.loads(export_task(t,k,rows)["mapping.json"])
            self.assertEqual(result["candidate"]["index"], expected)
            self.assertEqual(result["physics"]["requested_V"], rows[expected-1]["params_json"]["V"])
        for change in ("params", "revision", "unfinished", "score", "disagree", "incomplete", "no_best"):
            t,k,rows = records(self.path)
            if change == "params":
                rows[1]["params_json"]["V"] += 1
            elif change == "revision":
                t["config_json"].pop("projectRevision")
            elif change == "unfinished":
                k["finished"] = False
            elif change == "score":
                rows[0]["score"] *= -1
            elif change == "disagree":
                k["state_json"]["bo_binding"]["source"] = "other"
            elif change == "incomplete":
                rows.pop()
            else:
                for r, q in zip(k["state_json"]["bo_state"]["records"], rows):
                    r["feasible"] = q["is_valid"] = False
            with self.subTest(change=change), self.assertRaises(ms.Unsupported):
                export_task(t,k,rows)
        t,k,rows = records(self.path)
        self.path.write_bytes(self.path.read_bytes()+b"x")
        with self.assertRaisesRegex(ms.Unsupported, "工程版本"):
            export_task(t,k,rows)

    def test_cli_read_only_copy_deterministic_no_overwrite(self):
        task, ck, rows = records(self.path)
        db = self.path.parent/"db.sqlite"
        con = sqlite3.connect(db)
        try:
            for table, entries in (("tasks",[task]), ("checkpoints",[ck]), ("individuals",rows)):
                con.execute(f"create table {table} ("+",".join(entries[0].keys())+")")
                for row in entries:
                    con.execute(f"insert into {table} values ("+",".join("?"*len(row))+")",
                                [json.dumps(v) if isinstance(v,dict) else v for v in row.values()])
            con.commit()
        finally:
            con.close()
        before = ms.fingerprint(db)
        result = saved_task(db, "sim_verify")
        self.assertEqual(before, ms.fingerprint(db))
        archive = self.path.with_suffix(".zip")
        save_new(archive, zipped(result))
        with self.assertRaises(ms.Unsupported):
            save_new(archive,b"bad")
        self.assertEqual(archive.read_bytes(), zipped(result))
        with zipfile.ZipFile(archive) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.namelist(), list(result))


    def test_postprocessing_uses_only_registered_templates_and_active_operands(self):
        from engine.magic_post import _fields, _node, trace
        import struct

        def string(s):
            data = s.encode()+b"\x00"
            return struct.pack("<I", len(data))+data

        def node(flag, **fields):
            raw = (struct.pack("<II", 3, flag)+string("v1")+string("v2")+struct.pack("<I",len(fields))+
                   b"".join(string(k)+string(v) for k,v in fields.items())+b"ignored macro bytes")
            return _node(_fields(raw))

        nodes = {
            "mix": node(0, Expression="abs(A)/(abs(B)+1)/V", aRTemplateA="sum", aRTemplateB="current"),
            "sum": node(1, Expression="A+B", aRTemplateA="a", aRTemplateB="b"),
            "a": node(1, Expression="A*A", aRTemplateA=r"Port signals\o1(1),pic"),
            "b": node(0, Expression="A*A", aRTemplateA=r"Port signals\o1(2),pic"),
            "current": node(0, aAction="1D_LPass_TD", aR1dTemplateA=r"Signals\I", aR1dTemplateB="unused"),
            "fft": node(1, aAction="FT", aR1dTemplateA=r"Port signals\o1(2),pic", expr1="0", expr2="5"),
        }
        traced = trace({"templates":nodes}, r"Tables\1D Results\mix")
        self.assertEqual(traced["status"], "traced")
        self.assertEqual(traced["signals"], [r"Port signals\o1(1),pic",r"Port signals\o1(2),pic",r"Signals\I"])
        self.assertEqual(trace({"templates":nodes}, "Tables/1D Results/fft")["signals"], [r"Port signals\o1(2),pic"])
        nodes["current"]["inputs"]["A"] = "mix"
        self.assertEqual(trace({"templates":nodes}, "Tables/1D Results/mix")["status"], "partial")
        self.assertEqual(trace({"templates":nodes}, "unrecognized")["status"], "unresolved")
        with self.assertRaises(ValueError):
            _fields(b"\0"*512)

    def test_polar_mesh_retains_rotational_period_across_seam(self):
        for family, n in [("a8", 4), ("a12", 6)]:
            self.path.write_bytes(pack(fixture(family)))
            mesh = json.loads(export_project(self.path)["mapping.json"])["numerics"]["mesh"]
            self.assertEqual(mesh["identical_azimuthal_sectors"], n)
            self.assertEqual(mesh["axes"][1]["cells"] % n, 0)
            self.assertGreaterEqual(mesh["absorber_cells"], 10)
            self.assertLessEqual(mesh["absorber_cells"], 100)


class MagicRouteTests(unittest.TestCase):
    def test_download_completed_only_and_block_replaced_source(self):
        import main
        import database
        from engine import api_data_center
        from fastapi.testclient import TestClient
        from sqlalchemy.orm import sessionmaker

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/"source.cst"
            source = fixture()
            path.write_bytes(pack(source))
            key = ms.history_id(source[1][1]["history"], "a12")
            engine = database._create_sqlite_engine(f"sqlite:///{(root/'test.db').as_posix()}")
            try:
                database.Base.metadata.create_all(engine)
                sessions = sessionmaker(bind=engine, autoflush=False)
                t, k, rows = records(path)
                with sessions.begin() as db:
                    db.add(database.Task(**t))
                    db.flush()
                    db.add(database.Checkpoint(**k))
                    db.add_all([database.Individual(**r) for r in rows])
                with (patch.object(api_data_center, "SessionLocal", sessions),
                      patch.dict(ms._PROFILES, {key:"a12"}), TestClient(main.app) as client):
                    url = "/api/tasks/sim_verify/magic-input"
                    self.assertEqual(client.get(url.replace("sim_verify","not_here")).status_code,404)
                    response = client.get(url)
                    self.assertEqual(response.status_code, 200, response.content[:160])
                    self.assertEqual(response.headers["content-type"], "application/zip")
                    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
                        self.assertEqual(json.loads(z.read("mapping.json"))["candidate"]["index"], 2)
                        self.assertEqual(z.read("verify.m3d"), export_task(t,k,rows)["verify.m3d"])
                    path.write_bytes(path.read_bytes()+b"uncertain")
                    self.assertEqual(client.get(url).status_code, 422)
                    with sessions.begin() as db:
                        db.get(database.Task,t["id"]).status = "running"
                    self.assertEqual(client.get(url).status_code, 409)
            finally:
                engine.dispose()
