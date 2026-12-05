"""临时预演（只读）：测试规划用——在各候选接力窗口的第一步上，看相关开关会不会触发、触发后选什么点。
用法: .venv/Scripts/python.exe tools/_windows_preview.py
"""
import copy
import json
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
from scipy.stats import qmc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from engine.bo_cold import ColdBO  # noqa: E402
import launch_relay  # noqa: E402

F = "频率 (GHz)"
WINDOWS = [("B", "sim_063c3f9c85cd", 20), ("A", "sim_5ed73d56b731", 17), ("C", "sim_fb8036800c63", 30), ("BP", "sim_5543529085ec", 15)]
FLAGS = {
    "band": {"band": {"pullIn": True, "rescue": True, "cavities": 12}},
    "pullIn": {"band": {"pullIn": True}},
    "rescue": {"band": {"rescue": True, "cavities": 12}},
    "anchor": {"anchor": {"radius": 0.2}},
    "lock": {"lock": {"margin": 0.02}},
    "tilt": {"tilt": {"wrongShare": 0.3}},
}


def tilt_count(policy, state):
    """照 _candidate_pool 的做法撒覆盖点，单独问 _tilt_coverage 会翻几个。"""
    records = state["records"]
    center = policy._center(records)
    radius = state["radius"]
    lo, hi = (np.zeros(len(policy.names)), np.ones(len(policy.names))) if state["restart"] else (
        np.maximum(0, center - radius), np.minimum(1, center + radius))
    coverage = qmc.Sobol(len(policy.names), scramble=True, seed=(policy.seed + len(records)) % 2**32).random_base2(9)
    return policy._tilt_coverage(state, [*(lo + coverage * (hi - lo))], center, lo, hi)


def describe(p):
    audit = p.get("selection_audit") or {}
    chosen = audit.get("selected_choice") or {}
    return (f"{p['label']} | {p.get('strategy')} | {p.get('band')} | 预测频率 "
            f"{None if chosen.get('predicted_frequency') is None else round(chosen['predicted_frequency'], 4)} | "
            f"可行概率 {None if p.get('feasibility') is None else round(p['feasibility'], 3)} | "
            f"覆盖 {audit.get('coverage_count')} 其他 {audit.get('sensitivity_count')}")


def main():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    for arm, tid, n in WINDOWS:
        cfg = json.loads(db.execute("select config_json from tasks where id=?", (tid,)).fetchone()[0])
        recs = [r for r in json.load(open(ROOT / "backups" / "bo_runs" / tid / "summary.json", encoding="utf-8"))["records"]
                if r.get("metrics")]
        plain = ColdBO(cfg)
        state, _, _ = launch_relay.replay(plain, recs, n)
        state["warm_done"] = True
        records = state["records"]
        best = plain.best(records)
        center = plain._center(records)
        hit = next((r for r in records if np.allclose(r["x"], center)), None)
        band = next(b for b in plain.limits if b.metric == F)
        print(f"\n===== {arm} 的前 {n} 个点：可行点 {'有 (#%d)' % best['index'] if best else '无'}，半径 {state['radius']:.4g}，"
              f"重启 {state['restart']}，中心 #{hit['index'] if hit else None} "
              f"({'活着' if hit and any(r is hit for r in plain._living(records)) else '死的' if hit else ''}，"
              f"峰 {hit['constraints'].get(F) if hit else None}，离带 {band.violation(hit['constraints'][F]) if hit and hit['constraints'].get(F) is not None else None}）")
        living = plain._living(records)
        near = sorted(((band.violation(r["constraints"][F]), r["index"], "活" if any(q is r for q in living) else "死",
                        round(r["constraints"][F], 4)) for r in records
                       if r["constraints"].get(F) is not None and band.violation(r["constraints"][F]) <= 0.15), key=lambda t: t[0])
        print("  峰离带 ≤ 0.15 的点（离带, 编号, 死活, 峰）:", near[:8])
        t = time.time()
        base = plain.propose(copy.deepcopy(state))
        print(f"  [关]   {describe(base)}")
        picks = {"band": ("band",), "pullIn": ("pullIn",), "rescue": ("rescue",), "anchor": ("anchor",), "lock": ("lock",), "tilt": ("tilt",)}
        for name, bo in FLAGS.items():
            if name in ("anchor", "lock") and best is None:
                continue
            if name in ("band", "pullIn", "rescue", "tilt") and best is not None:
                continue
            policy = ColdBO({**cfg, "algo": {**cfg["algo"], "bo": {**cfg["algo"]["bo"], **bo}}})
            t = time.time()
            p = policy.propose(copy.deepcopy(state))
            same = np.allclose(p["x"], base["x"])
            extra = f" | 倾斜翻了 {tilt_count(policy, state)} 个" if name == "tilt" else ""
            if name in ("band", "pullIn", "rescue"):
                extra += f" | 下一个目标 {policy._band_target(state)}"
            print(f"  [{name}] {describe(p)} | {'和关着时同一个点' if same else '换了点'} | {time.time() - t:.1f}s{extra}")


if __name__ == "__main__":
    main()
