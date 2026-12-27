"""Optional developer check of A8 / A12 inputs against existing CAD queries (Shapely 2).

Read ASCII commands and a previously captured CAD table or directed sample set. Never connect to CST/MAGIC.
The reference must be from the same project and candidate. Object volumes can overlap.
"""
import argparse
import json
import math
from pathlib import Path
from zipfile import ZipFile

from engine.magic_readback import Reader
from engine.magic_contract import check_directions
from engine.magic_source import require, sha


def _cad(text):
    lines = iter(l.strip() for l in text.splitlines() if l.strip())
    count = int(next(lines).split()[1])
    items = {}
    for _ in range(count):
        name, material, volume, area = next(lines).split("|")
        bb = list(map(float, next(lines).split()[1:]))
        require(len(bb) == 6, "外包尺寸不完整")
        items[name.split(":")[-1]] = {"material": material, "volume_mm3": float(volume),
                                     "area_mm2": float(area), "bounds_mm": bb}
    require(len(items) == count, "CAD 表重复记录")
    return items, int(next(lines).split()[1]), float(next(lines).split()[1])


def _profile(reader, spec):
    """Reconstruct meridians directly from written point coordinates and radius functions."""
    from shapely.geometry import Polygon, box
    from shapely import set_precision
    name = spec["name"]
    cmd = reader.objects[name]
    kind = cmd[2]
    first = 4 if kind == "FUNCTIONAL" else 3
    r, phi, z = reader.points[cmd[first]]
    R, end, Z = reader.points[cmd[first+1]]
    a, b = (round(math.degrees(x), 11) for x in (phi, end))
    if kind == "CONFORMAL":
        poly = box(r, z, R, Z)
    elif kind == "FUNCTIONAL":
        f = cmd[3]
        mid = (phi+end)/2
        if name.startswith("slot"):
            u, v = [reader.function(f, x, mid, 0.) for x in (r, R)]
            poly = Polygon([(r, u), (R, v), (R, Z), (r, Z)])
        else:
            # Evaluate the radial root on both sides of the source breakpoint.
            levels = z, spec["shape"][1]*1e-3, Z
            inside = [(reader.function(f, 0., mid, y), y) for y in levels]
            poly = Polygon(inside + [(R, Z), (R, z)])
    else:
        require(kind == "LATHE", "无法反读的旋转截面")
        a, b = 0., 360.
        ss = [0., Z-z]
        if spec["kind"] == "round":
            d, n = spec["shape"]
            q = [d*1e-3*math.sin(math.pi*k/2048) for k in range(1025)]
            ss = [Z-z-q[-1]+v for v in q]
            ss = ([q[-1]-v for v in reversed(q)] if n == 2 else [0.])+ss
        outer = [(reader.function(cmd[5], s), z+s) for s in ss]
        inner = ([(reader.function(cmd[6], s), z+s) for s in ss] if len(cmd) == 7
                 else [(0., z), (0., Z)])
        poly = Polygon(outer+inner[::-1])
    # Round off sub-nanometre binary noise at coincident seams, in metres.
    poly = set_precision(poly, 1e-12)
    require(not poly.is_empty and poly.is_valid, f"{name} 截面异常")
    return a, b, poly


def _objects(active):
    """Reapply CST's Boolean tree, independently of the MCL material painting order."""
    from shapely import union_all
    from shapely.geometry import Polygon

    def group(prefix):
        shapes = [p for k,p in active.items() if k.startswith(prefix)]
        return union_all(shapes) if shapes else Polygon()

    sector = group("secwall") - group("secair")
    block = (active["block"] - group("cav")) | active["endplate"] | active["shell"] | sector
    block = block - group("slot")
    air = (active["airbody"] - block - active["feedcut"] - group("lower") - group("upper"))
    complete = (block | (active["coax"]-active["aircoax"]) | active["guide"] |
                active["taper"] | active["lip"] | active["emitter"])
    return {"anode_block": complete, "sector_air": group("secair"), "air": air,
            "cathode": active["feed"], "cathode_cap": active["cap"],
            "sup": active["rod"], "sup_2": active["rodend"],
            "V3": active["aircoax"], "V4": active["airguide"]}


def _measures(layers):
    # x in a meridian is radius. Revolve area and perimeter with the Jacobian r.
    # At each azimuthal discontinuity the symmetric difference is the true end face.
    volume, area = 0., 0.
    xx, yy, zz = [], [], []
    previous = layers[-1][2]
    for a, b, region in layers:
        area += region.symmetric_difference(previous).area
        previous = region
        if region.is_empty:
            continue
        angle = math.radians(b-a)
        volume += angle * region.area * region.centroid.x
        area += angle * region.length * region.boundary.centroid.x
        r, z, R, Z = region.bounds
        zz.extend((z,Z))
        for p in [a, b]+[v for v in (0,90,180,270,360) if a < v < b]:
            xx.extend(x*math.cos(math.radians(p)) for x in (r,R))
            yy.extend(x*math.sin(math.radians(p)) for x in (r,R))
    return {"area_mm2": area*1e6, "volume_mm3": volume*1e9,
            "bounds_mm": [x*1000 for values in (xx, yy, zz) for x in (min(values),max(values))]}


def compare(bundle, raw):
    report = json.loads(bundle["mapping.json"])
    require(report["source"]["family"] == "a8", "目前只支持 A8 的九实体 CAD 表")
    deck = bundle["verify.m3d"]
    require(sha(deck) == report["readback"]["sha256"], "输入文件已改动")
    reader = Reader(deck)
    references = report.get("numerics", {}).get("angles_from_history")
    directions = check_directions(reader, references) if references else []
    specs = report["operations"]
    cross = {p["name"]: _profile(reader, p) for p in specs
             if p["name"] not in ("world", "absorb", "sideband")}
    cuts = sorted({x for a,b,_ in cross.values() for x in (a,b)})
    cad, face, measured = _cad(raw.decode("utf-8-sig"))
    from shapely import union_all
    from shapely.geometry import box
    from shapely import set_precision
    end_z = max(ref["bounds_mm"][-1] for ref in cad.values())
    rmax = max(ref["bounds_mm"][1] for ref in cad.values())
    start_z = min(ref["bounds_mm"][-2] for ref in cad.values())
    domain = set_precision(box(0, start_z*1e-3, rmax*1e-3, end_z*1e-3), 1e-12)
    for name in ("world","absorb"):
        spec = next(s for s in specs if s["name"] == name)
        cross[name] = _profile(reader,spec)
    stacks = {name: [] for name in cad}
    diff_mm3, max_mm2 = 0., 0.
    for a,b in zip(cuts,cuts[1:]):
        parts = {name: p for name,(lo,hi,p) in cross.items() if lo <= (a+b)/2 < hi}
        objects = _objects(parts)
        require(objects.keys() == stacks.keys(), "参考实体清单不符")
        # A correct list of primitives alone does not prove that the MCL operations
        # paint the correct regions. Reconstruct vacuum in the actual command order
        # and compare it to the material-priority union from CST's object tree.
        void = domain
        for command in reader.actions:
            operation, shape = command.split()[:2]
            if shape in parts:
                void = (void | parts[shape]) if operation == "VOID" else (void - parts[shape])
        vacuum = union_all([p for k,p in objects.items() if cad[k]["material"] == "Vacuum"])
        metal = union_all([p for k,p in objects.items() if cad[k]["material"] == "PEC"])
        mismatch = ((void ^ (vacuum - metal)) & domain)
        if not mismatch.is_empty:
            diff_mm3 += math.radians(b-a)*mismatch.area*mismatch.centroid.x*1e9
            max_mm2 = max(max_mm2, mismatch.area*1e6)
        for k, poly in objects.items():
            stacks[k].append((a,b,poly))
    entries = {}
    for key, layers in stacks.items():
        mcl = _measures(layers)
        ref = cad[key]
        mat = "Vacuum" if key in ("air", "V3", "V4", "sector_air") else "PEC"
        entries[key] = {
            "reference": ref, "reconstructed": mcl,
            "material_match": mat == ref["material"],
            "relative_volume_error": abs(mcl["volume_mm3"]/ref["volume_mm3"]-1),
            "relative_area_error": abs(mcl["area_mm2"]/ref["area_mm2"]-1),
            "max_abs_bound_error_mm": max(abs(u-v) for u,v in zip(mcl["bounds_mm"],ref["bounds_mm"])),
        }
    r, z, R, Z = cross["emitter"][2].bounds
    reconstructed = 2*math.pi*R*(Z-z)*1e6
    match = face == int(report["physics"]["emission"]["face"][1])
    error = abs(reconstructed/measured-1)
    return {
        "description": "Offline continuous geometry only. No MAGIC discretization or field calculation.",
        "history_direction_checks": directions,
        "independent_oriented_cad_checked": False,
        "source": report["source"], "candidate": report["candidate"],
        "deck_sha256": sha(deck), "cad_table_sha256": sha(raw), "angular_intervals": len(cuts)-1,
        "objects": entries, "emitter": {"face": face, "id_match": match, "reference_area_mm2": measured,
                                       "reconstructed_area_mm2": reconstructed, "relative_error": error},
        "mcl_vs_csg": {"vacuum_symmetric_difference_mm3": diff_mm3, "largest_section_error_mm2": max_mm2},
        "meets_local_check": match and error <= 1e-5 and diff_mm3 < 1e-5 and max_mm2 < 1e-5 and all(
            v["material_match"] and v["relative_volume_error"] <= 1e-5 and
            v["relative_area_error"] <= 1e-5 and v["max_abs_bound_error_mm"] <= 1e-5
            for v in entries.values()),
    }


def query_points(parameters):
    """A8-specific CAD query plan in the global Cartesian coordinate system, mm.

    Use original variables, never the angular sectors generated by the MCL writer.
    Sample on both sides of boundaries, avoiding points exactly on a material seam.
    """
    import random
    out = []
    def add(kind, r, phi, z):
        a = math.radians(phi)
        xyz = [float(format(x, ".15g")) for x in (r*math.cos(a), r*math.sin(a), z)]
        out.append([kind, *xyz])

    p = parameters
    r, w, outer = p["r_cav"], p["r_slot"], p["r_sector"]
    s = (45.-p["phi_cav"])/2
    e = s + p["phi_slot"] + p["phi_r"]
    h = (p["z_anode"] - p["z_slot"])/2
    # Three full turns. The offset avoids coincident faces at integer degrees.
    for i in range(360):
        a = i + .371
        add("cavity", .5*(r+p["r_anode"]), a, 28.1)
        add("slot", r+.5*w, a, 58.7)
        add("sector", .5*(r+w+outer), a, 41.3)
    for i in range(8):
        k = 45.*i
        for delta in (-.05, .05):
            for a in (s, s+p["phi_cav"]):
                add("cavity_edge", .5*(r+p["r_anode"]), k+a+delta, 28.1)
            for a in (s, e):
                add("slot_edge", r+.5*w, k+a+delta, 58.7)
            for frac in (.15, .5, .85):
                add("slot_slope", r+frac*w, k+.5*(s+e), h+frac*p["p"]+delta)
            for top in (0., p["z_anode"]):
                add("end_cut", p["r_anode"]-1, k+2.385, top+delta)
            for z in (9.95, 10.05, 35.45, 59.95, 60.05):
                add("emitter", p["r_cathode"]+delta, k+3.421, z)
            for z in (-79.95, -70.05, -69.95):
                add("gap", p["r_cap"]+delta, k+12.35, z)
    for r0 in (.325, 4.12, 10.21, 15.1):
        for z in (-79.95, -75., -70.05, -69.95):
            add("gap", r0, 11.37, z)
    # Also sample both the guide and the whole remaining bounding cylinder.
    rng = random.Random(384739)
    for _ in range(1024):
        add("volume", rng.uniform(.08, outer+2.95), rng.uniform(0, 360), rng.uniform(-79.95, 327.05))
    return out


def ctx_query_points(p):
    """Global Cartesian samples for the supported cooled A12 history, in mm."""
    import random
    out = []
    def add(kind, r, phi, z):
        a = math.radians(phi)
        xyz = [float(format(x, ".15g")) for x in (r*math.cos(a), r*math.sin(a), z)]
        out.append([kind, *xyz])
    r = p["anode_cavity_r"]
    w = p["anode_trik"]
    for i in range(360):
        a = i + .371
        add("cavity", .5*(r+p["anode_inner_r"]), a, 24.55)
        add("slot", r+.5*w, a, 24.55)
        add("plug", .5*(r+w+p["sector_r"]), a, 24.55)
    for i in range(12):
        k = 30.*i
        for delta in (-.05, .05):
            for sign in (-1., 1.):
                add("cavity_edge", .5*(r+p["anode_inner_r"]), k+sign*.5*p["anode_cavity_angle"]+delta, 24.55)
                add("slot_edge", r+.5*w, k+sign*.5*p["slot_angle"]+delta, 24.55)
                add("plug_edge", .5*(r+w+p["sector_r"]), k+p["plug_angle_start"]+sign*.5*p["plug_angle"]+delta, 24.55)
            for height in (p["slot_z1"], p["slot_z2"]):
                add("slot_ends", r+.5*w, k+1.34, height+delta)
            for height in (0., 8., 44., 52.):
                add("channels", 35.44, k+2.245, height+delta)
            for z in (4.95, 5.05, 25.45, 44.95, 45.05):
                add("emitter", p["cathode_r"]+delta, k+3.421, z)
            for z in (-59.95, -40.05, -39.95):
                add("gap", 3.+delta, k+12.35, z)
    rng = random.Random(736513)
    for _ in range(1024):
        add("volume", rng.uniform(.08, 47.94), rng.uniform(0, 360), rng.uniform(-59.95, 259.95))
    return out


def _cad_materials(reader, specs, points):
    """Replay *written* MCL material operations at the supplied points."""
    import numpy as np
    from shapely import contains_xy
    x, y, z = np.asarray(points, dtype=float).T
    r = np.hypot(x, y)*1.e-3
    z = z*1.e-3
    phi = np.degrees(np.arctan2(y, x)) % 360.
    by_name = {p["name"]: p for p in specs}
    state = np.full(len(z), -1, dtype=np.int8)
    for cmd in reader.actions:
        action, key = cmd.split()[:2]
        lo, hi, poly = _profile(reader, by_name[key])
        inside = (lo <= phi) & (phi < hi) & contains_xy(poly, r, z)
        state[inside] = int(action == "VOID")
    require((state >= 0).all(), "部分坐标超出写入文件的几何域")
    return state.tolist()


def compare_samples(bundle, raw):
    """Verify independently measured, oriented CST occupancy on the same candidate."""
    report = json.loads(bundle["mapping.json"])
    deck = bundle["verify.m3d"]
    require(sha(deck) == report["readback"]["sha256"], "待核对的 M3D 文件摘要不符")
    ref = json.loads(raw)
    family = report["source"]["family"]
    if family == "ctx12":
        family = "a12"
    schemas = ("a12-cad-membership-1", "ctx12-cad-membership-1") if family == "a12" else ("a8-cad-membership-1",)
    require(family in ("a8", "a12") and ref.get("schema") in schemas and ref.get("units") == "mm" and
            ref.get("system") == "global XYZ", "CAD 样本格式、单位或坐标系不符")
    require(ref["source_sha256"] == report["source"]["sha256"], "CAD 样本与输入文件不属于同一工程")
    point = report.get("candidate")
    require(ref.get("index") == (point or {}).get("index"), "CAD 样本的候选编号不符")
    if point:
        params = point["parameters"]
    else:
        require(sha(bundle["source.json"]) == report["source_json_sha256"], "原工程参数记录摘要不符")
        params = {entry["name"].casefold(): entry["value"] for entry in json.loads(bundle["source.json"])["parameters"]}
    require(ref["parameters"].keys() == params.keys() and
            all(math.isclose(v, ref["parameters"][k], rel_tol=1e-11, abs_tol=1e-10) for k, v in params.items()),
            "CAD 实际回读参数与所选设计不符")
    if family == "a8":
        objects = ["anode_block", "sector_air", "cathode", "sup", "sup_2", "cathode_cap", "air", "V3", "V4"]
        materials = ["PEC", "Vacuum", "PEC", "PEC", "PEC", "PEC", "Vacuum", "Vacuum", "Vacuum"]
        expected = query_points(params)
    else:
        objects = ["component1:"+s for s in ("anode_bloke", "cold_channle1", "cold_channle2", "plug",
                                            "coaxial_in", "chamber1", "mode_converter", "chamber2")]
        objects += ["component2:"+s for s in ("cathode_rod", "endcap1", "endcap2", "emitter")]
        objects += ["component3:Vacuum"]
        materials = ["Copper (annealed)"]*8 + ["PEC"]*4 + ["Vacuum"]
        expected = ctx_query_points(params)
    require(ref["objects"] == objects and ref["materials"] == materials, "CAD 实体或材料清单不符")
    rows = ref["rows"]
    require(len(rows) == len(expected) and all(
        len(q) == 5 and q[0] == planned[0] and type(q[4]) is int and 0 <= q[4] < (1 << len(objects)) and
        all(math.isclose(u, v, abs_tol=1e-8, rel_tol=0.) for u, v in zip(q[1:4], planned[1:]))
        for q, planned in zip(rows, expected)), "CAD 方向、抽检坐标或样本清单不完整")
    metal = sum(1 << i for i, name in enumerate(materials) if name != "Vacuum")
    # Source is a PEC-background model. Vacuum overlapping a conductor is resolved as PEC.
    target = [int(bool(row[-1]) and not row[-1] & metal) for row in rows]
    actual = _cad_materials(Reader(deck), report["operations"], [q[1:4] for q in rows])
    kinds, errors = {}, []
    for (name, x, y, z, mask), want, got in zip(rows, target, actual):
        group = kinds.setdefault(name, dict(total=0, mismatches=0, vacuum=0, conductor=0))
        group["total"] += 1
        group["vacuum" if want else "conductor"] += 1
        if want != got:
            group["mismatches"] += 1
            errors.append(dict(kind=name, xyz_mm=[x, y, z], cst_membership=mask,
                               cst="Vacuum" if want else "PEC", mcl="Vacuum" if got else "PEC"))
    return dict(source_sha256=ref["source_sha256"], cad_samples_sha256=sha(raw), deck_sha256=sha(deck),
                family=family, index=ref.get("index"), cst_parameters_verified=len(params), count=len(rows), regions=kinds,
                mismatches=len(errors), examples=errors[:20], meets_local_check=not errors,
                native_grid_checked=False, physical_equivalence_verified=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--cad", type=Path, help="Nine-solid CST CAD measurement table")
    parser.add_argument("--samples", type=Path, help="Oriented CST point-in-solid probe JSON")
    args = parser.parse_args()
    if not (args.cad or args.samples):
        parser.error("provide --cad and/or --samples")
    with ZipFile(args.bundle) as z:
        bundle = {k:z.read(k) for k in ("mapping.json", "verify.m3d", "source.json") if k in z.namelist()}
        info = compare(bundle, args.cad.read_bytes()) if args.cad else {}
        if args.samples:
            oriented = compare_samples(bundle, args.samples.read_bytes())
            info.update(oriented_cad=oriented, independent_oriented_cad_checked=True,
                        meets_local_check=info.get("meets_local_check", True) and oriented["meets_local_check"])
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0 if info["meets_local_check"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
