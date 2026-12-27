"""CST solids -> ordered, cylindrical MAGIC operations, in source units (mm, degree).

Profiles are admitted by magic_source, not guessed from variable names. Dimensions
are evaluated from the active history, including cuts that outlive their tools.
"""
import math
import re
from dataclasses import asdict, dataclass

from .magic_source import require, scalar, split_fields


@dataclass(frozen=True)
class Part:
    name: str
    steps: tuple
    material: str
    lo: tuple                  # radius, azimuth, z
    hi: tuple
    kind: str = "box"
    shape: tuple = ()          # parameterization documented in volume() and in the manifest

    def __post_init__(self):
        r, a, z = self.lo
        R, A, Z = self.hi
        require(0 <= r < R and 0 <= a < A <= 360 and z < Z and
                all(math.isfinite(x) and abs(x) < 1e5 for x in self.lo + self.hi + self.shape),
                f"{self.name} 的半径、角度或轴向范围异常")
        if self.kind == "slot":
            require(min(self.shape) == z and max(self.shape) < Z, "槽口的倾斜下沿穿过上沿")
        if self.kind == "cone":
            i, j, u, v = self.shape
            require(0 <= i < u and 0 <= j < v and min(i, j) == r and max(u, v) == R, "模式转换器内外壁相交")
        if self.kind == "round":
            f, n = self.shape
            require(0 < f < R and n*f < Z-z and n in (1, 2), "阴极圆角越界")
        if self.kind == "notch":
            tip, knee, ri = self.shape
            require(tip in (z, Z) and z < knee < Z and r < ri < R, "端部切口超出截面")

    def volume(self):
        """Continuous solid/cut volume, before Boolean overlap. No meshing."""
        r, a, z = self.lo
        R, A, Z = self.hi
        h = Z-z
        area = (R-r)*(R+r)
        v = area*h
        if self.kind == "slot":
            # Lower z is linear in r. Integrate 2*r*(Z-zlower(r)) dr.
            u, w = self.shape
            v = area*(Z-u) - (w-u)*(R-r)*(r + 2*(R-r)/3)
        elif self.kind == "notch":
            tip, knee, ri = self.shape
            v -= abs(tip-knee)*((ri*ri+ri*r+r*r)/3 - r*r)
        elif self.kind == "cone":
            i, j, u, w = self.shape
            v = (u*u+u*w+w*w-i*i-i*j-j*j)*h/3
        elif self.kind == "round":
            f, n = self.shape
            v -= n*(R*R*f - ((R-f)**2*f + (R-f)*math.pi*f*f/2 + 2*f**3/3))
        else:
            require(self.kind == "box", "无可用的几何转换")
        require(v > 0, f"{self.name} 体积非正")
        return math.pi*v*(A-a)/360

    def data(self):
        return dict(asdict(self), primitive_mm3=self.volume())


def polygon(m, i):
    pts = []
    for line in m.history[i]["code"]:
        match = re.fullmatch(r"\s*\.(?:Point|LineTo)\s+(.+?)\s*", line, re.I)
        if match:
            fields = split_fields(match[1])
            require(len(fields) == 2, f"步骤 {i} 的旋转截面坐标异常")
            pts.append(tuple(scalar(x, m.values, f"截面 {i}") for x in fields))
    require(len(pts) >= 3 and all(x >= 0 for x, _ in pts), f"步骤 {i} 的旋转截面无效")
    return pts[:-1] if pts[0] == pts[-1] else pts


def angles(m, i, j):
    start = m.field(i, "StartAngle")
    width = m.field(i, "Angle")
    step = m.numbers(j, "Angle", 3)[2] % 360
    n = m.field(j, "Repetitions")
    require(n.is_integer() and 1 <= n <= 64 and 0 < width < step, f"步骤 {i} 角度或复制数不合法")
    count = round(360/step)
    require(count in (int(n), int(n)+1) and math.isclose(step*count, 360), "旋转阵列没有闭合")
    # Repetitions may include a final copy coincident with the original.
    for k in range(count):
        a = (start + step*k) % 360
        b = a + width
        yield a, min(b, 360.)
        if b > 360:
            yield 0., b-360.


def converter(m, i, material):
    """Split the closed meridian at every horizontal ledge. No linear fit to a curved contour."""
    points = polygon(m, i)
    require(m.field(i, "Angle") == 360 and len(points) == 6, "模式转换器轮廓变化")
    levels = sorted({z for _, z in points})
    require(len(levels) == 3 and levels[0] == points[0][1], "模式转换器端部位置异常")
    for k, (lo, hi) in enumerate(zip(levels, levels[1:])):
        edges = []
        for (x, y), (u, v) in zip(points, points[1:]+points[:1]):
            if min(y, v) < (lo+hi)/2 < max(y, v):
                edges.append(tuple(x if z == y else u if z == v else x + (u-x)*(z-y)/(v-y)
                                   for z in (lo, hi)))
        require(len(edges) == 2, "模式转换器截面多连通，无法可靠旋转")
        inner, outer = sorted(edges)
        yield Part(("taper", "lip")[k], (i,), material, (min(inner), 0., lo), (max(outer), 360., hi),
                   "cone", inner+outer)


def cylinder(m, i, name, material="pec", blend=None):
    r, R = (m.field(i, k) for k in ("InnerRadius", "OuterRadius"))
    z, Z = sorted(m.numbers(i, "Zrange", 2))
    if blend:
        step, n = blend
        return Part(name, (i, step), material, (r, 0., z), (R, 360., Z),
                    "round", (m.field(step, "Solid.BlendEdge"), n))
    return Part(name, (i,), material, (r, 0., z), (R, 360., Z))


def array(m, i, j, name, material, *more):
    points = polygon(m, i)
    radii, zs = zip(*points)
    r, R, z, Z = min(radii), max(radii), min(zs), max(zs)
    kind, shape = "box", ()
    require(len(points) == 4 and len(set(radii)) == 2, f"{name} 截面不符合约定")
    if m.family == "a8" and i == 7:
        require(points[0][0] == r and points[3][0] == R and points[1][1] == points[2][1] == Z,
                "槽口轮廓翻转")
        kind, shape = "slot", (points[0][1], points[3][1])
    else:
        require(len(set(zs)) == 2, f"{name} 应为矩形截面")
    for k, (a, A) in enumerate(angles(m, i, j)):
        yield Part(f"{name}{k:02}", (i, j)+more, material, (r, a, z), (R, A, Z), kind, shape)


def notches(m):
    # Ex and its mirror are deleted *after* insert into the air solid. In a PEC background
    # the two missing vacuum wedges remain conducting. Do not refill the entire end in vacuum.
    (R, z), (ri, _), (r, knee), (_, bottom), _ = polygon(m, 114)
    h = 2*m.numbers(117, "Center", 3)[2]
    require(bottom < knee < z, "切口深度不合法")
    for k, (a, A) in enumerate(angles(m, 114, 116)):
        yield Part(f"lower{k:02}", (114, 115, 116, 118, 143), "pec",
                   (r, a, bottom), (R, A, z), "notch", (z, knee, ri))
        yield Part(f"upper{k:02}", (114, 115, 116, 117, 119, 132), "pec",
                   (r, a, h-z), (R, A, h-bottom), "notch", (h-z, h-knee, ri))


def a8(m):
    yield cylinder(m, 31, "airbody", "void")
    yield cylinder(m, 145, "airguide", "void")
    yield from array(m, 10, 12, "secwall", "pec")
    yield from array(m, 11, 14, "secair", "void", 15)
    yield cylinder(m, 3, "block")
    yield cylinder(m, 9, "shell")
    yield cylinder(m, 13, "endplate")
    yield from array(m, 4, 5, "cav", "void", 6, 16)
    yield from array(m, 7, 8, "slot", "void", 20)
    yield from notches(m)
    yield cylinder(m, 136, "coax")
    yield cylinder(m, 134, "aircoax", "void")
    yield cylinder(m, 146, "guide")
    yield from converter(m, 144, "pec")
    # Insert #68 used a straight cylinder. Blend #131 only changed the metal solid.
    yield cylinder(m, 27, "feedcut")
    yield cylinder(m, 27, "feed", blend=(131, 1))
    yield cylinder(m, 28, "rod")
    yield cylinder(m, 29, "rodend")
    yield cylinder(m, 30, "cap", blend=(129, 2))
    yield cylinder(m, 124, "emitter")


def ctx12(m):
    yield cylinder(m, 24, "airbody", "void")
    yield cylinder(m, 7, "block", "copper")
    yield from array(m, 3, 4, "cav", "void", 8)
    yield from array(m, 5, 6, "slot", "void", 9)
    yield cylinder(m, 10, "channel1", "copper")
    yield cylinder(m, 11, "channel2", "copper")
    yield from array(m, 12, 13, "plug", "copper")
    yield cylinder(m, 14, "coax", "copper")
    yield cylinder(m, 15, "guide", "copper")
    yield from converter(m, 16, "copper")
    yield cylinder(m, 17, "inlet", "copper")
    yield cylinder(m, 19, "rod")
    yield cylinder(m, 20, "feed")
    yield cylinder(m, 21, "cap")
    yield cylinder(m, 22, "emitter")


def a8_volumes(parts):
    """Volumes of the nine CST *objects*, accounting for known unions and cuts.
    Vacuum objects may overlap subsequently created solids. Never sum these values
    as a physical volume. The profile checks below bound the overlap formulas.
    """
    def vol(*keys):
        return sum(p.volume() for p in parts if p.name.startswith(keys))

    s = {p.name: p for p in parts}
    r, R = s["shell"].lo[0], s["shell"].hi[0]
    h0 = s["shell"].hi[2] - s["coax"].lo[2]
    h1 = s["secwall00"].hi[2] - s["secwall00"].lo[2]
    sector_angle = sum(p.hi[1]-p.lo[1] for p in parts if p.name.startswith("secwall"))
    radial_area = math.pi*(R-r)*(R+r)
    base = vol("block", "shell", "endplate") - vol("slot", "cav")
    sector = vol("secwall") - vol("secair") - radial_area*h1*sector_angle/360
    coax = vol("coax") - vol("aircoax") - radial_area*h0
    return {
        "anode_block": base + sector + coax + vol("guide", "taper", "lip", "emitter"),
        "sector_air": vol("secair"), "cathode": s["feed"].volume(),
        "sup": s["rod"].volume(), "sup_2": s["rodend"].volume(), "cathode_cap": vol("cap"),
        "air": vol("airbody") - base - vol("feedcut", "lower", "upper"),
        "V3": vol("aircoax"), "V4": vol("airguide"),
    }


def assembly(m, physics):
    require(m.family in ("a8", "ctx12"), "未登记的几何族")
    is_a8 = m.family == "a8"
    parts = list(a8(m) if is_a8 else ctx12(m))
    s = {p.name: p for p in parts}
    require(len(s) == len(parts), "实体名称冲突")
    block, rod, emitter = s["block"], s["rod"], s["emitter"]
    air, guide, slot = s["airbody"], s["guide"], s["slot00"]
    start = physics["port_start_mm"][2]
    end = physics["port_end_mm"][2]
    rmax, zout = max(p.hi[0] for p in parts), guide.hi[2]
    require(air.lo[2] == start and end == rod.lo[2] and (not is_a8 or end == s["feed"].lo[2]),
            "离散端口端点没有落在入口面及馈入导体上")
    require(all(start <= p.lo[2] < p.hi[2] <= zout for p in parts), "存在超出端口范围的结构")
    require(rod.hi[0] < emitter.hi[0] < block.lo[0] and
            block.lo[2] <= emitter.lo[2] < emitter.hi[2] <= block.hi[2] and
            s["feed"].hi[2] < emitter.lo[2] and s["cap"].lo[2] > emitter.hi[2],
            "发射面、阳极或支撑杆的相对位置已改变，不能确认源面")
    require(rod.hi[2] == s["cap"].lo[2] and max(s["feed"].hi[0], s["cap"].hi[0]) < block.lo[0],
            "阴极端部可能与阳极短接或断开")
    require(s["coax"].hi[2] == s["taper"].lo[2] and s["lip"].hi[2] < zout and
            max(s["taper"].hi[0], s["lip"].hi[0]) < guide.lo[0], "模式转换器或出口存在干涉")
    require(s["cav00"].hi[0] == slot.lo[0] and slot.lo[2] >= block.lo[2], "耦合槽不在已核实的壳体内")
    if is_a8:
        shell, sec = s["shell"], s["secwall00"]
        require(air.hi[2] >= shell.hi[2] and start < sec.lo[2] < sec.hi[2] == s["coax"].lo[2]
                < shell.hi[2] <= s["coax"].hi[2] and shell.hi[0] < guide.lo[0] and
                shell.hi[2] > s["endplate"].lo[2] > max(s["cap"].hi[2], s["upper00"].hi[2]) and
                slot.hi[2] <= shell.hi[2] and s["lower00"].lo[2] > s["feed"].hi[2] and
                s["upper00"].hi[2] < s["cap"].lo[2] and
                s["lower00"].lo[0] > rod.hi[0] and s["secair00"].lo[2] < sec.hi[2],
                "A8 端部、扇区或槽口拓扑变化，无法核实布尔运算")
        require(s["aircoax"].hi[0] == guide.lo[0] and s["aircoax"].lo[0] == shell.hi[0] and
                s["airguide"].lo[2] == s["coax"].hi[2], "同轴和输出波导间不连续")
    else:
        require(slot.hi[2] <= block.hi[2] and s["coax"].hi[0] < guide.lo[0] and
                s["channel1"].hi[0] <= rmax and s["channel2"].hi[0] <= rmax and
                m.values["slot_z1"] < m.values["slot_z2"] and m.values["mode_converter_h"] > m.values["trik"],
                "CTX12 槽口、端部或同轴结构非法")
    details = {
        "domain_mm": {"radius": rmax, "z_min": start, "z_max": zout, "output_radius": guide.lo[0]},
        "emitter": {"radius_mm": emitter.hi[0], "z_mm": [emitter.lo[2], emitter.hi[2]],
                    "surface_mm2": 2*math.pi*emitter.hi[0]*(emitter.hi[2]-emitter.lo[2]),
                    "source": physics["emission"]["face"], "shape": "cylinder_side_only"},
        "meridian_mm": polygon(m, 144 if is_a8 else 16),
        "copies": {k: round(sum(p.hi[1]-p.lo[1] for p in parts if p.name.startswith(k)) /
                            m.field(idx, "Angle")) for k, idx in (
            (("cav", 4), ("slot", 7), ("secair", 11), ("lower", 114), ("upper", 114)) if is_a8
            else (("cav", 3), ("slot", 5), ("plug", 12)))},
    }
    if is_a8:
        details["cst_object_volumes_mm3"] = a8_volumes(parts)
    return parts, details
