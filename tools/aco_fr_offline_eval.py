"""换管子测试的离线评价：对 LLM 给出的设计，按归档里的已知点（活/死）和 B-H 工作比做预判。只用归档做评价，不进提示词。

用法: .venv/Scripts/python.exe tools/aco_fr_offline_eval.py <回答目录名> [<回答目录名> ...]
      回答目录在 backups/probes/ 下，里面有 answer_T.json / answer_L.json。
"""
import io
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine.llm_advisor import extract_json  # noqa: E402
import aco_fr_local_derivation as D  # noqa: E402
import aco_fr_transplant as A  # noqa: E402

BASE = A.BASELINE
RANGE = {"Va": 90e3, "cathode_r": 4.0, "anode_out_r": 10.0, "anode_in_r": 8.0}
SCALE = np.array([5e4, 1.0, 1.0, 1.0])


def dist(p, q):
    return float(np.linalg.norm((np.array([q["Va"], q["cathode_r"], q["anode_in_r"], q["anode_out_r"]]) -
                                 np.array([p["Va"], p["cathode_r"], p["anode_in_r"], p["anode_out_r"]])) / SCALE))


def hedge(p):
    """相对基准点的最小改动：动了几个变量、最大的相对改动。"""
    changed = {k: abs(p[k] - BASE[k]) / RANGE[k] for k in BASE if abs(p[k] - BASE[k]) > 1e-6}
    return len(changed), (max(changed.values()) * 100 if changed else 0.0)


def main():
    known = D.known_points()
    alive = [(q, eff, fr) for q, eff, fr in known if eff is not None and eff >= 20]
    dead = [(q, eff, fr) for q, eff, fr in known if eff is None or eff < 2]
    print(f"已知点 {len(known)}：起振高效（≥20%）{len(alive)} 个，死（<2%）{len(dead)} 个。距离按 Va 50 kV 与 1 mm 等权归一化。")
    for name in sys.argv[1:]:
        for arm in ("T", "L"):
            path = ROOT / "backups" / "probes" / name / f"answer_{arm}.json"
            if not path.exists():
                continue
            payload = extract_json(path.read_text(encoding="utf-8")) or {}
            print(f"\n### {name} 组 {arm}（{A.ARMS[arm]}）")
            print("| 设计 | Va kV | cathode | in | out | 间隙 | 腔深 | Va/V_BH(π)@2.45 | 离最近活点 | 离最近死点 | 最近活点（效率，频率，间隙，腔深） | 动了几个变量/最大改动 | 自评 |")
            print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
            for k, d in enumerate(payload.get("designs") or []):
                p = d["params"]; q = D.derive(p, 2.45)
                na = min(alive, key=lambda a: dist(p, a[0]))
                nd = min(dead, key=lambda x: dist(p, x[0]))
                nq = D.derive(na[0], 2.45)
                n_ch, mx = hedge(p)
                print(f"| {k + 1} | {p['Va'] / 1e3:.0f} | {p['cathode_r']:.2f} | {p['anode_in_r']:.2f} | {p['anode_out_r']:.2f} | {q['gap']:.2f} | {q['depth']:.2f} | "
                      f"{p['Va'] / 1e3 / q['V_BH_pi']:.2f} | {dist(p, na[0]):.2f} | {dist(p, nd[0]):.2f} | "
                      f"{na[0]['Va'] / 1e3:.0f}/{na[0]['cathode_r']:.2f}/{na[0]['anode_in_r']:.2f}/{na[0]['anode_out_r']:.2f} → {na[1]:.0f}%，{na[2]:.2f} GHz，间隙 {nq['gap']:.1f}，腔深 {nq['depth']:.1f} | "
                      f"{n_ch} 个/{mx:.0f}% | {d.get('confidence')} |")


if __name__ == "__main__":
    main()
