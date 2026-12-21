"""把 CST 建模历史树变成 LLM 读得懂的管型描述（不靠任何归档数据，只靠几何本身和知识库里的常识）。

做法：
  1. 把历史树里的每个实体表示成 (r, φ, z) 空间里的区域：圆柱、旋转体（r–z 轮廓绕 z 轴转一个角度）、
     复制旋转、复制平移、布尔减。参数表达式按本次任务的取值算成数值。
  2. 在空间里采样：每个点是金属还是真空。由此得出互作用空间、谐振腔、开口位置、输出口，并画两张 r–z 剖面图
     （一张过腔中心，一张过叶片中心）。
  3. 按常见结构的特点做判断：谐振腔形式、输出形式（全腔轴向/径向开口、衍射输出、单腔耦合）、波段估计。
     波段用知识库里《磁控管设计手册》(3.7.2) 式从阳极直径、腔数、阴阳极半径比、电压、磁场反推波长；
     叶缝比（叶片宽/隙缝宽）与手册给出的随波长范围对照。
  4. 每个部件给形状、位置和作用。作用文字来自知识库（手册第六章端帽、第四章谐振腔、第十二章同轴磁控管、
     HPM 教材第七章）；知识库里没有的部件标"作用未收录"，只按几何描述。

用法:
    .venv/Scripts/python.exe tools/tube_describe.py [工程路径] [--no-policy]
"""
import argparse
import errno
import json
import mmap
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


def _packed_entries(path, wanted):
    """从 .cst 包里取出 wanted 里的条目 {相对路径: 文本}。打不开、解不出都不抛，返回取到的那些。"""
    out = {}
    try:
        with open(path, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
            size, pos = len(data), data.find(PACKED_SIGNATURE)
            while 0 <= pos <= size - 4 - PACKED_HEADER.size:
                _ver, _flags, method, _mt, _md, _extra, _crc, csize, _usize, nlen, xlen = PACKED_HEADER.unpack(
                    data[pos + 4:pos + 4 + PACKED_HEADER.size])
                head = pos + 4 + PACKED_HEADER.size
                name = data[head:head + nlen].decode("utf-8", "replace").replace("\\", "/")
                start = head + nlen + xlen
                if 0 < nlen < 512 and csize > 0 and start + csize <= size and name in wanted and name not in out:
                    try:
                        body = data[start:start + csize]
                        out[name] = (zlib.decompress(body, -15) if method == 8 else body).decode("utf-8-sig")
                    except (zlib.error, UnicodeDecodeError):
                        pass
                pos = data.find(PACKED_SIGNATURE, pos + 4)     # 不按压缩后的大小跳：压缩数据里碰巧出现的签名不该让后面错位
    except (OSError, ValueError):
        return out
    return out


def read_project(project_path):
    """工程的参数表和建模历史树。先读工程文件夹（可能比 .cst 新），文件夹里没有的从 .cst 包里取；
    两处都没有才报找不到（和原来一样是 FileNotFoundError）。"""
    folder = Path(project_path)
    if not (folder / "Model").is_dir():
        folder = folder.with_suffix("")
    paths = {PROJECT_FILES[0]: folder / "Model" / "Parameters.json",
             PROJECT_FILES[1]: folder / "Model" / "3D" / "ModelHistory.json"}
    texts = {}
    for name, path in paths.items():
        try:
            texts[name] = path.read_text(encoding="utf-8")
        except OSError:
            texts[name] = None
    packed = _packed_entries(project_path, [name for name, text in texts.items() if text is None])
    for name, text in texts.items():
        if text is None:
            if name not in packed:
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(paths[name]))
            texts[name] = packed[name]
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
    return [s.strip().strip('"') for s in re.findall(r'"[^"]*"|[^,]+', text)]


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
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.4g}"


def ev(expression, values):
    """参数表达式 → 数值；算不出来返回 None。"""
    try:
        return float(eval(str(expression), {"__builtins__": {}}, dict(values)))  # noqa: S307 表达式来自工程文件
    except Exception:  # noqa: BLE001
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
            return all(self.box[i] - 1e-9 <= v <= self.box[i + 1] + 1e-9 for i, v in enumerate((x, y, z)))
        return False

    def extent(self):
        """(r 最小, r 最大, z 最小, z 最大)"""
        if self.kind == "box":
            x0, x1, y0, y1, z0, z1 = self.box
            return 0.0, math.hypot(max(abs(x0), abs(x1)), max(abs(y0), abs(y1))), z0, z1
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
            for dx, dy, dz in self.shifts:
                xx, yy, zz = x - dx, y - dy, z - dz
                rr = math.hypot(xx, yy)
                pp = math.degrees(math.atan2(yy, xx))
                if any(c.contains(rr, pp, zz, xx, yy) for c in self.cells):
                    break
            else:
                continue
            break
        else:
            return False
        return not any(s.contains(r, phi, z) for s in self.excluded)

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
        caption = str(item.get("caption") or "")
        code = [str(line).rstrip() for line in (item.get("code") or []) if str(line).strip()]
        if not code:
            continue
        parsed = parse_block(code)
        if parsed:
            block, f = parsed
            name = f"{f.get('Component', [''])[0]}:{f.get('Name', ['?'])[0]}" if f.get("Component") else f.get("Name", ["?"])[0]
            material = f.get("Material", [""])[0]
            if block == "Cylinder":
                cells = [Cell("cyl", ri=ev(f["InnerRadius"][0], values), ro=ev(f["OuterRadius"][0], values),
                              z0=ev(f["Zrange"][0], values), z1=ev(f["Zrange"][1], values),
                              expr={"内半径": f["InnerRadius"][0], "外半径": f["OuterRadius"][0],
                                    "z 起点": f["Zrange"][0], "z 终点": f["Zrange"][1]})]
                solids[name] = Solid(name, f.get("Component", [""])[0], material, cells); order.append(name)
            elif block == "Brick":
                box = []
                for key in ("Xrange", "Yrange", "Zrange"):
                    box += [ev(v, values) for v in f[key]]
                cells = [Cell("box", box=box, expr={"x 范围": " ".join(f["Xrange"]), "y 范围": " ".join(f["Yrange"]), "z 范围": " ".join(f["Zrange"])})]
                solids[name] = Solid(name, f.get("Component", [""])[0], material, cells); order.append(name)
            elif block == "Rotate":
                poly, cur = [], None
                if "Point" in f:
                    cur = (ev(f["Point"][0], values), ev(f["Point"][1], values)); poly.append(cur)
                for key in ("LineTo", "ArcTo"):
                    for i in range(0, len(f.get(key, [])) - 1, 2):
                        poly.append((ev(f[key][i], values), ev(f[key][i + 1], values)))
                a0 = ev(f.get("StartAngle", ["0"])[0], values) or 0.0
                a1 = a0 + (ev(f.get("Angle", ["360"])[0], values) or FULL)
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
                reps = int(ev(f.get("Repetitions", ["0"])[0], values) or 0)
                if kind == "Rotate":
                    angles = [ev(v, values) or 0.0 for v in f.get("Angle", [])]
                    step = next((a for a in angles if a), 0.0) % FULL
                    target.rotations = sorted({round(norm(k * step), 6) for k in range(reps + 1)})
                elif kind == "Translate":
                    vec = tuple(ev(v, values) or 0.0 for v in f.get("Vector", [])) + (0.0,) * 3
                    vec = vec[:3]
                    target.shifts = [tuple(k * c for c in vec) for k in range(reps + 1)]
        else:
            m = re.match(r'\s*Solid\.(Subtract|Add|Insert|Intersect)\s+"([^"]+)"\s*,\s*"([^"]+)"', code[0])
            if m and m.group(2) in solids and m.group(3) in solids:
                op, a, b = m.group(1), m.group(2), m.group(3)
                if op == "Subtract":
                    solids[a].excluded.append(solids[b])
                    solids[b].consumed = True
                elif op == "Add":
                    solids[a].cells += solids[b].cells
                    solids[a].excluded += solids[b].excluded
    return solids, order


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
        n = int(round((hi - lo) / step)) + 1
        for i in range(n):
            v = lo + i * step
            point = dict(fixed); point[axis] = v
            if self.is_vacuum(point["r"], point["phi"], point["z"]):
                if start is None:
                    start = v
            elif start is not None:
                out.append((start, v - step)); start = None
        if start is not None:
            out.append((start, hi))
        return [(a, b) for a, b in out if b - a > step * 0.5]

    def next_metal_radius(self, phi, z, r0):
        r = r0
        while r < self.rmax + 1e-9 and self.is_vacuum(r, phi, z):
            r += 0.25
        return None if r > self.rmax else r

    def map(self, phi, cols=34, label=""):
        """r–z 剖面图（过给定 φ）：# 金属，. 真空。返回行列表。"""
        dr = self.rmax / cols
        dz = dr * 2.2
        rows = int((self.zmax - self.zmin) / dz) + 1
        lines = [f"[{label}] r–z 剖面（φ={phi:g}°），列=半径 0–{fmt(self.rmax)} mm（每格 {dr:.1f} mm），行=z 从 {fmt(self.zmax)} 到 {fmt(self.zmin)}（每格 {dz:.1f} mm）；"
                 "# 非真空（金属，或在定义的真空区之外）  . 真空"]
        header = " " * 7 + "".join(str(int(round((i * dr) / 10)) if (i * dr) % 10 < dr else " ")[:1] for i in range(cols))
        lines.append(header + "   <- 半径/10 mm")
        for j in range(rows):
            z = self.zmax - j * dz
            row = "".join("." if self.is_vacuum(i * dr + dr / 2, phi, z) else "#" for i in range(cols))
            lines.append(f"z{z:6.0f} {row}")
        return lines


# ---------- 结构识别 ----------

def find(solids, *keywords):
    return [s for s in solids.values() if any(k in s.name.lower() for k in keywords)]


def describe_shape(s):
    box = s.extent()
    if box is None:
        return "无法从建模历史算出尺寸（没有解析出几何单元）"
    r0, r1, z0, z1 = box
    a0, a1, n = s.angle_span()
    kinds = {c.kind for c in s.cells}
    shape = []
    for c in s.cells:
        if c.kind == "cyl":
            shape.append("实心圆柱" if (c.ri or 0) < 1e-9 and c.ro > 0 else f"圆筒（内 {fmt(c.ri)}、外 {fmt(c.ro)}）")
        elif c.kind == "sector":
            if not c.poly:
                continue
            rs = [p[0] for p in c.poly]; zs = [p[1] for p in c.poly]
            rect = len(c.poly) == 4
            shape.append((f"扇形棱柱（r {fmt(min(rs))}–{fmt(max(rs))}，z {fmt(min(zs))}–{fmt(max(zs))}，张角 {fmt(c.a1 - c.a0)}°）" if rect else
                          f"旋转体（轮廓 r–z: " + " → ".join(f"({fmt(a)},{fmt(b)})" for a, b in c.poly) + f"，张角 {fmt(c.a1 - c.a0)}°）"))
        elif c.kind == "box":
            shape.append("长方体")
    text = "，".join(dict.fromkeys(shape))
    if n > 1:
        text += f"，绕 z 轴复制共 {n} 份，中心角 " + "、".join(fmt(norm(a0 + (a1 - a0) / 2 + rot)) for rot in s.rotations[:n]) + "°"
    text += f"；轴向 z {fmt(z0)}–{fmt(z1)}，最大半径 {fmt(r1)}"
    if s.excluded:
        text += "；挖去 " + "、".join(e.name.split(":")[-1] + (f"（{len(e.rotations)} 份）" if len(e.rotations) > 1 else "") for e in s.excluded)
    return text


def settings(history):
    """边界、端口、粒子源、磁场、频率范围等设置的要点（端口按编号只留最后状态，删掉的不列）。"""
    out, ports = [], {}
    for item in history:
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
                out = [t for t in out if not t.startswith("求解器频率范围")] + [f"求解器频率范围 {m.group(1)}–{m.group(2)} GHz（最后一次定义）"]
        parsed = parse_block(code)
        if not parsed:
            continue
        block, f = parsed
        if block == "PredefinedField":
            out.append(f"磁场：{' '.join(f.get('FieldType', []))}，方向分量 {' '.join(f.get('BFieldVector', []))}（沿 z）")
        elif block == "ParticleSource":
            out.append(f"粒子源：{' '.join(f.get('ParticleType', ['电子']))}，加在面 {' '.join(f.get('AddFace', []))}")
        elif block in ("DiscretePort", "Port"):
            num = f.get("PortNumber", ["?"])[0]
            if num == "?" and ":" in caption:
                num = caption.split(":")[-1].strip()
            vol = f.get("Voltage", [])
            p1 = " ".join(f.get("SetP1", [])[1:]) if "SetP1" in f else ""
            p2 = " ".join(f.get("SetP2", [])[1:]) if "SetP2" in f else ""
            where = f"，加在点 ({p1.replace('False ', '')}) 与 ({p2.replace('False ', '')}) 之间" if p1 and p2 else ""
            ports[num] = (f"端口 {num}：{' '.join(f.get('Type', ['波导']))}" + (f"，电压 {vol[0]}{where}" if vol else "") +
                          (f"，z {' '.join(f.get('Zrange', []))}，r 范围 ±{f.get('Xrange', ['?'])[1]}" if "Xrange" in f and "Zrange" in f else ""))
    return list(dict.fromkeys(out)) + list(ports.values())


def solve_lambda(d_a, n, sigma, u_a, b_gauss):
    """手册 (3.7.2)：d_a = 2Nλ sqrt(U_a/(1-σ²) / (1884 N λ B - 4.04e7))，单位 cm、V、高斯。解出 λ（取长波根）。"""
    k = 4 * n * n * u_a / (1 - sigma ** 2)
    a, b, c = k, -(1884 * n * b_gauss * d_a ** 2), 4.04e7 * d_a ** 2
    disc = b * b - 4 * a * c
    if disc <= 0 or a == 0:
        return None
    return (-b + math.sqrt(disc)) / (2 * a)


def mu_range_note(mu):
    for lam_lo, lam_hi, lo, hi in ((8, 40, 1.71, 2.33), (2.5, 3.5, 1.0, 1.57), (0.8, 1.2, 0.89, 1.22)):
        if lo <= mu <= hi:
            return f"{mu:.2f}，落在手册里波长 {lam_lo}–{lam_hi} cm 磁控管的典型范围 {lo}–{hi} 内"
    return f"{mu:.2f}，不在手册列出的三个典型范围（8–40 cm: 1.71–2.33；约 3 cm: 1–1.57；约 1 cm: 0.89–1.22）内"


def describe(project_path, policy=None):
    parameters, history = read_project(project_path)
    values = parameter_values(parameters, policy)
    solids, order = build_model(history, values)
    model = Model(solids)
    L = []

    # ---- 阴极组件 ----
    cath = find(solids, "cathode", "emitter", "endcap")
    emitter = find(solids, "emitter")
    endcaps = find(solids, "endcap")
    cath_solid = [s for s in cath if "hold" not in s.name.lower() and s not in endcaps]   # 含 rod/cathode/emitter，确定半径时再挑
    L.append("## 管型描述（本地从 CST 建模历史树算出；长度 mm，角度°；优化变量按基准值算；不使用任何历史仿真数据）")
    L.append("")
    L.append("### 一、阴极组件")
    for s in cath:
        L.append(f"- {s.name}：{describe_shape(s)}")
    if emitter and cath_solid:
        e0, e1, ez0, ez1 = emitter[0].extent()
        L.append(f"- 发射面：半径 {fmt(e0 if e0 else emitter[0].cells[0].ro)}，z {fmt(ez0)}–{fmt(ez1)}（长 {fmt(ez1 - ez0)}），是阴极中段的一段")

    # ---- 阳极谐振系统 ----
    L.append("")
    L.append("### 二、阳极谐振系统")
    anodes = [s for s in solids.values() if any(len(e.rotations) >= 3 for e in s.excluded)]
    block = None
    if anodes:
        block = max(anodes, key=lambda s: len(s.excluded))
        b0, b1, bz0, bz1 = block.extent()
        tools = [e for e in block.excluded if len(e.rotations) >= 3]
        tools.sort(key=lambda e: -(e.angle_span()[1] - e.angle_span()[0]))
        cav = tools[0]
        n = len(cav.rotations)
        ca0, ca1, _ = cav.angle_span()
        cav_cells = [c for c in cav.cells if c.kind == "sector"]
        cr = [p[0] for c in cav_cells for p in c.poly]; cz = [p[1] for c in cav_cells for p in c.poly]
        r_tip = block.cells[0].ri if block.cells[0].kind == "cyl" else max(cr)
        r_tip_expr = block.cells[0].expr.get("内半径") if block.cells[0].kind == "cyl" else None   # 叶片顶端半径的原始表达式（可能是优化变量，如 anode_in_r）
        r_out = b1
        depth = min(max(cr), r_out) - max(min(cr), r_tip)
        vane = FULL / n - (ca1 - ca0)
        cav_center = norm(ca0 + (ca1 - ca0) / 2)
        vane_center = norm(cav_center + FULL / (2 * n))
        L.append(f"- 阳极块 {block.name}：{describe_shape(block)}")
        L.append(f"- 谐振腔：{n} 个，由 {cav.name.split(':')[-1]} 旋转复制后挖出。单腔张角 {fmt(ca1 - ca0)}°，"
                 f"在阳极块内的径向范围 r {fmt(max(min(cr), r_tip))}–{fmt(min(max(cr), r_out))}（腔深 {fmt(min(max(cr), r_out) - max(min(cr), r_tip))}），"
                 f"轴向 z {fmt(min(cz))}–{fmt(max(cz))}"
                 + ("（贯穿阳极全高）" if abs(min(cz) - bz0) < 1e-6 and abs(max(cz) - bz1) < 1e-6 else ""))
        L.append(f"- 叶片（阳极内半径 r_tip = {fmt(r_tip)} 处）：张角 {fmt(vane)}°，叶缝比（叶片宽/隙缝宽）{mu_range_note(vane / (ca1 - ca0))}")
        inside = [s for s in cath_solid if s.extent()[2] >= bz0 - 5 and s.extent()[3] <= bz1 + 5 and s.extent()[1] < r_tip]
        cath_main = (max(inside, key=lambda s: s.extent()[1]) if inside else (max(cath_solid, key=lambda s: s.extent()[1]) if cath_solid else None))
        cath_solid = [cath_main] if cath_main else []
        L.append(f"- 互作用空间：r < {fmt(r_tip)}，z {fmt(bz0)}–{fmt(bz1)}（阳极全高 {fmt(bz1 - bz0)}）；"
                 + (f"阴极半径 {fmt(cath_main.extent()[1])}（{cath_main.name.split(':')[-1]}），互作用间隙 {fmt(r_tip - cath_main.extent()[1])}" if cath_main else "阴极半径未知"))
        slots = [e for e in tools[1:]]
        for sl in slots:
            sa0, sa1, sn = sl.angle_span()
            sr = [p[0] for c in sl.cells if c.kind == "sector" for p in c.poly]
            sz = [p[1] for c in sl.cells if c.kind == "sector" for p in c.poly]
            L.append(f"- 另有 {sn} 份的 {sl.name.split(':')[-1]}：张角 {fmt(sa1 - sa0)}°，r {fmt(min(sr))}–{fmt(max(sr))}，z {fmt(min(sz))}–{fmt(max(sz))}（与腔同角度中心：{abs(norm(sa0 + (sa1 - sa0) / 2) - cav_center) < 1 or abs(norm(sa0 + (sa1 - sa0) / 2) - cav_center) > FULL - 1}）")
        # ---- 开口 ----
        L.append("")
        L.append("### 三、腔体的开口与输出形式（按空间采样判断，步长 0.5 mm，边界值有 ±0.5 的误差；精确尺寸以第二、四节的数值为准）")

        def covering(phi, z, r):
            """(r, φ, z) 处是哪块金属（实体名）；真空返回 None。"""
            for s_ in model.metal:
                if s_.contains(r, phi, z):
                    return s_.name.split(":")[-1]
            return None

        def spans(ivs):
            return "、".join(f"{fmt(a)}–{fmt(b)}" for a, b in ivs) or "无"

        reach = model.intervals({"phi": cav_center, "r": r_out - 0.5}, "z", bz0, bz1, 0.5)    # 腔到达外壁的 z 段
        outside = model.intervals({"phi": cav_center, "r": r_out + 0.5}, "z", bz0, bz1, 0.5)  # 外壁外侧是真空的 z 段
        both = [(max(a, c), min(b, d)) for a, b in reach for c, d in outside if min(b, d) - max(a, c) > 0.5]
        if both:
            z_mid = (both[0][0] + both[0][1]) / 2
            outer = model.next_metal_radius(cav_center, z_mid, r_out + 0.5)
            L.append(f"- 径向开口：腔到达阳极外壁（r = {fmt(r_out)}）的 z 段是 {spans(reach)}；其中外壁外侧是真空、腔真正开口通到外面的 z 段是 {spans(both)}"
                     + (f"；开口外面是真空区，到 r = {fmt(outer)} 碰到金属（{covering(cav_center, z_mid, outer + 0.3) or '外壁'}）" if outer else "；开口外面直到最大半径都是真空") + "。")
            closed = []
            for a, b in reach:                       # reach 减 outside（按 0.5 mm 网格）
                z = a
                while z < b:
                    if any(c - 0.25 <= z <= d + 0.25 for c, d in outside):
                        z += 0.5
                        continue
                    z0 = z
                    while z < b and not any(c - 0.25 <= z <= d + 0.25 for c, d in outside):
                        z += 0.5
                    closed.append((z0, z - 0.5))
            if closed:
                zc = (closed[0][0] + closed[0][1]) / 2
                L.append(f"- 腔到达外壁但外侧被金属包住的 z 段：{spans(closed)}（包住它的是 {covering(cav_center, zc, r_out + 1.0) or '金属'}），这里腔不开口。")
        elif reach:
            L.append(f"- 径向：腔到达阳极外壁（r = {fmt(r_out)}）的 z 段是 {spans(reach)}，但外壁外侧全部被金属包住，腔不从外壁开口。")
        else:
            L.append(f"- 径向：腔不到达阳极外壁（r = {fmt(r_out)}），腔在阳极块内部封闭。")
        cav_top_open = model.intervals({"phi": cav_center, "z": bz1 + 0.5}, "r", r_tip, max(cr), 0.5) if bz1 + 0.5 <= model.zmax else []
        cav_bot_open = model.intervals({"phi": cav_center, "z": bz0 - 0.5}, "r", r_tip, max(cr), 0.5) if bz0 - 0.5 >= model.zmin else []
        for face, zz, word, opened in (("顶面", bz1 + 0.5, "上方", cav_top_open), ("底面", bz0 - 0.5, "下方", cav_bot_open)):
            if zz < model.zmin or zz > model.zmax:
                continue
            top_v = model.intervals({"phi": vane_center, "z": zz}, "r", 0.0, r_out, 0.5)
            parts = []
            r = r_tip
            for a, b in opened:          # 腔径向范围里，开口段与被盖段交替
                if a > r:
                    parts.append(f"r {fmt(r)}–{fmt(a)} 被 {covering(cav_center, zz, (r + a) / 2) or '金属'} 盖住")
                parts.append(f"r {fmt(a)}–{fmt(b)} 开口")
                r = b
            if r < max(cr) - 0.5:
                parts.append(f"r {fmt(r)}–{fmt(max(cr))} 被 {covering(cav_center, zz, (r + max(cr)) / 2) or '金属'} 盖住")
            L.append(f"- {face}（z = {fmt(bz1 if word == '上方' else bz0)}）{word}：腔的径向范围里 " + "；".join(parts) +
                     f"。互作用空间和叶片正{word}的真空区 r {spans(top_v)}。")
        vane_a0, vane_a1 = cav_center + (ca1 - ca0) / 2, cav_center + FULL / n - (ca1 - ca0) / 2
        vane_slot = model.intervals({"r": (r_tip + r_out) / 2, "z": (bz0 + bz1) / 2}, "phi", vane_a0 + 0.5, vane_a1 - 0.5, 1.0)
        if vane_slot:
            zs = model.intervals({"phi": (vane_slot[0][0] + vane_slot[0][1]) / 2, "r": (r_tip + r_out) / 2}, "z", bz0, bz1, 0.5)
            L.append(f"- 叶片上有狭缝：在叶片角度范围内 φ {spans(vane_slot)}、z {spans(zs)} 是真空（贯穿叶片的缝，衍射输出的典型特征）。")
        else:
            L.append("- 叶片上没有贯穿的狭缝。")
        verdict = []
        axial = bool(cav_top_open or cav_bot_open)
        if axial and both:
            verdict.append(f"全部 {n} 个腔同时从阳极{'顶面' if cav_top_open else '底面'}（轴向，r {spans(cav_top_open or cav_bot_open)}）"
                           f"和阳极外壁（径向，z {spans(both)}）开口通到公共输出区 → 全腔提取（轴向和径向都开口）")
        elif axial:
            verdict.append(f"全部 {n} 个腔在阳极{'顶面' if cav_top_open else '底面'}开口、通到外面公共区域 → 全腔提取（轴向开口）")
        elif both:
            verdict.append(f"全部 {n} 个腔在 z {spans(both)} 经阳极外壁开口通到外侧公共区域 → 全腔提取（径向开口）")
        if not verdict and vane_slot:
            verdict.append("腔体本身不开口、叶片上开贯穿狭缝 → 衍射输出（高频场从叶片间的缝经端面衍射到输出波导）")
        if not verdict:
            verdict.append("腔体既不从端面也不从外壁开口 → 腔体封闭，输出靠单个腔耦合到波导或同轴线（径向或轴向引出）")
        L.append("- 判断：" + "；".join(verdict) + "。")
        verdict_text = "；".join(v.split(" → ")[-1] for v in verdict)
        L.append("- 判断依据是开口位置，不是名称；请结合你对全腔提取、衍射输出、轴向/径向引出这些常见结构的了解核对。")
        open_text = ""
        if both:
            open_text += f"径向：腔在 z {spans(both)} 经阳极外壁（r = {fmt(r_out)}）开口通到外侧真空区" + (f"（到 r = {fmt(outer)}）" if both and outer else "") + "；"
        if cav_top_open:
            open_text += f"轴向：阳极顶面（z = {fmt(bz1)}）上方腔的 r {spans(cav_top_open)} 段开口；"
        if vane_slot:
            open_text += f"叶片上有贯穿狭缝 φ {spans(vane_slot)}；"
        params = dict(r_tip=r_tip, r_tip_expr=r_tip_expr, n=n, cav_center=cav_center, vane_center=vane_center, vane=vane, cav_angle=ca1 - ca0, block=(b0, b1, bz0, bz1), open_text=open_text,
                      cathode_r=cath_main.extent()[1] if cath_main else None,   # 阴极主体半径，B-H 推导用
                      # 阴极主体外半径的参数名（多数管子就是阴极半径那个变量）；开跑前体检认角色用
                      cathode_r_expr=str(cath_main.cells[0].expr.get("外半径", "")).strip() if (cath_main and cath_main.cells) else None,
                      # 阴极半径是不是优化变量（C_260515 的阴极固定，σ 一段的说法不同）；没有策略对象时为 None
                      cathode_variable=(str(cath_main.cells[0].expr.get("外半径", "")).strip() in policy.names) if (policy is not None and cath_main and cath_main.cells) else None,
                      # 叶片顶端半径的参数是不是优化变量（12 腔的 anode_inner_r 是固定参数，B-H 一段不能说它是变量）；没有策略对象时为 None
                      r_tip_variable=(str(r_tip_expr).strip() in policy.names) if (policy is not None and r_tip_expr) else None)
    else:
        L.append("- 没有识别出用旋转复制的工具挖出的谐振腔，阳极结构需从下面的剖面图判断。")
        params = {}

    # ---- 其余部件 ----
    L.append("")
    L.append("### 四、其余部件（按建模顺序）")
    for name in order:
        s = solids[name]
        if s.material.lower().startswith("vac"):
            continue
        if s in cath or s is block or (block and s in block.excluded):
            continue
        L.append(f"- {s.name}：{describe_shape(s)}")
    vacs = [s for s in solids.values() if s.material.lower().startswith("vac") and not s.consumed]
    L.append("- 真空区由这些实体围出：" + "；".join(
        f"{s.name.split(':')[-1]}（{describe_shape(s).split('；轴向')[0]}；z {fmt(s.extent()[2])}–{fmt(s.extent()[3])}，最大半径 {fmt(s.extent()[1])}）"
        if s.extent() is not None else f"{s.name.split(':')[-1]}（{describe_shape(s)}）" for s in vacs))
    L.append("- 工程设置：" + "；".join(settings(history)))
    # ---- 部件随参数的变化：哪个部件的哪个尺寸是哪个参数的表达式（避免把它们当成固定尺寸）----
    if policy is not None:
        deps = {}
        for s_ in solids.values():
            if s_.consumed:
                continue
            for c in s_.cells:
                for key, e in c.expr.items():
                    es = e if isinstance(e, str) else " ".join(e)
                    for v in policy.names:
                        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(v)}(?![A-Za-z0-9_])", es):
                            deps.setdefault(v, []).append(f"{s_.name.split(':')[-1]} 的{key} = {es.strip()}")
        if deps:
            L.append("- 部件尺寸随优化变量的变化（这些部件跟着参数一起变，不是固定尺寸）：")
            for v, items in deps.items():
                L.append(f"  - {v}：" + "；".join(dict.fromkeys(items)))

    # ---- 尺寸与波段 ----
    L.append("")
    L.append("### 五、尺寸与波段")
    va_name = policy.roles["voltage"] if policy is not None else "Va"
    b_name = policy.roles["magnetic_field"] if policy is not None else "Bz"
    if params and cath_solid:
        r_tip, n = params["r_tip"], params["n"]
        rc = cath_solid[0].extent()[1]
        sigma = rc / r_tip
        u_a = values.get(va_name); b = values.get(b_name)
        if u_a and b:
            lam = solve_lambda(2 * r_tip / 10, n, sigma, u_a, b * 1e4)
            if lam:
                L.append(f"- 阳极直径 {fmt(2 * r_tip)} mm、{n} 腔、阴阳极半径比 σ = {sigma:.2f}、电压 {u_a / 1e3:.0f} kV、磁场 {b} T："
                         f"按《磁控管设计手册》(3.7.2) 式反推工作波长 ≈ {lam:.1f} cm，即约 {29.98 / lam:.2f} GHz"
                         f"（手册公式是普通磁控管的工作线关系，相对论磁控管只能当量级参考）。")
                band_text = f"按阳极直径、腔数、阴阳极半径比、电压、磁场用手册 (3.7.2) 式估计约 {29.98 / lam:.1f} GHz（波长 {lam:.1f} cm）"
    L.append(f"- 整机轴向长度 {fmt(model.zmax - model.zmin)} mm（z {fmt(model.zmin)}–{fmt(model.zmax)}），最大半径 {fmt(model.rmax)} mm。")

    # ---- 开头总括：读完这四行就知道管子大概长什么样 ----
    verdict_text = locals().get("verdict_text", "")
    band_text = locals().get("band_text", "")
    head = ["### 一句话总括"]
    if params:
        gap = r_tip - cath_solid[0].extent()[1] if cath_solid else float("nan")
        em_len = (emitter[0].extent()[3] - emitter[0].extent()[2]) if emitter else float("nan")
        freq = next((t.replace("求解器频率范围 ", "") for t in settings(history) if t.startswith("求解器频率范围")), "")
        head.append(f"- {params['n']} 腔、叶片式（扇形腔）阳极的磁控管：阳极内半径 {fmt(params['r_tip'])} mm、外半径 {fmt(params['block'][1])} mm、"
                    f"高 {fmt(params['block'][3] - params['block'][2])} mm，单腔张角 {fmt(params['cav_angle'])}°、叶片张角 {fmt(params['vane'])}°，"
                    f"互作用间隙 {fmt(gap)} mm，发射区长 {fmt(em_len)} mm，阴极两端有端帽。")
        head.append(f"- 输出形式：{verdict_text}。{params.get('open_text', '')}")
        head.append(f"- 波段：{band_text or '未能估计'}" + (f"；工程求解器频率范围 {freq}。" if freq else "。"))
        head.append(f"- 整机轴向 z {fmt(model.zmin)}–{fmt(model.zmax)} mm，最大半径 {fmt(model.rmax)} mm；"
                    f"磁场 {fmt(values.get(b_name) or float('nan'))} T 沿 z 轴；阴极半径 {fmt(cath_solid[0].extent()[1]) if cath_solid else '?'} mm，"
                    f"电压基准值 {fmt((values.get(va_name) or float('nan')) / 1e3)} kV。")
    L[1:1] = head + [""]

    # ---- 剖面图 ----
    L.append("")
    L.append("### 六、剖面图（读法：每一行是一个 z 高度，从左到右半径增大；# 是非真空（金属或在定义的真空区之外），. 是真空；两张图过不同的角度）")
    if params:
        L += model.map(params["cav_center"], label="过腔中心")
        L.append("")
        L += model.map(params["vane_center"], label="过叶片中心")
    return "\n".join(L), model, params


PART_ROLES = {
    "anode": "阳极块（谐振系统的主体）：叶片之间的扇形空间就是谐振腔；腔的数目、形状和尺寸决定波长、特性阻抗和模式分隔（手册第四章）。",
    "cavity": "谐振腔：相邻两片叶片之间的扇形空间，π 模工作时相邻腔的高频场反相。",
    "out_cavity": "输出区的外壁圆筒，内侧真空区到它的内半径为止；全腔提取时它是同轴段的外导体（Shi 等 2017：同轴波导里的输出模式）。",
    "endcap": "阴极两端半径更大的圆盘。作用：挡住电子，不让它从互作用空间两端轴向跑掉（否则起振前电流大增、效率下降甚至不起振）。"
              "尺寸太小或离阳极端面太远会漏电子，太大或太靠近阳极端面易打火、频谱变坏（手册第六章）。"
              "相对论磁控管里端帽把轴向电流损失从约 80% 降到约 12%，双端帽还参与定义模式、抑制轴向模式竞争（HPM 教材第七章）。",
    "emitter": "阴极上真正发射电子的表面，粒子源加在这个面上；它决定了互作用空间里哪一段有电子。",
    "cathode_hold": "阴极的支撑和引出杆，不发射；电压负端加在它上面。",
    "rod": "阴极的支撑杆，不发射。",
    "cathode": "互作用空间的内导体，半径决定阴阳极半径比和互作用间隙。",
    "cold": "冷却水通道：管子工作时一部分电子回轰阳极产生热量，靠阳极冷却系统把热量散掉（手册第九章）。",
    "slot": "耦合缝：把谐振腔和外侧区域连通的窄缝。在同轴磁控管里它相当于隔模带的作用，把内腔和外侧腔耦合起来（手册第十二章）；这里它也是腔往外开口的通道。",
    "shell": "包在阳极外壁外面的金属壳，决定腔体在哪些高度不能往外开口。",
    "baffle": "横在轴上的金属圆盘，把它所在高度的中心的通道堵住，场和功率只能从它外面的环形区走。手册里没有对应条目；"
              "同类结构见 Liu 等 2025（改进的全腔提取磁控管用环形束流收集极把轴向泄漏电流引开、分散沉积，避免阳极等离子体），是否同一用途待核对。",
    "plug": "立在外区的金属板，作用看位置：在谐振腔内部的是调谐销/电感帽，靠扰动腔内磁场区的体积移动频率，插入越深频率越高"
            "（手册第八章；Delvert 等 2023 的倾斜调谐片就是插进腔里缩短谐振体积，顺带降低对着发生器一端端帽处的电场）；"
            "在阳极外侧环形区里的是外扇形腔的隔板，内腔经耦合缝与它们耦合（手册第十二章；He 等 2025：16 叶片、8 个耦合缝、8 个外扇形腔，"
            "再经相邻的同轴波导轴向输出）。按本描述给出的位置判断是哪一种。",
    "mode_converter": "渐变的同轴段（锥形过渡），把同轴段里的高频场过渡到输出波导。手册第五章：同轴-波导型输出器把内导体延伸进波导当激励天线，"
                      "阻抗变换系数 5 到 10；Delvert 等 2023 的渐变同轴段是输出窗前的锥形件，用来抑制传播中的模式竞争并保证功率容量。",
    "coaxial": "同轴输出段：内腔开口汇入的区域，以同轴波导模式（TEM 或 TE_n1）把功率引出；能激发哪种模式取决于电子辐条数（Shi 等 2017）。",
    "chamber": "真空室外壁（同轴段的外导体）。",
    "endface": "输出区底部的环形端盖，把输出区和下面的空间隔开。",
}


def roles_text(solids):
    L = ["### 七、各部件的作用（手册章节和文献来自本地知识库与文献检索；标'待核对'的只读了摘要）", ""]
    for s in solids.values():
        if s.material.lower().startswith("vac") or s.consumed:
            continue
        key = next((k for k in sorted(PART_ROLES, key=len, reverse=True) if k in s.name.lower()), None)
        role = PART_ROLES[key] if key else "作用未收录（知识库和词典里没有这个名称），按上面给出的位置和形状判断。"
        L.append(f"- {s.name}：{role}")
    return L


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project", nargs="?", default="", help="CST 工程文件路径 (.cst)")
    ap.add_argument("--no-policy", action="store_true", help="不套任务参数，用工程文件里的值")
    args = ap.parse_args()
    policy = None
    if not args.no_policy and Path(args.project).stem.lower() == "aco fr":
        try:
            import aco_fr_transplant as A
            policy = A.aco_policy()[1]
        except Exception as e:  # noqa: BLE001
            print(f"[提示] 没套上 ACO FR 任务参数（{e}）")
    if not args.no_policy and policy is None:
        try:
            import sqlite3
            from project_config import get_db_path
            db = sqlite3.connect(f"file:{get_db_path()}?mode=ro", uri=True)
            row = db.execute("SELECT config_json FROM tasks WHERE cst_path LIKE ? ORDER BY created_at DESC",
                             ("%" + Path(args.project).stem + "%",)).fetchone()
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


# ---------- Buneman-Hartree 阈值（知识库：Andreev 2019 式 2，与 HPM 教材式 7.8 同形）----------

M0C2_KEV = 510.999          # m0 c^2 / e，kV
C = 2.99792458e8
E_M = 1.758820e11           # e/m0，C kg^-1；e/(m0 c) = E_M / C，e/(m0 c^2) = E_M / C**2


def v_bh(f_ghz, r_a_mm, r_c_mm, b_t, n):
    """给定频率下第 n 个角向模式的 Buneman-Hartree 阈值电压，kV。"""
    w = 2 * math.pi * f_ghz * 1e9
    r_a, r_c = r_a_mm * 1e-3, r_c_mm * 1e-3
    first = E_M / C ** 2 * b_t * w * (r_a ** 2 - r_c ** 2) / (2 * n) * M0C2_KEV
    x = r_a * w / (C * n)
    return first - M0C2_KEV * (1 - math.sqrt(max(1 - x ** 2, 0.0)))


def bh_derivation_text(info, f0, b_t, variable_b=False, origin="由上面的结构表算出"):
    """本地推导段：由 r_a、r_c、腔数、磁场算基准几何下的阈值，并给出公式让 LLM 按预期频率重算。
    info 是 describe() 返回的 params（r_tip、n、cathode_r；cathode_r_expr、b_expr 有就按它写参数名），f0 是基准频率（GHz），
    b_t 是磁场（T）。磁场是优化变量时（variable_b）b_t 是它的基准值，文字里说明每个设计按自己的磁场代入。
    origin：这几个数的来路（读得出结构时是结构表；读不出时是“物理角色”一栏，见 tube_facts）。"""
    r_a, n = info["r_tip"], info["n"]
    r_c = info.get("cathode_r")
    if r_c is None:
        return ""
    cathode, field = info.get("cathode_r_expr") or "cathode_r", info.get("b_expr") or "Bz"
    v_pi = v_bh(f0, r_a, r_c, b_t, n // 2)
    v_next = v_bh(f0, r_a, r_c, b_t, n // 2 - 1)
    r_a_note = (f"（参数 {info['r_tip_expr']} 的基准值，它是优化变量，每个设计按自己的值代入）"
                if info.get("r_tip_variable") and re.fullmatch(r"[A-Za-z_]\w*", str(info.get("r_tip_expr") or "")) else "")
    b_note = f"（{field} 的基准值；{field} 是优化变量，每个设计按它自己的 {field} 代入）" if variable_b else ""
    return chr(10).join([
        f"本地推导（{origin}；r_a = {r_a:g} mm 是叶片顶端半径{r_a_note}，r_c = {cathode}（基准 {r_c:g} mm），N = {n}，"
        f"π 模 n = {n // 2}，相邻模式 n = {n // 2 - 1}，B = {b_t:g} T{b_note}，频率按 {f0:g} GHz）：",
        f"- 互作用间隙 r_a − r_c = {r_a - r_c:.2f} mm。",
        sigma_text(info),
        f"- Buneman-Hartree 阈值电压（Andreev 2019 式 2，与 C 波段相对论磁控管论文式 3 一致到相对论修正量级）："
        "eV/(m0 c^2) = e B w_n (r_a^2 − r_c^2) / (2 m0 c^2 n) − [1 − sqrt(1 − (r_a w_n/(c n))^2)]，w_n = 2π f。"
        f"π 模（n = {n // 2}）{v_pi:.0f} kV，相邻模式（n = {n // 2 - 1}）{v_next:.0f} kV（{v_next / v_pi:.2f} 倍）。",
        "- Hull 截止（相对论）：V = (m0 c^2/e)[sqrt(1 + (e B r_a/(m0 c))^2 (1 − r_c^2/r_a^2)^2) − 1] = "
        f"{M0C2_KEV * (math.sqrt(1 + (E_M / C * b_t * r_a * 1e-3) ** 2 * (1 - (r_c / r_a) ** 2) ** 2) - 1):.0f} kV。",
        "这些量随 r_a、r_c" + (f"、{field}" if variable_b else "") + " 变化，改 " + cathode + "、anode 内半径"
        + (f" 或 {field} " if variable_b else " ") + "时请按上面的公式重算，不要凭印象报数。"])


# 磁控管设计手册 第三章 表 3.2：阴-阳极直径比 σ = d_c/d_a 在实际磁控管里的范围（计算式 σ = 0.85 − 3.83/N）。
# 表里 N = 22 以上的扫描件数字不清，没有收。
SIGMA_TABLE = {8: (0.37, 0.42), 10: (0.50, 0.53), 12: (0.50, 0.58), 16: (0.60, 0.66), 18: (0.60, 0.68), 20: (0.62, 0.67), 22: (0.63, 0.70)}
SIGMA_NOTE = ("σ 在范围内偏小时电子效率较高，但过分减小有限度：阴极表面高频场弱，互作用空间里高频场与电子轮辐的最佳同步条件不易满足，"
              "工作不稳、效率也不再提高，起振电压还会升高（阴极负荷加重）。σ 高出范围较多时效率下降。"
              "改 cathode_r 时先算 σ，不要把阴极推出范围。")


def sigma_text(info):
    """阴-阳极直径比一段：按本管腔数查手册范围，换算成本管的阴极半径范围。info 是 describe() 返回的 params（r_tip、n、cathode_r）。
    12 腔实测（12-02）：σ < 0.45 的 8 个点没有一个效率 ≥ 12%，手册范围 0.50–0.58 里 161 个点 122 个 ≥ 20%。"""
    r_a, n = info["r_tip"], info["n"]
    r_c = info.get("cathode_r")
    if r_c is None or not n:
        return ""
    sigma0, calc = r_c / r_a, 0.85 - 3.83 / n
    rng = SIGMA_TABLE.get(n)
    if rng:
        head = (f"- 阴-阳极直径比 σ = r_c/r_a：手册（磁控管设计手册 第三章 表 3.2）N = {n} 的实际管子在 {rng[0]:.2f}–{rng[1]:.2f}"
                f"（计算式 σ = 0.85 − 3.83/N 给 {calc:.2f}）；本管 r_a = {r_a:g} mm，对应阴极半径 {rng[0] * r_a:.1f}–{rng[1] * r_a:.1f} mm，"
                f"基准点 σ = {sigma0:.2f}。")
    else:
        head = (f"- 阴-阳极直径比 σ = r_c/r_a：手册（磁控管设计手册 第三章 表 3.2）从 N = 8 起列出实际管子的范围（N = 8 为 0.37–0.42，腔数越多越大），"
                f"没有 N = {n}；计算式 σ = 0.85 − 3.83/N 给 {calc:.2f}，表外仅供参考。本管 r_a = {r_a:g} mm，基准点 σ = {sigma0:.2f}。")
    if info.get("cathode_variable") is False:
        # 阴极固定（C_260515：σ 0.42，低于手册 N = 10 的范围，实测 55%）：不要让 LLM 为了凑范围去改阳极内半径
        return head + ("阴极在本任务里是固定的，σ 随阳极内半径变。手册范围来自常规磁控管，相对论管在 ACO 型上实测偏低"
                       "（ACO FR 的高效点在 σ 0.30–0.40），不要为了凑这个范围去改阳极内半径；阳极内半径的方向看灵敏度和实测。")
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
    给读不出工程结构时用（tube_facts 的话、归档统计的工作比都用它算）。缺数返回 None。配置里直接给的数优先于按角色表取的。"""
    from .bo_cold import TUBE_VALUES
    wr = policy.physics.get("workingRatio") or {}
    n = policy.band["cavities"] if policy.band["cavities"] is not None else wr.get("n")
    values = {key: wr.get(key) or policy.role_value(role) for key, (_label, role) in TUBE_VALUES.items()}
    if not (n and all(values.values())):
        return None
    names = {key: policy.named(role) for key, (_label, role) in TUBE_VALUES.items()}
    return {"r_tip": values["rA"], "r_tip_expr": names["rA"], "r_tip_variable": names["rA"] in policy.names, "n": n,
            "cathode_r": values["rC"], "cathode_r_expr": names["rC"], "cathode_variable": names["rC"] in policy.names,
            "b_expr": names["b"], "b": values["b"], "cathode_name": names["rC"], "field_name": names["b"],
            "source": getattr(policy, "tube_sources", {}).get("cavities")}


def tube_facts(policy):
    """读不出工程结构时给大模型的“管型要点”：腔数和“物理角色”对应的阳极内半径、阴极半径、磁场，加上由它们算出的
    互作用间隙、阴-阳极直径比范围和 Buneman-Hartree 阈值（和读得出结构时是同一段算法）。
    写明哪些没读到，免得大模型把这段当成完整的结构描述。缺数（没有目标频率也算）返回空串：说不了就不硬说。"""
    info = tube_info(policy)
    f0 = policy.target_centers.get(policy.frequency)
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
    lines.append(bh_derivation_text(info, f0, info["b"], bool(info["field_name"] and info["field_name"] in policy.names),
                                    origin="按上面这几个数算出"))
    return "\n".join(lines)


def tube_section(project_path, policy, f0=None, *, described=None):
    """开局提示词里的管型节：结构描述 + 部件作用 + 本地推导（B-H 阈值和阴-阳极直径比）。f0 缺省取频率目标的中心。
    described=(text, model, params) 给定时直接复用，不再重复解析工程建模历史树。"""
    text, model, params = described if described is not None else describe(project_path, policy)
    roles = "\n".join(roles_text(model.solids)) if model is not None else ""
    # 磁场是优化变量时（C_260515 这类）固定参数里没有它，用基准值做推导，文字里说明每个设计按自己的磁场代入
    b_name = policy.named("magnetic_field")
    variable_b = bool(b_name and b_name in policy.names)
    if params and b_name:
        params = {**params, "b_expr": b_name}          # 推导段里写磁场参数的本名（别的管子不一定叫 Bz）
    b_t = float((policy.fixed.get(b_name) or (policy.physical(policy.anchor).get(b_name) if variable_b else 0.0) or 0.0) if b_name else 0.0)
    if f0 is None:
        freq = next((t["name"] for t in policy.targets.values() if t.get("mode") == "target"), None)
        f0 = policy.target_centers.get(freq) if freq else None
    derivation = bh_derivation_text(params, f0, b_t, variable_b) if (params and f0 and b_t) else ""
    if params and not derivation:                      # 没有基准频率或磁场时 B-H 算不了，σ 范围仍然给
        sigma = sigma_text(params)
        derivation = f"本地推导（由上面的结构表算出）：\n{sigma}" if sigma else ""
    return "\n".join(part for part in (text, roles, derivation) if part)
