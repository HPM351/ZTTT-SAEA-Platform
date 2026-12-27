"""Static read-back of the small MCL subset emitted by magic_deck, never a MAGIC interpreter."""
import ast
import math
import re

from .magic_contract import check_commands, check_directions
from .magic_source import require, sha, Unsupported


def close(actual, expected, where):
    require(math.isclose(actual, expected, rel_tol=2e-12, abs_tol=2e-15),
            f"反读不一致，{where}，读得 {actual}，预期 {expected}")


def point_matches(value, expected, context):
    for a, b in zip(value, (expected[0]*1e-3, math.radians(expected[1]), expected[2]*1e-3)):
        close(a, b, context)


class Reader:
    def __init__(self, deck):
        text = deck.decode("ascii")
        source = " ".join(s.strip() for s in text.splitlines() if not s.strip().startswith("!"))
        require(source.endswith(";"), "输入结尾缺少分号")
        self.cmds = [" ".join(s.split()) for s in source.split(";")[:-1]]
        self.funcs = {}
        self.objects = {}
        self.points = {}
        self.actions = []
        self.axes = {}
        self.evaluations = 0
        for cmd in self.cmds:
            tokens = cmd.replace(",", " ").split()
            require(tokens, "空指令")
            if tokens[0] in ("POINT", "VOLUME", "LINE", "AREA", "FUNCTION"):
                name = tokens[1].split("(")[0]
                require(name not in self.objects and name not in self.funcs, f"MCL 对象名重复 {name}")
                if tokens[0] == "FUNCTION":
                    spec, expr = cmd.split(" = ")
                    if name == "jfeed":
                        # Only these native runtime variables are used by our
                        # controller. The original spelling and exact wiring
                        # are checked against the full MCL command contract.
                        expr = (expr.replace("SYS$DTIME", "_dt").replace("OBS$feederr", "_err")
                                .replace("OBS$feedint", "_integral"))
                    expr = ast.parse(expr, mode="eval").body
                    self.funcs[name] = (spec.split("(")[1][:-1].split(","), expr)
                else:
                    self.objects[name] = tokens
                    if tokens[0] == "POINT":
                        require(len(tokens) == 5, "点坐标数量错误")
                        self.points[name] = tuple(map(float, tokens[2:]))
                    else:
                        require(all(p in self.points for p in tokens[3:5] if tokens[2] != "FUNCTIONAL")
                                and (tokens[2] != "FUNCTIONAL" or
                                     (tokens[3] in self.funcs and all(p in self.points for p in tokens[4:6]))),
                                f"{name} 引用未定义的点或函数")
            elif tokens[0] == "GRID":
                axis = tokens[2]
                if tokens[1] == "ORIGIN":
                    require(axis not in self.axes, "网格起点重复")
                    self.axes[axis] = [float(tokens[3])]
                else:
                    require(tokens[1::2] == ["UNIFORM", "DISTANCE", "CELLS"], "网格写出格式异常")
                    length, count = float(tokens[4]), int(tokens[6])
                    require(0 < length and 1 <= count <= 1000000, "生成了空网格段或网格过密")
                    self.axes[axis].append((length, count))
            elif tokens[0] in ("VOID", "CONDUCTOR"):
                self.actions.append(cmd)

    def one(self, prefix):
        matches = [s for s in self.cmds if s == prefix or s.startswith(prefix+" ")]
        require(len(matches) == 1, f"{prefix} 指令缺失或重复")
        return matches[0].split()

    def function(self, name, *args, feedback=None):
        """Evaluate numeric probes on a closed whitelist. No Python eval, macros or file access."""
        if name in ("MAX", "MIN", "SQRT"):
            return {"MAX": max, "MIN": min, "SQRT": math.sqrt}[name](*args)
        self.evaluations += 1
        require(name in self.funcs, f"缺少函数 {name}")
        params, root = self.funcs[name]
        require(len(params) == len(args), f"{name} 参数数量不符")
        values = dict(zip(params, args))
        if name == "jfeed" and feedback is not None:
            values["_dt"], values["_err"], values["_integral"] = feedback

        def value(n):
            if isinstance(n, ast.Constant) and type(n.value) in (int, float):
                return float(n.value)
            if isinstance(n, ast.Name):
                return values[n.id]
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
                return self.function(n.func.id, *(value(a) for a in n.args))
            if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
                return -value(n.operand)
            if isinstance(n, ast.BinOp):
                a, b = value(n.left), value(n.right)
                return {ast.Add: float.__add__, ast.Sub: float.__sub__, ast.Mult: float.__mul__,
                        ast.Div: float.__truediv__, ast.Pow: math.pow}[type(n.op)](a, b)
            raise ValueError("无法核对函数表达式")
        return value(root)

    def shape(self, p):
        record = self.objects[p.name]
        r, _, z = p.lo
        R, _, Z = p.hi
        kind = {"slot": "FUNCTIONAL", "notch": "FUNCTIONAL", "box": "CONFORMAL",
                "cone": "LATHE", "round": "LATHE"}[p.kind]
        require(record[0] == "VOLUME" and record[2] == kind, f"{p.name} 形状改变")
        index = 4 if kind == "FUNCTIONAL" else 3
        is_lathe = kind == "LATHE"
        point_matches(self.points[record[index]], (0, 0, z) if is_lathe else p.lo, p.name)
        point_matches(self.points[record[index+1]], (0, 0, Z) if is_lathe else p.hi, p.name)
        if kind == "CONFORMAL":
            return
        # Check both the zero set and the sense. A flipped inequality can leave the
        # same outline while exchanging metal and vacuum across the entire cut.
        for t in (0., 0.1, 0.25, 0.5, 0.75, 0.9, 1.):
            if p.kind == "slot":
                x = (r*(1-t)+R*t)*1e-3
                y = (p.shape[0]*(1-t)+p.shape[1]*t)*1e-3
                for delta in (-1e-5, 0., 1e-5):
                    close(self.function(record[3], x, 0., y+delta), -delta, p.name)
            elif p.kind == "notch":
                tip, knee, ri = p.shape
                y = z*(1-t)+Z*t
                x = r + (ri-r)*max(0., (y-knee)/(tip-knee))
                for delta in (-1e-5, 0., 1e-5):
                    close(self.function(record[3], x*1e-3+delta, 0., y*1e-3), -delta, p.name)
            else:
                length = t*(Z-z)
                if p.kind == "cone":
                    a, b, c, d = p.shape
                    outer, inner = c*(1-t)+d*t, a*(1-t)+b*t
                else:
                    fillet, n = p.shape
                    dist = min(Z-z-length, length if n == 2 else Z-z)
                    offset = max(0., fillet-dist)
                    outer = R-fillet+math.sqrt(max(0., fillet**2-offset**2))
                    inner = 0.
                for got, want in ((self.function(record[5], length*1e-3), outer*1e-3),
                                  (self.function(record[6], length*1e-3) if len(record) == 7 else 0., inner*1e-3)):
                    # sqrt close to a fillet endpoint amplifies round-off.
                    require(abs(got-want) < 1e-9, f"{p.name} 旋转截面半径错误")

    def grid(self, expected):
        require(set(self.axes) == {"X1", "X2", "X3"}, "网格维度错误")
        total = 1
        for axis in expected["axes"]:
            label = axis["axis"]
            factor = math.pi/180 if label == "X2" else 1e-3
            origin, *rows = self.axes[label]
            require(len(rows) == len(axis["segments"]), "网格分段数改变")
            for (distance, count), segment in zip(rows, axis["segments"]):
                close(origin, segment["start"]*factor, label)
                require(count == segment["cells"], f"{label} 网格数改变")
                origin += distance
                close(origin, segment["stop"]*factor, label)
            total *= sum(n for _, n in rows)
        require(total == expected["cells"], "网格总数改变")
        return total

    def electrical(self, physics, setup):
        require(self.one("PRESET") == "PRESET B3ST FUNCTION bzref".split(), "静磁场分量改变")
        outer = self.points["exithi"]
        origin = self.points["gaplo"]
        sites = [(0., 0., 0.), origin, (outer[0]*.3, math.pi/2, (origin[2]+outer[2])*.5),
                 (outer[0]*.9, math.pi*1.7, outer[2])]
        for pos in sites:
            close(self.function("bzref", *pos), physics["magnetic_T"][2], "静磁场")
        close(float(self.one("DURATION")[1]), physics["duration_ns"]*1e-9, "仿真时长")
        for name, key in (("gaplo", "port_start_mm"), ("gaphi", "port_end_mm")):
            point_matches(self.points[name], physics[key], key)
        require(self.one("LINE gapline")[2:] == ["CONFORMAL", "gaplo", "gaphi"], "端口方向改变")
        require(self.one("LINE gapref")[2:] == ["CONFORMAL", "gaphi", "gaplo"], "反馈测量方向改变")
        driver = setup["driver"]
        require(self.one("DRIVER") == ["DRIVER", "J3", "jfeed", "gapline"] and
                driver["kind"] == "axial_gap_voltage_pi" and driver["integral_steps"] == 4 and
                driver["time_step"] == "SYS$DTIME" and driver["error_sign"] == "refvolts - vrequest" and
                driver["feedback_line"] == "gapref" and driver["driver_line"] == "gapline",
                "反馈驱动或电压引用错误")
        # Independently reconstruct the deposited on-axis area from the MCL
        # first radial interval, rather than trusting the writer's density.
        dx, count = self.axes["X1"][1]
        radius_m = (dx/count)*0.6180340051651
        close(driver["effective_radius_mm"]*1e-3, radius_m, "驱动半径")
        close(driver["axis_radius_fraction"], 0.6180340051651, "驱动半径系数")
        close(driver["first_cell_mm"], dx/count*1000, "首格宽度")
        gap = self.points["gaphi"][2]-origin[2]
        require(gap > 0, "反读的轴向间隙应为正")
        close(driver["gap_mm"], gap*1000, "间隙长度")
        close(driver["epsilon_0_F_m"]*1e12, 8.8541878128, "真空介电常数")
        close(driver["capacitance_per_area_F_m2"]*gap*1e12, 8.8541878128, "电压反馈系数")
        # Independently test both signs, separate P/I contributions and a
        # different EM timestep. Do not use any recorded solver response here.
        for dt in (3.5e-14, 1.3e-13):
            for err, accum in ((0., 0.), (-3., 0.), (0., 7.), (5., -6.)):
                density = self.function("jfeed", dt, *origin, feedback=(dt, err, accum*dt))
                close(density*gap*dt/8.8541878128e-12, err+accum/4, "驱动反馈响应")
        pulse = physics["pulse_ns"]
        up, down = pulse["Trise"], pulse["Tfall"]
        times = [0., up/2, up, up+pulse["Thold"]/2, physics["duration_ns"]]
        if down:
            times.extend(pulse["Ttotal"]-down*f for f in (.25, .5, .75))
        for t in times:
            f = min(1., t/up if up else 1., (pulse["Ttotal"]-t)/down if down else 1.)
            close(self.function("vrequest", t*1e-9), physics["requested_V"]*f, "目标电压")
            for observed in (-100., 100.):
                close(self.function("eport", observed, t*1e-9), observed-physics["requested_V"]*f, "电压误差方向")
        e = self.one("EMISSION")
        sampling = setup["particle_sampling"]
        require(e[1:3] == ["EXPLOSIVE", "THRESHOLD"] and e[4] == "RESIDUAL" and
                e[6:14] == "PLASMA pfrac MODEL cathsrc SPECIES ELECTRON NUMBER 1".split() and
                e[14:] == ["TIMING", str(sampling["timing"])] and sampling["number"] == 1,
                "发射类型或宏粒子采样设置错误")
        emission = physics["emission"]
        close(float(e[3]), emission["threshold_V_m"], "发射阈值")
        close(float(e[5]), emission["residual_V_m"], "残余场")
        for t in (0., .5, 1., 2.):
            close(self.function("pfrac", t*emission["rise_ns"]*1e-9), min(t, 1.), "发射形成时间")
        require(self.one("EMIT")[1:] == "cathsrc emitter EXCLUDE OSYS$VOLUME INCLUDE sideband".split(),
                "发射面遮罩错误")
        if "copper_S_m" in physics:
            close(float(self.one("MATERIAL cuwire CONDUCTIVITY")[3]), physics["copper_S_m"], "铜电导率")
        for k, p in enumerate(setup["probes"]):
            if p["status"] == "field":
                point_matches(self.points[f"pr{k}"], p["polar"], f"探针 {k}")
                for axis in (1, 2, 3):
                    self.one(f"OBSERVE FIELD E{axis} pr{k}")
            else:
                require(f"pr{k}" not in self.points, "不应擅自移动探针")


def input_comparison(read, parts, geo, physics):
    """Values parsed from MCL, reported alongside CST targets in the project's units.

    Geometry commands, including angular seam splits, are already verified
    individually. Show representative dimensions, not a count of raw VOLUMEs
    (a single cavity can be split at 0 degrees).
    """
    rows = []

    def add(label, unit, source, actual):
        close(actual, source, label)
        rows.append(dict(label=label, unit=unit, cst=source, magic=actual))

    def rise_ns(name):
        # Read the time constant in the emitted linear ramp, independent of the CST value.
        divisions = [node for node in ast.walk(read.funcs[name][1]) if isinstance(node, ast.BinOp)
                     and isinstance(node.op, ast.Div) and isinstance(node.left, ast.Name) and node.left.id == "t"]
        if not divisions and name == "pulsen":
            return 0.
        require(len(divisions) == 1 and isinstance(divisions[0].right, ast.Constant),
                "不能核对电压上升或发射形成时间")
        return float(divisions[0].right.value)*1e9

    def limits(name):
        record = read.objects[name]
        j = 4 if record[2] == "FUNCTIONAL" else 3
        return read.points[record[j]], read.points[record[j+1]]

    by_name = {p.name: p for p in parts}
    for name, label in (("cav00", "谐振腔"), ("slot00", "耦合槽")):
        lo, hi = limits(name)
        add(label+"内半径", "mm", by_name[name].lo[0], lo[0]*1e3)
        add(label+"外半径", "mm", by_name[name].hi[0], hi[0]*1e3)
        add(label+"轴向下界", "mm", by_name[name].lo[2], lo[2]*1e3)
        add(label+"轴向上界", "mm", by_name[name].hi[2], hi[2]*1e3)
    lo, hi = limits("emitter")
    add("发射面半径", "mm", geo["emitter"]["radius_mm"], hi[0]*1e3)
    add("发射面起点", "mm", geo["emitter"]["z_mm"][0], lo[2]*1e3)
    add("发射面终点", "mm", geo["emitter"]["z_mm"][1], hi[2]*1e3)
    add("出口半径", "mm", geo["domain_mm"]["output_radius"], read.points["exithi"][0]*1e3)
    add("出口轴向位置", "mm", geo["domain_mm"]["z_max"], read.points["exithi"][2]*1e3)
    add("电压参考线起点", "mm", physics["port_start_mm"][2], read.points["gaplo"][2]*1e3)
    add("电压参考线终点", "mm", physics["port_end_mm"][2], read.points["gaphi"][2]*1e3)
    peak_t = physics["pulse_ns"]["Trise"] + physics["pulse_ns"]["Thold"]*.5
    add("电压目标幅值", "V", physics["requested_V"], read.function("vrequest", peak_t*1e-9))
    add("目标电压上升时间", "ns", physics["pulse_ns"]["Trise"], rise_ns("pulsen"))
    add("静磁场 Bz", "T", physics["magnetic_T"][2], read.function("bzref", 0., 0., 0.))
    add("发射场阈值", "V/m", physics["emission"]["threshold_V_m"], float(read.one("EMISSION")[3]))
    add("发射残余场", "V/m", physics["emission"]["residual_V_m"], float(read.one("EMISSION")[5]))
    add("发射形成时间", "ns", physics["emission"]["rise_ns"], rise_ns("pfrac"))
    add("仿真时长", "ns", physics["duration_ns"], float(read.one("DURATION")[1])*1e9)
    return rows


def _verify(deck, parts, geo, physics, setup):
    read = Reader(deck)
    identity = setup["identity"]
    text = deck.decode("ascii").splitlines()
    for field, key in (("CST", "source"), ("Evaluated parameter", "parameters")):
        prefix = "! " + field + " SHA256 "
        require([s for s in text if s.startswith(prefix)] == [prefix+identity[key]], "源工程或参数摘要不符")
    expected = ["FIELD_INTEGRAL E.DL gapline SUFFIX gapvolts",
                "FIELD_INTEGRAL E.DL gapref SUFFIX refvolts",
                "FIELD_INTEGRAL J_DRIVER.DA gapline SUFFIX driveamps",
                "FIELD_POWER E.J_DRIVER.DV gapline SUFFIX sourcework",
                "FIELD_POWER S.DA exitarea SUFFIX netflux",
                "EMITTED emitter ELECTRON CURRENT SUFFIX emitamps",
                "FIELD E1 rfout SUFFIX oute1", "FIELD E2 rfout SUFFIX oute2"]
    expected.extend(f"FIELD E{axis} pr{k} SUFFIX probe{k}e{axis}"
                    for k, probe in enumerate(setup["probes"]) if probe["status"] == "field"
                    for axis in (1, 2, 3))
    check_commands(read, parts, physics, setup, expected)
    directions = check_directions(read, setup["angles_from_history"])
    require(read.one("SYSTEM") == ["SYSTEM", "POLAR"] and read.cmds[-2:] == ["START", "STOP"],
            "缺少坐标系或结束语句")
    require({p.name for p in parts} == {k for k, v in read.objects.items() if v[0] == "VOLUME"},
            "实体集合不一致")
    actions = []
    for p in parts:
        read.shape(p)
        if p.material == "void":
            actions.append(f"VOID {p.name}")
        if p.material in ("pec", "copper"):
            actions.append(f"CONDUCTOR {p.name}" + (" MATERIAL cuwire" if p.material == "copper" else ""))
    require(actions == read.actions, "导体或真空布尔操作顺序改变")
    domain = geo["domain_mm"]
    z = domain["z_max"]
    wall = read.objects["entrywall"]
    z0, thickness = domain["z_min"], setup["zmin_wall"]["thickness_mm"]
    require(physics["zmin_boundary"] == "electric" and thickness > 0 and
            "CONDUCTOR entrywall" in actions and actions[-2:] == ["CONDUCTOR entrywall", "VOID absorb"],
            "入口电壁缺失或被后续操作覆盖")
    point_matches(read.points[wall[3]], (0., 0., z0-thickness), "入口电壁外侧")
    point_matches(read.points[wall[4]], (domain["radius"], 360., z0), "入口电壁内侧")
    close(read.axes["X3"][0], (z0-thickness)*1e-3, "入口电壁网格起点")
    close(read.axes["X3"][0]+read.axes["X3"][1][0], read.points["gaplo"][2], "电壁与间隙接触面")
    absorber = read.objects["absorb"]
    point_matches(read.points[absorber[3]], (0., 0., z), "吸收段入口")
    point_matches(read.points[absorber[4]], (domain["output_radius"], 360., z+setup["mesh"]["absorber_mm"]),
                  "吸收段外缘")
    face = geo["emitter"]
    r, (a, b) = face["radius_mm"], face["z_mm"]
    d = setup["emission_mask_inset_mm"]
    mask = read.objects["sideband"]
    require(0 < d < min(r, (b-a)/2) and "CONDUCTOR emitter" in actions, "发射掩膜越界或源体缺失")
    point_matches(read.points[mask[3]], (r-d, 0., a+d), "发射带下沿")
    point_matches(read.points[mask[4]], (r+d, 360., b-d), "发射带上沿")
    point_matches(read.points["exitlo"], (0., 0., z), "输出截面原点")
    point_matches(read.points["exithi"], (domain["output_radius"], 360., z), "输出截面外缘")
    read.one("AREA exitarea CONFORMAL exitlo exithi")
    point_matches(read.points["rfout"], (domain["output_radius"] * .5, 0., z), "出口横向场观测点")
    timer = read.one("TIMER reviewpic PERIODIC REAL")
    require(len(timer) == 7 and float(timer[4]) == 0, "复核帧时间设置有误")
    close(float(timer[5])*1e9, physics["duration_ns"], "复核帧结束时间")
    close(float(timer[6])*1e9, physics["duration_ns"]/24, "复核帧间隔")
    read.electrical(physics, setup)
    return {"kind": "generated_mcl_subset_readback", "sha256": sha(deck), "passed": True,
            "directions": directions, "program_checked": True, "zmin_face_checked": True,
            "input_comparison": input_comparison(read, parts, geo, physics),
            "commands": len(read.cmds), "volumes": len(parts), "material_operations": len(actions),
            "table_count": len(expected),
            "cells": read.grid(setup["mesh"]), "numeric_function_checks": read.evaluations,
            "magic_parser_invoked": False, "solver_started": False}


def verify(deck, parts, geo, physics, setup):
    """Reject malformed, additional or reordered commands before handing out a file."""
    try:
        return _verify(deck, parts, geo, physics, setup)
    except Unsupported:
        raise
    except (LookupError, SyntaxError, ValueError, ArithmeticError, TypeError, RecursionError) as exc:
        raise Unsupported(f"MCL 静态反读失败 · {exc}") from exc
