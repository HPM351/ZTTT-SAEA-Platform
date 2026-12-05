"""临时脚本（只读）：信赖域中心两条修法的离线重放。对 A、B、B′、C 的每个搜索步，用该步之前的真实记录重建 state，
打开 deadCenters / challengers，算出反事实的选点，再到全部真实数据（A、B、B′、C、R1 共 5 条轨迹）里找最近的已仿真点，
看它的实测结果。没有仿真器，这只是“规则会不会把搜索带向已知的好点”的检查，不是优化结果。
用法：python tools/trust_replay.py [one|multi]
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from engine.bo_cold import ColdBO  # noqa: E402

F, P, E = "频率 (GHz)", "功率 (GW)", "效率 (%)"
RUNS = [("A", "sim_5ed73d56b731"), ("B", "sim_063c3f9c85cd"), ("B′", "sim_5543529085ec"), ("C", "sim_fb8036800c63"),
        ("R1", "sim_51929fc1a9c2")]
SHORTEST = {"anode_cavity_r": "腔", "anode_cavity_angle": "腔角", "cathode_r": "阴极", "slot_angle": "缝角", "slot_z2": "缝长",
            "plug_angle": "挡板", "Va": "Va"}


def load_all():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    out = {}
    for tag, tid in RUNS:
        cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (tid,)).fetchone()[0])
        s = json.load(io.open(ROOT / "backups" / "bo_runs" / tid / "summary.json", encoding="utf-8"))
        out[tag] = (ColdBO(cfg), s["records"], s["parameters_by_point"])
    db.close()
    return out


def fmt_point(policy, x):
    p = policy.physical(x)
    return " ".join(f"{SHORTEST[n]} {p[n] / 1e3:.0f}" if n == "Va" else f"{SHORTEST[n]} {p[n]:.2f}" for n in policy.names)


def outcome(r):
    c, m = r.get("constraints") or {}, r.get("metrics") or {}
    if c.get(P) is None:
        return "无读数"
    return f"{c[P]:.2f} GW / {c.get(F):.3f} GHz / 效率 {m.get(E, float('nan')):.0f}%{'，可行' if r.get('feasible') else ''}"


def nearest(x, pool, skip=()):
    best = None
    for tag, r, xx in pool:
        if r["index"] in skip and tag in skip:
            continue
        d = float(np.max(np.abs(xx - x)))
        if best is None or d < best[0]:
            best = (d, tag, r)
    return best


def state_at(records, target):
    return {"records": records, "pending": None, "radius": target["radius"], "restart": target["restart"], "successes": 0,
            "failures": 0, "training_seen": 0, "network": None, "predictor_errors": []}


data = load_all()
pool = [(tag, r, np.array(r["x"])) for tag, (policy, recs, pbp) in data.items() for r in recs if not r.get("error")]
print(f"真实数据 {len(pool)} 个点，来自 {list(data)}")
mode = sys.argv[1] if len(sys.argv) > 1 else "one"

if mode == "one":
    for tag in ("A", "B", "B′", "C"):
        policy, recs, pbp = data[tag]
        policy.trust.update(deadCenters=True, challengers=True)
        n_init = len(policy.initial)
        print(f"\n===== {tag}：每一步的反事实选点（只在中心或选点变了时列出）=====")
        changed = 0
        for target in recs:
            if target["phase"] != "search" or target.get("quota"):
                continue
            hist = recs[:target["index"] - 1]
            state = state_at(hist, target)
            old_center = policy._center(hist)
            old_pick = policy._search({**state, "challenger": None, "challenger_cooldown": 0, "challengers_tried": []}) if False else None
            # 关闭时的中心（对照）
            flags = dict(policy.trust)
            policy.trust.update(deadCenters=False, challengers=False)
            base = policy._search(state_at(hist, target))
            policy.trust.update(flags)
            pick = policy.propose(state)
            session = state.get("challenger")
            center_idx = next((r["index"] for r in hist if np.allclose(r["x"], policy._center(hist))), None)
            moved = not np.allclose(pick["x"], base["x"])
            if not moved:
                continue
            changed += 1
            d, ntag, nr = nearest(np.array(pick["x"]), pool)
            choice = pick["selection_audit"]["selected_choice"]
            kind = f"挑战者(以 #{session['index']} {session['objective']:.2f} GW 为中心，剩 {session['left']})" if session else "中心"
            print(f"#{target['index']:2d} 实际 {fmt_point(policy, base['x'])} → {outcome(target)}")
            print(f"    反事实 [{kind}] {fmt_point(policy, pick['x'])} | GP 预测 频率 {choice['predicted_frequency']:.3f} 功率 {choice['predicted_objective']:.2f} 可行概率 {pick['feasibility']:.2f}")
            print(f"    最近的已仿真点：{ntag} #{nr['index']}（距离 {d:.3f}）→ {outcome(nr)}")
        print(f"  {tag}：{changed} 步的选点变了")

else:
    # multi：从真实轨迹的某一步起，反事实选点若与某个已仿真点足够近（切比雪夫 ≤ 0.02），就把那次仿真的结果当作它的结果，
    # 继续往下走；找不到就停。只能走出现有数据覆盖到的地方。
    TOL = 0.02
    for tag, start in (("C", 21), ("A", 21), ("B", 33)):
        policy, recs, pbp = data[tag]
        policy.trust.update(deadCenters=True, challengers=True)
        first = next(r for r in recs if r["index"] == start)
        state = state_at(recs[:start - 1], first)
        used = set()
        print(f"\n===== {tag} 从第 {start} 步起的替代重放（容差 {TOL}）=====")
        for step in range(12):
            n = len(state["records"]) + 1
            if policy.quota_step(state) is not None:          # 名额步不属于 GP，跳过（按真实轨迹里的那一步继续）
                real = next((r for r in recs if r["index"] == n), None)
                if real is None:
                    break
                policy.observe(state, {**real, "quota": real.get("quota") or {"skip": True}}, real["metrics"], 1.0)
                continue
            pick = policy.propose(state)
            if pick is None:
                break
            d, ntag, nr = nearest(np.array(pick["x"]), [(t, r, x) for t, r, x in pool if not (t == tag and r["index"] >= n)])
            session = state.get("challenger")
            kind = f"挑战者(#{session['index']})" if pick.get("challenger") else "GP"
            real = next((r for r in recs if r["index"] == n), None)
            if d > TOL:
                print(f"  第 {n} 步 [{kind}] {fmt_point(policy, pick['x'])} | 最近点 {ntag} #{nr['index']} 距离 {d:.3f}，超出容差，停")
                break
            policy.observe(state, pick, nr["metrics"], 1.0)
            best = policy.best(state["records"])
            print(f"  第 {n} 步 [{kind}] {fmt_point(policy, pick['x'])} ≈ {ntag} #{nr['index']}（{d:.3f}）→ {outcome(nr)}"
                  + (f" | 当前最佳 {best['objective']:.3f}" if best else "")
                  + (f" | 真实轨迹这一步：{outcome(real)}" if real else ""))
        best = policy.best(state["records"])
        real_best = max((r["objective"] for r in recs[:len(state["records"])] if r.get("feasible")), default=None)
        print(f"  替代重放 {len(state['records']) - start + 1} 步后的最佳：{best and round(best['objective'], 3)} | 真实轨迹同一步数的最佳：{real_best and round(real_best, 3)}")
