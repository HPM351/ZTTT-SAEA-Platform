"""Offline A8 audit of MAGIC3D 7.47 (double, ASCII) and optional CST CAD captures.

Read existing files only. The KMAT decoding is empirical and version-specific.
Checks sampled cell materials, not the solver's E/H stencil or electromagnetic equivalence.
Usage: python -m tools.magic_native_check --bundle INPUT.zip --run DIRECTORY
"""
from __future__ import annotations

import argparse
from itertools import product
import json
import math
from pathlib import Path
import re
import warnings
from zipfile import ZipFile

import numpy as np

from engine.magic_frames import values
from engine.magic_paths import local
from engine.magic_readback import Reader
from engine.magic_results import build_catalog, invalid_generated_traces, select_trace
from engine.magic_source import fingerprint, require, sha, signature
from tools.magic_cad_check import _profile, compare_samples
from tools.magic_native_sites import compare_all, compare_centres, compare_emitter, METAL
from tools.magic_native_volume import measure as measure_staircase

_LIMIT = 12_000_000
_MARK = b"$DMP$DMP$DMP$DMPSTARTBLOCK"


def load_input(path):
    with ZipFile(path) as f:
        names = ("mapping.json", "source.json", "verify.m3d")
        require(all(f.namelist().count(k) == 1 and f.getinfo(k).file_size <= 8*1024**2 for k in names),
                "需要包含唯一 mapping.json、source.json 和 verify.m3d 的单点包")
        return {k: f.read(k) for k in names}


def _input(bundle, run):
    ref = bundle["verify.m3d"]
    report = json.loads(bundle["mapping.json"])
    require(report["source"]["family"] == "a8" and (report.get("candidate") or {}).get("index") and
            report["generator"] in {"magic-review-3", "magic-review-4", "magic-review-5", "magic-review-6",
                                    "magic-review-7", "magic-review-8"},
            "仅核对已识别版本的 A8 单点输入")
    require(sha(ref) == report["readback"]["sha256"] and sha(bundle["source.json"]) == report["source_json_sha256"],
            "输入包 M3D 或源参数摘要不符")
    source = json.loads(bundle["source.json"])
    params = {q["name"].casefold(): q["value"] for q in source["parameters"]}
    ident = report["numerics"]["identity"]
    require(all(source[k] == v for k, v in report["source"].items()) and
            len(params) == len(source["parameters"]) and
            ident["source"] == source["sha256"] and ident["family"] == "a8" and
            signature(params) == ident["parameters"] == report["evaluated_parameter_sha256"] and
            signature([source["sha256"], params, report["generator"]])[:24].upper() == ident["tag"] and
            all(math.isclose(params[k.casefold()], v, rel_tol=1e-11, abs_tol=1e-10)
                for k, v in report["candidate"]["parameters"].items()), "设计标识、源工程或候选参数不一致")
    deck = run/"verify.m3d"
    require(deck.stat().st_size <= 8*1024**2, "M3D 文件过大")
    actual = deck.read_bytes()
    reader, tested = Reader(ref), Reader(actual)
    def without_duration(r):
        return [cmd for cmd in r.cmds if not cmd.startswith("DURATION ")]
    dt = tested.one("DURATION")
    duration = float(dt[1])
    require(len(dt) == 2 and 0 < duration <= float(reader.one("DURATION")[1]) and
            without_duration(reader) == without_duration(tested) and
            reader.cmds[-3].startswith("DURATION ") and tested.cmds[-3].startswith("DURATION "),
            "只允许缩短 DURATION，实际输入、命令顺序或时长不符")
    if (run/"limits.json").is_file():
        meta = json.loads((run/"limits.json").read_bytes())
        require(meta["reference"] == sha(ref) and meta["smoke"] == sha(actual) and
                math.isclose(meta["max_ns"], duration*1e9, rel_tol=1e-12) and
                meta.get("exit") == 0 and not meta.get("timeout_exceeded"), "冒烟输入、超时或退出状态不符")
    if (run/"smoke-plan.json").is_file():
        plan = json.loads((run/"smoke-plan.json").read_bytes())
        require(plan["source"] == source["sha256"] and plan["candidate_index"] == report["candidate"]["index"]
                and plan["generator"] == report["generator"] and plan["reference"] == sha(ref)
                and plan["smoke"] == sha(actual) and plan["max_ns"] == {"grid": .00025, "rise": .5001}.get(plan["stage"])
                and math.isclose(plan["max_ns"], duration*1.e9, rel_tol=1.e-12), "短测计划与实际运行不符")
    reader.grid(report["numerics"]["mesh"])
    tag = ("HPM-"+report["numerics"]["identity"]["tag"]).encode()
    require(re.fullmatch(rb"HPM-[A-F0-9]{24}", tag) and tag in actual, "设计标识无效")
    for ext, size in (("log", 256), ("grd", 1024), ("vu3", 768)):
        path = deck.with_suffix("."+ext)
        require(0 < path.stat().st_size <= size*1024**2, f"{ext} 缺失、为空或超出核对上限")
    log = deck.with_suffix(".log").read_bytes()
    with deck.with_suffix(".grd").open("rb") as f:
        header = f.read(2048)
    require(all(set(re.findall(rb"HPM-[A-F0-9]{24}", data.upper())) == {tag} for data in (header, log)),
            "LOG 或 GRD 的设计标识不对应")
    require(b"Program MAGIC3D / Double precision" in log and b"No input errors." in log and
            b"Version: 7.47," in header and b"PRECISION:DOUBLE TYPE:GRD" in header, "不支持的版本、精度或解析失败")
    entries = re.findall(rb"(?m)^\s*(\d+)\s+\d+\s+(\w+)\s+DEFAULT\s+(\d+)\s+0\s+0\s+0\s+\w+\s*$", log)
    labels = [cmd.split()[1] for cmd in reader.actions if cmd.startswith("CONDUCTOR ")]
    require([(int(i), name.decode().lower(), int(j)) for i, name, j in entries] ==
            [(i, name, i) for i, name in enumerate(labels, 1)], "原生日志导体编号或顺序不符")
    timing = int(reader.one("EMISSION")[-1])
    require([int(v) for v in re.findall(rb"Time step interval\s*=\s*(\d+)", log)] == [timing],
            "原生发射采样间隔不符")
    return report, reader, dict(zip(labels, range(1, len(labels)+1))), duration*1e9, timing


def _axis_grid(data, reader):
    blocks = data.split(_MARK, 3)
    require(len(blocks) == 4, "GRD 网格块被截断")
    h = blocks[2].splitlines()
    require(len(h) >= 18 and h[1].split()[0] == b"GRID" and h[2].strip() == b"X1X2X3" and
            int(h[13]) == 2, "缺少两组原生网格坐标")
    sizes = tuple(map(int, h[14:17]))
    require(min(sizes) > 2 and math.prod(sizes) <= _LIMIT and max(sizes) <= 100_000 and
            list(map(int, re.findall(rb"\d+", h[5]))) == list(sizes), "GRD 尺寸不符或超出范围")
    v = values(b" ".join(h[17:]), 2*sum(sizes))
    edges, centres, pos = [], [], 0
    for dim, (n, factor) in enumerate(zip(sizes, (1000., 180/math.pi, 1000.)), 1):
        origin, *rows = reader.axes[f"X{dim}"]
        require(all(c > 0 for _, c in rows) and sum(c for _, c in rows) == n-2, f"X{dim} 网格数量改变")
        axis = v[pos:pos+n-1]
        mid = v[pos+n:pos+2*n-2]  # true staggered radial locations differ from arithmetic midpoints
        pos += 2*n
        planned = origin+np.cumsum([0., *(length/count for length, count in rows for _ in range(count))])
        require(np.allclose(axis, planned, rtol=1e-11, atol=2e-12) and
                np.all((axis[:-1] < mid) & (mid < axis[1:])), f"X{dim} 原生网格边界或采样位置异常")
        edges.append(axis*factor)
        centres.append(mid*factor)
    return sizes, edges, centres


def _material(data, sizes, ncond):
    require(data.startswith(b"!DMP FORMAT: ASCII PRECISION:DOUBLE TYPE:VU3") and
            data.count(b" KMAT:CONDUCTOR") == 1 and data.count(b" KMATRIX:BOUNDARIES") == 1,
            "只支持包含唯一 KMAT 的 7.47 双精度 ASCII VU3")
    pos = data.index(b" KMAT:CONDUCTOR")
    stop = data.index(b" KMATRIX:BOUNDARIES")
    require(tuple(map(int, data[:pos].splitlines()[-1].split())) == tuple(sizes) and pos < stop,
            "VU3 导体矩阵与 GRD 尺寸不一致")
    shape = tuple(n+1 for n in sizes)
    require(min(sizes) > 2 and math.prod(sizes) <= _LIMIT and math.prod(shape) <= 2*_LIMIT,
            "VU3 网格超出范围")
    payload = data[data.index(b"\n", pos)+1:stop]
    require(not payload.translate(None, b"0123456789 \r\n\t"), "VU3 导体矩阵不是完整的正整数或零")
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        raw = np.fromstring(payload, sep=" ", dtype=np.int64)
    require(raw.size == math.prod(shape) and raw.min() >= 0 and (raw.max() >> 15) <= ncond,
            "VU3 数据被截断或出现未知导体编号")
    # Empirical 7.47 layout: Fortran array; guard planes; high bits agree
    # with the conductor IDs in the log. Lower flags are deliberately unused.
    return (raw.reshape(shape, order="F")[1:-2, 1:-2, 1:-2] >> 15).astype(np.int16)


def read_mesh(run, reader, ids):
    with (run/"verify.grd").open("rb") as f:
        sizes, edges, centres = _axis_grid(f.read(16*1024**2), reader)
    cells = _material((run/"verify.vu3").read_bytes(), sizes, len(ids))
    return edges, centres, cells


def _rebuild(reader, report, ids, centres):
    from shapely import contains_xy
    r, theta, z = centres
    materials = np.full((len(r), len(theta), len(z)), -1, dtype=np.int16)
    ops = {p["name"]: p for p in report["operations"]}
    for command in reader.actions:
        kind, name = command.split()[:2]
        lo, hi, poly = _profile(reader, ops[name])
        rz = contains_xy(poly, r[:, None]*1e-3, z[None, :]*1e-3)
        azimuth = (theta >= lo) & (theta < hi)
        materials[rz[:, None, :] & azimuth[None, :, None]] = ids[name] if kind == "CONDUCTOR" else 0
    require(materials.min() >= 0, "有未分类的网格单元")
    return materials


def _edge(axis, value):
    i = int(np.argmin(abs(axis-value)))
    require(abs(axis[i]-value) < 1e-7, "材料关键边界没有落在网格线上")
    return i


def converter(edges, cells, ids, ops):
    """Check the coaxial throat and the taper at *every* azimuth, including the lip."""
    r, theta, z = edges
    a, b = _edge(z, ops["taper"]["lo"][2]), _edge(z, ops["lip"]["hi"][2])
    require(0 < a < b < len(z), "锥壁采样范围异常")
    strip = np.isin(cells[:, :, a:b], (ids["taper"], ids["lip"]))
    bottom = (cells[:, :, a-1] == ids["coax"]) & (r[1:, None] <= ops["taper"]["hi"][0]+1e-7)
    with_rim = np.concatenate([bottom[:, :, None], strip], axis=2)
    shared = (with_rim[:, :, 1:] & with_rim[:, :, :-1]).sum(axis=0)
    joins = (strip[1:] & ~strip[:-1]).sum(axis=0) + strip[0]
    no_contact = np.nonzero(np.any(shared == 0, axis=0))[0]
    return dict(azimuths=len(theta)-1, slices=b-a, min_layers=int(strip.sum(axis=0).min()),
                disjoint_or_missing_strips=int((joins != 1).sum()), min_shared=int(shared.min()),
                face_gaps=int((shared == 0).sum()),
                open_at_mm=[float(z[a+j]) for j in no_contact],
                ok=bool(np.all(shared > 0) and np.all(joins == 1) and np.all(strip.sum(axis=0) >= 2)))


def slots(edges, cells, ops):
    """Use face neighbours only, restricting each 3-D path to that slot and its two mouths."""
    from scipy.ndimage import label
    summaries = []
    for item in ops.values():
        if item["kind"] != "slot":
            continue
        a, c, e = [_edge(axis, x) for axis, x in zip(edges, item["lo"])]
        b, d, f = [_edge(axis, x) for axis, x in zip(edges, item["hi"])]
        require(0 < a < b < cells.shape[0] and c < d and e < f, "槽口无相邻单元")
        vacuum = cells[a-1:b+1, c:d, e:f] == 0
        parts, count = label(vacuum)  # scipy's default is a six-neighbour cross for 3-D
        shared = (set(parts[0].ravel()) & set(parts[-1].ravel())) - {0}
        summaries.append(dict(name=item["name"], mouth_bins=d-c, inner_open_bins=int(vacuum[0].any(axis=1).sum()),
                              outer_open_bins=int(vacuum[-1].any(axis=1).sum()),
                              radial_paths=int(vacuum.all(axis=0).sum()), components=int(count),
                              through_components=len(shared), connected=bool(shared)))
    return summaries


def slot_profiles(edges, cells, ops):
    """Check both ends of the incline and the *straight* opening separately.

    An oblique connected component can exist even with a blocked or extra row
    on the straight path. Count rays only within the common angular coverage.
    This is not an effective electromagnetic coupling area.
    """
    r, theta, z = edges
    cavities = [p for name, p in ops.items() if name.startswith("cav")]
    sectors = [p for name, p in ops.items() if name.startswith("secair")]
    results = []
    for item in ops.values():
        if item["kind"] != "slot":
            continue
        a, c, e = [_edge(axis, x) for axis, x in zip(edges, item["lo"])]
        b, d, f = [_edge(axis, x) for axis, x in zip(edges, item["hi"])]
        require(0 < a < b < cells.shape[0] and c < d and e < f, "斜槽范围不完整")
        u, v = item["shape"]
        vacuum = cells[a:b, c:d, e:f] == 0
        monotone = bool(np.all(vacuum[:, :, :-1] <= vacuum[:, :, 1:]))
        # At a given angle, an entirely closed radial bin has no first open z.
        openings = []
        for k, nominal in ((0, u), (-1, v)):
            data = vacuum[k]
            starts = np.where(data.any(axis=1), e+np.argmax(data, axis=1), f)
            openings.append(dict(nominal_mm=nominal, first_min_mm=float(z[min(starts)]),
                                 first_max_mm=float(z[max(starts)]),
                                 closed_bins=int((starts == f).sum()),
                                 ok=bool(np.all(starts == _edge(z, nominal)) and max(starts) < f)))
        # Compare the vacuum section of each slice with the analytical
        # revolution of the sloping line. Opposite signed errors cannot cancel.
        slice_error = None
        if v > u:
            end = _edge(z, v)
            radius = r[a]+(r[b]-r[a])*(z[e:end+1]-u)/(v-u)
            x, y = radius[:-1], radius[1:]
            ideal = (x*x+x*y+y*y)/3.-r[a]**2
            observed = np.einsum("i,ijk->jk", np.diff(r[a:b+1]**2), vacuum[:, :, :end-e])
            slice_error = float(np.abs(observed-ideal).max()/(r[b]**2-r[a]**2))
        paths = []
        for cav, sector in product(cavities, sectors):
            if not (math.isclose(cav["hi"][0], r[a], abs_tol=1.e-7) and
                    math.isclose(sector["lo"][0], r[b], abs_tol=1.e-7)):
                continue
            start = max(cav["lo"][1], item["lo"][1], sector["lo"][1])
            stop = min(cav["hi"][1], item["hi"][1], sector["hi"][1])
            lower = max(item["lo"][2], cav["lo"][2], sector["lo"][2])
            low = max(lower, u, v)
            high = min(item["hi"][2], cav["hi"][2], sector["hi"][2])
            if stop <= start or high <= low:
                continue
            i, j = _edge(theta, start), _edge(theta, stop)
            k, l, h = (_edge(z, t) for t in (lower, low, high))
            rays = np.all(cells[a-1:b+1, i:j, k:h] == 0, axis=0)
            extra = int(rays[:, :l-k].sum())
            closed = int((~rays[:, l-k:]).sum())
            widths = rays @ np.diff(z[k:h+1])
            paths.append(dict(angle_deg=[start, stop], angular_bins=j-i, z_mm=[low, high],
                              nominal_mm=high-low, native_min_mm=float(widths.min()),
                              native_max_mm=float(widths.max()), layers=h-l,
                              rays=(j-i)*(h-l), closed_rays=closed, extra_rays=extra,
                              ok=not closed and not extra))
        results.append(dict(name=item["name"], inner=openings[0], outer=openings[1],
                            monotone=monotone, slice_max_fraction=slice_error, windows=paths,
                            ok=monotone and all(s["ok"] for s in openings) and bool(paths)
                            and all(s["ok"] for s in paths)))
    return results


def boundaries(edges, cells, ids, ops, report):
    r, phi, z = edges
    p, g = report["physics"], report["geometry"]
    lower, upper = [_edge(z, p[key][2]) for key in ("port_start_mm", "port_end_mm")]
    require(0 < lower < upper < cells.shape[2], "端口间隙不在原生网格内")
    wall = bool(np.all(cells[:, :, lower-1] == ids["entrywall"]))
    free = bool(np.all(cells[0, :, lower:upper] == 0))
    metal = bool(np.all(cells[0, :, upper] > 0))
    at_exit = _edge(z, g["domain_mm"]["z_max"])
    radius = _edge(r, g["domain_mm"]["output_radius"])
    mouth = bool(np.all(cells[:radius, :, at_exit-1:at_exit+1] == 0))
    e = g["emitter"]
    side = _edge(r, e["radius_mm"])
    bottom, top = [_edge(z, x) for x in e["z_mm"]]
    require(0 < side < cells.shape[0] and top > bottom, "发射面越界")
    touching = (cells[side-1, :, bottom:top] == ids["emitter"]) & (cells[side, :, bottom:top] == 0)
    # The side-selection mask is an input claim. Site availability on the
    # boundary is not a measurement of the emitted charge or active area.
    band = ops["sideband"]
    mask = (band["lo"][0] < r[side] < band["hi"][0] and z[bottom] < band["lo"][2] <
            band["hi"][2] < z[top] and band["lo"][1] == 0 and band["hi"][1] == 360)
    return dict(inlet_closed=wall, axial_vacuum=free, upper_metal=metal, exit_open=mouth,
                gap_z_mm=[float(z[lower]), float(z[upper])], gap_layers=upper-lower,
                side_r_mm=float(r[side]), side_z_mm=[float(z[bottom]), float(z[top])],
                side_cells=int(touching.size), side_vacuum_contacts=int(touching.sum()), side_mask=bool(mask),
                ok=bool(wall and free and metal and mouth and mask and touching.all()))


def near_boundaries(bundle, raw, edges, cells):
    """Compare fixed CAD probes first with continuous MCL, then with containing voxels."""
    report = compare_samples(bundle, raw)
    diff, ambiguous = {}, {}
    examples, on_edges = [], []
    for key, x, y, z, mask in json.loads(raw)["rows"]:
        pos = (math.hypot(x, y), math.degrees(math.atan2(y, x)) % 360, z)
        candidates = []
        for axis, q in zip(edges, pos):
            require(axis[0]-1e-8 <= q <= axis[-1]+1e-8, "CAD 测点超出原生网格")
            # A point on a shared grid face cannot be assigned to one voxel
            # by the last rounding bit of an XYZ -> polar conversion.
            left = max(0, int(np.searchsorted(axis, q-1e-8, "right"))-1)
            right = min(len(axis)-2, int(np.searchsorted(axis, q+1e-8, "right"))-1)
            candidates.append(range(left, right+1))
        locations = list(product(*candidates))
        require(locations, "CAD 测点落在网格外")
        ids = sorted({int(cells[q]) for q in locations})
        if ids[0] == 0 and ids[-1] > 0:
            ambiguous[key] = ambiguous.get(key, 0)+1
            on_edges.append(dict(kind=key, r_phi_z=list(pos), cad_mask=mask, adjacent_ids=ids))
            continue
        got = ids[0]
        if (got > 0) != (not mask or bool(mask & METAL)):
            diff[key] = diff.get(key, 0)+1
            examples.append(dict(kind=key, r_phi_z=list(pos), ijk=list(locations[0]), cad_mask=mask, native_id=got))
    return dict(count=report["count"], continuous_mismatches=report["mismatches"],
                containing_cell_mismatches=len(examples), by_region=diff, locations=examples,
                mixed_interfaces=len(on_edges), mixed_regions=ambiguous, mixed_locations=on_edges,
                samples_sha256=sha(raw))


def _requested(time, physics):
    p = physics["pulse_ns"]
    frac = np.ones_like(time, dtype=float)
    if p["Trise"]:
        frac = np.minimum(frac, time / p["Trise"])
    if p["Tfall"]:
        frac = np.minimum(frac, np.maximum(0., (p["Ttotal"]-time) / p["Tfall"]))
    return physics["requested_V"]*frac


def _pi_current(time, voltage, current, physics, axis_radius_mm):
    """Replay the numerical controller from raw native samples, including the first zero.

    This tests wiring and timing. It deliberately does not infer the load or an
    efficiency, nor declare the voltage close enough for a physical comparison.
    """
    dt_ns = float(time[0])
    require(dt_ns > 0 and np.allclose(time, dt_ns*np.arange(1, len(time)+1), rtol=1e-9, atol=1e-15),
            "电压控制核对需要从首步起按每个电磁步保存的原始读数")
    gap = (physics["port_end_mm"][2]-physics["port_start_mm"][2])*1e-3
    require(gap > 0 and axis_radius_mm > 0, "轴向间隙或原生驱动半径无效")
    coeff = 8.8541878128e-12 * math.pi*(axis_radius_mm*1e-3)**2 / (gap*dt_ns*1e-9)
    # OBS$ at the source sees the previous observation. The MAGIC 7.47
    # integrator accumulated e[n]*dt, as tested on the short reference deck.
    err = (voltage-_requested(time, physics))[:-1]
    expected = np.r_[0., (err + np.cumsum(err)/4)*coeff]
    diff = float(abs(expected-current).max())
    return dict(updates=len(err), step_ns=dt_ns, max_current_residual_A=diff,
                ok=bool(len(err) and diff <= 1.e-8*max(1., float(abs(current).max()))))


def _drive_window(time, traces, physics, bounds):
    """Signed readings in an explicit time window. No fit, automatic cut or score."""
    require(len(bounds) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                                     and math.isfinite(v) for v in bounds), "需要两个有限的时间端点")
    start, stop = map(float, bounds)
    require(time[0] <= start < stop <= time[-1], "选定时间窗须完整位于原始记录内，不能外推")
    inside = (time >= start) & (time <= stop)
    pulse = physics["pulse_ns"]
    knots = [pulse["Trise"], pulse["Ttotal"]-pulse["Tfall"], pulse["Ttotal"]]
    t = np.unique(np.r_[start, time[inside], [k for k in knots if start < k < stop], stop])
    dt = np.diff(t)
    target = _requested(t, physics)
    voltage = np.interp(t, time, traces["refvolts"])
    error = voltage-target
    # Exact integrals of each linear segment and its square, including the
    # interpolated ends. Source work is its own signed observation.
    def integral(y):
        return float(np.dot(dt, .5*(y[1:]+y[:-1])))

    def summarise(y, unit):
        value = np.interp(t, time, y)
        return dict(unit=unit, at_end=float(value[-1]), mean=integral(value)/(stop-start),
                    minimum=float(value.min()), maximum=float(value.max()))

    units = {"refvolts": "V", "gapvolts": "V", "driveamps": "A", "sourcework": "W", "emitamps": "A"}
    readings = {name: summarise(traces[name], unit) for name, unit in units.items()}
    rms = math.sqrt(float(np.dot(dt, (error[1:]**2+error[1:]*error[:-1]+error[:-1]**2)/3))/(stop-start))
    opposite = (traces["refvolts"][inside]*_requested(time[inside], physics)) < 0
    # Report separately the discrete right-step estimate. Partial steps use
    # proportional overlap. A raw zero between emission events is not a mean.
    overlap = np.maximum(0., np.minimum(time, stop)-np.maximum(np.r_[0., time[:-1]], start))
    step_charge = float(np.dot(overlap, traces["emitamps"]))*1.e-9
    return dict(start_ns=start, end_ns=stop, raw_samples=int(inside.sum()),
                target_at_end_V=float(target[-1]), signed_error_at_end_V=float(error[-1]),
                max_abs_error_V=float(abs(error).max()), time_rms_error_V=rms,
                opposite_sign_samples=int(opposite.sum()), raw_linear=readings,
                driver_work_J=integral(np.interp(t, time, traces["sourcework"]))*1.e-9,
                emitted_charge_step_estimate_C=step_charge, physical_equivalence_verified=False)


def raw_identities(deck, cat, pi_profile=None, *, window_ns=None, physics=None):
    """Pointwise internal consistency. Only calculate window statistics on request."""
    traces = {}
    time = None
    keys = ["refvolts", "gapvolts", "driveamps", "sourcework"]
    if window_ns is not None:
        require(physics is not None, "缺少原始电压设定")
        keys.append("emitamps")
    for key in keys:
        channel = next(c for c in cat["channels"] if c["key"].lower() == key and c["axis"] == "ns")
        x, y = select_trace(deck, channel)
        if time is None:
            time = x
        require(np.array_equal(time, x) and len(x) == len(y) == cat["log"]["steps"] and len(x) > 0
                and np.isfinite(x).all() and np.isfinite(y).all() and np.all(np.diff(x) > 0),
                "驱动通道时刻不对齐或存在无效采样")
        traces[key] = y
    with np.errstate(over="raise", invalid="raise"):
        residual_v = traces["refvolts"]+traces["gapvolts"]
        residual_w = traces["sourcework"]-traces["driveamps"]*traces["gapvolts"]
        ev = float(np.max(abs(residual_v)))
        ew = float(np.max(abs(residual_w)))
        # Text round-trip tolerance, not a physical acceptance threshold.
        valid = ev <= 1e-10*max(1., float(np.max(abs(traces["gapvolts"])))) and \
                ew <= 1e-10*max(1., float(np.max(abs(traces["sourcework"]))))
    result = dict(samples=len(time), abs_opposite_voltage_residual_V=ev,
                  abs_driver_power_residual_W=ew, ok=bool(valid))
    if pi_profile:
        result["pi_current"] = _pi_current(time, traces["refvolts"], traces["driveamps"], *pi_profile)
        result["ok"] &= result["pi_current"]["ok"]
    if window_ns is not None:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            result["selected_window"] = _drive_window(time, traces, physics, window_ns)
    return result


def _cad_reference(bundle, reference):
    """Allow a prior exact CAD capture when only the drive implementation changed.

    The original deck and capture metadata stay intact. compare_all additionally
    verifies the actual native GRD coordinate digest against that capture.
    """
    a, b = (json.loads(x["mapping.json"]) for x in (bundle, reference))
    # The same measured point can be chosen manually or by the "best"
    # action. The source task, index, parameters and readouts must still match.
    def candidate(item):
        return {k: v for k, v in item["candidate"].items() if k != "selection"}
    require(bundle["source.json"] == reference["source.json"] and
            candidate(a) == candidate(b) and
            all(a[k] == b[k] for k in ("source", "evaluated_parameter_sha256",
                                       "geometry", "operations", "physics")) and
            a["numerics"]["mesh"] == b["numerics"]["mesh"] and
            sha(reference["verify.m3d"]) == b["readback"]["sha256"],
            "借用 CAD 记录的工程、候选、参数、网格或参考输入不一致")
    def geometry(data):
        commands = Reader(data).cmds
        start = commands.index("SYSTEM POLAR")
        end = commands.index("PRESET B3ST FUNCTION bzref")
        require(start < end, "无法识别参考输入的几何指令范围")
        return commands[start:end+1]
    require(geometry(bundle["verify.m3d"]) == geometry(reference["verify.m3d"]),
            "参考文件几何、网格或材料指令不同，不能复用 CAD 采样")
    return b["readback"]["sha256"]


def audit(bundle, directory, *, cad_probes=None, cad_sites=None, full_cad=None, cad_reference=None,
          cad_face=None, window_ns=None):
    run = local(Path(directory).absolute(), file=False)
    report, reader, ids, duration, timing = _input(bundle, run)
    cat = build_catalog(run/"verify.m3d", duration, submitted=True)
    require(cat["log"]["complete"], "日志不支持本次输入时长和正常完成")
    edges, centres, cells = read_mesh(run, reader, ids)
    logical = _rebuild(reader, report, ids, centres)
    ops = {p["name"]: p for p in report["operations"]}
    mismatch = int((cells != logical).sum())
    cone = converter(edges, cells, ids, ops)
    apertures = slots(edges, cells, ops)
    wall = boundaries(edges, cells, ids, ops, report)
    missing = invalid_generated_traces(cat)
    if report["generator"] == "magic-review-3":
        missing = [k for k in missing if k not in {"refvolts", "driveamps"}]
    checks = {"material_ids": mismatch == 0, "converter": cone["ok"], "ends_and_emitter": wall["ok"],
              "slot_paths": len(apertures) == 8 and all(p["connected"] for p in apertures),
              "raw_channels": not missing, "frame_headers": not cat.get("frame_conflicts")}
    result = dict(scope="MAGIC 7.47 Double ASCII A8, sampled materials and cell occupancy",
                  note="VU3 KMAT high bits are empirically decoded, not a documented file contract.",
                  generator=report["generator"], candidate=report["candidate"]["index"],
                  source_sha256=report["source"]["sha256"], parameter_sha256=report["evaluated_parameter_sha256"],
                  input_sha256=report["readback"]["sha256"],
                  files={key:fingerprint(run/("verify."+key)) for key in ("m3d", "log", "grd", "vu3")},
                  native_shape=list(cells.shape), total=int(cells.size), material_id_mismatches=mismatch,
                  vacuum_metal_mismatches=int(((cells > 0) != (logical > 0)).sum()),
                  conductors=ids, converter=cone, apertures=apertures, boundaries=wall,
                  duration_ns=duration, timing=timing, log=cat["log"], counts=cat["counts"],
                  missing_traces=missing, checks=checks, physical_equivalence_verified=False)
    # Report the local error even when *every* sampled position matches.
    # There is no universal volume tolerance that certifies the fields.
    result["staircase"] = measure_staircase(reader, report, edges, cells)
    profiles = result["slot_profiles"] = slot_profiles(edges, cells, ops)
    checks["slot_mouths"] = len(profiles) == 8 and all(p["ok"] for p in profiles)
    if "slot_projection" in report["numerics"]["mesh"]:
        checks["slot_slices"] = all(p["slice_max_fraction"] is not None and
                                    p["slice_max_fraction"] < 1.e-7 for p in profiles)
    if window_ns is not None:
        require(report["generator"] != "magic-review-3" and not missing, "缺少独立的驱动电压、电流或发射通道")
    if report["generator"] != "magic-review-3" and not missing:
        pi_profile = ((report["physics"], float(centres[0][0]))
                      if report["generator"] in {"magic-review-6", "magic-review-7", "magic-review-8"} else None)
        raw = result["raw_identities"] = raw_identities(run/"verify.m3d", cat, pi_profile,
                                                       window_ns=window_ns, physics=report["physics"])
        checks["raw_identities"] = raw["ok"]
    if report["generator"] in {"magic-review-5", "magic-review-6", "magic-review-7", "magic-review-8"}:
        driver = report["numerics"]["driver"]
        got = float(centres[0][0])
        result["axis_radius_mm"] = got
        checks["drive_area"] = math.isclose(got, driver["effective_radius_mm"], abs_tol=1e-10, rel_tol=1.e-11)
        checks["timing"] = timing == report["numerics"]["particle_sampling"]["timing"]
        checks["side_cells"] = wall["side_cells"] == report["numerics"]["particle_sampling"]["side_cells"]
    if report["generator"] in {"magic-review-7", "magic-review-8"} and "taper_estimate" in report["numerics"]["mesh"]:
        estimate = report["numerics"]["mesh"]["taper_estimate"]["after"]
        actual = result["staircase"]["regions"]["taper"]
        checks["taper_estimate"] = all(math.isclose(estimate[k], actual[k], abs_tol=1.e-7)
                                       for k in ("relative_symmetric_diff", "relative_net"))
    if cad_probes is not None:
        data = result["cad_probes"] = near_boundaries(bundle, cad_probes, edges, cells)
        checks["continuous_probe_agreement"] = not data["continuous_mismatches"]
    if cad_sites is not None:
        data = result["cad_rays"] = compare_centres(centres, cells, report, cad_sites)
        checks["sampled_rays"] = not data["mismatches"]
    if cad_face is not None:
        data = result["cad_face"] = compare_emitter(bundle, wall, *cad_face)
        checks["cad_emitter"] = data["ok"]
    if cad_reference is not None:
        require(full_cad is not None, "提供参考输入时必须同时提供全量 CAD 记录")
        result["cad_reference_input_sha256"] = _cad_reference(bundle, cad_reference)
    if full_cad is not None:
        data = result["cad_physical_grid"] = compare_all(centres, cells, cad_reference or bundle, *full_cad)
        checks["all_physical_sites"] = not data["mismatches"]
    result["passed_requested_checks"] = all(checks.values())
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle", type=Path, required=True)
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--window-ns", nargs=2, type=float, metavar=("START", "END"),
                   help="Explicit signed drive comparison. Must be inside the recorded times.")
    p.add_argument("--cad-probes", type=Path, help="CST boundary probe JSON")
    p.add_argument("--cad-sites", type=Path, help="CST representative ray JSON")
    p.add_argument("--full-cad", type=Path, help="Folder with native.json and materials.txt")
    p.add_argument("--cad-reference", type=Path, help="Original input ZIP for an identical CAD and grid capture")
    p.add_argument("--cad-face", type=Path, help="CST emission face capture folder")
    opts = p.parse_args()
    def load(path, limit=32):
        if not path:
            return None
        require(path.stat().st_size <= limit*1024**2, "CAD 文件超出核对上限")
        return path.read_bytes()
    evidence = (load(opts.full_cad/"native.json", 2),
                load(opts.full_cad/"materials.txt", 96)) if opts.full_cad else None
    face = tuple(load(opts.cad_face/name, size) for name, size in
                 (("native.json", 2), ("face.txt", 2), ("triangles.txt", 64),
                  ("query.bas", 2))) if opts.cad_face else None
    detail = audit(load_input(opts.bundle), opts.run, cad_probes=load(opts.cad_probes),
                   cad_sites=load(opts.cad_sites), full_cad=evidence, cad_face=face,
                   cad_reference=load_input(opts.cad_reference) if opts.cad_reference else None,
                   window_ns=opts.window_ns)
    print(json.dumps(detail, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if detail["passed_requested_checks"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
