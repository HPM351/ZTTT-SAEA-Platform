"""工作比规律在 12 腔归档上的核对（只用数据库，不用仿真、不用 LLM）。

工作比 = Va / V_BH(π)，V_BH 按各点实际频率、自己的阴极半径算（Andreev 2019 式 2）；12 腔阳极内半径 21 mm、B = 0.54 T 固定。
另算相邻模式（n = N/2 − 1 = 5）的阈值，看工作电压是否落在两档阈值之间。

查的东西：
A. 全部点的工作比分布：起振的、死掉的各落在哪；效率按工作比分档。
B. 工作比是不是别的变量的代理：效率与工作比、Va、cathode_r、功率各自的秩相关；固定几何内（阴极、腔深、缝长都相近）只变电压的对照。
C. 相邻模式阈值：Va / V_BH(n=5) 的分布，超过 1 的点效率如何。
D. 两根管子并排：12 腔与 ACO FR 的窗口边界。

用法: .venv/Scripts/python.exe tools/working_ratio_12cav.py
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import aco_fr_local_derivation as D  # noqa: E402

TASKS_12 = ("sim_0b7822db30fa", "sim_51929fc1a9c2", "sim_9130437b5ad1", "sim_fa0e460ce7ab", "sim_908fb5b4e621")
VARS = ["anode_cavity_r", "anode_cavity_angle", "cathode_r", "slot_angle", "slot_z2", "plug_angle", "Va"]


def metric(m, prefix, exclude=()):
    return next((v for k, v in m.items() if k.startswith(prefix) and not any(e in k for e in exclude)), None)


def load_12():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    pts = {}
    for tid in TASKS_12:
        for p_json, m_json in db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id=?", (tid,)):
            p, m = json.loads(p_json), json.loads(m_json)
            if not all(v in p for v in VARS):
                continue
            f = metric(m, "频率"); eff = metric(m, "效率", ("fluc",)); pw = metric(m, "功率", ("fluc",)); fl = metric(m, "效率_fluc_rel")
            if f is None or eff is None or pw is None:
                continue
            key = tuple(round(p[v], 2) for v in VARS)
            pts.setdefault(key, {"p": {v: p[v] for v in VARS}, "eff": eff, "freq": f, "power": pw, "fluc": fl, "task": tid})
    db.close()
    return list(pts.values())


def load_aco():
    return [{"p": r[0], "eff": r[1], "freq": r[2], "power": r[3], "fluc": r[4]} for r in D.load_archive()]


def ratio(r_a, r_c, b, f, n, va):
    return va / 1e3 / D.v_bh(f, r_a, r_c, b, n)


def spearman(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1]) if len(a) > 2 else float("nan")


def main():
    rows12 = load_12()
    for r in rows12:
        r["ratio_pi"] = ratio(21.0, r["p"]["cathode_r"], 0.54, max(r["freq"], 0.5), 6, r["p"]["Va"])
        r["ratio_n5"] = ratio(21.0, r["p"]["cathode_r"], 0.54, max(r["freq"], 0.5), 5, r["p"]["Va"])
    alive = [r for r in rows12 if r["eff"] >= 5]
    dead = [r for r in rows12 if r["eff"] < 2]
    print(f"12 腔归档去重后 {len(rows12)} 点：效率 ≥5% 的 {len(alive)}，<2% 的 {len(dead)}。")

    print("\n## A. 工作比分布\n")
    print("| 工作比 Va/V_BH(π) | 全部点 | 其中效率 ≥5% | 其中 <2% | 效率 ≥5% 的效率中位 | 最高 |")
    print("|---|---|---|---|---|---|")
    for lo, hi in ((0, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.0), (1.0, 1.1), (1.1, 1.2), (1.2, 1.3), (1.3, 1.5), (1.5, 9)):
        allsel = [r for r in rows12 if lo <= r["ratio_pi"] < hi]
        a = [r["eff"] for r in allsel if r["eff"] >= 5]
        d = sum(1 for r in allsel if r["eff"] < 2)
        if allsel:
            print(f"| {lo}–{hi} | {len(allsel)} | {len(a)} | {d} | {np.median(a) if a else float('nan'):.0f}% | {max(a) if a else float('nan'):.0f}% |")
    a_rat = np.array([r["ratio_pi"] for r in alive])
    print(f"\n起振点（≥5%）工作比范围 {a_rat.min():.2f}–{a_rat.max():.2f}，中位 {np.median(a_rat):.2f}；死点（<2%）中位 {np.median([r['ratio_pi'] for r in dead]):.2f}。")
    print("注：死点的'频率'是噪声峰，算阈值时不可靠，死点的工作比只能看量级。")

    print("\n## B. 工作比是不是别的变量的代理\n")
    e = [r["eff"] for r in alive]
    print(f"效率（{len(alive)} 个起振点）与各量的秩相关：工作比 {spearman([r['ratio_pi'] for r in alive], e):+.2f}；"
          f"Va {spearman([r['p']['Va'] for r in alive], e):+.2f}；cathode_r {spearman([r['p']['cathode_r'] for r in alive], e):+.2f}；"
          f"腔深 anode_cavity_r {spearman([r['p']['anode_cavity_r'] for r in alive], e):+.2f}；"
          f"缝长 slot_z2 {spearman([r['p']['slot_z2'] for r in alive], e):+.2f}；功率 {spearman([r['power'] for r in alive], e):+.2f}。")
    hi = [r for r in alive if r["ratio_pi"] >= 1.2]
    lo_ = [r for r in alive if r["ratio_pi"] < 1.2]
    if hi and lo_:
        print(f"工作比 ≥1.2 的 {len(hi)} 点：效率中位 {np.median([r['eff'] for r in hi]):.0f}%，Va 中位 {np.median([r['p']['Va'] for r in hi]) / 1e3:.0f} kV，"
              f"cathode_r 中位 {np.median([r['p']['cathode_r'] for r in hi]):.2f}；<1.2 的 {len(lo_)} 点：效率中位 {np.median([r['eff'] for r in lo_]):.0f}%，"
              f"Va 中位 {np.median([r['p']['Va'] for r in lo_]) / 1e3:.0f} kV，cathode_r 中位 {np.median([r['p']['cathode_r'] for r in lo_]):.2f}")
    print("\n固定几何（六个几何变量都在 ±2% 内）、只变电压的对照，按电压从小到大：")
    groups = {}
    for r in alive:
        key = tuple(round(r["p"][v] * (1.0 if v == "Va" else 50) / (1.0 if v == "Va" else 1)) for v in VARS if v != "Va")
        groups.setdefault(tuple(round(r["p"][v], 2) for v in VARS if v != "Va"), []).append(r)
    shown = 0
    for key, items in sorted(groups.items(), key=lambda kv: -max(r["eff"] for r in kv[1])):
        if len(items) < 2:
            continue
        items = sorted(items, key=lambda r: r["p"]["Va"])
        print("  几何 cathode %.2f 腔深 %.2f 缝长 %.2f：" % (items[0]["p"]["cathode_r"], items[0]["p"]["anode_cavity_r"], items[0]["p"]["slot_z2"]) +
              "；".join(f"Va {r['p']['Va'] / 1e3:.0f} kV → 效率 {r['eff']:.0f}%、{r['freq']:.2f} GHz、工作比 {r['ratio_pi']:.2f}" for r in items))
        shown += 1
        if shown >= 12:
            break

    print("\n## C. 相邻模式（n = 5）的阈值\n")
    print("| Va / V_BH(n=5) | 全部点 | 效率 ≥5% | 效率中位 | 最高 |")
    print("|---|---|---|---|---|")
    for lo, hi in ((0, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.0), (1.0, 1.1), (1.1, 9)):
        sel = [r for r in rows12 if lo <= r["ratio_n5"] < hi]
        a = [r["eff"] for r in sel if r["eff"] >= 5]
        if sel:
            print(f"| {lo}–{hi} | {len(sel)} | {len(a)} | {np.median(a) if a else float('nan'):.0f}% | {max(a) if a else float('nan'):.0f}% |")
    over = [r for r in alive if r["ratio_n5"] >= 1.0]
    print(f"\n起振点里 Va 超过 n=5 阈值的：{len(over)} 个，效率中位 {np.median([r['eff'] for r in over]) if over else float('nan'):.0f}%，"
          f"最高 {max(r['eff'] for r in over) if over else float('nan'):.0f}%。")

    print("\n## D. 两根管子并排\n")
    aco = load_aco()
    for r in aco:
        r["ratio_pi"] = ratio(r["p"]["anode_in_r"], r["p"]["cathode_r"], 0.35, max(r["freq"], 0.5), 3, r["p"]["Va"])
        r["ratio_n2"] = ratio(r["p"]["anode_in_r"], r["p"]["cathode_r"], 0.35, max(r["freq"], 0.5), 2, r["p"]["Va"])
    aco_alive = [r for r in aco if r["eff"] >= 5 and r["fluc"] is not None and r["fluc"] <= 0.1]
    print("| 管子 | 腔数 | 起振点工作比范围（中位） | 效率最高档 | 相邻模式阈值 / π 模阈值（基准几何，忽略相对论项） |")
    print("|---|---|---|---|---|")
    for name, n, arr, ncomp in (("12 腔", 12, aco_alive if False else alive, 5), ("ACO FR", 6, aco_alive, 2)):
        arr = np.array([r["ratio_pi"] for r in arr])
        best = max(arr, key=lambda x: 0)
        best_bin = max(((lo, hi, [r["eff"] for r in (alive if name == "12 腔" else aco_alive) if lo <= r["ratio_pi"] < hi]) for lo, hi in ((0.8, 1.0), (1.0, 1.1), (1.1, 1.2), (1.2, 1.4))), key=lambda t: np.median(t[2]) if t[2] else -1)
        print(f"| {name} | {n} | {arr.min():.2f}–{arr.max():.2f}（{np.median(arr):.2f}） | {best_bin[0]}–{best_bin[1]}：中位 {np.median(best_bin[2]):.0f}%，最高 {max(best_bin[2]):.0f}% | n={ncomp}：{(n // 2) / ncomp:.2f} |")
    print("\n相邻模式阈值比按首项 ∝ 1/n 估：(N/2)/(N/2−1)；12 腔 6/5 = 1.20，ACO FR 3/2 = 1.50（含相对论项后略低）。")


if __name__ == "__main__":
    main()
