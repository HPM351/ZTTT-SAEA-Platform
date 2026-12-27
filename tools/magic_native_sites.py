"""Compare selected A8 GRD sites with native CST Solid.IsPointInsideShape measurements.

No solver, external program, project edit or database access. Lengths in mm.
"""
import hashlib
import io
import json
import math

import numpy as np

from engine.magic_source import require, sha


# CAD occupancy uses the PEC background and conductor priority in this A8 profile.
OBJECTS = ("anode_block", "sector_air", "cathode", "sup", "sup_2", "cathode_cap", "air", "V3", "V4")
MATERIALS = ("PEC", "Vacuum", "PEC", "PEC", "PEC", "PEC", "Vacuum", "Vacuum", "Vacuum")
METAL = sum(1 << i for i, name in enumerate(MATERIALS) if name != "Vacuum")


def site_plan(centres, cells, report):
    """Sample every (R,Z) in one ray per distinct vacuum mask, plus every other azimuth.

    Rotational repetition is a sampling assumption, not a CAD equivalence proof.
    All angles additionally get common orientation controls on both sides of the
    cavity and sector openings. Do not sample the numerical wall or absorber.
    """
    require(report["source"]["family"] == "a8", "本机 CAD 采样计划仅适用于 A8")
    r, phi, z = centres
    bounds = report["geometry"]["domain_mm"]
    inside = np.flatnonzero((bounds["z_min"] < z) & (z < bounds["z_max"]))
    require(len(inside) > 0, "CST 物理区没有轴向采样层")
    rays = {}
    selected = []
    sides = {p["name"]: p for p in report["operations"]}
    cavity, slot = sides["cav00"], sides["slot00"]
    inner, outer = slot["lo"][0], slot["hi"][0]
    radii = [0., sides["emitter"]["hi"][0] + .1, cavity["lo"][0] - 1,
             (cavity["lo"][0]+inner)/2, inner+.15*(outer-inner), (inner+outer)/2,
             outer-.15*(outer-inner), outer+.3, (outer+bounds["output_radius"])/2]
    ii = sorted({int(np.argmin(abs(r-a))) for a in radii})
    kk = sorted({int(inside[np.argmin(abs(z[inside]-a))]) for a in
                 (-75., -1., 12., 35., 58., 68., 71., 92., 118., 165., 265., 315.)})
    for j in range(len(phi)):
        mask = (cells[:, j, :][:, inside] != 0).tobytes()
        if mask in rays:
            selected.extend((i, j, k) for i in ii for k in kk)
        else:
            rays[mask] = j
            selected.extend((i, j, k) for i in range(len(r)) for k in inside)
    idx = np.asarray(selected, dtype=np.int32)
    rr, az, zz = r[idx[:, 0]], np.deg2rad(phi[idx[:, 1]]), z[idx[:, 2]]
    xyz = np.column_stack((rr*np.cos(az), rr*np.sin(az), zz))
    data = io.StringIO()
    np.savetxt(data, xyz, delimiter=",", fmt="%.14g")
    raw = data.getvalue().encode("ascii")
    meta = dict(schema="a8-native-grd-cst-1", index=(report.get("candidate") or {}).get("index"),
                source_sha256=report["source"]["sha256"], parameters_sha256=report["evaluated_parameter_sha256"],
                deck_sha256=report["readback"]["sha256"], xyz_sha256=sha(raw),
                index_sha256=hashlib.sha256(idx.astype("<i4").tobytes()).hexdigest(),
                representative_angles_deg=[float(phi[j]) for j in rays.values()],
                full_rz_count=len(rays)*len(r)*len(inside), count=len(idx),
                units="mm", system="global XYZ", objects=list(OBJECTS))
    return idx, raw, meta


def compare_centres(centres, cells, mapping, raw):
    doc = json.loads(raw)
    idx, _, plan = site_plan(centres, cells, mapping)
    require(doc["plan"] == plan and doc["materials"] == list(MATERIALS), "CAD 采样计划、设计参数或实体材料不符")
    parameters = mapping["candidate"]["parameters"]
    require(doc["api"] == "CST Studio Suite 2024 Solid.IsPointInsideShape" and
            set(doc["actual"]) == set(parameters) and
            all(math.isclose(doc["actual"][k], v, rel_tol=1e-11, abs_tol=1e-10)
                for k, v in parameters.items()), "CAD 实际参数有差异")
    rows = doc["masks"]
    require(len(rows) == len(idx) and all(type(x) is int and 0 <= x < (1 << len(OBJECTS)) for x in rows),
            "CAD 成员关系记录缺失或不合法")
    masks = np.array(rows, dtype=np.int32)
    cst = (masks == 0) | ((masks & METAL) != 0)
    ids = cells[tuple(idx.T)]
    diff = np.flatnonzero(cst != (ids != 0))
    examples = []
    for number in diff[:40]:
        examples.append(dict(ijk=idx[number].tolist(),
                             r_phi_z=[float(axis[i]) for axis, i in zip(centres, idx[number])],
                             cad_mask=rows[number], native_id=int(ids[number])))
    return dict(sample_sha256=sha(raw), count=len(idx), full_rz_count=plan["full_rz_count"],
                orientation_count=len(idx)-plan["full_rz_count"],
                rays_deg=plan["representative_angles_deg"], mismatches=len(diff),
                cst_metal_native_vacuum=int(cst[diff].sum()),
                cst_vacuum_native_metal=int((~cst[diff]).sum()), examples=examples)


def all_sites(centres, mapping):
    """Factor all 3-D cell sites into (x,y) and z arrays for a bounded CST CAD query."""
    require(mapping["source"]["family"] == "a8", "仅支持已核实的 A8 实体和材料顺序")
    r, phi, z = centres
    bounds = mapping["geometry"]["domain_mm"]
    layers = np.flatnonzero((bounds["z_min"] < z) & (z < bounds["z_max"]))
    require(0 < len(r)*len(phi)*len(layers) <= 12_000_000, "CAD 核对尺寸超出范围")
    az = np.deg2rad(phi)
    xy = np.column_stack([(r[:, None]*f(az)).ravel() for f in (np.cos, np.sin)])
    data = io.StringIO()
    np.savetxt(data, xy, delimiter=",", fmt="%.14g")
    np.savetxt(data, z[layers], fmt="%.14g")
    raw = data.getvalue().encode("ascii")
    plan = dict(schema="a8-all-grd-cst-1", index=mapping["candidate"]["index"],
                source_sha256=mapping["source"]["sha256"], parameters_sha256=mapping["evaluated_parameter_sha256"],
                deck_sha256=mapping["readback"]["sha256"], coordinates_sha256=sha(raw),
                shape=[len(r), len(phi), len(layers)], layers=layers.tolist(),
                order="R,theta,Z (Z fastest)", units="mm", system="global XYZ", objects=list(OBJECTS))
    return layers, raw, plan


def compare_all(centres, cells, bundle, data, raw):
    """Verify a captured CST occupancy table without repeating CST queries."""
    mapping = json.loads(bundle["mapping.json"])
    layers, _, plan = all_sites(centres, mapping)
    meta = json.loads(data)
    require(meta["plan"] == plan and meta["raw_sha256"] == sha(raw), "CST 全量核对坐标、工程、参数或文件摘要不符")
    require(sha(bundle["source.json"]) == mapping["source_json_sha256"], "源参数记录已变化")
    expected = {q["name"]: q["value"] for q in json.loads(bundle["source.json"])["parameters"]}
    require(meta["api"] == "CST Studio Suite 2024 Solid.IsPointInsideShape" and
            set(meta["actual"]) == set(expected) and
            all(math.isclose(meta["actual"][k], v, rel_tol=1e-11, abs_tol=1e-10)
                for k, v in expected.items()), "CST 实际重建参数不符")
    rows = raw.splitlines()
    require([x.decode("ascii").strip() for x in rows[:len(OBJECTS)]] == list(MATERIALS) and
            len(rows) == len(OBJECTS)+math.prod(plan["shape"]), "CST 实体材料或数量不符")
    masks = np.fromiter((int(s) for s in rows[len(OBJECTS):]), dtype=np.int64)
    require(masks.min() >= 0 and masks.max() < (1 << len(OBJECTS)), "CST 实体编号超出范围")
    masks = masks.reshape(plan["shape"])
    native = cells[:, :, layers]
    cad = (masks == 0) | ((masks & METAL) != 0)
    diff = cad != (native != 0)
    examples = []
    for i, j, k in np.argwhere(diff)[:24]:
        pos = [int(i), int(j), int(layers[k])]
        examples.append(dict(ijk=pos, r_phi_z=[float(axis[p]) for axis, p in zip(centres, pos)],
                             cad_mask=int(masks[i, j, k]), native_id=int(native[i, j, k])))
    return dict(material_file_sha256=sha(raw), record_sha256=sha(data), parameters=len(expected),
                cells=int(cad.size), metal=int(cad.sum()), vacuum=int((~cad).sum()),
                excluded_cells=int(cells.size-cad.size), mismatches=int(diff.sum()),
                cst_metal_native_vacuum=int((diff & cad).sum()), cst_vacuum_native_metal=int((diff & ~cad).sum()),
                examples=examples, continuous_boundaries_verified=False)


def compare_emitter(bundle, wall, data, raw, triangles, query):
    """Read a CST Pick/face export, including normals. Never execute the accompanying macro."""
    m = json.loads(bundle["mapping.json"])
    meta = json.loads(data)
    expected = {q["name"]: q["value"] for q in json.loads(bundle["source.json"])["parameters"]}
    require(meta["api"] == "CST Studio Suite 2024 Pick.GetPickedFaceAreaByIndex / ExportFaceTriangles / GetFaceIdFromPoint"
            and meta["index"] == m["candidate"]["index"] and
            meta["source_sha256"] == m["source"]["sha256"] and
            meta["parameters_sha256"] == m["evaluated_parameter_sha256"] and
            meta["deck_sha256"] == sha(bundle["verify.m3d"]) and
            set(meta["actual"]) == set(expected) and
            all(math.isclose(meta["actual"][k], v, rel_tol=1e-11, abs_tol=1e-10)
                for k, v in expected.items()), "发射面测量所属的工程、参数或输入不匹配")
    require((meta["raw_sha256"], meta["triangles_sha256"], meta["query_vba_sha256"]) ==
            (sha(raw), sha(triangles), sha(query)), "发射面证据文件摘要不符")
    name, face = m["physics"]["emission"]["face"]
    lines = raw.decode("ascii").splitlines()
    require(lines[:4] == ["sources 1", "picked 1", f"object {name}", f"face {face}"] and
            len(lines) == 5+64*13 and lines[4].startswith("area "), "发射面编号或测量记录有误")
    area = float(lines[4].split()[1])
    records = [s.split() for s in lines[5:]]
    sides = [s for s in records if s[0] == "side"]
    low = [s[1] for s in records if s[0] == "low"]
    high = [s[1] for s in records if s[0] == "high"]
    require(len(sides) == 704 and len(low) == len(high) == 64 and
            len(set(low)) == len(set(high)) == 1 and all(int(q) >= 0 for q in low+high),
            "发射圆柱侧面或端面抽样不完整")
    samples = np.loadtxt(io.BytesIO(triangles), comments=None, ndmin=2)
    require(samples.shape[1] == 6 and len(samples) >= 3 and len(samples) % 3 == 0 and
            np.isfinite(samples).all(), "CST 面三角片数据损坏")
    radius = np.hypot(samples[:, 0], samples[:, 1])
    normals = samples[:, 3:]
    norm = np.linalg.norm(normals, axis=1)
    require(np.all(radius > 0) and np.all(np.abs(norm-1.) < 1e-4), "发射面位置或单位法线无效")
    align = (samples[:, :2]*normals[:, :2]).sum(axis=1)/(radius*norm)
    points = samples[:, :3].reshape(-1, 3, 3)
    triangles_area = .5*np.linalg.norm(np.cross(points[:, 1]-points[:, 0],
                                                points[:, 2]-points[:, 0]), axis=1).sum()
    z_range = [float(samples[:, 2].min()), float(samples[:, 2].max())]
    r = wall["side_r_mm"]
    z0, z1 = wall["side_z_mm"]
    exact = 2*math.pi*r*(z1-z0)
    # The text export has six significant digits. Allow for rounded XYZ
    # and polygonal approximation; the CAD API's own area is checked separately.
    max_dr = float(abs(radius-r).max())
    side_hits = sum(s == ["side", face, "1", "0"] for s in sides)
    ok = (wall["ok"] and side_hits == len(sides) and len({face, low[0], high[0]}) == 3 and
          math.isclose(exact, area, rel_tol=1e-8) and math.isclose(exact, triangles_area, rel_tol=1e-3)
          and max_dr <= 1e-4 and np.allclose(z_range, [z0, z1], rtol=0, atol=1e-4)
          and align.min() > .99999 and abs(normals[:, 2]).max() < 1e-5)
    return dict(object=name, face=int(face), end_faces=[int(low[0]), int(high[0])],
                side_hits=side_hits, side_samples=len(sides), cap_samples=len(low+high),
                cad_area_mm2=area, grid_side_area_mm2=exact, triangles=len(points),
                triangles_area_mm2=float(triangles_area), z_mm=z_range, max_radius_error_mm=max_dr,
                min_radial_normal_cosine=float(align.min()), active_current_verified=False,
                record_sha256=sha(data), ok=bool(ok))
