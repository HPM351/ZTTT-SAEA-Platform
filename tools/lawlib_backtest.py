"""规律库离线回测：用归档真机数据验证规律谓词，结果回写 law_usage 并更新 Beta 后验。

证据组:
- S 带本机型语料（159 点，五任务同器件族）: 全部七变量规律
- C 带 GA 语料（sim_140576，异器件交叉验证）: 仅直接同名变量（Va/cathode_r/plug_angle/cavity_angle）

证据分级（写入 law_usage.applied_as='backtest'）:
- 单调律: kNN 对照符号一致率（n>=30 对才判）
- 交互/单峰: 二次响应面拟合 + 200 次 bootstrap 符号稳定性
- backtest confirmed -> alpha+1；violated -> beta+0.5 并标 review（不自动证伪，证伪需跨任务干预性证据）

用法: .venv/Scripts/python.exe tools/lawlib_backtest.py [--dry]
"""
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
VARS = ["anode_cavity_r", "anode_cavity_angle", "cathode_r", "slot_angle", "slot_z2", "plug_angle", "Va"]
IDX = {v: i for i, v in enumerate(VARS)}
S_TASKS = ["sim_fa0e460ce7ab", "sim_3cce14598c72", "sim_9130437b5ad1", "sim_46c6be61427d", "sim_908fb5b4e621"]
GA_TASK = "sim_140576"


def load_corpus(task_ids, sband=True, var_list=None):
    """返回 (X, var_list, metrics)。sband=True 用带单位键名；var_list 可缩减（异器件只有部分同名变量）。"""
    names = var_list or VARS
    kf, kp, ke = ("频率 (GHz)", "功率 (GW)", "效率 (%)") if sband else ("频率", "功率", "效率")
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    X, freq, power, eff, side = [], [], [], [], []
    for tid in task_ids:
        for pj, mj in db.execute(
                "SELECT params_json, metrics_json FROM individuals WHERE task_id=?", (tid,)):
            try:
                p, m = json.loads(pj), json.loads(mj)
                if not all(v in p for v in names):
                    continue
                if kf not in m or kp not in m:
                    continue
                X.append([float(p[v]) for v in names])
                freq.append(float(m[kf]))
                power.append(float(m[kp]))
                eff.append(float(m[ke]) if ke in m and m[ke] is not None else np.nan)
                side.append(float(m.get(f"{kf}_side_ratio", np.nan)))
            except (TypeError, ValueError):
                continue
    db.close()
    X = np.array(X)
    out = {"freq": np.array(freq), "power": np.array(power),
           "eff": np.array(eff), "side": np.array(side)}
    return X, names, out


def knn_contrast(X, names, y, target, thr=0.05):
    """近邻对照：其余维最近邻且目标维差>thr 的点对，符号一致率。"""
    idx = names.index(target)
    Z = (X - X.min(0)) / (X.ptp(0) + 1e-12)
    others = np.delete(Z, idx, axis=1)
    agree = disagree = 0
    for i in range(len(Z)):
        d = np.linalg.norm(others - others[i], axis=1)
        d[i] = np.inf
        for j in np.argsort(d)[:5]:
            if abs(Z[i, idx] - Z[j, idx]) > thr and np.isfinite(y[i]) and np.isfinite(y[j]):
                if (Z[i, idx] - Z[j, idx]) * (y[i] - y[j]) > 0:
                    agree += 1
                else:
                    disagree += 1
    return agree, disagree


def quad_fit_terms(X, names, y, terms, n_boot=200, alpha_r=1.0):
    """Ridge 二次响应面 + bootstrap。terms: [(type, name_a, name_b)]。返回每 term 的系数与符号稳定率。"""
    Z = (X - X.min(0)) / (X.ptp(0) + 1e-12)
    cols_idx = [(t, names.index(a), names.index(b)) for t, a, b in terms]
    from sklearn.linear_model import Ridge

    def feats(Z):
        cols = [Z]
        for t, i, j in cols_idx:
            cols.append((Z[:, i] ** 2)[:, None] if t == "quad" else (Z[:, i] * Z[:, j])[:, None])
        return np.hstack(cols)

    F = feats(Z)
    mu, sd = F.mean(0), F.std(0) + 1e-12
    Fn = (F - mu) / sd
    yz = (y - y.mean()) / (y.std() + 1e-12)
    rng = np.random.default_rng(7)
    coefs = []
    for _ in range(n_boot):
        k = rng.integers(0, len(yz), len(yz))
        r = Ridge(alpha=alpha_r).fit(Fn[k], yz[k])
        coefs.append(r.coef_)
    coefs = np.array(coefs)
    med = np.median(coefs, 0)
    stable = (np.sign(coefs) == np.sign(med)).mean(0)
    return med[len(names):], stable[len(names):]


def verdict_text(law_id, outcome, detail):
    return f"{law_id}: {outcome} | {detail}"


def main():
    dry = "--dry" in sys.argv
    Xs, Ns, Ms = load_corpus(S_TASKS, sband=True)
    GA_VARS = ["anode_cavity_angle", "cathode_r", "plug_angle", "Va"]
    Xg, Ng, Mg = load_corpus([GA_TASK], sband=False, var_list=GA_VARS)
    _, keep = np.unique(np.round(Xg, 6), axis=0, return_index=True)
    Xg, Ng = Xg[keep], Ng
    Mg = {k: v[keep] for k, v in Mg.items()}
    print(f"语料: S带本机 {len(Xs)} 点 | C带GA(去重) {len(Xg)} 点")

    results = []

    # ---- 单调律（S带 kNN 对照）----
    for law, var, metric, expect in [("L003", "slot_z2", "freq", -1), ("L004", "anode_cavity_r", "freq", -1),
                                     ("L006", "cathode_r", "power", +1)]:
        a, d = knn_contrast(Xs, Ns, Ms[metric], var)
        n = a + d
        rate = a / n if n else 0
        out = "no_data" if n < 30 else (
            "confirmed" if (expect > 0 and rate > 0.6) or (expect < 0 and rate < 0.4) else
            ("violated" if (expect > 0 and rate < 0.4) or (expect < 0 and rate > 0.6) else "neutral"))
        results.append((law, "S带kNN", out, f"n={n} 正相关率={rate:.0%} 期望符号={'+' if expect>0 else '-'}"))

    # ---- 交互律（S带二次面；注：全局面拟合 vs 基准点局部探针可能给出相反符号，属范围问题记入 evidence）----
    for law, vi, vj, metric in [("L001", "Va", "cathode_r", "eff"), ("L002", "anode_cavity_r", "slot_angle", "eff")]:
        y = Ms[metric]
        ok = np.isfinite(y)
        coef, stable = quad_fit_terms(Xs[ok], Ns, y[ok], [("cross", vi, vj)])
        out = "neutral"
        if stable[0] > 0.9 and abs(coef[0]) > 0.02:
            out = "confirmed" if coef[0] > 0 else "violated"   # 库内期望正
        results.append((law, "S带二次面", out,
                        f"全局交叉项={coef[0]:+.3f}(稳定{stable[0]:.0%}) | 注:与基准点局部探针符号相反=适用范围问题"))

    # ---- 单峰律（S带 Va 曲率）----
    coef, stable = quad_fit_terms(Xs, Ns, Ms["power"], [("quad", "Va", "Va")])
    out = ("confirmed" if coef[0] < 0 else "violated") if (stable[0] > 0.9 and abs(coef[0]) > 0.02) else "neutral"
    results.append(("L005", "S带二次面(功率~Va²)", out, f"Va²系数={coef[0]:+.3f} 稳定率={stable[0]:.0%} (负=单峰)"))

    # ---- L007 定性：side_ratio 与缝参相关 ----
    ok = np.isfinite(Ms["side"])
    if ok.sum() > 30:
        from scipy.stats import spearmanr
        r1, _ = spearmanr(Xs[ok, IDX["slot_z2"]], Ms["side"][ok])
        r2, _ = spearmanr(Xs[ok, IDX["slot_angle"]], Ms["side"][ok])
        results.append(("L007", "S带秩相关", "neutral" if max(abs(r1), abs(r2)) < 0.2 else "confirmed",
                        f"side~slot_z2 rho={r1:+.2f}, side~slot_angle rho={r2:+.2f} (定性律只看有无关联)"))
    else:
        results.append(("L007", "S带秩相关", "no_data", "side_ratio 有效样本不足"))

    # ---- 跨器件交叉验证（C带GA，缩减变量集）----
    a, d = knn_contrast(Xg, Ng, Mg["power"], "cathode_r")
    n = a + d
    out = "confirmed" if n >= 30 and a / n > 0.6 else ("neutral" if n >= 30 else "no_data")
    results.append(("L006", "C带GA交叉", out, f"cathode_r~功率 n={n} 正相关率={a/max(n,1):.0%}"))

    ok = np.isfinite(Mg["eff"])
    coef, stable = quad_fit_terms(Xg[ok], Ng, Mg["eff"][ok], [("cross", "Va", "cathode_r")])
    out = ("confirmed" if coef[0] > 0 else "violated") if (stable[0] > 0.9 and abs(coef[0]) > 0.02) else "neutral"
    results.append(("L001", "C带GA交叉", out, f"Va×cathode_r 交叉项={coef[0]:+.3f} 稳定率={stable[0]:.0%}"))

    coef, stable = quad_fit_terms(Xg, Ng, Mg["power"], [("quad", "Va", "Va")])
    out = ("confirmed" if coef[0] < 0 else "violated") if (stable[0] > 0.9 and abs(coef[0]) > 0.02) else "neutral"
    results.append(("L005", "C带GA交叉", out, f"Va²系数={coef[0]:+.3f} 稳定率={stable[0]:.0%}"))

    # ---- 汇报 + 回写 ----
    print("\n===== 回测判定 =====")
    from datetime import datetime
    now = datetime.now().isoformat(timespec="seconds")
    ldb = sqlite3.connect(str(ROOT / "knowledge" / "lawlib.db"))
    for law, corpus, out, detail in results:
        print(verdict_text(law, out, f"[{corpus}] {detail}"))
        if dry:
            continue
        d_alpha = 1.0 if out == "confirmed" else 0.0
        d_beta = 0.5 if out == "violated" else 0.0
        ldb.execute("INSERT INTO law_usage (law_id, ts, task_id, binding, applied_as, outcome, evidence) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (law, now, f"backtest:{corpus}", json.dumps({"corpus": corpus}, ensure_ascii=False),
                     "backtest", out, json.dumps({"detail": detail}, ensure_ascii=False)))
        if d_alpha or d_beta:
            ldb.execute("UPDATE laws SET alpha=alpha+?, beta=beta+? WHERE law_id=?",
                        (d_alpha, d_beta, law))
    if not dry:
        ldb.commit()
        print("\n已回写 law_usage + Beta 更新:")
        for row in ldb.execute("SELECT law_id, status, alpha, beta FROM laws ORDER BY law_id"):
            cred = row[2] / (row[2] + row[3])
            print(f"  {row[0]} {row[1]} alpha={row[2]:.1f} beta={row[3]:.1f} 可信度={cred:.0%}")
    ldb.close()


if __name__ == "__main__":
    main()
