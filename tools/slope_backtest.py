"""临时脚本（只读）：给 LLM 的“频率斜率”准不准——用五条真实轨迹回测。

每条轨迹在每个检查点 t，只用 t 之前的记录，按三种口径估计频率 GP 在各已评估活点处的梯度：
  full   = 全量数据拟合的 GP 梯率（现在给 LLM 的）；
  median = 24 次重采样梯度的中位数；
  alive  = 只用起振点拟合的 GP 梯度。
再对 t 之后实测的、离该点足够近（归一化最大距离 ≤ R）的活点，比较频率变化的预测（梯度 · 位移，线性）与实测。
对照：预测“不变”（Δf = 0），以及 GP 自己对两点的预测差（非线性）。
只用各轨迹自己的记录；不做任何仿真。
用法：.venv/Scripts/python.exe tools/slope_backtest.py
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
from engine.bo_cold import ColdBO, gp, gradient  # noqa: E402

F = "频率 (GHz)"
RUNS = {"A": "sim_5ed73d56b731", "B": "sim_063c3f9c85cd", "B′": "sim_5543529085ec", "C": "sim_fb8036800c63", "R1": "sim_51929fc1a9c2"}
CUTS = (15, 20, 25, 30, 35, 40)
R = 0.15
policy = ColdBO(launch_r3.build_config("C"))
names = policy.names


def load(tid):
    return json.loads((ROOT / "backups" / "bo_runs" / tid / "summary.json").read_text(encoding="utf-8"))["records"]


def grads_at(model, xs):
    return np.array([gradient(model, x) for x in xs])


rows = []
for tag, tid in RUNS.items():
    recs = [r for r in load(tid) if not r.get("error")]
    alive_all = {r["index"] for r in policy._alive(recs)}
    for cut in CUTS:
        hist = recs[:cut]
        with_f = [r for r in hist if r["constraints"].get(F) is not None]
        alive = [r for r in policy._alive(hist) if r["constraints"].get(F) is not None]
        if len(alive) < 6 or len(with_f) < 8:
            continue
        X = np.array([r["x"] for r in with_f])
        y = np.array([r["constraints"][F] for r in with_f])
        full = gp(X, y)
        only = gp(np.array([r["x"] for r in alive]), np.array([r["constraints"][F] for r in alive]))
        anchors = [r for r in alive if r["constraints"][F] is not None]
        ax = np.array([r["x"] for r in anchors])
        g_full, g_alive = grads_at(full, ax), grads_at(only, ax)
        f_all = np.array([r["constraints"][F] for r in anchors])
        later = [r for r in recs[cut:] if r["index"] in alive_all and r["constraints"].get(F) is not None]
        if not later:
            continue
        lx = np.array([r["x"] for r in later])
        dist = np.max(np.abs(lx[None, :, :] - ax[:, None, :]), axis=2)
        rng = np.random.default_rng(11)
        votes, bagged = [], []                 # bagged：每个重采样 GP 对“后来的点 − 锚点”的预测差
        for _ in range(24):
            pick = rng.integers(0, len(with_f), len(with_f))
            if len(set(pick)) >= 8:
                m = gp(X[pick], y[pick])
                votes.append(grads_at(m, ax))
                bagged.append(m.predict(lx)[None, :] - m.predict(ax)[:, None])
        g_med = np.median(np.array(votes), axis=0)
        bag_two = np.median(np.array(bagged), axis=0)                                      # (锚点, 后来的点)
        top = np.argmax(np.abs(g_full), axis=1)
        same = np.mean(np.sign(np.array(votes)) == np.sign(g_full)[None], axis=0)[np.arange(len(anchors)), top]   # 影响最大变量的稳定度
        f_all = np.array([r['constraints'][F] for r in anchors])
        for i, r in enumerate(anchors):
            for j in np.nonzero(dist[i] <= R)[0]:
                dx = lx[j] - ax[i]
                rows.append({"run": tag, "cut": cut, "anchor": r["index"], "later": later[j]["index"], "dist": dist[i, j], "bag": bag_two[i, j],
                             "meas": later[j]["constraints"][F] - f_all[i],
                             "full": g_full[i] @ dx, "median": g_med[i] @ dx, "alive": g_alive[i] @ dx,
                             "gp": float(full.predict(lx[j][None, :])[0] - full.predict(ax[i][None, :])[0]),
                             "stable": same[i].max()})

data = {k: np.array([r[k] for r in rows]) for k in ("dist", "meas", "full", "median", "alive", "gp", "bag", "stable")}
print(f"配对 {len(rows)} 组（{len(RUNS)} 条轨迹，检查点 {CUTS}，距离 ≤ {R}）")
print("实测频率变化的分布：中位 {:.3f}，绝对值的中位 {:.3f}，绝对值 ≥ 0.1 的占 {:.0%}".format(
    np.median(data["meas"]), np.median(np.abs(data["meas"])), np.mean(np.abs(data["meas"]) >= 0.1)))


def table(mask, title):
    err = {k: data[k][mask] - data["meas"][mask] for k in ("full", "median", "alive", "gp", "bag", "zero")}
    print(f"\n{title}（{int(mask.sum())} 组）")
    print("  口径        平均绝对误差  误差中位   实测/预测 的斜率   同号率")
    for k, label in (("zero", "预测不变"), ("full", "全量 GP 梯度"), ("median", "重采样中位梯度"), ("alive", "只用起振点梯度"),
                     ("gp", "GP 两点预测差"), ("bag", "重采样 GP 两点差中位")):
        e = err[k]
        pred = data["meas"][mask] * 0 if k == "zero" else data[k][mask]
        both = np.abs(pred) > 0.03
        slope = np.sum(pred * data["meas"][mask]) / max(np.sum(pred * pred), 1e-12)
        sign = np.mean(np.sign(pred[both]) == np.sign(data["meas"][mask][both])) if both.any() else float("nan")
        print(f"  {label:10s}  {np.mean(np.abs(e)):.3f} GHz     {np.median(np.abs(e)):.3f}     {slope:5.2f}          {sign:.0%}")


data["zero"] = np.zeros_like(data["meas"])
table(np.ones(len(rows), bool), "全部")
for lo, hi in ((0.0, 0.05), (0.05, 0.10), (0.10, 0.15)):
    table((data["dist"] > lo) & (data["dist"] <= hi), f"距离 {lo}–{hi}")
table(np.abs(data["meas"]) >= 0.1, "实测变化 ≥ 0.1 GHz（拉进带要的就是这个量级）")
table((np.abs(data["meas"]) >= 0.1) & (data["dist"] > 0.05), "实测变化 ≥ 0.1 GHz 且距离 > 0.05")
table(data["stable"] >= 0.8, "主变量方向稳定（≥ 80%）的锚点")
table(data["stable"] < 0.8, "主变量方向不稳的锚点")
