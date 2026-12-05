"""临时统计（只读）：回答“预测只出带一点点（半带宽以内）的点，算不算计算与仿真之间的误差”。
(1) 同一根管、同一个带（5.72–5.88）的历次运行里，按“选点时的预测频率”分三档，看活着的点实测进带的比例；
(2) C 前 30 点的状态上，锁频的硬砍和“软限制”（出带不超过 soft 的不砍）各留多少候选。
用法: .venv/Scripts/python.exe tools/_soft_zone_stats.py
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
from engine.bo_cold import ColdBO, gp  # noqa: E402
import launch_relay  # noqa: E402

F = "频率 (GHz)"
LOW, HIGH = 5.72, 5.88
RUNS = ["sim_5ed73d56b731", "sim_063c3f9c85cd", "sim_5543529085ec", "sim_fb8036800c63", "sim_51929fc1a9c2",
        "sim_d23e7cda6e6b", "sim_47e4ecdb597c", "sim_f87bfed9deab", "sim_3f073d143184", "sim_91150fd62d86"]


def zone(f):
    if HIGH < f <= HIGH + 0.08 or LOW - 0.08 <= f < LOW:
        return "略出带（≤ 0.08）"
    return "带内" if LOW <= f <= HIGH else "出带较远（> 0.08）"


def history():
    rows = []
    for tid in RUNS:
        path = ROOT / "backups" / "bo_runs" / tid / "summary.json"
        if not path.exists():
            continue
        for r in json.loads(path.read_text(encoding="utf-8"))["records"]:
            if r.get("phase") != "search" or r.get("error"):
                continue
            predicted = ((r.get("selection_audit") or {}).get("selected_choice") or {}).get("predicted_frequency")
            measured = (r.get("constraints") or {}).get(F)
            power = (r.get("constraints") or {}).get("功率 (GW)")
            if predicted is None or measured is None or power is None or power < 0.05:
                continue                                   # 死点的峰是噪声，不算
            rows.append((zone(predicted), LOW <= measured <= HIGH, abs(measured - predicted), r.get("feasible")))
    print("=== 历次运行里活着的搜索点（按选点时的预测频率分档）===")
    for name in ("带内", "略出带（≤ 0.08）", "出带较远（> 0.08）"):
        part = [q for q in rows if q[0] == name]
        if part:
            print(f"  {name:14s} {len(part):3d} 个：实测在带内 {sum(q[1] for q in part):2d}（{np.mean([q[1] for q in part]):.0%}），"
                  f"可行 {sum(bool(q[3]) for q in part):2d}，|实测 − 预测| 中位 {np.median([q[2] for q in part]):.3f} GHz")


def window():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", ("sim_fb8036800c63",)).fetchone()[0])
    db.close()
    recs = [r for r in json.loads((ROOT / "backups" / "bo_runs" / "sim_fb8036800c63" / "summary.json").read_text(encoding="utf-8"))["records"]
            if r.get("metrics")]
    plain = ColdBO(cfg)
    state, _, _ = launch_relay.replay(plain, recs, 30)
    state["warm_done"] = True
    on = ColdBO({**cfg, "algo": {**cfg["algo"], "bo": {**cfg["algo"]["bo"], "lock": {"margin": 0.02}}}})
    records = state["records"]
    pool, labels, _ = on._candidate_pool(copy.deepcopy(state))
    priors = (on._kernel_prior(records), on._fit_physics_prior(records)[1])
    rows = [r for r in records if r["constraints"][F] is not None]
    model = gp([r["x"] for r in rows], [r["constraints"][F] for r in rows], length_scale_prior=priors[0], physics_prior=priors[1])
    mu = np.asarray(model.predict(np.asarray(pool, dtype=float)))
    band = next(b for b in on.limits if b.metric == F)
    inside = (mu >= band.low + 0.02) & (mu <= band.high - 0.02)
    slight = ~inside & (mu >= band.low - 0.08) & (mu <= band.high + 0.08)
    print(f"\n=== C 前 30 点的状态：候选池 {len(pool)} 个的预测频率 ===")
    print(f"  带内（留余量 0.02）{int(inside.sum())} 个 | 略出带（半带宽 0.08 以内，硬砍会砍掉、软限制会留下）{int(slight.sum())} 个 | 出带更远 {int((~inside & ~slight).sum())} 个")
    below = int((slight & (mu < band.low)).sum())
    print(f"  略出带的里面：在下缘外 {below} 个，在上缘外 {int(slight.sum()) - below} 个")


if __name__ == "__main__":
    history()
    window()
