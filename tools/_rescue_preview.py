"""临时预演（只读）：救活的自动触发——把原运行前 n 个点装回状态，让引擎自己挑救活的出发点、自己算阴极电压，
和 12-04 手工探针挑的点、算的数对比。不提交仿真。
用法: .venv/Scripts/python.exe tools/_rescue_preview.py
"""
import copy
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from engine.bo_cold import ColdBO  # noqa: E402
import launch_relay  # noqa: E402

F = "频率 (GHz)"
WINDOWS = [("A", "sim_5ed73d56b731", 17), ("A", "sim_5ed73d56b731", 19), ("B′", "sim_5543529085ec", 15),
           ("B′", "sim_5543529085ec", 23), ("B", "sim_063c3f9c85cd", 23)]
# 12-04 手工探针的设计（腔半径 / 腔角 / 阴极 / 缝角 / 缝长 / 挡板角 / 电压）
MANUAL = {"A": ("A16_fixstart", [29.17, 16.50, 11.15, 8.52, 30.10, 18.01, 494306]),
          "B′": ("BP3_fixstart", [31.19, 21.54, 11.15, 7.35, 36.56, 20.67, 494306])}
ORDER = ["anode_cavity_r", "anode_cavity_angle", "cathode_r", "slot_angle", "slot_z2", "plug_angle", "Va"]


def values(policy, x):
    p = policy.physical(x)
    return [round(p[k], 2) for k in ORDER]


def main():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    for arm, tid, n in WINDOWS:
        cfg = json.loads(db.execute("select config_json from tasks where id=?", (tid,)).fetchone()[0])
        recs = [r for r in json.loads((ROOT / "backups" / "bo_runs" / tid / "summary.json").read_text(encoding="utf-8"))["records"]
                if r.get("metrics")]
        for reach in (0.15, 0.10):
            policy = ColdBO({**cfg, "algo": {**cfg["algo"], "bo": {**cfg["algo"]["bo"], "band": {
                "pullIn": True, "rescue": True, "cavities": 12, "reach": reach}}}})
            state, _, _ = launch_relay.replay(policy, recs, n)
            state["warm_done"] = True
            kind, target = policy._band_target(state)
            if target is None:
                print(f"{arm} 前 {n} 点，离带阈值 {reach}：引擎不进带，照常选点")
                continue
            line = f"{arm} 前 {n} 点，离带阈值 {reach}：引擎选 {policy.BAND_LABELS[kind]}，从 #{target['index']} 出发"
            if kind == "rescue":
                p = policy.propose(copy.deepcopy(state))
                v = values(policy, p["x"])
                name, m = MANUAL[arm]
                same = [a == b for a, b in zip(v, m)]
                line += (f"\n    引擎算出的设计 {v}，记号 {p.get('label')} / {p.get('band')}"
                         f"\n    手工探针 {name} {m}；逐项相同 {same}")
            print(line)


if __name__ == "__main__":
    main()
