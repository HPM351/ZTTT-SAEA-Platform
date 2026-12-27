"""Optional offline geometric discrepancy, not an EM error or acceptance threshold.

Compare the continuous, written MCL contours to actual MAGIC KMAT occupancy.
Integrate the meridian with Jacobian r over native angular sectors. No interpolation
of field results, implicit symmetry of the native output or CST solver calls.
"""
import math

import numpy as np

from engine.magic_source import require
from tools.magic_cad_check import _profile


def _rectangles(r, z, mask):
    """Merge consecutive radial bins and repeated layers, with no diagonal filling."""
    require(mask.shape == (len(r)-1, len(z)-1), "截面尺寸不符")
    breaks = np.r_[0, 1+np.flatnonzero(np.any(mask[:, 1:] != mask[:, :-1], axis=0)), len(z)-1]
    for left, right in zip(breaks, breaks[1:]):
        changes = np.flatnonzero(np.diff(np.r_[False, mask[:, left], False]))
        for lo, hi in changes.reshape(-1, 2):
            yield r[lo], z[left], r[hi], z[right]


def _moment(poly):
    return 0. if poly.is_empty else float(poly.area*poly.centroid.x)*1.e9  # m³ to mm³ per radian


def _amounts(target, actual):
    return np.array([_moment(x) for x in (target, actual, target-actual, actual-target)])


def _summary(values, phase):
    wanted, native, missing, extra = map(float, values)
    require(wanted > 0 and math.isclose(native-wanted, extra-missing, abs_tol=1.e-4, rel_tol=1.e-7),
            "阶梯截面体积不守恒或区域为空")
    return dict(phase=phase, reference_mm3=wanted, native_mm3=native,
                missing_mm3=missing, excess_mm3=extra, symmetric_diff_mm3=missing+extra,
                relative_symmetric_diff=(missing+extra)/wanted, relative_net=(native-wanted)/wanted)


def _window(op):
    if op["kind"] == "notch":
        low, high = sorted(op["shape"][:2])
        return "end_bevels", (op["lo"][0], low, op["shape"][2], high)
    if op["kind"] == "slot" or op["name"] in ("taper", "lip"):
        name = "apertures" if op["kind"] == "slot" else op["name"]
        return name, (op["lo"][0], op["lo"][2], op["hi"][0], op["hi"][2])
    return None, None


def measure(reader, report, edges, cells):
    """Native staircasing in the physical extent, excluding added ends.

    'physical_grid' includes the surrounding PEC fill in the modelled cylinder.
    Local windows are counted over all copies, individually normalised and must
    not be summed with the overall value. Endpoint curves use _profile's precision.
    """
    from shapely import set_precision, union_all
    from shapely.geometry import box

    r, theta, z = edges
    require(cells.shape == tuple(len(v)-1 for v in edges) and all(np.all(np.diff(v) > 0) for v in edges)
            and abs(theta[0]) < 1.e-7 and abs(theta[-1]-360) < 1.e-7, "缺少完整的极坐标网格")
    ops = {q["name"]: q for q in report["operations"]}
    bounds = report["geometry"]["domain_mm"]

    def region(bounds_mm):
        return set_precision(box(*(v*1.e-3 for v in bounds_mm)), 1.e-12)

    domain = region((0., bounds["z_min"], bounds["radius"], bounds["z_max"]))
    require(abs(r[0]) < 1.e-7 and abs(r[-1]-bounds["radius"]) < 1.e-7 and
            z[0] <= bounds["z_min"] and z[-1] >= bounds["z_max"], "有效域与原生网格不符")
    cuts = []
    for command in reader.actions:
        action, name = command.split()[:2]
        op = ops[name]
        lo, hi, poly = _profile(reader, op)
        a, b = [int(np.argmin(abs(theta-x))) for x in (lo, hi)]
        require(0 <= a < b < len(theta) and abs(theta[a]-lo) < 1.e-7 and abs(theta[b]-hi) < 1.e-7,
                "角向材料边界与原生网格不一致，不能按整扇区积分")
        key, limits = _window(op)
        cuts.append((a, b, action, poly, key, region(limits) if key else None))

    # Hashable tuples include the actual occupancy for each sector. Never assume
    # that ostensibly identical azimuthal copies have identical staircasing.
    grouped = {}
    for j, width in enumerate(np.diff(theta)):
        active = tuple((action, p, k, roi) for a, b, action, p, k, roi in cuts if a <= j < b)
        state = active, np.packbits(cells[:, j, :] != 0).tobytes()
        if state not in grouped:
            grouped[state] = [j, 0.]
        grouped[state][1] += math.radians(width)
    require(len(grouped) <= 256, "原生截面变化种类过多，无法可靠核验")
    totals = {}
    for (active, _), (j, angle) in grouped.items():
        target = domain
        windows = {}
        for action, poly, key, roi in active:
            require(action in ("CONDUCTOR", "VOID"), "材料指令异常")
            target = target | poly if action == "CONDUCTOR" else target - poly
            if key:
                windows.setdefault(key, []).append(roi)
        target = target & domain
        pieces = []
        for rect in _rectangles(r, z, cells[:, j, :] != 0):
            require(len(pieces) < 50000, "原生网格异常碎片过多")
            pieces.append(region(rect))
        actual = union_all(pieces) & domain
        totals.setdefault("physical_grid", np.zeros(4))[:] += angle*_amounts(target, actual)
        for key, parts in windows.items():
            roi = union_all(parts) & domain
            reference, native = ((roi-target, roi-actual) if key == "apertures" else
                                 (roi & target, roi & actual))
            totals.setdefault(key, np.zeros(4))[:] += angle*_amounts(reference, native)
    require(set(totals) == {"physical_grid", "apertures", "end_bevels", "taper", "lip"},
            "缺少 A8 体积核对范围")
    return dict(scope="Continuous MCL versus KMAT cells. Includes PEC fill, excludes extra ends. "
                      "Local windows overlap the physical grid. Not an electromagnetic error bound.",
                regions={k: _summary(v, "vacuum" if k == "apertures" else "metal") for k, v in totals.items()},
                distinct_sections=len(grouped))
