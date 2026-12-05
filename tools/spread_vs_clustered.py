"""临时脚本（只读）：同样多的训练点，“挤在一团”和“铺开”哪种让 GP 更准——多球（多中心）方案的前提检查。

数据：五条轨迹 + 12-04 探针里的起振点（去重）。每次试验把点随机分成测试集（30%）和训练池（70%），
从训练池里按三种方式各取 n 个点：
  团   = 随机挑一个锚点，取它最近的 n−1 个邻居（像一个信赖域球里采出来的点）；
  随机 = 训练池里随机抽 n 个（铺在已经去过的区域）；
  最散 = 贪心最大化最小距离取 n 个（尽量铺开）。
各拟合频率 GP 和功率 GP，在同一套测试点上算平均绝对误差。
用法：.venv/Scripts/python.exe tools/spread_vs_clustered.py
"""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import launch_r3  # noqa: E402
from engine.bo_cold import ColdBO, gp  # noqa: E402

F, P = "频率 (GHz)", "功率 (GW)"
RUNS = ["sim_5ed73d56b731", "sim_063c3f9c85cd", "sim_5543529085ec", "sim_fb8036800c63", "sim_51929fc1a9c2"]
policy = ColdBO(launch_r3.build_config("C"))
seen, rows = set(), []
for tid in RUNS:
    recs = json.loads((ROOT / "backups" / "bo_runs" / tid / "summary.json").read_text(encoding="utf-8"))["records"]
    for r in policy._alive(recs):
        if r.get("error") or r["constraints"].get(F) is None or r["objective"] is None:
            continue
        key = (tuple(np.round(np.array(r["x"]) * policy.grid_steps).astype(int)) if policy.grid_steps is not None
               else tuple(np.round(r["x"], 4)))
        if key not in seen:
            seen.add(key)
            rows.append((np.array(r["x"]), r["constraints"][F], r["objective"]))
for it in json.loads((ROOT / "backups" / "probes" / "trust_probe_20261204" / "results.json").read_text(encoding="utf-8")):
    if (it["metrics"].get(P) or 0) >= 0.1 and it["metrics"].get(F) is not None:
        rows.append(((np.array(it["values"]) - policy.low) / policy.width, it["metrics"][F], it["metrics"][P]))
X = np.array([r[0] for r in rows])
yf = np.array([r[1] for r in rows])
yp = np.array([r[2] for r in rows])
print(f"起振且去重的点 {len(rows)} 个")


def pick(mode, pool, n, rng):
    if mode == "随机":
        return list(rng.choice(pool, n, replace=False))
    if mode == "团":
        anchor = int(rng.choice(pool))
        d = np.max(np.abs(X[pool] - X[anchor][None, :]), axis=1)
        return [int(pool[k]) for k in np.argsort(d)[:n]]
    chosen = [int(pool[int(np.argmin(np.max(np.abs(X[pool] - X[pool].mean(axis=0)[None, :]), axis=1)))])]
    while len(chosen) < n:                                                  # 最散：贪心最大化最小距离
        d = np.min(np.max(np.abs(X[pool][:, None, :] - X[chosen][None, :, :]), axis=2), axis=1)
        d[np.isin(pool, chosen)] = -1
        chosen.append(int(pool[int(np.argmax(d))]))
    return chosen


def spread(idx):
    pts = X[idx]
    return float(np.mean(np.min(np.max(np.abs(pts[:, None, :] - pts[None, :, :]), axis=2) + np.eye(len(idx)) * 9, axis=1)))


rng = np.random.default_rng(5)
TRIALS, out = 40, {}
for _ in range(TRIALS):
    perm = rng.permutation(len(rows))
    test, pool = perm[:int(0.3 * len(rows))], perm[int(0.3 * len(rows)):]
    for n in (20, 30):
        for mode in ("团", "随机", "最散"):
            idx = pick(mode, pool, n, rng)
            mf, mp = gp(X[idx], yf[idx]), gp(X[idx], yp[idx])
            ef = np.mean(np.abs(mf.predict(X[test]) - yf[test]))
            ep = np.mean(np.abs(mp.predict(X[test]) - yp[test]))
            out.setdefault((n, mode), []).append((ef, ep, spread(idx), np.std(yf[idx])))
print("同一套测试点上的平均绝对误差（40 次试验）：")
print("  训练点数  取法   点间最小距离的均值   训练点频率的标准差   频率误差 GHz   功率误差 GW")
for n in (20, 30):
    for mode in ("团", "随机", "最散"):
        a = np.array(out[(n, mode)])
        print(f"  {n:6d}   {mode:3s}   {a[:, 2].mean():.3f}              {a[:, 3].mean():.3f}              "
              f"{a[:, 0].mean():.3f}          {a[:, 1].mean():.3f}")
print(f"\n参照：不做预测、一律报中位数时的误差——频率 {np.mean(np.abs(yf - np.median(yf))):.3f} GHz，功率 {np.mean(np.abs(yp - np.median(yp))):.3f} GW")
