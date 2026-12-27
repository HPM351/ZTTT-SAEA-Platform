"""Independent static checks for the exact MCL subset emitted by our converter.

No generator calls. Check the entire sequence, not only the commands used for
reporting. The numeric reader checks values and function samples separately.
"""
from __future__ import annotations

import math
import re

from .magic_source import require


def _schema(parts, physics, setup, diagnostics):
    identity = setup["identity"]
    label = "A12" if identity["family"] == "a12" else identity["family"]
    yield f'HEADER DEVICE "CST {label} HPM-{identity["tag"]}"'
    yield 'HEADER REMARKS "Static export. Check source feedback and output termination."'
    yield from ("TERMINATE ERROR", "GRAPHICS NOPAUSE", "GRAPHICS NOWINDOW", "SYSTEM POLAR")
    for i, part in enumerate(parts):
        lo, hi = f"pa{i:03}", f"pb{i:03}"
        fx, fy = f"fx{i:03}", f"fy{i:03}"
        yield f"POINT {lo} #, #, #"
        yield f"POINT {hi} #, #, #"
        if part.kind == "box":
            yield f"VOLUME {part.name} CONFORMAL {lo} {hi}"
        elif part.kind in ("slot", "notch"):
            if part.kind == "slot":
                yield f"FUNCTION {fx}(r,phi,z) = #+(r-#)*(#)-z"
            else:
                yield f"FUNCTION {fy}(z) = MAX(0.,(z-(#))/(#))"
                yield f"FUNCTION {fx}(r,phi,z) = #+#*{fy}(z)-r"
            yield f"VOLUME {part.name} FUNCTIONAL {fx} {lo} {hi}"
        elif part.kind in ("cone", "round"):
            if part.kind == "round":
                arg = "MAX(#-s,s-#)" if part.shape[1] == 2 else "s-#"
                yield f"FUNCTION {fy}(s) = MAX(0.,{arg})"
                yield f"FUNCTION {fx}(s) = #+SQRT(MAX(0.,#**2-{fy}(s)**2))"
            else:
                yield f"FUNCTION {fx}(s) = #+s*(#)"
                yield f"FUNCTION {fy}(s) = #+s*(#)"
            hole = f" {fy}" if part.kind == "cone" and any(part.shape[:2]) else ""
            yield f"VOLUME {part.name} LATHE {lo} {hi} {fx}{hole}"
        else:
            raise ValueError(f"无法核对的实体类型 {part.kind}")
    yield from ("POINT gaplo #, #, #", "POINT gaphi #, #, #", "LINE gapline CONFORMAL gaplo gaphi",
                "LINE gapref CONFORMAL gaphi gaplo",
                "POINT exitlo #, #, #", "POINT exithi #, #, #", "AREA exitarea CONFORMAL exitlo exithi",
                "POINT rfout #, #, #")
    for k, probe in enumerate(setup["probes"]):
        if probe["status"] == "field":
            yield f"POINT pr{k} #, #, #"
    for i, axis in enumerate(setup["mesh"]["axes"], 1):
        yield f"GRID ORIGIN X{i} #"
        for seg in axis["segments"]:
            yield f"GRID UNIFORM X{i} DISTANCE # CELLS {seg['cells']}"
    if "copper_S_m" in physics:
        yield "MATERIAL cuwire CONDUCTIVITY #"
    for p in parts:
        if p.material == "void":
            yield f"VOID {p.name}"
        elif p.material in ("pec", "copper"):
            yield f"CONDUCTOR {p.name}" + (" MATERIAL cuwire" if p.material == "copper" else "")
    yield "FUNCTION bzref(r,phi,z) = #"
    yield "PRESET B3ST FUNCTION bzref"
    pulse = physics["pulse_ns"]
    ramp = "MIN(1.,MAX(0.,t/#))" if pulse["Trise"] else "1."
    if pulse["Tfall"]:
        yield "FUNCTION tailfn(t) = MIN(1.,MAX(0.,(#-t)/#))"
        ramp += "*tailfn(t)"
    yield "FUNCTION pulsen(t) = " + ramp
    yield "FUNCTION vrequest(t) = #*pulsen(t)"
    yield "FUNCTION eport(y,t) = y-vrequest(t)"
    yield "OBSERVE FIELD_INTEGRAL E.DL gapref SUFFIX feederr TRANSFORM eport NOPLOT NODUMP"
    yield "OBSERVE FIELD_INTEGRAL E.DL gapref SUFFIX feedint TRANSFORM eport INTEGRATE NOPLOT NODUMP"
    yield "FUNCTION jfeed(t,r,phi,z) = (#/SYS$DTIME)*(OBS$feederr+OBS$feedint/(#*SYS$DTIME))"
    yield "DRIVER J3 jfeed gapline"
    yield "FREESPACE absorb NEGATIVE X3 ALL"
    yield "FUNCTION pfrac(t) = MIN(1.,MAX(0.,t/#))"
    yield ("EMISSION EXPLOSIVE THRESHOLD # RESIDUAL # PLASMA pfrac MODEL cathsrc "
           f"SPECIES ELECTRON NUMBER 1 TIMING {30 if identity['family'] == 'a8' else 1}")
    yield "EMIT cathsrc emitter EXCLUDE OSYS$VOLUME INCLUDE sideband"
    for spec in diagnostics:
        yield f"OBSERVE {spec} DUMP NOPLOT WRITE_TABLE"
    yield "TIMER reviewpic PERIODIC REAL # # #"
    for axis in (1, 2):
        for trigger in ("reviewpic", "TSYS$LAST"):
            yield f"CONTOUR FIELD E{axis} exitarea {trigger} SHADE NOPLOT DUMP"
    for trigger in ("reviewpic", "TSYS$LAST"):
        yield f"PHASESPACE AXES X3 X1 {trigger} NOPLOT DUMP"
    yield from ("MAXWELL BIASED", "DURATION #", "START", "STOP")


def check_commands(reader, parts, physics, setup, diagnostics):
    schema = list(_schema(parts, physics, setup, diagnostics))
    require(len(reader.cmds) == len(schema), "MCL 指令有遗漏、重复或额外内容")
    number = r"[-+]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)(?:E[+-]?[0-9]+)?"
    for i, (cmd, spec) in enumerate(zip(reader.cmds, schema), 1):
        if "#" in spec:
            valid = re.fullmatch(number.join(re.escape(t) for t in spec.split("#")), cmd)
        else:
            valid = cmd == spec
        require(valid, f"MCL 第 {i} 条指令、引用或顺序与预期不符 · {spec[:96]}")


def check_directions(reader, references):
    """Classify directions using the original Rotate/Transform arguments.

    Test every open interval cut by either set of edges. This is invariant to
    the arbitrary 0/360 split, but detects a mirrored/offset asymmetric array.
    """
    checks = []
    for key, source in references.items():
        step = source["rotate_deg"] % 360
        start, width = source["start_deg"], source["width_deg"]
        require(0 < width < step, f"{key} 角宽或转角不合法")
        count = round(360/step)
        require(0 < count <= 64 and source["repetitions"] in (count, count-1)
                and math.isclose(step*count, 360, abs_tol=1e-8), f"{key} 阵列未闭合")
        cuts = {0., 360.}
        for i in range(count):
            cuts.update(((start+i*step) % 360, (start+width+i*step) % 360))
        intervals = []
        for name, obj in reader.objects.items():
            if obj[0] != "VOLUME" or not re.fullmatch(key+r"\d+", name):
                continue
            lo, hi = (math.degrees(reader.points[label][1]) for label in obj[-2:])
            require(0 <= lo < hi <= 360+1e-8, f"{key} 角区间不合法")
            cuts.update((lo, hi))
            intervals.append((lo, hi))
        edges = sorted(cuts)
        tested = 0
        for a, b in zip(edges, edges[1:]):
            if b-a <= 1e-8:  # degree, smaller than the permitted minimum grid spacing
                continue
            phi = (a+b)/2
            actual = sum(lo < phi < hi for lo, hi in intervals)
            require(actual == int((phi-start) % step < width),
                    f"{key} 在 {phi:.9g}° 处与 CST 步骤 {source['profile']} 的方向或覆盖不符")
            tested += 1
        require(tested and intervals, f"{key} 缺少方向核验点")
        checks.append(dict(name=key, sectors=count, checked_intervals=tested))
    return checks
