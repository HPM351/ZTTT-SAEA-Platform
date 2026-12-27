"""把 CST 建模历史树变成 LLM 读得懂的管型描述（不靠任何归档数据，只靠几何本身和知识库里的常识）。

做法：
  1. 把历史树里的每个实体表示成 (r, φ, z) 空间里的区域：圆柱、旋转体（r–z 轮廓绕 z 轴转一个角度）、
     复制旋转、复制平移、布尔减。参数表达式按本次任务的取值算成数值。
  2. 采样显式真空体，在腔中心和叶片中心画 r–z 剖面图。局部截面不能判定整管输出方式。
  3. 用《磁控管设计手册》的工作线与叶缝比作参考，提示反演歧义，不将其用作本征频率。
  4. 区分建模历史、按名称推测的部件功能及理想圆柱近似的阈值。

用法:
    .venv/Scripts/python.exe tools/tube_describe.py [工程路径] [--no-policy]
"""
import argparse
import ast
import errno
import json
import mmap
import operator
import math
import os
import re
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


# ---------- 历史树读取与表达式 ----------

# .cst 文件本身是个压缩包（12-21 在 CST 2024 写的三份工程上查实）：本地文件头和 zip 一样，只是签名里的 PK 换成了 DE、
# 日期后面多 4 个字节。工程文件夹（.cst 旁边同名的那个）是 CST 打开工程时才生成的，只拷了 .cst 的机器上没有它，
# 这时就从包里取。只按本地文件头逐个找，不靠包尾的目录（CST 把那里的签名也换了）
PACKED_SIGNATURE = b"DE\x03\x04"
PACKED_HEADER = struct.Struct("<HHHHHIIIIHH")     # 版本、标志、方法、时间、日期、多出的 4 字节、CRC、压缩后、原始大小、名长、扩展长
PROJECT_FILES = ("Model/Parameters.json", "Model/3D/ModelHistory.json")


def _packed_entries(path, wanted, *, verified_limit=None, binary=False):
    """从 .cst 包里取出 wanted 里的条目 {相对路径: 文本}。打不开、解不出都不抛，返回取到的那些。"""
    out = {}
    if not wanted:
        return out
    try:
        with open(path, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
            size, pos = len(data), data.find(PACKED_SIGNATURE)
            while 0 <= pos <= size - 4 - PACKED_HEADER.size:
                _ver, _flags, method, _mt, _md, _extra, _crc, csize, _usize, nlen, xlen = PACKED_HEADER.unpack(
                    data[pos + 4:pos + 4 + PACKED_HEADER.size])
                head = pos + 4 + PACKED_HEADER.size
                name = data[head:head + nlen].decode("utf-8", "replace").replace("\\", "/")
                start = head + nlen + xlen
                if verified_limit is not None and name in wanted:
                    # Engineering export needs an unambiguous, intact pair of entries.
                    if (name in out or method not in (0, 8) or start+csize > size or _flags & 1
                            or not 0 < _usize <= verified_limit or not 0 < csize <= verified_limit):
                        return {}
                    try:
                        body = data[start:start+csize]
                        if method == 8:
                            d = zlib.decompressobj(-15)
                            body = d.decompress(body, _usize+1)
                            if not d.eof or d.unused_data:
                                return {}
                        if len(body) != _usize or zlib.crc32(body) != _crc:
                            return {}
                        out[name] = body if binary else body.decode("utf-8-sig")
                    except (zlib.error, UnicodeDecodeError):
                        return {}
                elif 0 < nlen < 512 and csize > 0 and start + csize <= size and name in wanted and name not in out:
                    try:
                        body = data[start:start + csize]
                        decoded = zlib.decompress(body, -15) if method == 8 else body
                        out[name] = decoded if binary else decoded.decode("utf-8-sig")
                    except (zlib.error, UnicodeDecodeError):
                        pass
                pos = data.find(PACKED_SIGNATURE, pos + 4)     # 不按压缩后的大小跳：压缩数据里碰巧出现的签名不该让后面错位
    except (OSError, ValueError):
        return out
    return out


def _project_texts(project_path, names, *, partial=False):
    """副本优先读取 .cst 内成套的参数和建模树，直接运行优先读取可编辑的工程目录。"""
    from .job_files import prefer_packed_model
    if prefer_packed_model(project_path):
        source = _packed_entries(project_path, PROJECT_FILES)
        if source:
            if not partial and not all(key in source for key in names):
                raise ValueError("工程包内参数表或建模历史不完整，跳过自动结构推断")
            return source
    folder = Path(project_path)
    if not (folder / "Model").is_dir():
        folder = folder.with_suffix("")
    paths = {name: folder / name for name in names}
    texts = {}
    for name, path in paths.items():
        try:
            texts[name] = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            texts[name] = None
    packed = _packed_entries(project_path, [name for name, text in texts.items() if text is None])
    for name, text in texts.items():
        if text is None:
            if name not in packed:
                if partial:
                    continue
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(paths[name]))
            texts[name] = packed[name]
    return texts


def read_project(project_path):
    texts = _project_texts(project_path, PROJECT_FILES)
    return (json.loads(texts[PROJECT_FILES[0]])["parameters"],
            json.loads(texts[PROJECT_FILES[1]])["history"])


def parameter_values(parameters, policy):
    values = {}
    for p in parameters:
        try:
            values[str(p.get("name"))] = float(p.get("value"))
        except (TypeError, ValueError):
            continue
    if policy is not None:
        values.update({k: float(v) for k, v in policy.physical(policy.anchor).items()})
        values.update({k: float(v) for k, v in policy.fixed.items()})
    return values


def split_fields(text):
    """把 'a', 'b', 3 这种按逗号拆开，引号内的逗号不拆。"""
    return [s.strip().strip('"') for s in re.findall(r'"[^"]*"|[^,\s][^,]*', text)]


def parse_block(code):
    """With X ... End With → (X, {键: [值...]})；返回 None 表示不是这种块。"""
    head = re.match(r"\s*With\s+(\w+)", code[0]) if code else None
    if not head:
        return None
    fields = {}
    for line in code[1:]:
        m = re.match(r"\s*\.(\w+)\s*(.*)$", line)
        if not m or m.group(1) in ("End",):
            continue
        fields.setdefault(m.group(1), []).extend(split_fields(m.group(2)))
    return head.group(1), fields


def fmt(value):
    if isinstance(value, str):
        return value
    if value is None or not math.isfinite(value):
        return "未知"
    if value == round(value):
        return str(int(round(value)))
    return f"{value:.12g}"


_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.Pow: math.pow}


def ev(expression, values):
    """只求工程参数、实常数、括号及普通算术组成的有限实数表达式。"""
    def evaluate(node):
        if isinstance(node, ast.Name):
            return float(values[node.id])
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            return (-1 if isinstance(node.op, ast.USub) else 1) * evaluate(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            return _BINARY[type(node.op)](evaluate(node.left), evaluate(node.right))
        raise ValueError("未支持的参数表达式")

    try:
        source = str(expression).strip().replace("^", "**")
        if len(source) > 2048:
            return None
        value = evaluate(ast.parse(source, mode="eval").body)
        return value if math.isfinite(value) else None
    except (SyntaxError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        return None


FULL = 360.0


# ---------- 几何区域 ----------

def norm(a):
    return a % FULL


def angle_in(phi, a0, a1):
    return (norm(phi - a0) <= a1 - a0 + 1e-9) or (a1 - a0 >= FULL - 1e-9)


def in_polygon(r, z, poly):
    inside = False
    n = len(poly)
    for i in range(n):
        r1, z1 = poly[i]
        r2, z2 = poly[(i + 1) % n]
        if (z1 > z) != (z2 > z):
            if r < (r2 - r1) * (z - z1) / (z2 - z1 + 1e-300) + r1:
                inside = not inside
    return inside


class Cell:
    def __init__(self, kind, poly=None, a0=0.0, a1=FULL, ri=None, ro=None, z0=None, z1=None, box=None, expr=None):
        self.kind, self.poly, self.a0, self.a1 = kind, poly, a0, a1
        self.ri, self.ro, self.z0, self.z1, self.box = ri, ro, z0, z1, box
        self.expr = expr or {}       # 尺寸的原始表达式，用来说明哪个部件跟着哪个参数变

    def contains(self, r, phi, z, x, y):
        if self.kind == "cyl":
            return self.ri - 1e-9 <= r <= self.ro + 1e-9 and self.z0 - 1e-9 <= z <= self.z1 + 1e-9
        if self.kind == "sector":
            return angle_in(phi, self.a0, self.a1) and in_polygon(r, z, self.poly)
        if self.kind == "box":
            return all(self.box[2 * i] - 1e-9 <= v <= self.box[2 * i + 1] + 1e-9 for i, v in enumerate((x, y, z)))
        return False

    def extent(self):
        """(r 最小, r 最大, z 最小, z 最大)"""
        if self.kind == "box":
            x0, x1, y0, y1, z0, z1 = self.box
            return (math.hypot(max(0, x0, -x1), max(0, y0, -y1)),
                    math.hypot(max(abs(x0), abs(x1)), max(abs(y0), abs(y1))), z0, z1)
        if self.kind == "sector":
            if not self.poly:
                return None                  # 轮廓点没求出来的旋转体（C_260515 的 solid5 这类）
            rs = [p[0] for p in self.poly]
            zs = [p[1] for p in self.poly]
            return min(rs), max(rs), min(zs), max(zs)
        return self.ri, self.ro, self.z0, self.z1


class Solid:
    def __init__(self, name, component, material, cells):
        self.name, self.component, self.material, self.cells = name, component, material, cells
        self.rotations = [0.0]      # 绕 z 轴复制的角度偏移
        self.shifts = [(0.0, 0.0, 0.0)]   # 平移复制的位移
        self.excluded = []          # 被减掉的实体
        self.consumed = False       # 作为工具被减掉后，CST 里它不再是独立实体

    def contains(self, r, phi, z):
        x, y = r * math.cos(math.radians(phi)), r * math.sin(math.radians(phi))
        for rot in self.rotations:
            # 把采样点逆变换回原始实体坐标。只修正 φ 会漏掉依赖 x、y 的长方体。
            cs, sn = math.cos(math.radians(rot)), math.sin(math.radians(rot))
            for dx, dy, dz in self.shifts:
                xx, yy, zz = x - dx, y - dy, z - dz
                xx, yy = cs * xx + sn * yy, cs * yy - sn * xx
                rr = math.hypot(xx, yy)
                pp = math.degrees(math.atan2(yy, xx))
                if (any(c.contains(rr, pp, zz, xx, yy) for c in self.cells)
                        and not any(s.contains(rr, pp, zz) for s in self.excluded)):
                    return True
        return False

    def extent(self):
        xs = [e for e in (c.extent() for c in self.cells) if e is not None]
        if not xs:
            return None                   # 建模历史里没解析出几何单元的实体（C_260515 的 solid5 这类），调用方要能处理
        r0 = min(x[0] for x in xs); r1 = max(x[1] for x in xs)
        z0 = min(x[2] for x in xs) + min(s[2] for s in self.shifts)
        z1 = max(x[3] for x in xs) + max(s[2] for s in self.shifts)
        return r0, r1, z0, z1

    def angle_span(self):
        """角向：单份的张角与起始角，以及份数"""
        a0 = min(c.a0 for c in self.cells if c.kind == "sector") if any(c.kind == "sector" for c in self.cells) else 0.0
        a1 = max(c.a1 for c in self.cells if c.kind == "sector") if any(c.kind == "sector" for c in self.cells) else FULL
        return a0, a1, len(self.rotations)


def build_model(history, values):
    solids, order = {}, []
    for item in history:
        code = [str(line).rstrip() for line in (item.get("code") or []) if str(line).strip()]
        if not code:
            continue
        parsed = parse_block(code)
        if parsed:
            block, f = parsed
            name = f"{f.get('Component', [''])[0]}:{f.get('Name', ['?'])[0]}" if f.get("Component") else f.get("Name", ["?"])[0]
            material = f.get("Material", [""])[0]
            if block == "Cylinder":
                if (f.get("Axis", ["z"])[0].casefold() != "z"
                        or any(ev(f.get(key, ["0"])[0], values) != 0 for key in ("Xcenter", "Ycenter"))):
                    raise ValueError(f"{name} 未识别为以 z 轴为中心的圆柱")
                ri, ro = ev(f["InnerRadius"][0], values), ev(f["OuterRadius"][0], values)
                ends = [ev(v, values) for v in f["Zrange"]]
                if (None in (ri, ro, *ends) or len(ends) != 2 or not 0 <= ri < ro or ends[0] == ends[1]):
                    raise ValueError(f"{name} 的圆柱半径或高度无法确认")
                cells = [Cell("cyl", ri=ri, ro=ro, z0=min(ends), z1=max(ends),
                              expr={"内半径": f["InnerRadius"][0], "外半径": f["OuterRadius"][0],
                                    "z 起点": f["Zrange"][0], "z 终点": f["Zrange"][1]})]
                solids[name] = Solid(name, f.get("Component", [""])[0], material, cells); order.append(name)
            elif block == "Brick":
                box = []
                for key in ("Xrange", "Yrange", "Zrange"):
                    bounds = [ev(v, values) for v in f[key]]
                    if len(bounds) != 2 or None in bounds:
                        raise ValueError(f"{name} 的长方体边界无法确认")
                    box += sorted(bounds)
                cells = [Cell("box", box=box, expr={"x 范围": " ".join(f["Xrange"]), "y 范围": " ".join(f["Yrange"]), "z 范围": " ".join(f["Zrange"])})]
                solids[name] = Solid(name, f.get("Component", [""])[0], material, cells); order.append(name)
            elif block == "Rotate":
                for key, axis in (("Origin", (0, 0, 0)), ("Rvector", (1, 0, 0)), ("Zvector", (0, 0, 1))):
                    if key in f and tuple(ev(v, values) for v in f[key]) != axis:
                        raise ValueError(f"{name} 的旋转坐标系超出简化几何的适用范围")
                poly = []
                if "Point" in f:
                    if ("ArcTo" in f or ev(f.get("Height", ["0"])[0], values) != 0
                            or ev(f.get("RadiusRatio", ["1"])[0], values) != 1):
                        raise ValueError(f"{name} 需核实曲线、螺旋或变径轮廓")
                    points = f["Point"] + f.get("LineTo", [])
                    poly = [(ev(r, values), ev(z, values)) for r, z in zip(points[::2], points[1::2])]
                    if len(poly) < 3 or any(None in point for point in poly):
                        raise ValueError(f"{name} 的旋转轮廓无法确认")
                a0 = ev(f.get("StartAngle", ["0"])[0], values)
                sweep = ev(f.get("Angle", ["360"])[0], values)
                if a0 is None or not sweep:
                    raise ValueError(f"{name} 的旋转角无法确认")
                a0, a1 = sorted((a0, a0 + sweep))
                expr = {}
                for key in ("Point", "LineTo", "ArcTo"):
                    for i in range(0, len(f.get(key, [])) - 1, 2):
                        expr[f"{key}[{i // 2}] (r, z)"] = f"{f[key][i]} , {f[key][i + 1]}"
                expr["起始角"] = f.get("StartAngle", ["0"])[0]
                expr["张角"] = f.get("Angle", ["360"])[0]
                cells = [Cell("sector", poly=poly, a0=a0, a1=a1, expr=expr)]
                solids[name] = Solid(name, f.get("Component", [""])[0], material, cells); order.append(name)
            elif block == "Transform":
                target = solids.get(f.get("Name", [""])[0])
                if target is None:
                    continue
                kind = f.get("Transform", [""])[-1]
                reps = ev(f.get("Repetitions", ["0"])[0], values)
                if reps is None or not reps.is_integer() or reps < 0:
                    raise ValueError(f"{name} 的复制次数无法确认")
                reps = int(reps)
                copies = range(reps + 1) if f.get("MultipleObjects", ["True"])[0].casefold() == "true" else [reps]
                if kind == "Rotate":
                    angles = [ev(v, values) for v in f.get("Angle", [])]
                    center = [ev(v, values) for v in f.get("Center", ["0", "0", "0"])]
                    if (len(angles) != 3 or None in angles or any(angles[:2]) or center[:2] != [0, 0]
                            or any(dx or dy for dx, dy, dz in target.shifts)):
                        raise ValueError(f"{name} 未识别为沿 z 轴的旋转复制")
                    step = angles[2] % FULL
                    target.rotations = sorted({round(norm(rot + k * step), 6) % FULL
                                               for rot in target.rotations for k in copies})
                elif kind == "Translate":
                    vec = tuple(ev(v, values) for v in f.get("Vector", []))
                    if len(vec) != 3 or None in vec or any(vec[:2]):
                        raise ValueError(f"{name} 未识别为沿 z 轴平移")
                    target.shifts = sorted({(dx, dy, dz + k * vec[2]) for dx, dy, dz in target.shifts for k in copies})
                else:
                    raise ValueError(f"{name} 的变换 {kind} 暂不支持")
        else:
            deleted = re.match(r'\s*Solid\.Delete\s+"([^"]+)"', code[0])
            if deleted:
                solids.pop(deleted[1], None)
                continue
            moved = re.match(r'\s*Solid\.ChangeComponent\s+"([^"]+)"\s*,\s*"([^"]+)"', code[0])
            if moved and moved[1] in solids:
                solid = solids.pop(moved[1])
                solid.component = moved[2]
                solid.name = f"{moved[2]}:{moved[1].split(':')[-1]}"
                solids[solid.name] = solid
                order.append(solid.name)
                continue
            m = re.match(r'\s*Solid\.(Subtract|Add|Insert|Intersect)\s+"([^"]+)"\s*,\s*"([^"]+)"', code[0])
            if m and m.group(2) in solids and m.group(3) in solids:
                op, a, b = m.group(1), m.group(2), m.group(3)
                if op == "Subtract":
                    solids[a].excluded.append(solids[b])
                    solids[b].consumed = True
                elif op == "Add" and all(s.rotations == [0] and s.shifts == [(0, 0, 0)] and not s.excluded
                                         for s in (solids[a], solids[b])):
                    solids[a].cells += solids[b].cells
                    solids[b].consumed = True
                else:
                    raise ValueError(f"{a} 的布尔操作 {op} 暂不支持")
    return solids, [name for name in dict.fromkeys(order) if name in solids]


# ---------- 空间采样 ----------

class Model:
    def __init__(self, solids):
        self.solids = solids
        live = [s for s in solids.values() if not s.consumed]
        self.vac = [s for s in live if s.material.lower().startswith("vac")]
        self.metal = [s for s in live if not s.material.lower().startswith("vac")]
        extents = [e for e in (s.extent() for s in live) if e is not None]
        self.rmax = max(e[1] for e in extents)
        self.zmin, self.zmax = min(e[2] for e in extents), max(e[3] for e in extents)

    def is_vacuum(self, r, phi, z):
        if not any(s.contains(r, phi, z) for s in self.vac):
            return False
        return not any(s.contains(r, phi, z) for s in self.metal)

    def intervals(self, fixed, axis, lo, hi, step):
        """沿某个轴扫描，返回真空区间的列表 [(a, b)]。fixed 是 (r, phi, z) 里另外两个量的字典。"""
        out, start = [], None
        n = int(math.floor((hi - lo) / step)) + 1
        for i in range(n):
            v = lo + i * step
            point = dict(fixed); point[axis] = v
            if self.is_vacuum(point["r"], point["phi"], point["z"]):
                if start is None:
                    start = v
            elif start is not None:
                out.append((start, v - step)); start = None
        if start is not None:
            out.append((start, lo + (n - 1) * step))
        return [(a, b) for a, b in out if b - a > step * 0.5]

    def next_metal_radius(self, phi, z, r0):
        r = r0
        while r < self.rmax + 1e-9 and self.is_vacuum(r, phi, z):
            r += 0.25
        return None if r > self.rmax else r

    def map(self, phi, cols=34, label=""):
        """r–z 剖面图（过给定 φ），# 未识别为真空，. 显式真空。"""
        dr = self.rmax / cols
        dz = dr * 2.2
        rows = int((self.zmax - self.zmin) / dz) + 1
        lines = [f"[{label}] r–z 剖面（φ={phi:g}°），列=半径 0–{fmt(self.rmax)} mm（每格 {dr:.1f} mm），行=z 从 {fmt(self.zmax)} 到 {fmt(self.zmin)}（每格 {dz:.1f} mm）；"
                 "# 未识别为真空  . 显式真空"]
        header = " " * 7 + "".join(str(int(round((i * dr) / 10)) if (i * dr) % 10 < dr else " ")[:1] for i in range(cols))
        lines.append(header + "   <- 半径/10 mm")
        for j in range(rows):
            z = self.zmax - j * dz
            row = "".join("." if self.is_vacuum(i * dr + dr / 2, phi, z) else "#" for i in range(cols))
            lines.append(f"z{z:6.0f} {row}")
        return lines


# ---------- 结构识别 ----------

def find(solids, *keywords):
    return [s for s in solids.values() if not s.consumed and not s.material.lower().startswith("vac")
            and any(_part_matches(s, k) for k in keywords)]


def _part_matches(s, key):
    return re.search(rf"(?<![a-z]){re.escape(key)}(?![a-z])", s.name.split(":")[-1].lower()) is not None


def _rectangular_profile(poly):
    """完整轴向矩形才可将旋转体视作等半径圆柱。"""
    points = set(poly)
    return (len(points) == 4 and len({r for r, z in points}) == len({z for r, z in points}) == 2
            and all(r == rr or z == zz for (r, z), (rr, zz) in zip(poly, poly[1:] + poly[:1])))


def _outer_radius_expr(s):
    if len(s.cells) != 1 or s.excluded:
        return None
    c = s.cells[0]
    if c.kind == "cyl":
        return c.expr.get("外半径")
    if c.kind == "sector" and c.a1 - c.a0 == FULL and _rectangular_profile(c.poly):
        expressions = [value for key, value in c.expr.items() if "(r, z)" in key]
        return next((expr.split(",")[0].strip() for (r, z), expr in zip(c.poly, expressions)
                     if r == c.extent()[1]), None)
    return None


def _cavity_pair(solids):
    """只识别从圆筒内壁向外、沿整周等角重复的扇形切口。多个候选时不猜腔数。"""
    candidates = []
    for block in solids.values():
        if (block.consumed or block.material.lower().startswith("vac") or len(block.cells) != 1
                or block.cells[0].kind != "cyl" or block.shifts != [(0, 0, 0)]):
            continue
        ri, ro, z0, z1 = block.extent()
        for cut in block.excluded:
            n = len(cut.rotations)
            if (n < 3 or len(cut.cells) != 1 or cut.cells[0].kind != "sector" or not cut.cells[0].poly
                    or cut.shifts != [(0, 0, 0)] or cut.excluded):
                continue
            if any(abs(angle - cut.rotations[0] - i * FULL / n) > 2e-6 for i, angle in enumerate(cut.rotations)):
                continue
            c0, c1, cz0, cz1 = cut.extent()
            a0, a1, _ = cut.angle_span()
            if (0 < ri < ro and c0 <= ri < c1 and max(z0, cz0) < min(z1, cz1)
                    and 0 < a1 - a0 < FULL / n):
                candidates.append((block, cut))
    return candidates[0] if len(candidates) == 1 else (None, None)


def describe_shape(s):
    box = s.extent()
    if box is None:
        return "无法从建模历史算出尺寸（没有解析出几何单元）"
    r0, r1, z0, z1 = box
    a0, a1, n = s.angle_span()
    shape = []
    for c in s.cells:
        if c.kind == "cyl":
            shape.append("实心圆柱" if (c.ri or 0) < 1e-9 and c.ro > 0 else f"圆筒（内 {fmt(c.ri)}、外 {fmt(c.ro)}）")
        elif c.kind == "sector":
            if not c.poly:
                continue
            rs = [p[0] for p in c.poly]; zs = [p[1] for p in c.poly]
            rect = _rectangular_profile(c.poly)
            shape.append((f"矩形轮廓旋转体（r {fmt(min(rs))}–{fmt(max(rs))}，z {fmt(min(zs))}–{fmt(max(zs))}，张角 {fmt(c.a1 - c.a0)}°）" if rect else
                          f"旋转体（轮廓 r–z: " + " → ".join(f"({fmt(a)},{fmt(b)})" for a, b in c.poly) + f"，张角 {fmt(c.a1 - c.a0)}°）"))
        elif c.kind == "box":
            shape.append("长方体")
    text = "，".join(dict.fromkeys(shape))
    if n > 1:
        text += f"，绕 z 轴共 {n} 份，旋转偏移 " + "、".join(fmt(rot) for rot in s.rotations) + "°"
    if len(s.shifts) > 1:
        text += "，轴向偏移 " + "、".join(fmt(dz) for _, _, dz in s.shifts)
    text += f"；轴向 z {fmt(z0)}–{fmt(z1)}，最大半径 {fmt(r1)}"
    if s.excluded:
        text += "；挖去 " + "、".join(e.name.split(":")[-1] + (f"（{len(e.rotations)} 份）" if len(e.rotations) > 1 else "") for e in s.excluded)
    return text


_UNIT_KEYS = {"geometry": "geometry", "frequency": "frequency", "voltage": "voltage", "angle": "angle",
              "magneticfluxdensity": "magneticfluxdensity", "bfield": "magneticfluxdensity",
              "magneticinduction": "magneticfluxdensity"}


def project_units(history):
    """只认 Units 块或 Units. 前缀，避免把端口电压值或磁场向量当成单位。"""
    units = {}
    for item in history:
        if not isinstance(item, dict):
            continue
        with_units = False
        code = item.get("code") or []
        if not isinstance(code, (list, tuple, str)):
            continue
        for raw in ([code] if isinstance(code, str) else code):
            for line in str(raw).splitlines():
                if re.match(r"\s*With\s+", line, re.I):
                    with_units = bool(re.match(r"\s*With\s+Units\b", line, re.I))
                elif re.match(r"\s*End\s+With", line, re.I):
                    with_units = False
                match = re.match(r'\s*(Units\s*)?\.(\w+)\s+"([^"]+)"', line, re.I)
                if match and (match[1] or with_units):
                    key, value = match[2].lower(), match[3].strip()
                    # H 的 A/m 与 B 的 T 属于不同物理量，不可混作 B 的单位声明。
                    if key == "magneticfield" and value.lower() in {
                            "t", "mt", "ut", "µt", "μt", "nt", "tesla", "g", "gs", "gauss", "kg"}:
                        key = "magneticfluxdensity"
                    if key in _UNIT_KEYS and value:
                        units[_UNIT_KEYS[key]] = value
    return units


class IncompatibleTubeUnits(ValueError):
    """工程已明确声明不兼容单位，不能按缺少建模历史的方式回退。"""


def tube_unit_conflict(units):
    """仅判断物理公式依赖的量。未声明的仍遵循旧工程约定，频谱由目标单独换算。"""
    expected = (("geometry", "长度", "mm"), ("voltage", "电压", "V"), ("magneticfluxdensity", "磁感应强度", "T"),
                ("angle", "角度", "°"))
    conflicts = []
    for key, label, accepted in expected:
        value = units.get(key)
        if value and value.casefold() not in _UNIT_ALIASES[accepted]:
            conflicts.append(f"{label}为 {value}，公式要求 {accepted}")
    return "工程" + "，".join(conflicts) if conflicts else None


# 物理角色跨工程不变，变量名、单位和说明取自本次导入。只给出候选，禁止按数值大小猜测。
# 每行依次是 CST 单位类别、公式使用的单位、物理量的完整同义名称。
_ROLE_TERMS = {
    "cathode_radius": ("geometry", "mm", ("阴极发射面半径", "发射面半径", "cathode emission radius")),
    "anode_inner_radius": ("geometry", "mm", ("叶片顶端半径", "anode in r", "inner anode radius", "vane tip radius")),
    "cavity_radius": ("geometry", "mm", ("谐振腔半径", "阳极谐振腔半径", "anode cavity radius")),
    "voltage": ("voltage", "V", ("阴极电压", "二极管电压", "阳极电压", "cathode voltage", "anode voltage", "diode voltage")),
    "magnetic_field": ("magneticfluxdensity", "T", ("轴向磁感应强度", "axial magnetic field", "axial flux density")),
    "slot_angle": ("angle", "°", ("缝隙角", "耦合缝张角", "slot opening angle")),
}
_UNIT_ALIASES = {
    "mm": ("mm", "millimeter", "millimetre", "毫米"), "V": ("v", "volt", "伏", "伏特"),
    "T": ("t", "tesla", "特斯拉"), "°": ("°", "deg", "degree", "degrees", "度"),
}
_UNIT_SUFFIXES = {u for aliases in _UNIT_ALIASES.values() for u in aliases} | {
    "cm", "m", "μm", "um", "nm", "in", "mil", "kv", "mv", "mt", "μt", "ut", "g", "gs", "kg", "gauss", "rad",
    "厘米", "微米", "千伏", "毫特斯拉", "高斯", "弧度"}


def role_metadata(project_path, source_path=None):
    """即使几何解析失败也可单独用参数注释或工程单位。副本不混入同名旧目录。"""
    if not project_path:
        return {}, {}
    try:
        texts = _project_texts(project_path, PROJECT_FILES, partial=True)
        # 仅工作副本完全没有内置及目录元数据时才允许旧格式工程回退到源目录。
        if not any(texts.values()) and source_path and str(source_path) != str(project_path):
            texts = _project_texts(source_path, PROJECT_FILES, partial=True)
    except (OSError, ValueError, TypeError):
        return {}, {}

    def rows(key, section):
        try:
            data = json.loads(texts[key])[section]
            return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
        except (KeyError, ValueError, TypeError, RecursionError):
            return []

    parameters = {r["name"]: r for r in rows(PROJECT_FILES[0], "parameters") if isinstance(r.get("name"), str)}
    return parameters, project_units(rows(PROJECT_FILES[1], "history"))


def _term(value):
    return re.sub(r"[\s_-]+", "", value).casefold()


def _caption(text):
    """只拆出尾部明确的单位，例如「阴极半径 (mm)」或 cathode_radius_mm。"""
    match = re.fullmatch(r"(.+?)(?:\s*[(（\[【]\s*|[\s_/]+)([^\s_/()（）\[\]【】]+)\s*[)）\]】]?", text.strip())
    if match and match[2].casefold() in _UNIT_SUFFIXES:
        return _term(match[1]), match[2]
    return _term(text), None


def _declared_unit(row):
    value = row.get("unit")
    return value.strip() if isinstance(value, str) else ""


def parameter_role_hints(project_path, names, *, metadata=None):
    """本地建议不修改任何配置。多候选及同名异义需消歧，单位未知时 compatible 为 None。"""
    from .bo_cold import DEFAULT_ROLES, ROLE_LABELS
    parameters, units = metadata if metadata is not None else role_metadata(project_path)
    aliases = {_term(term): role for role, (_, _, extra) in _ROLE_TERMS.items()
               for term in (role, ROLE_LABELS[role], DEFAULT_ROLES[role], *extra)}
    groups = {}
    for name in dict.fromkeys(names):
        row = parameters.get(name, {})
        matches, suffixes = {}, []
        for key in ("name", "description", "desc", "descr", "comment"):
            value = name if key == "name" else row.get(key)
            if not isinstance(value, str) or len(value) > 256:
                continue
            term, unit = _caption(value)
            if term in aliases:
                matches[aliases[term]] = "参数名" if key == "name" else "参数说明"
            if unit:
                suffixes.append(unit)
        for role, source in matches.items():
            category, expected, _ = _ROLE_TERMS[role]
            group = groups.setdefault(role, {"role": role, "label": ROLE_LABELS[role], "unit": expected,
                                             "ambiguous": False, "candidates": []})
            supplied = [u for u in (_declared_unit(row), *suffixes, units.get(category)) if u]
            conflict = next((u for u in supplied if u.casefold() not in _UNIT_ALIASES[expected]), None)
            group["ambiguous"] |= bool(group["candidates"]) or len(matches) > 1
            group["candidates"].append({"name": name, "source": source,
                                        "unit": conflict or (supplied[0] if supplied else None),
                                        "compatible": conflict is None if supplied else None})
    return [groups[role] for role in ROLE_LABELS if role in groups]


def role_unit_conflicts(parameters, active_roles):
    """逐项核对已绑定参数的显式单位。名称与说明中的单位仅作提示。"""
    conflicts = {}
    for role, name in (active_roles or {}).items():
        if name and role in _ROLE_TERMS:
            expected = _ROLE_TERMS[role][1]
            actual = _declared_unit(parameters.get(name, {}))
            if actual and actual.casefold() not in _UNIT_ALIASES[expected]:
                conflicts[role] = f"工程参数 {name} 声明单位为 {actual}，公式要求 {expected}"
    return conflicts


def read_unit_conflict(project_path, source_path=None, *, active_roles=None):
    """公式同时核对全局声明和当前绑定的参数。"""
    parameters, units = role_metadata(project_path, source_path)
    return tube_unit_conflict(units) or next(iter(role_unit_conflicts(parameters, active_roles).values()), None)


def _sources(history, block_name):
    """按名称保留最后的定义，去掉历史里已删除的源。"""
    active = {}
    for item in history:
        code = [str(line).rstrip() for line in (item.get("code") or []) if str(line).strip()]
        if not code:
            continue
        deleted = re.match(rf'\s*{block_name}\.Delete\s+"([^"]+)"', code[0])
        if deleted:
            active.pop(deleted[1], None)
        parsed = parse_block(code)
        if parsed and parsed[0] == block_name:
            fields = parsed[1]
            active[fields.get("Name", ["?"])[0]] = fields
    return list(active.values())


def _field_conflict(history, values, b_name):
    """仅在建模历史有显式矛盾时拦截轴向场推导。缺省时按角色假设并在提示中说明。"""
    fields = [f for f in _sources(history, "PredefinedField") if "BFieldVector" in f or "FieldType" in f]
    if not fields:
        return False
    if len(fields) != 1 or fields[0].get("FieldType", ["Bconst"]) != ["Bconst"]:
        return True
    vec = [ev(v, values) for v in fields[0].get("BFieldVector", [])]
    b = values.get(b_name)
    return (len(vec) != 3 or vec[:2] != [0, 0] or vec[2] is None or b is None
            or not math.isclose(abs(vec[2]), abs(b)))


def settings(history):
    """建模指令摘录，端口按编号保留、粒子源按名称保留最近定义。"""
    out, ports = [], {}
    freq_unit = "（工程频率单位未读到）"
    for item in history:
        freq_unit = project_units([item]).get("frequency", freq_unit)
        caption = str(item.get("caption") or "")
        code = [str(line).rstrip() for line in (item.get("code") or []) if str(line).strip()]
        if not code:
            continue
        if caption.startswith("delete port"):
            m2 = re.search(r"(\d+)\s*$", caption)
            if m2:
                ports.pop(m2.group(1), None)
            continue
        if caption.startswith("define frequency range"):
            m = re.search(r'FrequencyRange\s+"([^"]+)"\s*,\s*"([^"]+)"', code[0])
            if m:
                out = [t for t in out if not t.startswith("求解器频率范围")] + [f"求解器频率范围 {m.group(1)}–{m.group(2)} {freq_unit}（最后一次定义）"]
        parsed = parse_block(code)
        if not parsed:
            continue
        block, f = parsed
        if block in ("DiscretePort", "Port"):
            num = f.get("PortNumber", ["?"])[0]
            if num == "?" and ":" in caption:
                num = caption.split(":")[-1].strip()
            vol = f.get("Voltage", [])
            p1 = " ".join(f.get("SetP1", [])[1:]) if "SetP1" in f else ""
            p2 = " ".join(f.get("SetP2", [])[1:]) if "SetP2" in f else ""
            where = f"，加在点 ({p1.replace('False ', '')}) 与 ({p2.replace('False ', '')}) 之间" if p1 and p2 else ""
            ports[num] = (f"端口 {num}：{' '.join(f.get('Type', [block]))}" + (f"，电压 {vol[0]}{where}" if vol else "") +
                          (f"，z {' '.join(f['Zrange'])}，x 范围 {' '.join(f['Xrange'])}" if "Xrange" in f and "Zrange" in f else ""))
    for f in _sources(history, "PredefinedField"):
        out.append(f"磁场：{' '.join(f.get('FieldType', []))}，方向分量 {' '.join(f.get('BFieldVector', ['未知']))}")
    for f in _sources(history, "ParticleSource"):
        out.append(f"粒子源：{' '.join(f.get('ParticleType', ['未知']))}，加在面 {' '.join(f.get('AddFace', [])) or '未知'}")
    return list(dict.fromkeys(out)) + list(ports.values())


def _working_wavelengths(d_a, n, sigma, u_a, b_gauss):
    """手册 (3.7.2) 工作线 d_a = 2Nλ sqrt(U_a/(1-σ²) / (1884 N λ B - 4.04e7))，cm、V、高斯。"""
    if (any(v is None or isinstance(v, bool) or not math.isfinite(v) or v <= 0
            for v in (d_a, n, sigma, u_a, b_gauss)) or sigma >= 1 or n % 2):
        return ()
    k = 4 * n * n * u_a / (1 - sigma ** 2)
    a, b, c = k, -(1884 * n * b_gauss * d_a ** 2), 4.04e7 * d_a ** 2
    disc = b * b - 4 * a * c
    if disc < 0 or not math.isfinite(disc) or a == 0:
        return ()
    # 同一工作线可能有两支，短波根用根的乘积回代以避免相减损失精度。
    q = (-b + math.sqrt(disc)) / 2
    return (q / a, c / q) if disc > 0 else (q / a,)


def solve_lambda(d_a, n, sigma, u_a, b_gauss):
    """兼容旧接口，只返回工作线长波支。不能据此判定模式或预测工作频率。"""
    roots = _working_wavelengths(d_a, n, sigma, u_a, b_gauss)
    return roots[0] if roots else None


def mu_range_note(mu):
    ranges = (("8–40", 1.71, 2.33), ("约 3", 1.0, 1.57), ("约 1", 0.89, 1.22))
    matches = [f"λ {lam} cm（{lo:g}–{hi:g}）" for lam, lo, hi in ranges if lo <= mu <= hi]
    return (f"μ ≈ {mu:.3g}。按同一半径处弧长之比近似，《磁控管设计手册》第 56–57 页的经验范围中"
            + ("与之重合的有" + "、".join(matches) if matches else "未匹配这三档")
            + "。不能据此反推波段或判定可行性。")


def describe(project_path, policy=None):
    parameters, history = read_project(project_path)
    units = project_units(history)
    conflict = tube_unit_conflict(units)
    if conflict:
        raise IncompatibleTubeUnits(conflict)
    values = parameter_values(parameters, policy)
    solids, order = build_model(history, values)
    model = Model(solids)
    L = []

    # ---- 阴极组件 ----
    sources = _sources(history, "ParticleSource")
    faces = {name for f in sources if f.get("ParticleType") == ["electron"] for name in f.get("AddFace", [])[::2]}
    emitter = [s for s in solids.values() if s.name in faces and not s.consumed and s.extent() is not None]
    cath = list(dict.fromkeys(find(solids, "cathode", "emitter", "endcap") + emitter))
    endcaps = find(solids, "endcap")
    cath_solid = [s for s in (emitter if faces else cath)
                  if s not in endcaps and not any(_part_matches(s, key) for key in ("hold", "rod"))
                  and _outer_radius_expr(s)]
    L.append("## 管型描述（本地从 CST 建模历史树算出，长度 mm，角度 °，优化变量按基准值算，不使用历史仿真数据）")
    L.append("几何为部分建模指令的近似重建，圆角、拾取面等可能未还原。未声明单位时假设 mm / ° / V / T。")
    L.append("")
    L.append("### 一、阴极候选组件")
    for s in cath:
        L.append(f"- {s.name}：{describe_shape(s)}")
    if emitter:
        L.append("- 电子源关联实体为 " + "、".join(s.name for s in emitter) + "，不能把实体全长当作有效发射长度。请核对源的启用状态和绑定面。")
    else:
        L.append("- 未解析到电子源关联实体。阴极识别仅根据名称与几何，需核实发射面。")

    # ---- 阳极谐振系统 ----
    L.append("")
    L.append("### 二、阳极谐振系统")
    block, cav = _cavity_pair(solids)
    if block:
        b0, b1, bz0, bz1 = block.extent()
        ca0, ca1, n = cav.angle_span()
        ca0, ca1 = ca0 + cav.rotations[0], ca1 + cav.rotations[0]
        cr = [p[0] for p in cav.cells[0].poly]
        cz = [p[1] for p in cav.cells[0].poly]
        r_tip = b0
        r_tip_expr = block.cells[0].expr.get("内半径")
        r_out = b1
        vane = FULL / n - (ca1 - ca0)
        cav_center = norm(ca0 + (ca1 - ca0) / 2)
        vane_center = norm(cav_center + FULL / (2 * n))
        L.append(f"- 阳极块 {block.name}：{describe_shape(block)}")
        L.append(f"- 推测谐振腔 {n} 个，由 {cav.name.split(':')[-1]} 旋转复制后挖出。单腔张角 {fmt(ca1 - ca0)}°，"
                 f"在阳极块内的径向范围 r {fmt(max(min(cr), r_tip))}–{fmt(min(max(cr), r_out))}（腔深 {fmt(min(max(cr), r_out) - max(min(cr), r_tip))}），"
                 f"与圆筒的轴向重叠 z {fmt(max(min(cz), bz0))}–{fmt(min(max(cz), bz1))}"
                 + ("（轮廓轴向范围覆盖阳极全高）" if min(cz) <= bz0 and max(cz) >= bz1 else ""))
        L.append(f"- 叶片（阳极内半径 r_tip = {fmt(r_tip)} 处）：张角 {fmt(vane)}°，叶缝比（叶片宽/隙缝宽）{mu_range_note(vane / (ca1 - ca0))}")
        inside = [s for s in cath_solid if s.extent()[2] < bz1 and s.extent()[3] > bz0 and 0 < s.extent()[1] < r_tip]
        cath_main = inside[0] if len(inside) == 1 else None
        cath_solid = [cath_main] if cath_main else []
        rc_expr = _outer_radius_expr(cath_main) if cath_main else None
        L.append(f"- 阳极块 z {fmt(bz0)}–{fmt(bz1)}（高 {fmt(bz1 - bz0)}）。"
                 + (f"按 {cath_main.name} 外表面估计阴极半径 {fmt(cath_main.extent()[1])}，径向间隙 {fmt(r_tip - cath_main.extent()[1])}。"
                    if cath_main else "阴极半径无法唯一确定。"))
        for sl in block.excluded:
            if sl is cav or sl.extent() is None or len(sl.cells) != 1 or sl.cells[0].kind != "sector":
                continue
            sa0, sa1, sn = sl.angle_span()
            sr0, sr1, sz0, sz1 = sl.extent()
            L.append(f"- 另一切除体 {sl.name} 共 {sn} 份，单份张角 {fmt(sa1 - sa0)}°，首份中心角 "
                     f"{fmt(norm((sa0 + sa1) / 2 + sl.rotations[0]))}°，r {fmt(sr0)}–{fmt(sr1)}，z {fmt(sz0)}–{fmt(sz1)}。")
        # ---- 局部开口 ----
        L.append("")
        L.append("### 三、开口线索（单个候选腔中心截面，线性步长 0.5 mm，角度步长 1°）")
        L.append("只识别显式真空体内的连续采样点，可能漏掉薄壁、窄缝或背景真空。两侧都有真空也不证明连通。")

        def spans(ivs):
            return "、".join(f"{fmt(a)}–{fmt(b)}" for a, b in ivs) or "未识别"

        hints = []
        for face, axis, boundary, sign, lo, hi in (
                ("外壁", "r", r_out, 1, bz0, bz1),
                ("顶面", "z", bz1, 1, r_tip, min(r_out, max(cr))),
                ("底面", "z", bz0, -1, r_tip, min(r_out, max(cr)))):
            scan = "z" if axis == "r" else "r"
            inner, outer = [model.intervals({"phi": cav_center, axis: boundary + offset * sign},
                                            scan, lo, hi, 0.5) for offset in (-0.5, 0.5)]
            L.append(f"- {face} {axis} = {fmt(boundary)}，相距该面 0.5 mm 的真空采样段，"
                     f"内侧 {scan} {spans(inner)}，外侧 {scan} {spans(outer)}。")
            if any(min(b, d) > max(a, c) for a, b in inner for c, d in outer):
                hints.append(face)
        vane_a0, vane_a1 = cav_center + (ca1 - ca0) / 2, cav_center + FULL / n - (ca1 - ca0) / 2
        vane_slot = model.intervals({"r": (r_tip + r_out) / 2, "z": (bz0 + bz1) / 2}, "phi",
                                    vane_a0 + 0.5, vane_a1 - 0.5, 1.0)
        L.append(f"- 在叶片径向和轴向中点沿角度采样，真空段 φ（°）为 {spans(vane_slot)}。")
        open_text = ("、".join(hints) + "两侧真空采样段有重叠。" if hints else "未识别到两侧重叠的真空采样段。")
        L.append("- " + open_text + "输出形式需核对各腔三维连通性、端口与场分布，不能由局部采样判定。")
        params = dict(r_tip=r_tip, r_tip_expr=r_tip_expr, n=n, cav_center=cav_center, vane_center=vane_center, vane=vane, cav_angle=ca1 - ca0, block=(b0, b1, bz0, bz1), open_text=open_text,
                      cathode_r=cath_main.extent()[1] if cath_main else None,   # 阴极主体半径，B-H 推导用
                      # 阴极主体外半径的参数名（多数管子就是阴极半径那个变量）；开跑前体检认角色用
                      cathode_r_expr=rc_expr,
                      # 阴极半径是不是优化变量（C_260515 的阴极固定，σ 一段的说法不同）；没有策略对象时为 None
                      cathode_variable=(rc_expr in policy.names) if policy is not None and
                      rc_expr in (set(policy.names) | set(policy.fixed)) else None,
                      # 叶片顶端半径的参数是不是优化变量（12 腔的 anode_inner_r 是固定参数，B-H 一段不能说它是变量）；没有策略对象时为 None
                      r_tip_variable=(str(r_tip_expr).strip() in policy.names) if (policy is not None and r_tip_expr) else None)
    else:
        L.append("- 未能唯一识别整周等间隔且接触圆筒内壁的扇形切口，腔数和阳极结构有待核实。")
        params = {}

    # ---- 其余部件 ----
    L.append("")
    L.append("### 四、其余部件（按建模顺序）")
    for name in order:
        s = solids[name]
        if s.consumed or s.material.lower().startswith("vac"):
            continue
        if s in cath or s is block or (block and s in block.excluded):
            continue
        L.append(f"- {s.name}：{describe_shape(s)}")
    vacs = [s for s in solids.values() if s.material.lower().startswith("vac") and not s.consumed]
    L.append("- 识别到的显式真空体：" + "；".join(
        f"{s.name.split(':')[-1]}（{describe_shape(s).split('；轴向')[0]}；z {fmt(s.extent()[2])}–{fmt(s.extent()[3])}，最大半径 {fmt(s.extent()[1])}）"
        if s.extent() is not None else f"{s.name.split(':')[-1]}（{describe_shape(s)}）" for s in vacs))
    L.append("- 工程设置摘录（历史指令可能已被覆盖，需核对最终设置）：" + "；".join(settings(history)))
    # ---- 部件随参数的变化：哪个部件的哪个尺寸是哪个参数的表达式（避免把它们当成固定尺寸）----
    if policy is not None:
        deps = {}
        for s_ in solids.values():
            for c in s_.cells:
                for key, e in c.expr.items():
                    es = e if isinstance(e, str) else " ".join(e)
                    for v in policy.names:
                        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(v)}(?![A-Za-z0-9_])", es):
                            deps.setdefault(v, []).append(f"{s_.name.split(':')[-1]} 的{key} = {es.strip()}")
        if deps:
            L.append("- 含优化变量的尺寸表达式（含布尔切除体，未覆盖间接依赖）：")
            for v, items in deps.items():
                L.append(f"  - {v}：" + "；".join(dict.fromkeys(items)))

    # ---- 尺寸与波段 ----
    L.append("")
    L.append("### 五、尺寸与波段")
    va_name = policy.named("voltage") if policy is not None else "Va"
    b_name = policy.named("magnetic_field") if policy is not None else "Bz"
    # 即使腔体阵列未能重建，建模历史里的横向场等矛盾仍可独立核实。
    field_conflict = _field_conflict(history, values, b_name)
    if field_conflict:
        L.append("- 建模历史中的磁场不能确认为与参数相符的恒定轴向场，跳过工作线和磁场阈值推导。")
    if params:
        params["field_conflict"] = field_conflict
        if policy is not None:
            for key, role in (("r_tip", "anode_inner_radius"), ("cathode_r", "cathode_radius")):
                bound = policy.role_value(role)
                if bound is not None and params[key] is not None and not math.isclose(bound, params[key]):
                    params["radius_conflict"] = True
                    L.append(f"- {policy.named(role)} 角色基准值与几何识别的半径冲突，跳过几何推导并核对角色。")
    if (params and cath_solid and not params["field_conflict"] and not params.get("radius_conflict")
            and not getattr(policy, "voltage_conflict", False)
            and (policy is None or not policy.cavities or policy.cavities == n)):
        sigma = cath_main.extent()[1] / r_tip
        u_a, b = values.get(va_name), values.get(b_name)
        if u_a and b:
            roots = _working_wavelengths(2 * r_tip / 10, n, sigma, u_a, b * 1e4)
            if roots:
                def branch(lam):
                    # λ 为真空波长。理想 π 模 n=N/2 时 r_a ω/(c n) = 2π d_a/(N λ)。
                    beta = 2 * math.pi * (2 * r_tip / 10) / (n * lam)
                    limit = "（π 模同步相速不低于 c，超出 B-H 适用域）" if beta >= 1 else ""
                    return f"{lam:.3g} cm{limit}"

                L.append("- 《磁控管设计手册》第 51 页式 (3.7.2) 为普通磁控管工作线。"
                         f"用 d_a = {fmt(2 * r_tip / 10)} cm、N = {n}、σ ≈ {sigma:.3g}、"
                         f"U_a = {fmt(u_a)} V、B = {fmt(b * 1e4)} G 反解，"
                         + "λ 的正实根为 " + "、".join(branch(lam) for lam in roots)
                         + "。这些仅为代数解，不能替代相对论磁控管的本征模或热测频率，也不能据此排除候选。")
    L.append(f"- 已解析实体包络 z {fmt(model.zmin)}–{fmt(model.zmax)} mm，外半径约 {fmt(model.rmax)} mm。")

    if params:
        gap = r_tip - cath_main.extent()[1] if cath_main else None
        freq = next((t for t in settings(history) if t.startswith("求解器频率范围")), "")
        head = ["### 结构概览（推测，需核对）",
                f"- {n} 腔叶片式阳极，内半径 {fmt(r_tip)} mm、外半径 {fmt(r_out)} mm，"
                f"高 {fmt(bz1 - bz0)} mm，腔张角 {fmt(ca1 - ca0)}°、叶片张角 {fmt(vane)}°，径向间隙 {fmt(gap)} mm。",
                f"- 输出形式待核实。{open_text}波段待核实。" + (f"{freq}，不代表工作频率。" if freq else ""),
                f"- 基准参数按角色或名称假设，磁场 {fmt(values.get(b_name))} T，"
                f"阴极半径 {fmt(params['cathode_r'])} mm，电压 {fmt(values.get(va_name))} V。"]
        L[2:2] = head + [""]

    # ---- 剖面图 ----
    L.append("")
    L.append("### 六、剖面图（读法：每一行是一个 z 高度，从左到右半径增大；# 是未识别为真空的区域，. 是显式真空；两张图过不同的角度）")
    if params:
        L += model.map(params["cav_center"], label="过腔中心")
        L.append("")
        L += model.map(params["vane_center"], label="过叶片中心")
    elif field_conflict:
        params = {"field_conflict": True}
    return "\n".join(L), model, params


# 下列内容仅为术语提示。名称无法验证发射、传输方向、谐振模式或调谐效果。
PART_ROLES = {
    "anode": "可能是阳极。结合电位和切口核实互作用区边界与谐振系统。",
    "cavity": "可能是谐振腔或构成腔壁的实体。理想等周期结构的 π 模在相邻腔间相移为 π，实际模式要由场相位验证。",
    "out_cavity": "可能与输出腔有关。核实内外导体、开口和输出端口的位置。",
    "endcap": "可能是端帽。若位于阴极端部，可能影响端部场与电子轴向损失，效果需核对电流和场分布。",
    "emitter": "可能是发射体。实际发射面和启用状态应由粒子源配置确认。",
    "cathode_hold": "可能支承或引出阴极，电位与发射状态需核对端口和粒子源。",
    "cathode_rod": "可能是阴极支撑杆，不能直接用杆半径代替发射面半径。",
    "rod": "可能是杆状部件，需核对支承、电连接及发射条件。",
    "cathode": "可能是阴极。需核对面对阳极的实际发射面和电位。",
    "cold": "可能与冷却结构有关，需核对材料与通道，名称不能证明存在水冷。",
    "slot": "可能是耦合缝。是否耦合取决于相邻空间、位置与局部场分布。",
    "shell": "可能是外壳，需核对材料、边界与开孔。",
    "baffle": "可能是挡板。对场和电子的作用需结合材料、位置与轨迹核实。",
    "plug": "可能是腔内调谐件或外侧隔板。频移方向取决于扰动位置及模场分布，不能仅由插入深度断言。",
    "mode_converter": "可能是模式转换段。需核对过渡结构和端口各模式功率。",
    "coaxial": "可能属于同轴段。实际传播模式需核对截面、截止条件、激励与端口模态分解。",
    "coaxial_cavity": "可能属于同轴腔结构。应核对导体、腔壁和耦合位置，不能据此确定输出模式。",
    "chamber": "可能是腔室或腔壁。是否兼作外导体需核对材料和连接关系。",
    "endface": "可能是端部构件。需核对是否有通孔、环隙及端口。",
}


def roles_text(solids):
    L = ["### 七、按名称推测的部件作用（仅作术语提示，不作为本工程的结论或约束）", ""]
    for s in solids.values():
        if s.material.lower().startswith("vac") or s.consumed:
            continue
        key = next((k for k in sorted(PART_ROLES, key=len, reverse=True) if _part_matches(s, k)), None)
        role = PART_ROLES[key] if key else "未匹配已知部件名，功能待核实。"
        L.append(f"- {s.name}：{role}")
    return L


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project", nargs="?", default="", help="CST 工程文件路径 (.cst)")
    ap.add_argument("--no-policy", action="store_true", help="不套任务参数，用工程文件里的值")
    args = ap.parse_args()
    policy = None
    if not args.no_policy:
        try:
            import sqlite3
            from project_config import get_db_path
            db = sqlite3.connect(f"file:{get_db_path()}?mode=ro", uri=True)
            row = db.execute("SELECT config_json FROM tasks WHERE cst_path = ? COLLATE NOCASE ORDER BY created_at DESC",
                             (str(Path(args.project).resolve()),)).fetchone()
            db.close()
            cfg = json.loads(row[0])
            from engine.bo_cold import ColdBO
            policy = ColdBO(cfg)
        except Exception as e:  # noqa: BLE001
            print(f"[提示] 没套上任务参数（{e}），改用工程文件里的值")
    text, model, params = describe(args.project, policy)
    parameters, history = read_project(args.project)
    solids, _ = build_model(history, parameter_values(parameters, policy))
    text += "\n" + "\n".join(roles_text(solids))
    print(text)
    print(f"\n字符数 {len(text)}，行数 {text.count(chr(10)) + 1}")


if __name__ == "__main__":
    main()


# ---------- Buneman-Hartree 阈值（High Power Microwaves, 2nd ed., p. 273, Eq. 7.8）----------

M0C2_KEV = 510.999          # m0 c^2 / e，kV
C = 2.99792458e8
E_M = 1.758820e11           # e/m0，C kg^-1；e/(m0 c) = E_M / C，e/(m0 c^2) = E_M / C**2


def v_bh(f_ghz, r_a_mm, r_c_mm, b_t, n):
    """给定频率下第 n 个角向模式的 Buneman-Hartree 阈值电压，kV。"""
    if (any(v is None or isinstance(v, bool) or not math.isfinite(v) or v <= 0
            for v in (f_ghz, r_a_mm, r_c_mm, b_t, n)) or int(n) != n or r_c_mm >= r_a_mm):
        raise ValueError("B-H 需正频率、正磁场幅值、正整数模号以及 0 < r_c < r_a")
    w = 2 * math.pi * f_ghz * 1e9
    r_a, r_c = r_a_mm * 1e-3, r_c_mm * 1e-3
    first = E_M / C ** 2 * b_t * w * (r_a ** 2 - r_c ** 2) / (2 * n) * M0C2_KEV
    x = r_a * w / (C * n)
    if not 0 < x < 1:
        raise ValueError("B-H 模型要求 0 < r_a ω_n / (c n) < 1")
    return first - M0C2_KEV * x ** 2 / (1 + math.sqrt(1 - x ** 2))


def valid_v_bh(f_ghz, r_a_mm, r_c_mm, b_t, n):
    """返回可用于计算工作比的正阈值 kV。参数不全或超出公式实数域时禁止外推。"""
    try:
        threshold = v_bh(f_ghz, r_a_mm, r_c_mm, b_t, n)
    except (ValueError, ArithmeticError, TypeError):
        return None
    return threshold if math.isfinite(threshold) and threshold > 0 else None


def v_hull(r_a_mm, r_c_mm, b_t, *, relativistic=True):
    """光滑同轴圆柱、均匀轴向场、零初速发射的 Hull 截止电压大小（kV）。"""
    if (any(v is None or isinstance(v, bool) or not math.isfinite(v) for v in (r_a_mm, r_c_mm, b_t))
            or not 0 < r_c_mm < r_a_mm):
        raise ValueError("Hull 截止需要有限的磁场和半径，且 0 < 阴极半径 < 阳极内半径")
    # Orzechowski & Bekefi, MIT PFC/JA-78-4, p. 3, Eq. (1).
    # d_e = (r_a² - r_c²)/(2 r_a)，薄间隙下趋于 r_a - r_c。
    d_e_m = (r_a_mm - r_c_mm) * (1 + r_c_mm / r_a_mm) * 0.5e-3
    x = E_M / C * abs(b_t) * d_e_m
    if not relativistic:
        return M0C2_KEV * 0.5 * x ** 2
    # 有理化 sqrt(1+x²)-1，避免弱场或薄间隙时相减损失精度。
    return M0C2_KEV * x * (x / (math.hypot(1.0, x) + 1.0))


def hull_cutoff_text(r_a_mm, r_c_mm, b_t):
    """仅给出圆柱近似的参考值，不作为带叶片模型的起振或可行性判据。"""
    return ("- Hull 截止（相对论，光滑同轴圆柱、零初速发射，MIT PFC/JA-78-4 式 1）：d_e = (r_a^2 − r_c^2)/(2 r_a)，半径换算为 m，"
            "V_H = (m0 c^2/e)[sqrt(1 + (e B d_e/(m0 c))^2) − 1] = "
            f"{v_hull(r_a_mm, r_c_mm, b_t):.0f} kV。仅作磁绝缘参考，不能据此判定起振或淘汰设计。")


def bh_derivation_text(info, f0, b_t, variable_b=False, origin="由上面的结构表算出"):
    """本地推导段：由 r_a、r_c、腔数、磁场算基准几何下的阈值，并给出公式让 LLM 按预期频率重算。
    info 是 describe() 返回的 params（r_tip、n、cathode_r；cathode_r_expr、b_expr 有就按它写参数名），f0 是基准频率（GHz），
    b_t 是磁场（T）。磁场是优化变量时（variable_b）b_t 是它的基准值，文字里说明每个设计按自己的磁场代入。
    origin：这几个数的来路（读得出结构时是结构表；读不出时是“物理角色”一栏，见 tube_facts）。"""
    r_a, n = info["r_tip"], info["n"]
    r_c = info.get("cathode_r")
    if r_c is None or not n or n % 2:
        return ""
    cathode, field = info.get("cathode_r_expr") or "阴极半径", info.get("b_expr") or "轴向磁场"
    v_pi = valid_v_bh(f0, r_a, r_c, b_t, n // 2)
    if v_pi is None:
        return ""
    r_a_note = (f"（参数 {info['r_tip_expr']} 的基准值，它是优化变量，每个设计按自己的值代入）"
                if info.get("r_tip_variable") and re.fullmatch(r"[A-Za-z_]\w*", str(info.get("r_tip_expr") or "")) else "")
    b_note = f"（{field} 的基准值；{field} 是优化变量，每个设计按它自己的 {field} 代入）" if variable_b else ""
    return chr(10).join([
        f"本地推导（{origin}；r_a = {r_a:g} mm 是叶片顶端半径{r_a_note}，r_c = {cathode}（基准 {r_c:g} mm），N = {n}，"
        f"π 模 n = {n // 2}，B = {b_t:g} T{b_note}，频率按 {f0:g} GHz）：",
        f"- 互作用间隙 r_a − r_c = {r_a - r_c:.2f} mm。",
        sigma_text(info),
        "- 阈值推导假设均匀轴向磁场，忽略轴向变化，π 模对应偶数等周期腔数的一半。以下公式使用 SI 单位，e 为元电荷大小。",
        "- Buneman-Hartree 阈值电压（High Power Microwaves 第 2 版，第 273 页式 7.8）："
        "eV/(m0 c^2) = e B w_n (r_a^2 − r_c^2) / (2 m0 c^2 n) − [1 − sqrt(1 − (r_a w_n/(c n))^2)]，"
        "w_n = 2π f_n，f_n 应取该模自身频率。要求 n 为正整数且 0 < r_a w_n/(c n) < 1。"
        f"按给定参考频率估算 π 模（n = {n // 2}）{v_pi:.0f} kV。缺少邻模自身频率，不给出邻模阈值。"
        "不能据此判定起振、抑模或模式分离。",
        hull_cutoff_text(r_a, r_c, b_t),
        "这些量随 r_a、r_c" + (f"、{field}" if variable_b else "") + " 变化，改 " + cathode + "、anode 内半径"
        + (f" 或 {field} " if variable_b else " ") + "时请按上面的公式重算，不要凭印象报数。"])


# 磁控管设计手册 第三章 表 3.2：阴-阳极直径比 σ = d_c/d_a 在实际磁控管里的范围（计算式 σ = 0.85 − 3.83/N）。
# 只收录有上下限的区间。表中更大腔数的单点值不作范围使用。
SIGMA_TABLE = {8: (0.37, 0.42), 10: (0.50, 0.53), 12: (0.50, 0.58), 16: (0.60, 0.66), 18: (0.60, 0.68), 20: (0.62, 0.67), 22: (0.63, 0.70)}
SIGMA_NOTE = ("手册范围仅作参考，不能推定本管最优区间。用户明确指定阴极范围时，不要把阴极推出范围。")


def sigma_text(info):
    """仅将手册实例范围换算到基准阳极内半径，不作为本管可行域。"""
    r_a, n = info["r_tip"], info["n"]
    r_c = info.get("cathode_r")
    if (any(v is None or isinstance(v, bool) or not math.isfinite(v) for v in (r_a, r_c, n))
            or n < 2 or n % 2 or not 0 < r_c < r_a):
        return ""
    sigma0, calc = r_c / r_a, 0.85 - 3.83 / n
    rng = SIGMA_TABLE.get(n)
    if rng:
        head = (f"- 阴-阳极直径比 σ = r_c/r_a：《磁控管设计手册》第 44 页表 3.2 所列 N = {n} 的实际管子在 {rng[0]:.2f}–{rng[1]:.2f}"
                f"（经验式 3.3.2 的 σ = 0.85 − 3.83/N 给 {calc:.2f}）；本管 r_a = {r_a:g} mm，对应阴极半径 {rng[0] * r_a:.1f}–{rng[1] * r_a:.1f} mm，"
                f"基准点 σ = {sigma0:.2f}。")
    else:
        head = (f"- 阴-阳极直径比 σ = r_c/r_a。当前收录的手册表格没有 N = {n} 的数据。"
                f"本管 r_a = {r_a:g} mm，基准点 σ = {sigma0:.2f}。")
    if info.get("cathode_variable") is False:
        return head + "阴极在本任务里是固定的，σ 随阳极内半径变。请根据本管仿真和约束调整，手册数值仅供参考。"
    return head + SIGMA_NOTE


# ---------- “物理角色”一栏：角色表、用户补充的角色、读不出结构时的管型要点（12-21） ----------

def _param_note(policy, name):
    """这个参数在任务里的样子（物理单位）：固定参数给它的值，优化变量给范围和基准值。"""
    if name in policy.fixed:
        return f"固定 {fmt(policy.fixed[name])}"
    index = policy.names.index(name)
    return f"优化变量 {fmt(policy.low[index])}–{fmt(policy.high[index])}，基准 {fmt(policy.physical(policy.anchor)[name])}"


def role_text(policy, roles=None):
    """“物理角色”一栏的文字：六个角色各对应到了哪个参数（带范围或固定值），再列用户自己补充的角色和说明。
    roles 给定时按它（体检里刚认出来的），不给时按策略对象的角色表。没有可说的返回空串。"""
    from .bo_cold import ROLE_LABELS
    roles = policy.roles if roles is None else roles
    known = set(policy.names) | set(policy.fixed)
    lines = []
    for role, label in ROLE_LABELS.items():
        name = roles.get(role)
        if isinstance(name, str) and name in known:
            lines.append(f"- {label}：{name}（{_param_note(policy, name)}）")
    custom = getattr(policy, "custom_roles", None) or []
    if custom:
        lines.append("用户补充的角色（用户写的说明，告诉你这些参数是什么；只作参考，不是约束）：")
        lines += [f"- {name}（{param}，{_param_note(policy, param)}）：{note}" for name, param, note in custom]
    return "\n".join(lines)


def tube_info(policy):
    """按“物理角色”一栏和腔数拼出的一份管子参数，键名同 describe() 返回的 params（r_tip、n、cathode_r…），
    给读不出工程结构时用。与 working_ratio_at 一致，优先取设计的实际角色值，角色缺失才按工作比配置补。"""
    from .bo_cold import TUBE_VALUES
    if policy.unit_conflict:
        return None
    wr = policy.physics.get("workingRatio") or {}
    n = policy.band["cavities"] if policy.band["cavities"] is not None else wr.get("n")
    names = {key: policy.named(role) for key, (_label, role) in TUBE_VALUES.items()}
    values = {key: policy.role_value(role) if names[key] else wr.get(key) for key, (_label, role) in TUBE_VALUES.items()}
    if not (n and all(values.values())):
        return None
    return {"r_tip": values["rA"], "r_tip_expr": names["rA"], "r_tip_variable": names["rA"] in policy.names, "n": n,
            "cathode_r": values["rC"], "cathode_r_expr": names["rC"], "cathode_variable": names["rC"] in policy.names,
            "b_expr": names["b"], "b": values["b"], "cathode_name": names["rC"], "field_name": names["b"],
            "source": getattr(policy, "tube_sources", {}).get("cavities")}


def _reference_ghz(policy):
    wr = policy.physics.get("workingRatio") or {}
    return wr.get("f0") or policy.frequency_to_ghz(policy.target_centers.get(policy.frequency))


def tube_facts(policy):
    """读不出工程结构时给大模型的“管型要点”：腔数和“物理角色”对应的阳极内半径、阴极半径、磁场，加上由它们算出的
    互作用间隙、阴-阳极直径比范围和 Buneman-Hartree 阈值（和读得出结构时是同一段算法）。
    写明哪些没读到，免得大模型把这段当成完整的结构描述。缺数（没有目标频率也算）返回空串：说不了就不硬说。"""
    info = tube_info(policy)
    f0 = _reference_ghz(policy)
    if info is None or not f0:
        return ""

    def line(label, symbol, param, value):
        if param:
            return f"- {label} {symbol}：{param}，{_param_note(policy, param)}"
        return f"- {label} {symbol}：{value:g}（配置里直接给的，没有对应到参数）"

    lines = [
        "管型要点（没有读出工程的结构；下面几个数来自配置页的“物理角色”一栏和腔数，长度 mm、电压 V、磁场 T）：",
        f"- 腔数 N = {info['n']:g}" + (f"（{info['source']}）" if info.get("source") else ""),
        line("阳极内半径", "r_a", info["r_tip_expr"], info["r_tip"]),
        line("阴极半径", "r_c", info["cathode_r_expr"], info["cathode_r"]),
        line("轴向磁场", "B", info["field_name"], info["b"]),
        "- 没有读到的：腔的形状和尺寸、开口位置和输出形式、叶片和端帽的几何、波段估计。上面几个数就是全部的结构信息，"
        "涉及没读到的那些时请明说不确定。",
    ]
    if not policy.voltage_conflict:
        lines.append(bh_derivation_text(info, f0, info["b"], bool(info["field_name"] and info["field_name"] in policy.names),
                                        origin="按上面这几个数算出"))
    return "\n".join(lines)


def tube_section(project_path, policy, f0=None, *, described=None):
    """开局提示词里的管型节：结构描述 + 部件作用 + 本地推导（B-H 阈值和阴-阳极直径比）。f0 缺省取工作比参考频率或目标中心。
    described=(text, model, params) 给定时直接复用，不再重复解析工程建模历史树。"""
    if policy.unit_conflict:
        return ""
    text, model, params = described if described is not None else describe(project_path, policy)
    roles = "\n".join(roles_text(model.solids)) if model is not None else ""
    if policy.voltage_conflict or (params and not params.get("n")):
        return "\n".join([text, roles])
    if params and policy.cavities and params.get("n") != policy.cavities:
        return "\n".join([text, roles, f"结构识别与手填腔数 {policy.cavities} 不一致，本次按手填值配置，请核对，跳过结构推导。"])
    if params and params.get("radius_conflict"):
        return "\n".join([text, roles])
    # 磁场是优化变量时（C_260515 这类）固定参数里没有它，用基准值做推导，文字里说明每个设计按自己的磁场代入
    b_name = policy.named("magnetic_field")
    variable_b = bool(b_name and b_name in policy.names)
    if params and b_name:
        params = {**params, "b_expr": b_name}          # 推导段里写磁场参数的本名（别的管子不一定叫 Bz）
    b_t = float((policy.fixed.get(b_name) or (policy.physical(policy.anchor).get(b_name) if variable_b else 0.0) or 0.0) if b_name else 0.0)
    if f0 is None:
        f0 = _reference_ghz(policy)
    derivation = bh_derivation_text(params, f0, b_t, variable_b) if (params and f0 and b_t and not params.get("field_conflict")) else ""
    if params and not derivation:                      # 没有基准频率或磁场时 B-H 算不了，σ 范围仍然给
        sigma = sigma_text(params)
        derivation = f"本地推导（由上面的结构表算出）：\n{sigma}" if sigma else ""
    return "\n".join(part for part in (text, roles, derivation) if part)
