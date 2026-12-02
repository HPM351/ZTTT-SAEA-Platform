"""管型摘要原型：本地解析 CST 建模历史树，整理成带数值的结构表，代替 VBA 原文给 LLM（用户 12-01 提的“表述方式”“本地检查结构”）。

读工程目录里的 Model/Parameters.json 和 Model/3D/ModelHistory.json（只读），按 llm_hooks.HISTORY_KEEP 挑条目，
把几何条目（圆柱/旋转体/变换/布尔）解析成“名称、材料、尺寸表达式（按本次任务参数算出的数值）”，
边界、端口、粒子源、磁场、激励信号保留设置项，求解器数值设置只留标题。解析不了的条目原样保留标题。
参数值取任务的基准值和固定值，任务没列的取工程里的值（与 llm_hooks.model_history_text 同一口径）。

用法:
    .venv/Scripts/python.exe tools/tube_summary.py [工程路径]      # 打印 ACO FR（默认）或指定工程的摘要
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import llm_hooks  # noqa: E402

BOILERPLATE = {"Reset", "Create", "Component", "MultipleObjects", "GroupObjects", "MultipleSelection", "Destination",
               "InvertPickedPoints", "UsePickedPoints", "Mode", "Height", "RadiusRatio", "NSteps", "SplitClosedEdges",
               "SegmentedProfile", "SimplifySolid", "UseAdvancedSegmentedRotation", "CutEndOff", "Origin", "Rvector",
               "Zvector", "Center", "Xcenter", "Ycenter", "Segments", "LoadContentForModify", "OriginX", "OriginY",
               "OriginZ", "XcenterFx", "YcenterFx"}
PHYSICS_BLOCKS = ("Boundary", "DiscretePort", "Port", "ParticleSource", "PredefinedField", "TimeSignal")
PORT_KEYS = ("PortNumber", "Type", "Impedance", "Voltage", "NumberOfModes", "Orientation", "Xrange", "Yrange", "Zrange",
             "Radius", "Monitor", "SetP1", "SetP2")          # 端口块里只有这些和物理有关
SKIP = ("delete monitor", "delete pic phase space monitor", "delete probe", "delete time monitor", "define frequency range")
GEOMETRY_BLOCKS = ("Cylinder", "Brick", "Cone", "Sphere", "Torus", "Rotate", "Transform", "Extrude", "Sweep")


def read_project(project_path):
    folder = Path(project_path)
    if not (folder / "Model").is_dir():
        folder = folder.with_suffix("")
    parameters = json.loads((folder / "Model" / "Parameters.json").read_text(encoding="utf-8"))["parameters"]
    history = json.loads((folder / "Model" / "3D" / "ModelHistory.json").read_text(encoding="utf-8"))["history"]
    return parameters, history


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


def show(expression, values):
    value = ev(expression, values)
    return f"{expression} ({fmt(value)})" if value is not None else str(expression)


def geometry_line(block, fields, values):
    name = fields.get("Name", ["?"])[0]
    material = fields.get("Material", [""])[0]
    if block in ("Cylinder", "Cone", "Sphere", "Torus"):
        parts = [f"{block.lower()} \"{name}\""]
        if material:
            parts.append(f"材料 {material}")
        for key in ("InnerRadius", "OuterRadius", "Radius", "Rcenter", "A", "B", "C", "TopRadius", "BottomRadius"):
            if key in fields:
                parts.append(f"{key} {show(fields[key][0], values)}")
        for key in ("Zrange", "Xrange", "Yrange", "Axis", "Xcenter", "Ycenter", "Zcenter"):
            if key in fields:
                parts.append(f"{key} " + " – ".join(show(v, values) for v in fields[key]))
        return "; ".join(parts)
    if block == "Brick":
        parts = [f"brick \"{name}\""]
        if material:
            parts.append(f"材料 {material}")
        for key in ("Xrange", "Yrange", "Zrange"):
            if key in fields:
                parts.append(f"{key} " + " – ".join(show(v, values) for v in fields[key]))
        return "; ".join(parts)
    if block == "Rotate":
        profile = [f"({fmt(ev(fields['Point'][0], values))}, {fmt(ev(fields['Point'][1], values))})"] if "Point" in fields else []
        for key in ("LineTo", "ArcTo"):
            for i in range(0, len(fields.get(key, [])) - 1, 2):
                a, b = ev(fields[key][i], values), ev(fields[key][i + 1], values)
                profile.append(f"({fmt(a) if a is not None else fields[key][i]}, {fmt(b) if b is not None else fields[key][i + 1]})")
        parts = [f"rotate \"{name}\""]
        if material:
            parts.append(f"材料 {material}")
        if "StartAngle" in fields:
            parts.append(f"起始角 {show(fields['StartAngle'][0], values)}")
        if "Angle" in fields:
            parts.append(f"张角 {show(fields['Angle'][0], values)}")
        parts.append("轮廓 (r, z) mm: " + " → ".join(profile))
        return "; ".join(parts)
    if block == "Transform":
        kind = fields.get("Transform", [""])[-1]
        name = fields.get("Name", ["?"])[0]
        if kind == "Rotate":
            angles = [ev(v, values) for v in fields.get("Angle", [])]
            axis = "xyz"[next((i for i, a in enumerate(angles) if a), 0)] if any(angles) else "?"
            raw = next((a for a in angles if a), None)
            step = raw % 360 if raw is not None else None      # CST 按 360° 取余（12 腔插板写的是 7260°，等效 60°）
            copies = 1 + int(ev(fields.get("Repetitions", ["0"])[0], values) or 0)
            angle_text = f"{fmt(raw)}°" if step in (None, raw) else f"{fmt(raw)}°（取余后 {fmt(step)}°）"
            return f"rotate-copy \"{name}\": 绕 {axis} 轴每 {angle_text} 复制，共 {copies} 个（含原件）"
        if kind == "Translate":
            vector = fields.get("Vector", [])
            copies = 1 + int(ev(fields.get("Repetitions", ["0"])[0], values) or 0)
            return f"translate-copy \"{name}\": 平移向量 ({', '.join(show(v, values) for v in vector)})，共 {copies} 个（含原件）"
        return f"transform \"{name}\": {kind}"
    return f"{block.lower()} \"{name}\""


def rotate_copies(project_path, values=None):
    """历史里每个 rotate-copy 的份数（含原件）：{实体名: 份数}。"""
    _, history = read_project(project_path)
    copies = {}
    for item in history:
        parsed = parse_block([str(line) for line in (item.get("code") or []) if str(line).strip()])
        if not parsed or parsed[0] != "Transform" or parsed[1].get("Transform", [""])[-1] != "Rotate":
            continue
        count = ev(parsed[1].get("Repetitions", ["0"])[0], values or {})
        copies[parsed[1].get("Name", ["?"])[0]] = 1 + int(count or 0)
    return copies


def tube_summary(project_path, policy=None):
    parameters, history = read_project(project_path)
    values = parameter_values(parameters, policy)
    lines = ["管型摘要（本地从 CST 建模历史树解析；长度 mm，角度°；括号里是按本次任务参数算出的数值；"
             "优化变量按基准值算）", "", "参数:"]
    for p in parameters:
        name = str(p.get("name", ""))
        role = ""
        if policy is not None and name in policy.names:
            index = policy.names.index(name)
            role = f" [优化变量 {fmt(policy.low[index])}–{fmt(policy.high[index])}]"
        elif policy is not None:
            role = " [固定]"
        lines.append(f"  {name} = {fmt(values.get(name, 'nan'))} {p.get('descr') or ''}{role}".rstrip())
    from tube_describe import settings  # 延迟导入，避免循环
    facts = settings(history)
    if facts:
        lines += ["", "工程设置：" + "；".join(facts)]
    lines += ["", "结构（按建模顺序；每条缩进行是一个实体或操作）:"]
    seen = set()
    for item in history:
        caption = str(item.get("caption") or "")
        code = [str(line).rstrip() for line in (item.get("code") or []) if str(line).strip()]
        if not caption.startswith(llm_hooks.HISTORY_KEEP) or not code or caption.startswith(SKIP):
            continue
        parsed = parse_block(code)
        if parsed:
            block, fields = parsed
            if block in GEOMETRY_BLOCKS:
                line = "  " + geometry_line(block, fields, values)
            elif block in PHYSICS_BLOCKS:
                keys = PORT_KEYS if block in ("Port", "DiscretePort") else None
                keep = {k: v for k, v in fields.items() if k not in BOILERPLATE and k not in ("Name", "Material")
                        and (keys is None or k in keys)}
                line = f"  {caption}: " + "; ".join(f"{k} {' '.join(v)}" for k, v in keep.items())
            else:
                line = f"  {caption}"
        else:
            line = "  " + caption if not re.match(r"(Solid|Component|Pick)\.", code[0]) else f"  {caption}: {code[0].strip()}"
        if line in seen:
            continue
        seen.add(line)
        lines.append(line)
    return "\n".join(lines)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # 原地重设编码；新建包装会让被替换的那层关闭底层缓冲
    path = sys.argv[1] if len(sys.argv) > 1 else r"F:\cst files\ACO for report\ACO FR.cst"
    text = tube_summary(path)
    print(text)
    print(f"\n字符数 {len(text)}，行数 {text.count(chr(10)) + 1}")


if __name__ == "__main__":
    main()
