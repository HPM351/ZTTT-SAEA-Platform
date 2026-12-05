"""临时脚本（只读）：把“误差随新点离已知点的距离涨”这条规律用上去，看能不能更准。两次运行之间不共享任何数据。

两层：
A. 预测值——把预测锚在离新点最近的、活着的、谱干净的已评估点上，GP 只算“改了之后差多少”，基频用那个点的实测：
     GP        现状：GP 直接预测新点；
     锚定      实测(x0) + [GP(x) − GP(x0)]；
     重采样锚定 实测(x0) + 重采样 GP 的“x − x0”差的中位数；
     局部线性   实测(x0) + 重采样中位斜率 · (x − x0)。
   没有锚点（最近的也超过 D_MAX）时一律退回 GP。
B. 可行概率——P(在带内) 用 GP 自报 σ、距离项 σ = max(σ, a + b·d)、以及只靠本次运行自己的误差在线估的 σ，
   看“判断在不在带内”准不准（AUC、Brier 分数、按阈值筛出来的点里真在带内的比例）。
用法：.venv/Scripts/python.exe -u tools/distance_term_test.py
"""
import io
import json
import sys
from pathlib import Path

import numpy as np
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import launch_r3  # noqa: E402
from engine.bo_cold import ColdBO, gp, gradient  # noqa: E402

F, P, S = "频率 (GHz)", "功率 (GW)", "频率 (GHz)_side_ratio"
RUNS = {"A": "sim_5ed73d56b731", "B": "sim_063c3f9c85cd", "C": "sim_fb8036800c63", "R1": "sim_51929fc1a9c2"}
LO, HI, D_MAX = 5.72, 5.88, 0.25
policy = ColdBO(launch_r3.build_config("C"))
BINS = ((0.0, 0.05), (0.05, 0.1), (0.1, 0.2), (0.2, 1.01))


def alive(q):
    return (q.get("metrics") or {}).get(P) is not None and q["metrics"][P] >= 0.1 and not q.get("error")


def clean(q):
    s = q["constraints"].get(S)
    return s is None or s <= 0.8


def mae(e):
    e = np.asarray(e, dtype=float)
    return float(np.mean(np.abs(e))) if len(e) else float("nan")


rows = []
for tag, tid in RUNS.items():
    recs = json.loads((ROOT / "backups" / "bo_runs" / tid / "summary.json").read_text(encoding="utf-8"))["records"]
    n = 0
    for k, r in enumerate(recs):
        if r["phase"] != "search" or not alive(r):
            continue
        hist = [q for q in recs[:k] if not q.get("error")]
        with_f = [q for q in hist if q["constraints"].get(F) is not None]
        if len(with_f) < 6:
            continue
        x = np.array(r["x"])
        X = np.array([q["x"] for q in with_f])
        y = np.array([q["constraints"][F] for q in with_f])
        full = gp(X, y)
        mu, sd = full.predict(x[None, :], return_std=True)
        anchors = [q for q in with_f if alive(q) and clean(q)]
        d = None
        if anchors:
            x0s = np.array([q["x"] for q in anchors])
            j = int(np.argmin(np.max(np.abs(x0s - x[None, :]), axis=1)))
            d = float(np.max(np.abs(x0s[j] - x)))
        anchored = resampled = linear = None
        if d is not None and d <= D_MAX:
            q0 = anchors[j]
            x0 = np.array(q0["x"])
            f0 = q0["constraints"][F]
            anchored = f0 + float(mu[0] - full.predict(x0[None, :])[0])
            rng = np.random.default_rng(13)
            diffs, grads = [], []
            for _ in range(24):
                pick = rng.integers(0, len(y), len(y))
                if len(set(pick)) >= 6:
                    m = gp(X[pick], y[pick])
                    diffs.append(float(m.predict(x[None, :])[0] - m.predict(x0[None, :])[0]))
                    grads.append(gradient(m, x0))
            resampled = f0 + float(np.median(diffs))
            linear = f0 + float(np.median(np.array(grads), axis=0) @ (x - x0))
        rows.append({"run": tag, "index": r["index"], "d": d if d is not None else 9.0, "act": r["metrics"][F], "gp": float(mu[0]),
                     "sd": float(sd[0]), "anchored": anchored, "resampled": resampled, "linear": linear, "label": r.get("label")})
        n += 1
    print(f"{tag}：{n} 个活着的搜索点已算", flush=True)


def table(key, title, mask=lambda q: True):
    sel = [q for q in rows if q[key] is not None and mask(q)]
    raw = [q["gp"] - q["act"] for q in sel]
    new = [q[key] - q["act"] for q in sel]
    print(f"  {title:34s} n={len(sel):3d}  GP {mae(raw):.3f} → {mae(new):.3f}   "
          f"（中位 {np.median(np.abs(raw)):.3f} → {np.median(np.abs(new)):.3f}；误差 ≤ 0.03 的比例 {np.mean(np.abs(raw) <= 0.03):.0%} → {np.mean(np.abs(new) <= 0.03):.0%}）")


print("\n===== A. 频率预测值：锚在最近的已知活点上（单位 GHz）=====")
for key, name in (("anchored", "锚定：实测(x0) + GP 的差"), ("resampled", "重采样锚定：实测(x0) + 重采样差的中位"), ("linear", "局部线性：实测(x0) + 中位斜率 × 位移")):
    print(f"\n{name}（没有锚点在 {D_MAX} 以内的点退回 GP）")
    table(key, "全部")
    for lo, hi in BINS:
        table(key, f"新点离最近已知活点 {lo}–{hi}", lambda q, lo=lo, hi=hi: lo < q["d"] <= hi)
    table(key, "实测在带内的点", lambda q: LO <= q["act"] <= HI)
    table(key, "实测在带外的点", lambda q: not LO <= q["act"] <= HI)

print("\n===== B. 可行概率：P(实测频率在带内) 准不准（只算活着的点）=====")
d_all = np.array([q["d"] for q in rows])
e_all = np.array([q["gp"] - q["act"] for q in rows])
run_all = np.array([q["run"] for q in rows])
mu_all = np.array([q["gp"] for q in rows])
sd_all = np.array([q["sd"] for q in rows])
inband = np.array([LO <= q["act"] <= HI for q in rows]).astype(float)
# 距离项的系数 a + b·d：对每一次运行用另外三次的误差拟合，不偷看自己
coeff = {}
for tag in RUNS:
    other = run_all != tag
    A = np.vstack([np.ones(other.sum()), np.minimum(d_all[other], 0.4)]).T
    coeff[tag] = np.linalg.lstsq(A, np.abs(e_all[other]), rcond=None)[0]
print("  距离项 σ = max(σ_GP, a + b·d)，a、b 用另外三次运行拟合：", {t: (round(a, 3), round(b, 3)) for t, (a, b) in coeff.items()})


def pinband(mu, s):
    return norm.cdf((HI - mu) / s) - norm.cdf((LO - mu) / s)


def evaluate(name, s):
    p = pinband(mu_all, s)
    order = np.argsort(p)
    ranks = np.empty(len(p))
    ranks[order] = np.arange(1, len(p) + 1)
    n1, n0 = inband.sum(), (1 - inband).sum()
    auc = (ranks[inband == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)
    brier = np.mean((p - inband) ** 2)
    parts = [f"AUC {auc:.3f}   Brier {brier:.3f}"]
    for thr in (0.5, 0.8):
        acc = p >= thr
        parts.append(f"P ≥ {thr}: 筛出 {acc.mean():.0%} 的点，其中真在带内 {inband[acc].mean() if acc.any() else float('nan'):.0%}")
    print(f"  {name:28s} " + "   ".join(parts))


print(f"  共 {len(rows)} 个点，实测在带内的占 {inband.mean():.0%}")
evaluate("GP 自报 σ", sd_all)
evaluate("距离项（另三次运行定系数）", np.maximum(sd_all, np.array([coeff[t][0] + coeff[t][1] * min(q["d"], 0.4) for q, t in zip(rows, run_all)])))
evaluate("σ × 2", sd_all * 2)
# 在线：只用本次运行里之前的误差，估“离已知点不超过 d 的那些步”的均方根误差
online = []
for i, q in enumerate(rows):
    prev = [(rows[j]["d"], e_all[j]) for j in range(i) if rows[j]["run"] == q["run"] and rows[j]["d"] <= q["d"] + 0.05 and rows[j]["d"] <= 0.5]
    s = float(np.sqrt(np.mean([e * e for _, e in prev]))) if len(prev) >= 4 else float(coeff[q["run"]][0] + coeff[q["run"]][1] * min(q["d"], 0.4))
    online.append(max(q["sd"], s))
evaluate("在线估（本次运行自己的误差）", np.array(online))
json.dump([{**q, "inband": bool(b)} for q, b in zip(rows, inband)], io.open(ROOT / "tools" / "distance_term_rows.json", "w", encoding="utf-8"), ensure_ascii=False)
