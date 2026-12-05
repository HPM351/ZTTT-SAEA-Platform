"""临时离线对比（只读，不提交仿真、不改引擎）：频率 GP 的训练集怎么对待死点的噪声峰。

用户 12-05 提的三个方案，逐步向前预测（只用当前点之前的记录训练，预测下一个真实提交的点）：
  现状      所有有频率读数的记录都进训练集
  去掉死点  活点（功率读数不低于本次运行目前最大值的 5%）才进训练集
  加权      按杂模比给每个点权重，杂模越少权重越高，杂模比越接近 1 权重越接近 0
权重在 GP 里的实现：噪声方差 = 基础噪声 / 权重（基础噪声与引擎 gp() 的固定噪声项相同）。
杂模比有两种：
  现有      metrics 里的“频率 (GHz)_side_ratio”= 目标窗口外最强的峰 ÷ 主峰（主峰在带外时恒为 1）
  真        从存下来的频谱重算：离主峰 0.05 GHz 以外最强的峰 ÷ 主峰
用法: .venv/Scripts/python.exe tools/_freq_fit_variants.py
"""
import json
import sqlite3
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
import numpy as np
from scipy.signal import find_peaks
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import Matern

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine.bo_cold import ColdBO, gp, log_interval_probability  # noqa: E402

F, P, S = "频率 (GHz)", "功率 (GW)", "频率 (GHz)_side_ratio"
LOW, HIGH, GUARD, ALIVE = 5.72, 5.88, 0.05, 0.05
# 五次独立运行 + 两次接力（接力只评估它新走的那几步，前缀的频谱在源任务里）
RUNS = [("A", "sim_5ed73d56b731", None, 0), ("B", "sim_063c3f9c85cd", None, 0), ("B′", "sim_5543529085ec", None, 0),
        ("C", "sim_fb8036800c63", None, 0), ("R1", "sim_51929fc1a9c2", None, 0),
        ("接力B20", "sim_91150fd62d86", "sim_063c3f9c85cd", 20), ("接力C30", "sim_90b42b22508c", "sim_fb8036800c63", 30)]
VARIANTS = ["现状", "去掉死点", "加权·真杂模比", "加权·现有杂模比", "加权·真杂模比·强"]


def curves_for(db, task_id, fallback):
    """{记录序号: (x, y)}。接力任务的前缀点取源任务的频谱。"""
    out = {}
    for tid in ((fallback, task_id) if fallback else (task_id,)):
        for gen, blob in db.execute("select gen_index, waves_json from waveforms where task_id=?", (tid,)):
            cur = json.loads(blob).get(F + "_curve")
            if cur and len(cur.get("x", [])) > 10:
                out.setdefault(gen, (np.array(cur["x"]), np.array(cur["y"])))
    return out


def purity(x, y, f_main):
    """离主峰 GUARD 以外最强的峰 ÷ 主峰，以及它离主峰多远。"""
    peaks, _ = find_peaks(y)
    if len(peaks) < 2:
        return 0.0, 0.0
    main = peaks[np.argmin(np.abs(x[peaks] - f_main))]
    far = peaks[np.abs(x[peaks] - x[main]) > GUARD]
    if not len(far):
        return 0.0, 0.0
    q = far[np.argmax(y[far])]
    return float(y[q] / y[main]), float(abs(x[q] - x[main]))


def fit(X, y, noise):
    """与引擎 gp() 同核、同长度尺度界、同优化器；noise 是每个点的噪声方差（归一化目标上的），标量即现状。"""
    n = len(y)
    m, s = y.mean(), y.std()
    model = GaussianProcessRegressor(kernel=Matern(length_scale=np.full(X.shape[1], 0.3), length_scale_bounds=(1e-2, 1e2), nu=2.5),
                                     normalize_y=False, alpha=noise, optimizer="fmin_l_bfgs_b", n_restarts_optimizer=2,
                                     random_state=42).fit(X, (y - m) / s)

    def predict(points):
        mu, sd = model.predict(points, return_std=True)
        return m + s * mu, s * sd
    return predict


def main():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    rows, dist = [], {"死": [], "活": []}
    for name, tid, fallback, start in RUNS:
        recs = [r for r in json.loads((ROOT / "backups" / "bo_runs" / tid / "summary.json").read_text(encoding="utf-8"))["records"]
                if r.get("metrics") and not r.get("error")]
        curves = curves_for(db, tid, fallback)
        top_end = max(r["constraints"].get(P) or 0 for r in recs)
        info = {}
        for r in recs:
            f = r["constraints"].get(F)
            if f is None or f <= 0:
                continue
            p = r["constraints"].get(P) or 0
            ratio, gap = purity(*curves[r["index"]], f) if r["index"] in curves else (None, None)
            info[r["index"]] = {"x": np.array(r["x"]), "f": f, "p": p, "side": r["constraints"].get(S), "ratio": ratio, "gap": gap}
            if ratio is not None:
                dist["活" if p >= ALIVE * top_end else "死"].append((ratio, gap))
        n_init = start or sum(1 for r in recs if r.get("phase") in ("baseline", "sensitivity"))
        for k in range(n_init, len(recs)):
            r = recs[k]
            if r["index"] not in info:
                continue
            train = [info[q["index"]] for q in recs[:k] if q["index"] in info]
            if len(train) < 8:
                continue
            top = max(t["p"] for t in train)
            alive = np.array([t["p"] >= ALIVE * top for t in train])
            X = np.array([t["x"] for t in train])
            y = np.array([t["f"] for t in train])
            base = max(float(np.var(y)) * 0.01, 1e-4)          # 引擎 gp() 的固定噪声项
            if not info[r["index"]]["ratio"] and info[r["index"]]["ratio"] != 0.0:
                continue                                             # 这个点没有频谱，算不了真杂模比
            rt = np.array([t["ratio"] if t["ratio"] is not None else np.nan for t in train])
            st = np.array([t["side"] if t["side"] is not None else np.nan for t in train])
            gt = np.array([t["gap"] if t["gap"] is not None else np.nan for t in train])
            out = {"name": name, "k": r["index"], "f": r["constraints"][F], "p": r["constraints"].get(P) or 0,
                   "feasible": bool(r.get("feasible")), "n_train": len(train), "n_dead": int((~alive).sum()),
                   "near_dead": bool((~alive).any() and np.min(np.max(np.abs(X[~alive] - X[-1:]), axis=1)) <= 0.15) if (~alive).any() else False,
                   "x": [float(v) for v in info[r["index"]]["x"]]}
            point = info[r["index"]]["x"][None, :]
            # 现状：引擎的 gp()
            m = gp(X, y)
            mu, sd = m.predict(point, return_std=True)
            out["现状"] = (float(mu[0]), float(sd[0]))
            # 去掉死点
            if alive.sum() >= 6:
                predict = fit(X[alive], y[alive], max(float(np.var(y[alive])) * 0.01, 1e-4))
                out["去掉死点"] = tuple(float(v[0]) for v in predict(point))
            # 加权：噪声方差 = 基础 / 权重
            for label, ratio in (("加权·真杂模比", rt), ("加权·现有杂模比", st)):
                w = np.clip(1.0 - np.nan_to_num(ratio, nan=0.0), 1e-3, 1.0)
                predict = fit(X, y, base / w)
                out[label] = tuple(float(v[0]) for v in predict(point))
            # 加权·强：噪声标准差 = 基础噪声 + 杂模比 × 第二峰离主峰的距离（读数可能错到第二峰那里）
            sd_i = np.sqrt(base) + np.nan_to_num(rt * gt, nan=0.0) / y.std()
            predict = fit(X, y, sd_i ** 2)
            out["加权·真杂模比·强"] = tuple(float(v[0]) for v in predict(point))
            rows.append(out)
    for k, v in dist.items():
        a = np.array(v)
        print(f"{k}点 {len(a)} 个：真杂模比（第二峰/主峰）中位 {np.median(a[:, 0]):.2f}，≥ 0.8 的占 {np.mean(a[:, 0] >= 0.8):.0%}，≤ 0.3 的占 {np.mean(a[:, 0] <= 0.3):.0%}；"
              f"第二峰离主峰中位 {np.median(a[:, 1]):.2f} GHz")
    (ROOT / "tools" / "_freq_fit_variants.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    print(f"共 {len(rows)} 步向前预测，明细存 tools/_freq_fit_variants.json")


if __name__ == "__main__":
    main()
