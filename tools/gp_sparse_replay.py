"""离线回放：GP 在数据稀疏处是否"很自信地偏"，距离修正能否缓解。

对每条臂的每个搜索点 k：只用 #1..k-1 的实测数据拟合 GP，盲预测第 k 个点的频率。
比较三种方案：
  base    现有 GP
  dist    base + 距离项：sd' = sqrt(sd^2 + (c * d)^2)，d = 到最近实测点的切比雪夫距离(归一化)
  ls      base + 距离项，但距离按 GP 自己学到的 ARD 长度尺度加权（灵敏方向上的距离算得更远）

指标（都是越低越好，覆盖率越接近名义值越好）：
  MAE            频率预测的平均绝对误差
  z-RMS          标准化残差 RMS = sqrt(mean((实测-预测)^2 / sd^2))；校准良好时约等于 1
  90% 覆盖率     实测落在 预测±1.645*sd 内的比例；校准良好时约等于 0.90

用法: .venv/Scripts/python.exe tools/gp_sparse_replay.py
只读归档，不跑 CST，不改任何源码。
"""
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sklearn.gaussian_process import GaussianProcessRegressor  # noqa: E402
from sklearn.gaussian_process.kernels import Matern  # noqa: E402
import warnings  # noqa: E402

warnings.filterwarnings("ignore")

RUNS = {
    "窄框纯BO": "sim_fa0e460ce7ab",
    "窄框LLM": "sim_3cce14598c72",
    "宽框纯BO": "sim_9130437b5ad1",
    "宽框LLM": "sim_46c6be61427d",
}
INIT = 19          # 敏感度点数


def config_of(tid):
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (tid,)).fetchone()[0])
    db.close()
    return cfg


def fit_predict(X, y, Xq, restarts=2):
    """复刻 engine.bo_cold.gp 的配置，返回 (mu, sd, 学到的长度尺度)。"""
    noise_floor = max(float(np.var(y)) * 0.01, 1e-4)
    model = GaussianProcessRegressor(
        kernel=Matern(length_scale=np.full(X.shape[1], 0.3), length_scale_bounds=(1e-2, 1e2), nu=2.5),
        normalize_y=True, alpha=noise_floor, optimizer="fmin_l_bfgs_b",
        n_restarts_optimizer=restarts, random_state=42,
    ).fit(X, y)
    mu, sd = model.predict(Xq, return_std=True)
    ls = model.kernel_.get_params()["length_scale"]
    return mu, sd, np.atleast_1d(ls)


def distance_terms(X, Xq, ls):
    """d_cheb：到最近实测点的切比雪夫距离；d_ard：按长度尺度加权的欧氏距离到最近点。"""
    Z = X[None, :, :] / ls[None, None, :]
    Q = Xq[:, None, :] / ls[None, None, :]
    ard = np.sqrt(((Q - Z) ** 2).sum(axis=2)).min(axis=1)        # (n_query,)
    cheb = np.max(np.abs(Xq[:, None, :] - X[None, :, :]), axis=2).min(axis=1)
    return cheb, ard


def main():
    for label, tid in RUNS.items():
        cfg = config_of(tid)
        names = [p["name"] for p in cfg["paramsList"] if p.get("opt")]
        recs = json.load(open(ROOT / "backups" / "bo_runs" / tid / "summary.json", encoding="utf-8"))["records"]
        freq_name = next(t["name"] for t in cfg["targetsList"] if t.get("mode") == "target")
        band = next((t["target_val"] - t["tolerance"], t["target_val"] + t["tolerance"])
                    for t in cfg["targetsList"] if t.get("mode") == "target")
        X_all = np.array([r["x"] for r in recs])
        y_all = np.array([(r.get("metrics") or {}).get(freq_name) for r in recs], dtype=float)
        ok = np.isfinite(y_all)
        res = {k: {"err": [], "z": [], "cov": [], "inband_p": []} for k in ("base", "dist", "ard")}
        first_seen = []
        for k in range(INIT, len(recs)):
            if not ok[k]:
                continue
            tr = np.arange(k)[ok[:k]]
            X, y = X_all[tr], y_all[tr]
            xq = X_all[k][None, :]
            mu, sd, ls = fit_predict(X, y, xq)
            cheb, ard = distance_terms(X, xq, ls)
            truth = y_all[k]
            from scipy.stats import norm
            for name, s2 in (("base", sd ** 2),
                             ("dist", sd ** 2 + (0.30 * cheb[0]) ** 2),
                             ("ard", sd ** 2 + (0.10 * ard[0]) ** 2)):
                s = float(np.sqrt(s2[0]))
                res[name]["err"].append(abs(truth - mu[0]))
                res[name]["z"].append((truth - mu[0]) / s)
                res[name]["cov"].append(abs(truth - mu[0]) <= 1.645 * s)
                # 预测的带内概率——选点时真正用的量
                a, b = (band[0] - mu[0]) / s, (band[1] - mu[0]) / s
                res[name]["inband_p"].append(norm.cdf(b) - norm.cdf(a))
            first_seen.append((recs[k]["index"], truth, mu[0], sd[0], cheb[0], ard[0]))

        print(f"\n===== {label}（{len(res['base']['err'])} 个盲预测点；目标带 {band[0]:.2f}–{band[1]:.2f}）=====")
        print(f"  {'方案':<6} {'MAE(GHz)':>9} {'z-RMS':>7} {'90%覆盖率':>9} {'平均σ':>7} {'带内概率>0.3 且实际出带':>22}")
        for name in ("base", "dist", "ard"):
            err, z, cov, p = (np.array(res[name][k]) for k in ("err", "z", "cov", "inband_p"))
            sig = err / np.abs(z)
            false_conf = int(((p > 0.3) & (err > 0.2)).sum())
            print(f"  {name:<6} {err.mean():>9.3f} {np.sqrt((z**2).mean()):>7.2f} {cov.mean():>9.2f} {sig.mean():>7.3f} {false_conf:>22d}")

        if label == "窄框LLM":
            print("\n  —— 窄框 LLM 臂逐点盲预测（频率，GHz）——")
            print(f"  {'点':>4} {'实测':>7} {'GP预测':>8} {'GP的σ':>7} {'实际误差':>8} {'误差/σ':>7} {'到最近点距离':>12}")
            for idx, truth, mu0, sd0, cheb0, ard0 in first_seen[:10]:
                print(f"  #{idx:<3d} {truth:>7.3f} {mu0:>8.3f} {sd0:>7.3f} {abs(truth-mu0):>8.3f} {abs(truth-mu0)/sd0:>7.1f} {cheb0:>12.3f}")


if __name__ == "__main__":
    main()
