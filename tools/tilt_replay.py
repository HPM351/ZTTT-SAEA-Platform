"""非对称可行域的离线预演（12-04，用户提出：温和倾斜，对半分改成三七开，只倾斜与频率相关的参数）。

做法：引擎的候选池照旧撒；之后把落在“斜率反方向一侧”的候选点，随机取一部分沿相关参数照中心镜像到另一侧，
反方向一侧约占 30%（引擎开关 bo.tilt = {"wrongShare": 0.3}，镜像多少由引擎按这个比例算）。
“相关参数” = 全量程对频率的影响 ≥ 0.05 GHz 且重采样符号稳定度 ≥ 80% 的变量；判断一侧只看这些参数，其余参数照旧对称。
只在还没有可行点、中心活着、峰在带外时倾斜（知道该往哪边抬频 / 降频）。

在真实轨迹的每个“中心活着且在带外”的搜索步上，比较两种候选池下引擎会选什么点。只是 GP 自己怎么看自己，
不能当效果证据，用来看改动到底改变了什么。真机对比才有结论。

更正（12-04）：这个脚本的第一版自己镜像了 60% 的反方向候选点，实际是 80 : 20，不是当时说的 70 : 30；
现在改用引擎的开关，比例才是三七开。

用法: .venv/Scripts/python.exe tools/tilt_replay.py
"""
import copy
import io
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from engine.bo_cold import ColdBO  # noqa: E402
import launch_relay  # noqa: E402

F = "频率 (GHz)"
WRONG_SHARE = 0.3
SOURCES = {"A": "sim_5ed73d56b731", "B": "sim_063c3f9c85cd", "BP": "sim_5543529085ec", "C": "sim_fb8036800c63", "R1": "sim_51929fc1a9c2"}
RUNS = {"A": ("A", "sim_5ed73d56b731"), "B": ("B", "sim_063c3f9c85cd"), "BP": ("BP", "sim_5543529085ec"),
        "C": ("C", "sim_fb8036800c63"), "R1": ("R1", "sim_51929fc1a9c2"), "接力A": ("A", "sim_d23e7cda6e6b"),
        "接力B": ("B", "sim_47e4ecdb597c"), "接力BP": ("BP", "sim_f87bfed9deab"), "接力C": ("C", "sim_3f073d143184")}


def with_tilt(cfg):
    """同一份配置，只打开引擎的温和倾斜开关。"""
    return {**cfg, "algo": {**cfg["algo"], "bo": {**(cfg["algo"].get("bo") or {}), "tilt": {"wrongShare": WRONG_SHARE}}}}


def main():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    configs = {k: json.loads(db.execute("select config_json from tasks where id=?", (t,)).fetchone()[0]) for k, t in SOURCES.items()}
    db.close()
    plain, tilted = {k: ColdBO(v) for k, v in configs.items()}, {k: ColdBO(with_tilt(v)) for k, v in configs.items()}
    rows = []
    for name, (arm, tid) in RUNS.items():
        recs = [r for r in json.load(open(ROOT / "backups" / "bo_runs" / tid / "summary.json", encoding="utf-8"))["records"] if r.get("metrics")]
        n_init = len(plain[arm].initial)
        for i in range(max(n_init, 6), len(recs)):
            r = recs[i]
            if r["phase"] != "search" or r.get("quota") or r.get("challenger") or r.get("restart"):
                continue
            before = recs[:i]
            state, _, _ = launch_relay.replay(plain[arm], before, len(before))
            state["warm_done"] = True
            c = plain[arm]._center(state["records"])
            hit = [b for b in state["records"] if np.allclose(b["x"], c)]
            if not hit or not any(q is hit[0] for q in plain[arm]._living(state["records"])):
                continue
            fc = (hit[0].get("constraints") or {}).get(F)
            band = next(b for b in plain[arm].limits if b.metric == F)
            if fc is None or band.violation(fc) == 0:
                continue
            a = plain[arm].propose(copy.deepcopy(state))
            b = tilted[arm].propose(copy.deepcopy(state))
            distance = lambda p: abs((p["selection_audit"]["selected_choice"]["predicted_frequency"] or 0) - (band.low + band.high) / 2)
            rows.append(dict(run=name, step=i + 1, center=hit[0]["index"], fc=fc, same=np.allclose(a["x"], b["x"]),
                             label_a=a["label"], label_b=b["label"], fa=distance(a), fb=distance(b),
                             pa=a["feasibility"], pb=b["feasibility"], da=float(np.linalg.norm(np.array(a["x"]) - c)),
                             db=float(np.linalg.norm(np.array(b["x"]) - c)), real_inband=band.violation(r["constraints"][F]) == 0,
                             real_feasible=bool(r["feasible"])))
            print(f"{name:5s} 第 {i + 1:2d} 点前 中心 #{hit[0]['index']} {fc:.3f} | 原选 {a['label']} 预测频率 {a['selection_audit']['selected_choice']['predicted_frequency']:.3f} 可行概率 {a['feasibility']:.2f} 离中心 {rows[-1]['da']:.2f}"
                  f" | 倾斜后{'同一个点' if rows[-1]['same'] else b['label'] + ' 预测频率 %.3f 可行概率 %.2f 离中心 %.2f' % (b['selection_audit']['selected_choice']['predicted_frequency'], b['feasibility'], rows[-1]['db'])}",
                  flush=True)
    n = len(rows)
    changed = [q for q in rows if not q["same"]]
    print(f"\n共 {n} 个状态；倾斜后选了不同点的 {len(changed)} 个")
    print(f"引擎预测的频率离带中心：原 {np.median([q['fa'] for q in rows]):.3f} → 倾斜后 {np.median([q['fb'] for q in rows]):.3f} GHz")
    print(f"引擎预测的可行概率中位：原 {np.median([q['pa'] for q in rows]):.3f} → 倾斜后 {np.median([q['pb'] for q in rows]):.3f}")
    print(f"选的点离中心的距离中位：原 {np.median([q['da'] for q in rows]):.2f} → 倾斜后 {np.median([q['db'] for q in rows]):.2f}")


if __name__ == "__main__":
    main()
