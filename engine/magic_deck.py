"""Render the audited geometry and source settings as ASCII MAGIC3D MCL, without executing it."""
import math
from bisect import bisect_left
from statistics import median

from .magic_geometry import Part
from .magic_source import GENERATOR_VERSION, family_label, require, signature

# MAGIC3D 7.47 Double, SYSTEM POLAR, on-axis J3. A GRD dual radius of
# 0.6180340051651 * dr was reproduced across four first-cell widths.
# Independent open-loop J_DRIVER.DA agreed with J * pi * radius**2.
# Do not generalize to off-axis sources, different coordinate systems or solvers.
_POLAR_AXIS_FRACTION_747 = 0.6180340051651
_EPS0_F_M = 8.8541878128e-12


def real(x):
    require(math.isfinite(x), "输入中存在非有限数")
    return "0." if not x else f"{x:.16E}"


def mm(x):
    return real(x * 1e-3)


def ns(x):
    return real(x * 1e-9)


def coords(point):
    r, phi, z = point
    return f"{mm(r)}, {real(math.radians(phi))}, {mm(z)}"


def _converter_faces(parts, axes):
    """Check face contact at cell centres; edge-only contact is not accepted."""
    cones = sorted((p for p in parts if p.kind == "cone"), key=lambda p: p.lo[2])
    require(len(cones) == 2 and cones[0].hi[2] == cones[1].lo[2], "模式转换器两段不相接")
    # The coaxial wall terminates in the lower rim of the taper. Its radial
    # centres must meet the first cone slice, as well as successive slices.
    r0, _, r1, _ = cones[0].shape
    def centres(axis):
        return (s["start"]+(i+.5)*s["spacing"] for s in axis["segments"] for i in range(s["cells"]))
    def strip(lo, hi):
        # Do not count a centre on the edge. Rounding in the native parser
        # can put that centre on either side of the material interface.
        return bisect_left(radial, lo+1e-9), bisect_left(radial, hi-1e-9)
    require(axes[0]["cells"] <= 100000 and axes[2]["cells"] <= 100000, "转换器网格过密，无法可靠核验")
    radial = list(centres(axes[0]))
    lower, upper = strip(r0, r1)
    layers, overlaps = [], []
    for z in centres(axes[2]):
        for part in cones:
            if part.lo[2] < z < part.hi[2]:
                t = (z-part.lo[2])/(part.hi[2]-part.lo[2])
                a, b, c, d = part.shape
                lo, hi = strip(a+(b-a)*t, c+(d-c)*t)
                layers.append(hi-lo)
                overlaps.append(max(0, min(hi, upper)-max(lo, lower)))
                lower, upper = lo, hi
                break
    require(layers, "转换器没有有效网格层")
    return dict(slices=len(layers), min_layers=min(layers), min_shared=min(overlaps),
                open_interfaces=overlaps.count(0), native_verified=False)


def grid(parts, geometry, extension, *, resolve_cones=False):
    # Grid each interval independently. A feature does not disappear when the
    # search varies an angle, slot depth, converter length or electrode radius.
    anchors = [set(), set(), set()]
    for p in parts:
        for point in (p.lo, p.hi):
            for axis, value in enumerate(point):
                anchors[axis].add(value)
        if p.kind == "slot":
            anchors[2].update(p.shape)
        elif p.kind == "notch":
            anchors[2].add(p.shape[1])
        elif p.kind == "round":
            f, n = p.shape
            anchors[0].add(p.hi[0]-f)
            anchors[2].add(p.hi[2]-f)
            if n == 2:
                anchors[2].add(p.lo[2]+f)
        elif p.kind == "cone":
            anchors[0].update(p.shape)
    # Split the 0/360 seam the same way in each period. Otherwise only one of
    # several geometrically identical gaps will be bisected by the grid origin.
    repeats = math.gcd(*geometry["copies"].values())
    anchors[1].update(k*360./repeats for k in range(repeats))
    anchors[2].add(geometry["domain_mm"]["z_max"]+extension)
    # The inclined end cuts are small compared with the axial mesh cap.
    # With only one layer the entire sloping edge becomes one square step.
    cuts = {tuple(sorted(p.shape[:2])) for p in parts if p.kind == "notch"}
    axes = []
    for i, (points, cap) in enumerate(zip(anchors, (2.0, 3.0, 2.5)), 1):
        a = sorted(points)
        segments = []
        for x, y in zip(a, a[1:]):
            d = y-x
            require(d >= 1e-5, f"X{i} 存在近重合的边界 {x:g} / {y:g}，需人工核查，未合并")
            n = max(1, math.ceil(d/cap-1e-12))
            if i == 3:
                for low, high in cuts:
                    if low <= x < high:
                        n = max(n, math.ceil(5*d/(high-low)-1e-12))
            if resolve_cones and i in (1, 3):
                for cone in parts:
                    if cone.kind != "cone" or not cone.lo[i-1] <= x < cone.hi[i-1]:
                        continue
                    a0, a1, b0, b1 = cone.shape
                    width = min(b0-a0, b1-a1)
                    require(width > 1.e-5, "转换器壁厚过小，无法确认导体连续")
                    # Two centres across the wall, at most half a wall of
                    # radial shift between successive axial slices.
                    slope = max(abs(a1-a0), abs(b1-b0))/(cone.hi[2]-cone.lo[2])
                    n = max(n, math.ceil(2.001*d*(1. if i == 1 else slope)/width))
            if i == 1:
                for part in parts:
                    if part.kind == "slot" and part.lo[0] <= x < part.hi[0] and part.shape[0] != part.shape[1]:
                        # Resolve a strongly slanted lower edge in more than one radial cell.
                        slope_cells = max(6, math.ceil(abs(part.shape[1]-part.shape[0])/2.5))
                        n = max(n, math.ceil(slope_cells*d/(part.hi[0]-part.lo[0])-1e-12))
            segments.append({"start": x, "stop": y, "cells": n, "spacing": d/n})
        count = sum(s["cells"] for s in segments)
        axes.append({"axis": f"X{i}", "unit": "degree" if i == 2 else "mm",
                     "cells": count, "min_interval": min(s["spacing"] for s in segments),
                     "segments": segments})
    require(10 <= axes[-1]["segments"][-1]["cells"] <= 100, "吸收段必须覆盖 10 至 100 层网格")
    angles = axes[1]["segments"]
    period = len(angles)//repeats
    require(period and len(angles) == period*repeats and
            all(s["cells"] == angles[i % period]["cells"] and
                math.isclose(s["spacing"], angles[i % period]["spacing"], abs_tol=1e-10)
                for i, s in enumerate(angles)), "角向网格没有保持几何的旋转对称性")
    for axis in axes:
        # A relative warning, not a Courant limit or a prediction of solver speed.
        sizes = [s["spacing"] for s in axis["segments"]]
        axis["min_to_median"] = axis["min_interval"]/median(sizes)
    faces = _converter_faces(parts, axes)
    if faces["min_layers"] < 2 or faces["open_interfaces"]:
        require(not resolve_cones, "转换器薄壁未保持两层金属及相邻单元面接触，请检查轮廓和网格")
        refined = grid(parts, geometry, extension, resolve_cones=True)
        refined["converter"]["before"] = faces
        return refined
    return {"axes": axes, "cells": math.prod(a["cells"] for a in axes),
            "end_cut_layers": [sum(s["cells"] for s in axes[2]["segments"] if lo <= s["start"] < hi)
                               for lo, hi in sorted(cuts)],
            "converter": dict(faces, refined=resolve_cones),
            "identical_azimuthal_sectors": repeats,
            "absorber_mm": extension, "absorber_cells": axes[-1]["segments"][-1]["cells"],
            "half_free_space_wavelength_min_Hz": 299792458/(2*extension*1e-3)}


def _resolve_a8_slot(parts, mesh):
    """Fit the polar grid to an inclined, revolved A8 cut. Never edit the cut.

    A slice with a linear boundary r(z) has mean squared radius
    (r0²+r0*r1+r1²)/3. Using its square root as a radial grid edge preserves
    the volume in *that slice*. A continuous integral alone cannot guarantee
    an open mouth, so check both ends and every intervening material sample.
    """
    ops = {p.name: p for p in parts}
    slot, cav, sector = (ops[k] for k in ("slot00", "cav00", "secair00"))
    u, v = slot.shape
    a, b = slot.lo[0], slot.hi[0]
    low = max(u, v, cav.lo[2], sector.lo[2])
    high = min(slot.hi[2], cav.hi[2], sector.hi[2])
    if low >= high:
        mesh["slot_no_axial_overlap"] = True
    radial, angular, axial = mesh["axes"]
    source = next((s for s in radial["segments"] if s["start"] == a and s["stop"] == b), None)
    bands = [s for s in axial["segments"] if u <= s["start"] < v]
    layers = sum(s["cells"] for s in bands)
    # Keep all existing physical anchors. Skip shallow, reversed or heavily
    # fragmented profiles rather than coarsening the mesh or adding tiny cells.
    if (source is None or not 6 <= layers <= 256 or
            not source["cells"] <= layers+1 <= 1.5*source["cells"] or
            bands[0]["start"] != u or bands[-1]["stop"] != v):
        return
    z = [s["start"]+i*s["spacing"] for s in bands for i in range(s["cells"])] + [v]
    r = [a+(b-a)*(t-u)/(v-u) for t in z]
    cuts = [a]+[math.sqrt((x*x+x*y+y*y)/3.) for x, y in zip(r, r[1:])]+[b]
    segments = []
    for i, (x, y) in enumerate(zip(cuts, cuts[1:])):
        # An end cell occupies half an axial slice in projection. At a
        # uniform-segment split the slice itself can be half the pitch.
        # Allow both factors, but avoid slivers from nearly coincident edges.
        if y-x < max(1.e-5, source["spacing"]/4):
            return
        centre = math.hypot(x+y, (y-x)/2.)-(x+y)/2.
        intercept = u+(centre-a)*(v-u)/(b-a)
        if ((i and intercept <= (z[i-1]+z[i])/2.+1.e-7) or
                (i < layers and intercept >= (z[i]+z[i+1])/2.-1.e-7)):
            return
        segments.append(dict(start=x, stop=y, cells=1, spacing=y-x))
    # Preserve the lip and all other breakpoints. A short straight-through
    # interval gets at least four cells if doing so won't set a smaller dz.
    revised = []
    window_cells = 0
    for s in axial["segments"]:
        if low <= s["start"] < high:
            dz = (s["stop"]-s["start"])/4.
            if s["cells"] < 4 and dz >= axial["min_interval"]:
                s = dict(s, cells=4, spacing=dz)
            window_cells += s["cells"]
        revised.append(s)
    def updated(axis, rows):
        sizes = [s["spacing"] for s in rows]
        return dict(axis, segments=rows, cells=sum(s["cells"] for s in rows),
                    min_interval=min(sizes), min_to_median=min(sizes)/median(sizes))
    index = radial["segments"].index(source)
    rows = radial["segments"][:index]+segments+radial["segments"][index+1:]
    axes = [updated(radial, rows), angular, updated(axial, revised)]
    faces = _converter_faces(parts, axes)
    if faces["min_layers"] < 2 or faces["min_shared"] < 1:
        return
    mesh["slot_projection"] = dict(method="equal_volume_by_z", native_verified=False,
                                   slope_layers=layers, radial_cells=len(segments),
                                   through_z_mm=[low, high] if high > low else None,
                                   through_layers=window_cells, previous_cells=mesh["cells"])
    mesh["axes"] = axes
    mesh["cells"] = math.prod(s["cells"] for s in axes)
    mesh["converter"].update(faces)


def _taper_measure(taper, radial_edges, strips):
    """Predict staircase volume from the drawn cone, with no solver results or fit.

    Radius at full-grid edges is distinct from the material sample in a polar
    cell. The second centre estimate is empirical (MAGIC 7.47 GRD). If an
    interface is ambiguous we skip that candidate, never move the metal.
    """
    r = radial_edges
    centres = [math.hypot(a+b, (b-a)/2.)-(a+b)/2. for a, b in zip(r, r[1:])]
    inner0, inner1, outer0, outer1 = taper.shape
    start, end = taper.lo[2], taper.hi[2]

    def radii(z):
        t = (z-start)/(end-start)
        return inner0+(inner1-inner0)*t, outer0+(outer1-outer0)*t

    def mean_square(a, b):
        return (a*a+a*b+b*b)/3.

    def abs_diff(a, b, c):
        # Integral over the normalised axial interval of |r(z)^2 - c^2|.
        # Split at the crossing so under- and over-fill cannot cancel.
        t = max(0., min(1., (c-a)/(b-a))) if a != b else 0.
        v = a+(b-a)*t
        return t*abs(mean_square(a, v)-c*c)+(1.-t)*abs(mean_square(v, b)-c*c)

    volume = net = diff = max_offset = 0.
    last = None
    for seg in strips:
        dz = seg["spacing"]
        for i in range(seg["cells"]):
            a, b = radii(seg["start"]+i*dz)
            c, d = radii(seg["start"]+(i+1)*dz)
            u, v = (a+c)/2, (b+d)/2
            lo, hi = bisect_left(centres, u), bisect_left(centres, v)
            if (hi-lo < 2 or (last and min(last[1], hi) <= max(last[0], lo)) or
                    any(abs(x-y) < 1.e-7 for x, j in ((u, lo), (v, hi))
                        for y in centres[max(0, j-1):j+1])):
                return None
            last = lo, hi
            x, y = r[lo], r[hi]
            if x >= min(b, d) or y <= max(a, c):
                return None  # disjoint cross sections invalidate the two-surface integral
            area = mean_square(b, d)-mean_square(a, c)
            volume += area*dz
            net += (y*y-x*x-area)*dz
            diff += (abs_diff(a, c, x)+abs_diff(b, d, y))*dz
            max_offset = max(max_offset, abs(x-a), abs(x-c), abs(y-b), abs(y-d))
    if volume <= 0:
        return None
    return dict(relative_symmetric_diff=diff/volume, relative_net=net/volume,
                max_radial_offset_mm=max_offset)


def _balance_a8_taper(parts, mesh):
    """Vary only the counts within the existing two axial taper intervals.

    Select the smaller worst error (extra or missing PEC) under an 8% total
    cell overhead. Keep all anchors, upstream mesh, aperture and time settings.
    The bounds constrain cost, not physical acceptance or mesh convergence.
    """
    taper = next(p for p in parts if p.name == "taper")
    axes = mesh["axes"]
    axis = axes[2]
    intervals = [s for s in axis["segments"] if taper.lo[2] <= s["start"] < taper.hi[2]]
    if (len(intervals) != 2 or intervals[0]["start"] != taper.lo[2] or
            intervals[-1]["stop"] != taper.hi[2] or sum(s["cells"] for s in intervals) > 256):
        return
    r = [s["start"]+i*s["spacing"] for s in axes[0]["segments"] for i in range(s["cells"])]
    r.append(axes[0]["segments"][-1]["stop"])
    base = _taper_measure(taper, r, intervals)
    if base is None:
        return

    def score(data):
        return (data["relative_symmetric_diff"]+abs(data["relative_net"]))/2.

    def choices(s):
        for delta in range(1+min(10, s["cells"]//2)):
            n = s["cells"]+delta
            yield dict(s, cells=n, spacing=(s["stop"]-s["start"])/n)

    best = base
    selected = intervals
    for left in choices(intervals[0]):
        for right in choices(intervals[1]):
            extra = left["cells"]+right["cells"]-sum(s["cells"] for s in intervals)
            if not 0 < extra <= .08*axis["cells"]:
                continue
            estimate = _taper_measure(taper, r, (left, right))
            if (estimate and score(estimate) < score(best)-1.e-10 and
                    estimate["relative_symmetric_diff"] <= base["relative_symmetric_diff"] and
                    abs(estimate["relative_net"]) <= abs(base["relative_net"]) and
                    estimate["max_radial_offset_mm"] <= base["max_radial_offset_mm"]):
                best, selected = estimate, (left, right)
    if selected is intervals:
        return
    revised = [selected[0] if s is intervals[0] else selected[1] if s is intervals[1] else s
               for s in axis["segments"]]
    counts = sum(s["cells"] for s in revised)
    faces = _converter_faces(parts, [*axes[:2], dict(axis, segments=revised, cells=counts)])
    if faces["min_layers"] < 2 or faces["min_shared"] < 1:
        return
    mesh["taper_estimate"] = dict(before=base, after=best, native_verified=False,
                                  previous_cells=mesh["cells"], method="minimax_pec_volume")
    sizes = [s["spacing"] for s in revised]
    axis.update(segments=revised, cells=counts, min_interval=min(sizes), min_to_median=min(sizes)/median(sizes))
    mesh["converter"].update(faces)
    mesh["cells"] = math.prod(a["cells"] for a in axes)


def grid_commands(mesh):
    for i, axis in enumerate(mesh["axes"], 1):
        unit = (lambda x: real(math.radians(x))) if i == 2 else mm
        yield f"GRID ORIGIN X{i} {unit(axis['segments'][0]['start'])};"
        for row in axis["segments"]:
            yield f"GRID UNIFORM X{i} DISTANCE {unit(row['stop']-row['start'])} CELLS {row['cells']};"


def solid(p, num):
    """One shape. Explicit named points keep long floating-point values off long lines."""
    r, a, z = p.lo
    R, A, Z = p.hi
    tag = f"{num:03}"
    lo, hi = f"pa{tag}", f"pb{tag}"
    fun, inner = f"fx{tag}", f"fy{tag}"
    yield f"! {p.name} / CST " + " ".join(map(str, p.steps))
    if p.kind in ("cone", "round"):
        yield f"POINT {lo} {coords((0, 0, z))};"
        yield f"POINT {hi} {coords((0, 0, Z))};"
        if p.kind == "round":
            f, n = p.shape
            # The free end of the feed, or both ends of the floating cap.
            d = f"s-{mm(Z-z-f)}"
            if n == 2:
                d = f"MAX({mm(f)}-s,{d})"
            yield f"FUNCTION {inner}(s) = MAX(0.,{d});"
            yield f"FUNCTION {fun}(s) = {mm(R-f)}+SQRT(MAX(0.,{mm(f)}**2-{inner}(s)**2));"
            yield f"VOLUME {p.name} LATHE {lo} {hi} {fun};"
        else:
            i, j, u, v = p.shape
            for name, start, stop in ((fun, u, v), (inner, i, j)):
                yield f"FUNCTION {name}(s) = {mm(start)}+s*({real((stop-start)/(Z-z))});"
            hole = " "+inner if i or j else ""
            yield f"VOLUME {p.name} LATHE {lo} {hi} {fun}{hole};"
        return
    yield f"POINT {lo} {coords(p.lo)};"
    yield f"POINT {hi} {coords(p.hi)};"
    if p.kind == "box":
        yield f"VOLUME {p.name} CONFORMAL {lo} {hi};"
        return
    # In a FUNCTIONAL clip box the negative side of f is inside.
    if p.kind == "slot":
        u, v = p.shape
        yield f"FUNCTION {fun}(r,phi,z) = {mm(u)}+(r-{mm(r)})*({real((v-u)/(R-r))})-z;"
    else:
        require(p.kind == "notch", "未登记的隐式实体")
        tip, knee, ri = p.shape
        yield f"FUNCTION {inner}(z) = MAX(0.,(z-({mm(knee)}))/({mm(tip-knee)}));"
        yield f"FUNCTION {fun}(r,phi,z) = {mm(r)}+{mm(ri-r)}*{inner}(z)-r;"
    yield f"VOLUME {p.name} FUNCTIONAL {fun} {lo} {hi};"


def drive(physics, mesh):
    """Keep CST's original axial gap. A feedback current is *not* an ideal voltage source."""
    z1, z2 = physics["port_start_mm"][2], physics["port_end_mm"][2]
    radial = mesh["axes"][0]["segments"][0]
    require(radial["start"] == physics["port_start_mm"][0] == physics["port_end_mm"][0] == 0,
            "仅核实了极坐标轴线上的电流驱动面积")
    radius = radial["spacing"] * _POLAR_AXIS_FRACTION_747
    # One vacuum Ampere update changes the axial line integral by
    # -J3 * dt * gap / epsilon_0. The dual area only converts J3 to current.
    # Use the previous measured error and its integral, never a fitted port
    # impedance or a measured CST output waveform.
    gap_m = (z2-z1)*1.e-3
    require(gap_m > 0, "反馈驱动要求正向、非零的轴向真空间隙")
    return {
        "kind": "axial_gap_voltage_pi",
        "positive_reference": "CST positive gap voltage, measured by MAGIC 7.47 E.DL on P2 to P1",
        "feedback_line": "gapref", "driver_line": "gapline",
        "feedback_voltage": "refvolts", "raw_driver_voltage": "gapvolts",
        "area_basis": "MAGIC3D 7.47 Double POLAR on-axis J3, GRD and open-loop J_DRIVER.DA",
        "first_cell_mm": radial["spacing"], "axis_radius_fraction": _POLAR_AXIS_FRACTION_747,
        "effective_radius_mm": radius,
        "gap_mm": z2-z1, "epsilon_0_F_m": _EPS0_F_M, "capacitance_per_area_F_m2": _EPS0_F_M/gap_m,
        "time_step": "SYS$DTIME", "integral_steps": 4, "error_sign": "refvolts - vrequest",
        "controller": "Previous step gap voltage error plus integral, normalized by vacuum gap and EM step",
        "ideal_voltage_source_matched": False, "polarity_confirmed": False,
    }


def waveform(signal):
    rise, hold, fall = (signal[x] for x in ("Trise", "Thold", "Tfall"))
    lead = f"MIN(1.,MAX(0.,t/{ns(rise)}))" if rise else "1."
    if fall:
        yield f"FUNCTION tailfn(t) = MIN(1.,MAX(0.,({ns(rise+hold+fall)}-t)/{ns(fall)}));"
        lead += "*tailfn(t)"
    yield f"FUNCTION pulsen(t) = {lead};"


def diagnostics(m, geometry):
    """Record a probe inside PEC or outside the bore explicitly. Do not shift it into vacuum."""
    if m.family != "a8":
        return []
    pts = []
    for idx in (39, 40, 37, 38):
        x, y, z = (m.field(idx, c+"pos") for c in "XYZ")
        r, a = math.hypot(x, y), math.degrees(math.atan2(y, x)) % 360
        domain = geometry["domain_mm"]
        status = "field"
        if r > domain["radius"] or not domain["z_min"] <= z <= domain["z_max"]:
            status = "outside_domain"
        elif not (m.values["z_sector_end"] < z < geometry["meridian_mm"][0][1]
                  and m.values["r_cav"] + m.values["r_slot"] < r < domain["output_radius"]):
            status = "not_in_verified_coax_vacuum"
        pts.append({"step": idx, "xyz_mm": [x, y, z], "polar": [r, a, z], "status": status})
    return pts


def _current_loop(m, parts):
    """Recognised A8 history only. Keep the reference as drawn, never relocate it."""
    if m.family != "a8":
        return None
    circle, move, monitor = 46, 47, 48
    curve = m.args(circle, "Curve")[0]+":"+m.args(circle, "Name")[0]
    require(m.args(move, "Name") == m.args(monitor, "Curve") == [curve] and
            m.args(monitor, "InvertOrientation") == ["False"], "电流环与原始构造步骤不符")
    radius = m.field(circle, "Radius")
    x, y, z = m.numbers(move, "Vector", 3)
    x += m.field(circle, "Xcenter")
    y += m.field(circle, "Ycenter")
    feed = next(p for p in parts if p.name == "feed")
    # Check only the cylindrical portion, away from both ends and the fillet.
    fillet = feed.shape[0] if feed.kind == "round" else 0.
    inside = (feed.material == "pec" and feed.lo[0] == 0 and
              math.hypot(x, y)+radius < feed.hi[0]-1.e-7 and
              feed.lo[2]+fillet < z < feed.hi[2]-fillet)
    return dict(name=m.args(monitor, "Name")[0], curve=curve, steps=[circle, move, monitor],
                radius_mm=radius, center_mm=[x, y, z], feed_radius_mm=feed.hi[0],
                status="inside_pec" if inside else "not_mapped", substituted=False)


def _rotation_reference(m):
    """Read CST azimuths directly, independent of Part placement and seam splitting."""
    rows = ({"cav": (4, 5), "slot": (7, 8), "secwall": (10, 12), "secair": (11, 14),
             "lower": (114, 116), "upper": (114, 116)} if m.family == "a8" else
            {"cav": (3, 4), "slot": (5, 6), "plug": (12, 13)})
    reference = {}
    for key, (profile, rotation) in rows.items():
        x, y, angle = m.numbers(rotation, "Angle", 3)
        require(x == y == 0 and m.numbers(profile, "Origin", 3) == [0, 0, 0] and
                m.numbers(profile, "Rvector", 3) == [1, 0, 0] and
                m.numbers(profile, "Zvector", 3) == [0, 0, 1] and
                m.numbers(rotation, "Center", 3)[:2] == [0, 0], f"{key} 的原点或旋转轴已变化")
        if key == "upper":
            nx, ny, nz = m.numbers(117, "PlaneNormal", 3)
            require(nx == ny == 0 and nz != 0, "端部镜像不再保持原方位")
        reference[key] = dict(profile=profile, transform=rotation, start_deg=m.field(profile, "StartAngle"),
                              width_deg=m.field(profile, "Angle"), rotate_deg=angle,
                              repetitions=m.field(rotation, "Repetitions"))
    return reference


def prepare(m, parts, geo, physics):
    domain = geo["domain_mm"]
    # Absorber is a numerical extension only. The original measurement location never moves.
    extension = 60. if m.family == "a8" else 80.
    radius = domain["radius"]
    exit_r, z0, z1 = domain["output_radius"], domain["z_min"], domain["z_max"]
    complete = [Part("world", (0,), "pec", (0., 0., z0), (radius, 360., z1+extension))]
    complete.extend(parts)
    # A 3-D CONDUCTOR needs a volume. Its inside face coincides with the
    # electric Zmin plane. No portion of the original gap is filled or moved.
    require(physics["zmin_boundary"] == "electric", "入口电边界未核实")
    wall_mm = 2.5
    complete.append(Part("entrywall", (0,), "pec", (0., 0., z0-wall_mm), (radius, 360., z0)))
    complete.append(Part("absorb", (), "void", (0., 0., z1), (exit_r, 360., z1+extension)))
    mesh = grid(complete, geo, extension)
    if m.family == "a8":
        _resolve_a8_slot(complete, mesh)
        _balance_a8_taper(complete, mesh)
    driver = drive(physics, mesh)
    probes = diagnostics(m, geo)
    e = geo["emitter"]
    r = e["radius_mm"]
    z, Z = e["z_mm"]
    # A selection mask, not an additional material object. Keep off both end faces.
    delta = min(0.001, (Z-z)*1e-4, r*1e-4)
    mask = Part("sideband", (), "selection", (r-delta, 0., z+delta), (r+delta, 360., Z-delta))
    # Particle sampling is a MAGIC numerical choice, never a CST field or
    # a change to the physical emission threshold. The nine local A8 examples
    # all use a weighted emission step every 30 Lorentz steps. Do not infer a
    # setting for other families from those examples.
    side_layers = sum(s["cells"] for s in mesh["axes"][2]["segments"] if z <= s["start"] and s["stop"] <= Z)
    require(side_layers > 0, "发射面没有有效轴向网格")
    sampling = dict(timing=30 if m.family == "a8" else 1, number=1,
                    basis="a8_reference" if m.family == "a8" else "default",
                    side_cells=side_layers*mesh["axes"][1]["cells"],
                    zero_threshold=physics["emission"]["threshold_V_m"] == 0,
                    convergence_verified=False)
    identity = dict(family=m.family, source=m.evidence["sha256"], parameters=signature(dict(m.values)),
                    tag=signature([m.evidence["sha256"], dict(m.values), GENERATOR_VERSION])[:24].upper())
    return complete+[mask], {"mesh": mesh, "driver": driver, "probes": probes, "identity": identity,
                             "particle_sampling": sampling, "cst_current_loop": _current_loop(m, parts),
                             "angles_from_history": _rotation_reference(m),
                             "zmin_wall": dict(inner_face_mm=z0, thickness_mm=wall_mm,
                                               native_boundary_verified=False),
                             "emission_mask_inset_mm": delta}


def commands(m, parts, geo, physics, setup):
    mesh, drive_data = setup["mesh"], setup["driver"]
    z = geo["domain_mm"]["z_max"]
    radius = geo["domain_mm"]["output_radius"]
    yield "! REVIEW INPUT ONLY. No run, equivalence or modal efficiency certified."
    yield "! CST SHA256 " + m.evidence["sha256"]
    yield "! Evaluated parameter SHA256 " + signature(dict(m.values))
    yield (f"! Requested gap voltage {physics['requested_V']:.12g} V. Bz {physics['magnetic_T'][2]:.12g} T. "
           f"Duration {physics['duration_ns']:.12g} ns.")
    e = geo["emitter"]
    yield (f"! Emitting cylinder side: r {e['radius_mm']:.12g} mm, z {e['z_mm'][0]:.12g} to "
           f"{e['z_mm'][1]:.12g} mm. Check the mask on the grid.")
    yield "! Feedback current and absorbing extension are adaptations. See mapping.json."
    yield "! All coordinates below are in metres and radians. Times are in seconds."
    # Per-design identity echoed in LOG and the GRD header. Independent of
    # process, job number, timestamp and paths so repeated exports stay identical.
    tag = signature([m.evidence["sha256"], dict(m.values), GENERATOR_VERSION])[:24].upper()
    yield f'HEADER DEVICE "CST {family_label(m.family)} HPM-{tag}";'
    yield 'HEADER REMARKS "Static export. Check source feedback and output termination.";'
    yield "TERMINATE ERROR;"
    yield "GRAPHICS NOPAUSE;"
    yield "GRAPHICS NOWINDOW;"
    yield "SYSTEM POLAR;"
    for i, p in enumerate(parts):
        yield from solid(p, i)
    yield "! CST voltage reference line (P1 to P2), original zmax power section."
    for label, p in zip(("gaplo", "gaphi"), (physics["port_start_mm"], physics["port_end_mm"])):
        yield f"POINT {label} {coords(p)};"
    yield "LINE gapline CONFORMAL gaplo gaphi;"
    # On the installed 7.47, E.DL is the potential change along the line.
    # Keep the actual driver on P1 -> P2. Use a second, native voltage
    # measurement for feedback. Never negate a saved trace in postprocessing.
    yield "LINE gapref CONFORMAL gaphi gaplo;"
    yield f"POINT exitlo {coords((0, 0, z))};"
    yield f"POINT exithi {coords((radius, 360, z))};"
    yield "AREA exitarea CONFORMAL exitlo exithi;"
    yield "! Independent transverse field samples at half the output radius, not CST port modes."
    yield f"POINT rfout {coords((radius * .5, 0, z))};"
    for k, probe in enumerate(setup["probes"]):
        if probe["status"] == "field":
            yield f"POINT pr{k} {coords(probe['polar'])};"
        else:
            yield f"! CST probe {k} omitted: {probe['status']}. See mapping.json."
    yield "! Nonuniform, feature-aligned polar grid. No mesh convergence claim."
    yield from grid_commands(mesh)
    if "copper_S_m" in physics:
        yield "! Conductivity metadata only. No implicit single-frequency surface loss."
        yield f"MATERIAL cuwire CONDUCTIVITY {real(physics['copper_S_m'])};"
    for p in parts:
        if p.material == "selection":
            continue
        command = "VOID" if p.material == "void" else "CONDUCTOR"
        material = " MATERIAL cuwire" if p.material == "copper" else ""
        yield f"{command} {p.name}{material};"
    yield "! Static field and requested voltage are source data."
    yield f"FUNCTION bzref(r,phi,z) = {real(physics['magnetic_T'][2])};"
    yield "PRESET B3ST FUNCTION bzref;"
    yield from waveform(physics["pulse_ns"])
    yield f"FUNCTION vrequest(t) = {real(physics['requested_V'])}*pulsen(t);"
    yield "! Numerical voltage control. Observe the raw response before comparing solvers."
    yield "! J3 uses the measured voltage error, the vacuum gap and the EM step."
    yield "! Set any TIME_STEP override before the controller. Keep OBSERVE at every step."
    yield "FUNCTION eport(y,t) = y-vrequest(t);"
    yield "OBSERVE FIELD_INTEGRAL E.DL gapref SUFFIX feederr TRANSFORM eport NOPLOT NODUMP;"
    yield "OBSERVE FIELD_INTEGRAL E.DL gapref SUFFIX feedint TRANSFORM eport INTEGRATE NOPLOT NODUMP;"
    gain = real(drive_data["capacitance_per_area_F_m2"])
    count = real(drive_data["integral_steps"])
    yield (f"FUNCTION jfeed(t,r,phi,z) = ({gain}/SYS$DTIME)*"
           f"(OBS$feederr+OBS$feedint/({count}*SYS$DTIME));")
    yield "DRIVER J3 jfeed gapline;"
    yield "FREESPACE absorb NEGATIVE X3 ALL;"
    emission = physics["emission"]
    yield f"FUNCTION pfrac(t) = MIN(1.,MAX(0.,t/{ns(emission['rise_ns'])}));"
    yield "! NUMBER and TIMING define numerical sampling in MAGIC. Check particle convergence."
    yield f"EMISSION EXPLOSIVE THRESHOLD {real(emission['threshold_V_m'])} RESIDUAL {real(emission['residual_V_m'])}"
    yield f"  PLASMA pfrac MODEL cathsrc SPECIES ELECTRON NUMBER 1 TIMING {setup['particle_sampling']['timing']};"
    yield "EMIT cathsrc emitter EXCLUDE OSYS$VOLUME INCLUDE sideband;"
    yield "! Raw diagnostics only. Net flux is not a selected CST waveguide mode."
    yield "OBSERVE FIELD_INTEGRAL E.DL gapline SUFFIX gapvolts DUMP NOPLOT WRITE_TABLE;"
    yield "OBSERVE FIELD_INTEGRAL E.DL gapref SUFFIX refvolts DUMP NOPLOT WRITE_TABLE;"
    yield "OBSERVE FIELD_INTEGRAL J_DRIVER.DA gapline SUFFIX driveamps DUMP NOPLOT WRITE_TABLE;"
    yield "OBSERVE FIELD_POWER E.J_DRIVER.DV gapline SUFFIX sourcework DUMP NOPLOT WRITE_TABLE;"
    yield "OBSERVE FIELD_POWER S.DA exitarea SUFFIX netflux DUMP NOPLOT WRITE_TABLE;"
    yield "OBSERVE EMITTED emitter ELECTRON CURRENT SUFFIX emitamps DUMP NOPLOT WRITE_TABLE;"
    for axis in (1, 2):
        yield f"OBSERVE FIELD E{axis} rfout SUFFIX oute{axis} DUMP NOPLOT WRITE_TABLE;"
    for k, probe in enumerate(setup["probes"]):
        if probe["status"] == "field":
            for axis in range(1, 4):
                yield f"OBSERVE FIELD E{axis} pr{k} SUFFIX probe{k}e{axis} DUMP NOPLOT WRITE_TABLE;"
    # A bounded set of native 2-D snapshots for the history workbench.
    # Use the same output surface and no changes to drive or boundary conditions.
    duration = physics["duration_ns"]
    yield f"TIMER reviewpic PERIODIC REAL 0. {ns(duration)} {ns(duration/24)};"
    for axis in (1, 2):
        yield f"CONTOUR FIELD E{axis} exitarea reviewpic SHADE NOPLOT DUMP;"
        yield f"CONTOUR FIELD E{axis} exitarea TSYS$LAST SHADE NOPLOT DUMP;"
    yield "PHASESPACE AXES X3 X1 reviewpic NOPLOT DUMP;"
    yield "PHASESPACE AXES X3 X1 TSYS$LAST NOPLOT DUMP;"
    yield "MAXWELL BIASED;"
    yield f"DURATION {ns(physics['duration_ns'])};"
    yield "START;"
    yield "STOP;"


def render(m, parts, geo, physics, setup):
    lines = list(commands(m, parts, geo, physics, setup))
    require(all(len(line) <= 132 and line.isascii() for line in lines), "MCL 行过长或含非 ASCII 字符")
    return ("\r\n".join(lines)+"\r\n").encode("ascii")
