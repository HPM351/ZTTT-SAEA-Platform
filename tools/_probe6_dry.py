"""干跑：第六批探针的两个设计（B′ 的死中心 #3 只改阴极电压；从 A16_fixstart 缝长 +0.2 mm 再走一步），
核对整张参数表。只读，不仿真。用法: .venv/Scripts/python.exe tools/_probe6_dry.py
"""
import io
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import launch_r3  # noqa: E402  它会把标准输出包成 UTF-8，这里不要再包一层（旧包装被回收时会关掉底层缓冲）
from engine.bo_cold import ColdBO  # noqa: E402

ORDER = ["anode_cavity_r", "anode_cavity_angle", "cathode_r", "slot_angle", "slot_z2", "plug_angle", "Va"]
CATH, VA = 11.15, 494306.0
policy = ColdBO(launch_r3.build_config("C"))


def table(values):
    x = (np.array(values, dtype=float) - policy.low) / policy.width
    return policy.physical(list(x)), float(policy.working_ratio_at(list(x)))


def diff(a, b):
    return {k: (a.get(k), b.get(k)) for k in set(a) | set(b) if a.get(k) != b.get(k)}


bp = json.load(open(ROOT / "backups" / "bo_runs" / "sim_5543529085ec" / "summary.json", encoding="utf-8"))
ref = bp["parameters_by_point"]["3"]
r3 = next(q for q in bp["records"] if q["index"] == 3)
vals = [ref[n] for n in ORDER]
p0, wr0 = table(vals)
fixed = list(vals)
fixed[2], fixed[6] = CATH, VA
p2, wr2 = table(fixed)
print("原 B′ #3：读数 %.5f GW，峰 %.4f GHz" % (r3["metrics"].get("功率 (GW)") or 0, r3["constraints"]["频率 (GHz)"]))
print("   7 变量:", [round(v, 3) for v in vals])
print("   还原原点参数表不一致的项:", diff(p0, ref) or "无")
print("   工作比 %.2f → %.2f" % (wr0, wr2))
print("   变体 7 变量:", [round(v, 3) for v in fixed])
print("   和原点不同的项:", diff(ref, p2))

d = {q["key"]: q for q in json.load(open(ROOT / "backups" / "probes" / "trust_probe_20261204" / "results.json", encoding="utf-8"))}
a16 = d["A16_fixstart"]["params"]
chain = [a16[n] for n in ORDER]
chain[4] = round(chain[4] + 0.2, 2)
p3, wr3 = table(chain)
c = d["A16_fixstart"]["assessed"]["constraints"]
print("链条第二步（从 A16_fixstart 出发；它实测 %.3f GW、峰 %.4f GHz）" % (c["功率 (GW)"], c["频率 (GHz)"]))
print("   7 变量:", [round(v, 3) for v in chain], "| 工作比 %.2f" % wr3)
print("   和 A16_fixstart 不同的项:", diff(a16, p3))
