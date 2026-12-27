"""Small fabricated ASCII grid, topology and CAD tests. Never start a solver."""
import json
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from engine.magic_source import sha
from tools import magic_native_check as check
from tools import magic_native_sites as sites
from tools import magic_native_volume as volume


class NativeMeshTests(unittest.TestCase):
    def test_staircase_decomposes_disconnected_rings_without_counting_gaps(self):
        r, z = np.array([0., 1., 3., 4., 5.]), np.array([-2., 0., 1., 2.])
        mask = np.array([[1, 1, 0], [0, 0, 1], [1, 1, 1], [1, 1, 0]], dtype=bool)
        self.assertEqual(list(volume._rectangles(r, z, mask)), [(0., -2., 1., 1.), (3., -2., 5., 1.),
                                                              (1., 1., 4., 2.)])
        self.assertEqual(list(volume._rectangles(r, z, mask & False)), [])
        with self.assertRaises(ValueError):
            list(volume._rectangles(r, z, mask.T))

    def test_staircase_relative_difference_is_not_cancelled_by_equal_volumes(self):
        value = volume._summary([10, 10, 2., 2.], "metal")
        self.assertEqual(value["relative_symmetric_diff"], .4)
        self.assertEqual(value["relative_net"], 0.)
        for bad in ([0, 1, 0, 1], [1, 1, 1, 0]):
            with self.assertRaises(ValueError):
                volume._summary(bad, "metal")

    def test_volume_is_radius_weighted_and_keeps_missing_and_excess_separate(self):
        try:
            from shapely.geometry import box
        except ImportError:
            self.skipTest("Optional offline check requires Shapely 2")
        # 1 mm long annular regions [1,3] and [2,4] mm. Per radian V = (b²-a²)/2.
        a = box(.001, 0., .003, .001)
        b = box(.002, 0., .004, .001)
        np.testing.assert_allclose(volume._amounts(a, b), [4, 6, 1.5, 3.5])

    def test_requested_window_tracks_voltage_without_autoselection_or_a_score(self):
        physics = dict(requested_V=2., pulse_ns=dict(Trise=2., Tfall=1., Ttotal=4.))
        t = np.array([1., 2., 3., 4.])
        v = np.array([1., 2., 2., 0.])
        samples = dict(refvolts=v, gapvolts=-v, driveamps=-np.ones_like(t)*2,
                       sourcework=v*2, emitamps=np.array([0., -10., 0., -20.]))
        cat = dict(channels=[dict(key=k, axis="ns") for k in samples], log=dict(steps=4))
        with patch.object(check, "select_trace", side_effect=lambda _, ch: (t, samples[ch["key"]])):
            self.assertNotIn("selected_window", check.raw_identities(None, cat))
            doc = check.raw_identities(None, cat, window_ns=(1.5, 3.5), physics=physics)
            self.assertTrue(doc["ok"])
            row = doc["selected_window"]
            self.assertEqual(row["raw_samples"], 2)
            self.assertFalse(row["physical_equivalence_verified"])
            self.assertEqual(row["raw_linear"]["driveamps"]["mean"], -2.)
            self.assertEqual(row["raw_linear"]["refvolts"]["at_end"], 1.)
            self.assertEqual(row["time_rms_error_V"], 0.)
            self.assertAlmostEqual(row["driver_work_J"]*1e9, 7.25)
            self.assertAlmostEqual(row["emitted_charge_step_estimate_C"]*1e9, -15.)
            for bounds in [(0., 3.), (1., 4.01), (2., 2.), (3., 2.), (1., math.nan),
                           (True, 3.), (math.inf, 4.)]:
                with self.assertRaises(ValueError):
                    check.raw_identities(None, cat, window_ns=bounds, physics=physics)

    def test_tracking_error_preserves_sign_and_unsampled_pulse_corners(self):
        # The two raw samples skip the entire flat top. Include both corners
        # when integrating error, without inventing any additional raw samples.
        t = np.array([1., 4.])
        plus, minus = np.ones_like(t), -np.ones_like(t)
        physics = dict(requested_V=-2., pulse_ns=dict(Trise=2., Tfall=1., Ttotal=4.))
        traces = dict(refvolts=plus, gapvolts=minus, driveamps=minus, sourcework=plus, emitamps=minus)
        w = check._drive_window(t, traces, physics, (1., 4.))
        self.assertEqual(w["max_abs_error_V"], 3.)
        self.assertEqual(w["opposite_sign_samples"], 1)
        self.assertAlmostEqual(w["time_rms_error_V"], math.sqrt(59/9))
        self.assertEqual(w["raw_samples"], 2)

    def test_native_power_polarity_and_equal_times_are_independent_checks(self):
        keys = ["refvolts", "gapvolts", "driveamps", "sourcework"]
        data = dict(zip(keys, np.array([[0., 3., 5.], [0., -3., -5.], [0., -4., -6.], [0., 12., 30.]])))
        catalog = dict(channels=[dict(key=k, axis="ns") for k in keys], log=dict(steps=3))
        times = np.array([.1, .2, .3])
        def run():
            with patch.object(check, "select_trace", side_effect=lambda _, ch: (times, data[ch["key"]])):
                return check.raw_identities(None, catalog)
        self.assertTrue(run()["ok"])
        for k in keys:
            data[k][1] *= -1
            self.assertFalse(run()["ok"])
            data[k][1] *= -1
        data[keys[0]][0] = np.nan
        with self.assertRaises(ValueError):
            run()
        data[keys[0]][0] = 0.
        times[1] = times[0]
        with self.assertRaises(ValueError):
            run()

    def test_pi_uses_previous_error_and_actual_step_with_unmodified_current(self):
        physics = dict(port_start_mm=[0., 0., -10.], port_end_mm=[0., 0., 0.], requested_V=2.,
                       pulse_ns=dict(Trise=2., Tfall=1., Ttotal=4.))
        t = np.arange(1., 5.)
        # Reference 1,2,2,0. Errors -1,-.5,+.25,0; initial integral is zero.
        v = np.array([0., 1.5, 2.25, 0.])
        expected = np.array([0., -1.25, -.875, -.0625])*8.8541878128e-12*math.pi*1e-6/1e-11
        self.assertTrue(check._pi_current(t, v, expected, physics, 1.)["ok"])
        for a in (-expected, np.roll(expected, 1), expected*.5):
            self.assertFalse(check._pi_current(t, v, a, physics, 1.)["ok"])
        with self.assertRaises(ValueError):
            check._pi_current(t+.01, v, expected, physics, 1.)

    def test_only_an_identical_grid_and_design_can_reuse_cad(self):
        deck = b"SYSTEM POLAR; CONDUCTOR test; PRESET B3ST FUNCTION bzref; DRIVER J3 x line;"
        def bundle(raw):
            mapping = dict(source={}, evaluated_parameter_sha256="one", candidate=dict(index=3),
                           geometry={}, operations=[], physics={}, numerics=dict(mesh={}),
                           readback=dict(sha256=sha(raw)))
            return {"source.json": b"{}", "verify.m3d": raw, "mapping.json": json.dumps(mapping).encode()}
        current = bundle(deck)
        manual = dict(current)
        mapping = json.loads(manual["mapping.json"])
        mapping["candidate"]["selection"] = "manual"
        manual["mapping.json"] = json.dumps(mapping).encode()
        self.assertEqual(check._cad_reference(current, manual), sha(deck))
        mapping["candidate"]["index"] = 2
        manual["mapping.json"] = json.dumps(mapping).encode()
        with self.assertRaises(ValueError):
            check._cad_reference(current, manual)
        self.assertEqual(check._cad_reference(current, bundle(deck.replace(b"J3 x", b"J3 y"))),
                         sha(deck.replace(b"J3 x", b"J3 y")))
        for wrong in (bundle(deck.replace(b"CONDUCTOR", b"VOID")),
                      {**current, "source.json": b"different"},
                      {**current, "verify.m3d": deck+b"STOP;"}):
            with self.assertRaises(ValueError):
                check._cad_reference(current, wrong)

    def test_emission_face_cannot_be_a_cap_misidentified_or_inverted(self):
        # Synthetic cylinder extruded from a regular 128-gon.
        th = np.arange(129)*2*math.pi/128
        base = np.column_stack((np.cos(th), np.sin(th), np.zeros_like(th)))
        top = base+[0, 0, 1]
        xyz = np.stack([base[:-1], base[1:], top[:-1], top[:-1], base[1:], top[1:]], axis=1).reshape(-1, 3)
        wall = dict(side_r_mm=1., side_z_mm=[0., 1.], ok=True)
        meta = dict(candidate=dict(index=3), evaluated_parameter_sha256="p", source=dict(sha256="s"),
                    physics=dict(emission=dict(face=["tube", "2"])))
        bundle = {"source.json": b'{"parameters":[]}', "mapping.json": json.dumps(meta).encode(),
                  "verify.m3d": b"deck"}
        original = (f"sources 1\npicked 1\nobject tube\nface 2\narea {2*math.pi}\n" +
                    ("side 2 1 0\n"*11+"low 1\nhigh 3\n")*64).encode()
        def run(raw, sign=1.):
            tri = "\n".join(" ".join(map(str, [x, y, z, sign*x, sign*y, 0.])) for x, y, z in xyz).encode()
            data = dict(api="CST Studio Suite 2024 Pick.GetPickedFaceAreaByIndex / ExportFaceTriangles / GetFaceIdFromPoint",
                        index=3, actual={}, source_sha256="s", parameters_sha256="p", deck_sha256=sha(b"deck"),
                        raw_sha256=sha(raw), triangles_sha256=sha(tri), query_vba_sha256=sha(b"query"))
            return sites.compare_emitter(bundle, wall, json.dumps(data).encode(), raw, tri, b"query")
        self.assertTrue(run(original)["ok"])
        self.assertFalse(run(original, -1.)["ok"])
        self.assertFalse(run(original.replace(b"low 1", b"low 2"))["ok"])
        self.assertFalse(run(original.replace(b"side 2", b"side 1", 1))["ok"])
        with self.assertRaises(ValueError):
            run(original.replace(b"face 2", b"face 1"))

    def test_dual_grid_is_read_not_replaced_by_arithmetic_midpoints(self):
        reader = SimpleNamespace(axes={f"X{i}": [0., (.002, 2)] for i in range(1, 4)})
        block = [b" 0", b" GRID 0 2 6", b" X1X2X3", b" 0", b" 41", b" $$$ARRAY_ 4_BY_ 4_BY_ 4",
                 *([b"0"]*7), b" 2", b" 4", b" 4", b" 4"]
        vectors = [b"0 .001 .002 .003 .000618 .00157 .0025 .0035"]*3
        raw = check._MARK.join([b"header", b"device", b"\n".join(block+vectors)+b"\n", b"data"])
        sizes, edges, centres = check._axis_grid(raw, reader)
        self.assertEqual(sizes, (4, 4, 4))
        self.assertEqual(list(edges[0]), [0., 1., 2.])
        self.assertAlmostEqual(centres[0][0], .618)
        for bad in (raw.replace(b".000618", b"0", 1), raw.replace(b".001 ", b".0011 ", 1),
                    raw.replace(b"4_BY_", b"6_BY_", 1), raw[:len(raw)//2]):
            with self.assertRaises(ValueError):
                check._axis_grid(bad, reader)

    def test_kmat_layout_and_conflicts(self):
        data = np.zeros((5, 6, 7), dtype=np.int32)
        data[1, 2, 3] = (3 << 15)+31
        data[0, 1, 1] = (2 << 15)+60
        raw = (b"!DMP FORMAT: ASCII PRECISION:DOUBLE TYPE:VU3\n 4 5 6\n KMAT:CONDUCTOR  \n" +
               b" ".join(str(n).encode() for n in data.ravel(order="F"))+b"\n KMATRIX:BOUNDARIES\n")
        mat = check._material(raw, (4, 5, 6), 3)
        self.assertEqual(mat.shape, (2, 3, 4))
        self.assertEqual(int(mat.sum()), 3)
        self.assertEqual(int(mat[0, 1, 2]), 3)
        for bad, n in ((raw, 2), (raw[:-24], 3), (raw+raw, 3),
                       (raw.replace(b"4 5 6", b"4 6 5"), 3),
                       (raw.replace(b"0 0", b"1 2 3", 1), 3),
                       (raw.replace(b"0 0", b"q 0", 1), 3)):
            with self.assertRaises(ValueError):
                check._material(bad, (4, 5, 6), n)

    def test_wall_requires_face_contact_at_every_azimuth(self):
        edges = [np.arange(8.), np.arange(6.), np.arange(5.)]
        ids = {"coax": 1, "taper": 2, "lip": 3}
        ops = {"taper": dict(lo=[0, 0, 1], hi=[6, 5, 3]), "lip": dict(hi=[4, 5, 4])}
        metal = np.zeros((7, 5, 4), dtype=np.int16)
        for k in range(4):
            metal[4-k:6-k, :, k] = [1, 2, 2, 3][k]
        self.assertTrue(check.converter(edges, metal, ids, ops)["ok"])
        metal[:, 3, 2] = 0
        metal[1:3, 3, 2] = 2
        audit = check.converter(edges, metal, ids, ops)
        self.assertFalse(audit["ok"])
        self.assertEqual(audit["open_at_mm"], [2.])
        self.assertEqual(audit["face_gaps"], 1)

    def test_vacuum_connectivity_has_no_diagonal_shortcuts(self):
        edges = [np.arange(5.), np.arange(3.), np.arange(4.)]
        ops = {"slot00": dict(name="slot00", kind="slot", lo=[1, 0, 0], hi=[3, 2, 3])}
        blocks = np.ones((4, 2, 3), dtype=np.int16)
        blocks[:2, 0, 0] = 0
        blocks[2:, 0, 1] = 0
        self.assertFalse(check.slots(edges, blocks, ops)[0]["connected"])
        blocks[2, 0, 0] = 0
        self.assertTrue(check.slots(edges, blocks, ops)[0]["connected"])

    def test_through_component_does_not_prove_correct_opening(self):
        edges = [np.arange(5.), np.arange(3.), np.arange(6.)]
        ops = {"slot00": dict(name="slot00", kind="slot", lo=[1, 0, 0], hi=[3, 2, 5], shape=[0, 2]),
               "cav00": dict(name="cav00", kind="box", lo=[0, 0, 0], hi=[1, 2, 4]),
               "secair00": dict(name="secair00", kind="box", lo=[3, 0, 0], hi=[4, 2, 5])}
        cells = np.zeros((4, 2, 5), dtype=np.int16)
        cells[2, :, :2] = 1
        normal = check.slot_profiles(edges, cells, ops)[0]
        self.assertTrue(normal["ok"])
        self.assertEqual(normal["windows"][0]["rays"], 4)
        self.assertEqual(normal["windows"][0]["native_min_mm"], 2.)
        self.assertGreater(normal["slice_max_fraction"], 0.)
        cells[2, 0, 1] = 0  # one angular cell opens a row too soon
        cells[1, 1, 0] = 1  # the other end starts too late
        cells[0, 1, 2] = 1  # one straight ray blocked, oblique paths remain
        self.assertTrue(check.slots(edges, cells, ops)[0]["connected"])
        wrong = check.slot_profiles(edges, cells, ops)[0]
        self.assertFalse(wrong["ok"])
        self.assertFalse(wrong["inner"]["ok"])
        self.assertFalse(wrong["outer"]["ok"])
        self.assertEqual(wrong["windows"][0]["extra_rays"], 1)
        self.assertEqual(wrong["windows"][0]["closed_rays"], 1)
        cells[1, 0, 3] = 1
        self.assertFalse(check.slot_profiles(edges, cells, ops)[0]["monotone"])

    def test_edge_ambiguity_not_resolved_by_roundoff(self):
        edges = [np.arange(3.), np.array([0., 360.]), np.arange(2.)]
        cells = np.array([0, 1]).reshape(2, 1, 1)
        raw = json.dumps({"rows": [["slope", x, 0., .5, 1] for x in (1-1.e-12, 1+1.e-12, .3)]}).encode()
        with patch.object(check, "compare_samples", return_value=dict(count=3, mismatches=0)):
            res = check.near_boundaries({}, raw, edges, cells)
        self.assertEqual(res["mixed_interfaces"], 2)
        self.assertEqual(res["containing_cell_mismatches"], 1)

    def test_cst_physical_cells_exclude_artificial_layers_and_preserve_metal_priority(self):
        source = json.dumps({"parameters": [{"name": "width", "value": 4.}]}).encode()
        report = dict(source={"family": "a8", "sha256": "hash"}, source_json_sha256=sha(source),
                      geometry={"domain_mm": {"z_min": 0., "z_max": 2.}},
                      candidate={"index": 2}, evaluated_parameter_sha256="second", readback={"sha256": "key"})
        bundle = {"source.json": source, "mapping.json": json.dumps(report).encode()}
        centres = [np.array([.4, 1.4]), np.array([45.]), np.array([-.5, .5, 1.5, 2.5])]
        cells = np.array([10, 1, 0, 0, 10, 2, 0, 0]).reshape((2, 1, 4))
        layers, _, plan = sites.all_sites(centres, report)
        self.assertEqual(layers.tolist(), [1, 2])
        data = ("\n".join(sites.MATERIALS)+"\n0\n2\n3\n64\n").encode()
        meta = dict(api="CST Studio Suite 2024 Solid.IsPointInsideShape", plan=plan,
                    raw_sha256=sha(data), actual={"width": 4.})
        first = sites.compare_all(centres, cells, bundle, json.dumps(meta).encode(), data)
        self.assertEqual((first["cells"], first["excluded_cells"], first["mismatches"]), (4, 4, 0))
        cells[1, 0, 1] = 0
        second = sites.compare_all(centres, cells, bundle, json.dumps(meta).encode(), data)
        self.assertEqual(second["cst_metal_native_vacuum"], 1)
        for changed in (dict(meta, plan=dict(plan, index=3)), dict(meta, actual={"width": 2.}),
                        dict(meta, raw_sha256="old")):
            with self.assertRaises(ValueError):
                sites.compare_all(centres, cells, bundle, json.dumps(changed).encode(), data)
