"""敏感度的外推有效范围（只读离线分析，不用 CST）。

两个基准点各有一次 19 点轴向敏感度实验：
  A = sim_fa0e460ce7ab（11-11，"5.325 GHz 新基准"，带外，0.475 GW）
  B = sim_908fb5b4e621（11-10，"5.8 GHz 标准点"，带内，1.429 GW）
用它们的一阶模型（基准点响应 + 轴向斜率）去预测归档里所有别的实测点，按离基准点的距离分档统计：
  - 频率：误差中位数、误差不超过带宽一半（0.08 GHz）的比例、变化方向一致的比例
  - 功率：只在有可用功率的点上，对数功率变化的相关系数和方向一致比例
  - 带内判别：预测带内 vs 实测带内
再做两件事：A 与 B 的斜率对照（换基准点后方向和幅度变不变）；A 的模型预测 B 邻域、B 的模型预测 A 邻域。

数据：backups/bo_runs/sim_*/summary.json 的全部记录，按物理坐标去重；坐标用宽框归一化 [0,1]^7。
输出：reports/SENSITIVITY_REACH_<日期>.md

用法: .venv/Scripts/python.exe tools/sensitivity_reach.py
"""
import io
import json
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from engine.bo_cold import ColdBO  # noqa: E402

RUNS = ROOT / "backups" / "bo_runs"
A, B = "sim_fa0e460ce7ab", "sim_908fb5b4e621"
FREQ, POWER = "频率 (GHz)", "功率 (GW)"
WIDE = np.array([25.5, 12, 8, 6, 27, 13, 390000.0]), np.array([32.5, 22, 14, 14, 39, 22, 610000.0])
UNITS = [("mm", 1.0), ("度", 1.0), ("mm", 1.0), ("度", 1.0), ("mm", 1.0), ("度", 1.0), ("kV", 1000.0)]
BAND = (5.72, 5.88)
HALF = 0.08
BINS = [(0.0, 0.1), (0.1, 0.2), (0.2, 0.3), (0.3, 0.5), (0.5, 0.7), (0.7, 9.0)]
OUT = ROOT / "reports" / f"SENSITIVITY_REACH_{time.strftime('%Y%m%d')}.md"
READINGS = [
    "1. **方向是稳的。** 从两个基准点各自出发，预测的频率变化方向与实测一致的点接近 100%，一直到整个参数框（各距离档的\"方向一致\"列都是 100%，只有 B 的 0.1–0.2 档 2 个点例外）。这是\"方向对了就好说\"的数据版本。",
    "2. **幅度只在附近准。** 误差不超过带宽一半（0.08 GHz）的比例，在 0.1 以内是 100%，0.1–0.2 降到 40%（A）或 0（B），更远约 30%（A）、0–16%（B）。A 的线性模型判\"带内\"的精确率 44–72%、召回率 40%：它低估了往带内方向的频率升幅（把 A 的模型直接搬到 B，预测 5.44 GHz，实测 5.79 GHz）。",
    "3. **换基准点：斜率可迁移，基准值不可迁移。** 两个基准点相距 0.35（归一化），一个带外一个带内。把 A 的斜率搬到 B、配上 B 自己的基准值去预测 B 的 ±10% 邻域，19 个点的误差中位数 0.008 GHz（B 用自己的斜率是 0.002）；反过来是 0.006 对 0.008。逐变量看：缝长的斜率几乎完全一致（预测 ±0.094 对实测 ±0.096 GHz）；阳极腔半径方向一致、幅度差 1.3–1.7 倍（B 附近的斜率更陡）；阴极半径方向一致、两边都低估；三个弱变量在两边都约为 0，符号没有意义。连基准值一起搬（直接外推）误差 0.23–0.35 GHz。",
    "4. **功率不能线性外推。** 对数功率变化的相关系数只在 0.3 以内是正的（+0.3 到 +0.6），更远接近 0 或为负。功率取决于是否在带内和模式竞争，一阶模型抓不住。敏感度表对频率方向有用，对远处的功率没有预测力。",
    "5. **预测不了\"不起振\"。** R2 里 LLM 失败的两个设计，线性频率预测正常（5.77、5.81 GHz），实测根本没起振。起振与否是敏感度表的盲区，LLM 自己也给这两个标了风险。",
    "6. **对 LLM 开局设计的核对。** 给灵敏度表时（R2），4 个设计的线性预测都在带内（5.77–5.81 GHz），2 个可行，可行的两个实测与预测差 0.04–0.08 GHz。不给灵敏度表、只知道方向时（对照 C1），4 个设计的线性预测在 6.3–6.9 GHz，高出目标带 0.4–1.0 GHz，实测全部带外、3 个不起振、0 个可行。差在步长：不给幅度时 LLM 把缝长缩了 3.5–6 mm、腔半径缩了 0.3–3.1 mm，是所需步长的 2–4 倍。目标带只有 ±1.4%，方向对而步长错就出带。",
    "",
    "局限：归档点集中在以前的运行到过的地方，不是均匀采样；不稳定点的频率是噪声峰；两个基准点只差 0.35，器件只有这一台；对照 C1 和 R2 各一次 LLM 抽样。脚本 `F:\HPM_opt_Web\tools\sensitivity_reach.py`，对照脚本 `F:\HPM_opt_Web\tools\warmstart_control.py`。",
]


def load_configs():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    out = {}
    for task_id, text in db.execute("SELECT id, config_json FROM tasks"):
        if not text:
            continue
        try:
            out[task_id] = json.loads(text)
        except ValueError:
            continue
    db.close()
    return out


def physical_of(cfg):
    return ColdBO(cfg).physical


def collect(configs):
    """全部 sim_* 任务的记录 -> 物理坐标去重的点。同一物理点多条记录时保留有可用功率、且功率最大的那条。"""
    best = {}
    for folder in sorted(RUNS.glob("sim_*")):
        summary = folder / "summary.json"
        if folder.name not in configs or not summary.exists():
            continue
        policy = ColdBO(configs[folder.name])
        for r in json.load(open(summary, encoding="utf-8"))["records"]:
            if r.get("status") in ("interrupted", "solve_error") or r["constraints"].get(FREQ) is None:
                continue
            p = policy.physical(r["x"])
            v = np.array([p[n] for n in policy.names])
            key = tuple(np.round(v / (WIDE[1] - WIDE[0]) * 100).astype(int))
            c = r["constraints"]
            item = {"x": (v - WIDE[0]) / (WIDE[1] - WIDE[0]), "freq": c[FREQ], "power": c.get(POWER),
                    "usable": r["objective"] is not None, "task": folder.name, "index": r["index"]}
            rank = (item["usable"], -(item["power"] if item["power"] is not None else -1))
            if key not in best or rank > best[key][0]:
                best[key] = (rank, item)
    return [v[1] for v in best.values()]


def baseline(configs, task_id):
    cfg = configs[task_id]
    policy = ColdBO(cfg)
    records = json.load(open(RUNS / task_id / "summary.json", encoding="utf-8"))["records"][:19]
    p = policy.physical(policy.anchor)
    v = np.array([p[n] for n in policy.names])
    slopes = {}
    for metric in (FREQ, POWER):
        grad, known = policy._sensitivities(records, metric)
        slopes[metric] = grad / policy.width            # 每物理单位
    base = records[0]
    return {"task": task_id, "v": v, "x": (v - WIDE[0]) / (WIDE[1] - WIDE[0]), "names": policy.names,
            "freq": base["constraints"][FREQ], "power": base["objective"], "records": records, "slopes": slopes}


def predict(model, points):
    delta = np.array([p["x"] for p in points]) - model["x"]
    grad_wide = model["slopes"][FREQ] * (WIDE[1] - WIDE[0])
    return model["freq"] + delta @ grad_wide, delta


def analyse(model, points, label):
    pred_f, delta = predict(model, points)
    dist = np.linalg.norm(delta, axis=1)
    meas_f = np.array([p["freq"] for p in points])
    pred_change = pred_f - model["freq"]
    meas_change = meas_f - model["freq"]
    usable = np.array([p["usable"] for p in points])
    lines = [f"### 从 {label} 往外推（基准点 {model['freq']:.3f} GHz，" +
             " ".join(f"{n}={v / f:g}{u}" for n, v, (u, f) in zip(model["names"], model["v"], UNITS)) + "）", "",
             "| 离基准点的距离（宽框归一化） | 点数 | 频率误差中位数 (GHz) | 误差 ≤0.08 GHz 的比例 | 频率变化方向一致的比例 | 预测带内且实测带内 / 预测带内 | 有可用功率的点 | 对数功率变化相关系数 | 功率变化方向一致的比例 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for lo, hi in BINS:
        sel = (dist > lo) & (dist <= hi) if lo > 0 else (dist >= lo) & (dist <= hi)
        idx = np.where(sel)[0]
        n = len(idx)
        if n == 0:
            lines.append(f"| {lo:.1f}–{hi:.1f} | 0 | | | | | | | |")
            continue
        err = np.abs(meas_f[idx] - pred_f[idx])
        big = np.abs(pred_change[idx]) > 0.05
        agree = np.mean(np.sign(meas_change[idx][big]) == np.sign(pred_change[idx][big])) if big.any() else None
        pred_in = (pred_f[idx] >= BAND[0]) & (pred_f[idx] <= BAND[1])
        meas_in = (meas_f[idx] >= BAND[0]) & (meas_f[idx] <= BAND[1])
        hit = f"{np.mean(meas_in[pred_in]):.0%} / {pred_in.sum()}" if pred_in.any() else "无"
        u = idx[usable[idx]]
        if len(u) >= 3:
            lp = np.log(np.array([points[i]["power"] for i in u]))
            grad_wide = model["slopes"][POWER] * (WIDE[1] - WIDE[0])
            pred_lp = np.log(model["power"]) + (np.array([points[i]["x"] for i in u]) - model["x"]) @ grad_wide if model["power"] else None
            corr = np.corrcoef(lp, pred_lp)[0, 1] if pred_lp is not None else None
            pc, mc = pred_lp - np.log(model["power"]), lp - np.log(model["power"])
            bigp = np.abs(pc) > 0.2
            pagree = np.mean(np.sign(mc[bigp]) == np.sign(pc[bigp])) if bigp.any() else None
        else:
            corr = pagree = None
        fmt = lambda v, p = "+.2f": "" if v is None else format(v, p)  # noqa: E731
        pct = lambda v: "" if v is None else format(v, ".0%")  # noqa: E731
        lines.append(f"| {lo:.1f}–{hi:.1f} | {n} | {np.median(err):.3f} | {np.mean(err <= HALF):.0%} | {pct(agree)} | {hit} | {len(u)} | {fmt(corr)} | {pct(pagree)} |")
    recall = np.mean(((pred_f >= BAND[0]) & (pred_f <= BAND[1]))[meas_in_all(meas_f)]) if meas_in_all(meas_f).any() else None
    lines += ["", f"实测带内的点共 {meas_in_all(meas_f).sum()} 个，其中被预测为带内的占 {'' if recall is None else format(recall, '.0%')}。", ""]
    return lines, pred_f, delta


def meas_in_all(meas_f):
    return (meas_f >= BAND[0]) & (meas_f <= BAND[1])


def main():
    configs = load_configs()
    points = collect(configs)
    ma, mb = baseline(configs, A), baseline(configs, B)
    names = ma["names"]
    out = [f"# 敏感度的外推有效范围（{time.strftime('%Y-%m-%d')}，离线分析）", "",
           f"数据：归档里 {len(points)} 个去重的实测点（全部 sim_* 任务）。一阶模型 = 基准点响应 + 19 点轴向实验的斜率。"
           f"距离用宽框归一化坐标的欧氏距离（0.1 约等于阳极腔半径 0.7 mm、缝长 1.2 mm、电压 22 kV）。"
           "“有可用功率”指功率和两条波动约束都能读出来（不起振或波动爆表的点不算）。", ""]
    # Part 1: slopes A vs B
    out += ["## 1. 两个基准点的斜率对照", "",
            "| 变量 | 基准点 A | 基准点 B | 频率斜率 A (GHz/单位) | 频率斜率 B | 符号 | 功率斜率 A (GW/单位) | 功率斜率 B | 符号 |", "|---|---|---|---|---|---|---|---|---|"]
    for i, n in enumerate(names):
        u, f = UNITS[i]
        fa, fb = ma["slopes"][FREQ][i] * f, mb["slopes"][FREQ][i] * f
        pa, pb = ma["slopes"][POWER][i] * f, mb["slopes"][POWER][i] * f
        sign = lambda a, b: "一致" if np.sign(a) == np.sign(b) and a != 0 else ("都约为 0" if a == 0 and b == 0 else "不一致")  # noqa: E731
        out.append(f"| {n} | {ma['v'][i] / f:g} {u} | {mb['v'][i] / f:g} {u} | {fa:+.4g} | {fb:+.4g} | {sign(fa, fb)} | {pa:+.4g} | {pb:+.4g} | {sign(pa, pb)} |")
    d = np.linalg.norm(ma["x"] - mb["x"])
    out += ["", f"两个基准点相距 {d:.2f}（宽框归一化）。A 在带外（{ma['freq']:.3f} GHz），B 在带内（{mb['freq']:.3f} GHz）。", ""]
    # Part 2: reach from each baseline
    out += ["## 2. 从各自基准点往外推", ""]
    lines_a, pred_a, delta_a = analyse(ma, points, "A")
    lines_b, pred_b, delta_b = analyse(mb, points, "B")
    out += lines_a + lines_b
    # Part 3: cross
    out += ["## 3. 交叉：用 A 的模型预测 B 的 19 个点，用 B 的模型预测 A 的 19 个点", ""]
    for model, other, lab in ((ma, mb, "A 的模型 → B 的 19 点"), (mb, ma, "B 的模型 → A 的 19 点")):
        recs = [r for r in other["records"] if r["constraints"].get(FREQ) is not None]
        policy = ColdBO(configs[other["task"]])
        xs = np.array([[policy.physical(r["x"])[n] for n in names] for r in recs])
        xs = (xs - WIDE[0]) / (WIDE[1] - WIDE[0])
        grad_wide = model["slopes"][FREQ] * (WIDE[1] - WIDE[0])
        pf = model["freq"] + (xs - model["x"]) @ grad_wide
        mf = np.array([r["constraints"][FREQ] for r in recs])
        # 用 B 自己的基准值替换模型基准值后（只借 A 的斜率），看斜率是否可迁移
        pf2 = other["freq"] + (xs - other["x"]) @ grad_wide
        own = other["freq"] + (xs - other["x"]) @ (other["slopes"][FREQ] * (WIDE[1] - WIDE[0]))
        e_direct = np.median(np.abs(mf - pf))
        e_slopes = np.median(np.abs(mf - pf2))
        e_own = np.median(np.abs(mf - own))
        out.append(f"- {lab}：19 个点的频率误差中位数，直接外推 {e_direct:.3f} GHz；"
                   f"只借斜率、用对方自己的基准值时 {e_slopes:.3f} GHz（最大 {np.max(np.abs(mf - pf2)):.3f}）；"
                   f"对照：用对方自己的斜率时 {e_own:.3f} GHz（最大 {np.max(np.abs(mf - own)):.3f}）。")
        out.append("")
        out.append("| 变量 | 实测 −点 的频率变化 | 实测 +点 的频率变化 | 借来斜率的预测（− / +） | 对方自己斜率的预测（− / +） |")
        out.append("|---|---|---|---|---|")
        delta_phys = xs * (WIDE[1] - WIDE[0])
        for i, n in enumerate(names):
            row = {"m": [], "b": [], "o": []}
            for k, r in enumerate(recs):
                if r.get("axis") != i:
                    continue
                sign = -1 if "−" in r["label"] else 1
                row["m"].append((sign, mf[k] - other["freq"]))
                row["b"].append((sign, (pf2[k] - other["freq"])))
                row["o"].append((sign, (own[k] - other["freq"])))
            if not row["m"]:
                continue
            get = lambda lst, sg: next((f"{v:+.3f}" for s, v in lst if s == sg), "—")  # noqa: E731
            out.append(f"| {n} | {get(row['m'], -1)} | {get(row['m'], 1)} | {get(row['b'], -1)} / {get(row['b'], 1)} | {get(row['o'], -1)} / {get(row['o'], 1)} |")
        out.append("")
    out += ["", "## 4. LLM 开局设计的线性预测与实测", ""]
    for task in ("sim_0b7822db30fa",):
        policy = ColdBO(configs[task])
        recs = json.load(open(RUNS / task / "summary.json", encoding="utf-8"))["records"][1:5]
        for r in recs:
            p = policy.physical(r["x"])
            v = np.array([p[n] for n in names])
            x = (v - WIDE[0]) / (WIDE[1] - WIDE[0])
            pf = ma["freq"] + (x - ma["x"]) @ (ma["slopes"][FREQ] * (WIDE[1] - WIDE[0]))
            c = r["constraints"]
            out.append(f"- 第 {r['index']} 次：线性预测 {pf:.3f} GHz，实测 {c[FREQ]:.3f} GHz，"
                       f"功率 {'' if r['objective'] is None else format(r['objective'], '.3f') + ' GW'}，可行 {r['feasible']}，"
                       f"离 A {np.linalg.norm(x - ma['x']):.2f}")
    control = ROOT / "backups" / "probes" / "warmstart_control_20261130" / "result.json"
    if control.exists():
        out += ["", "同一次提示词不给灵敏度表时 LLM 的 4 个设计（对照 C1）：", ""]
        grad = ma["slopes"][FREQ]
        for k, r in enumerate(json.load(open(control, encoding="utf-8")), 1):
            p = r["parameters"]
            v = np.array([p[n] for n in names])
            pf = ma["freq"] + float(((v - ma["v"]) * grad).sum())
            c = r["assessed"]["constraints"]
            power = r["assessed"]["objective"]
            out.append(f"- 设计 {k}：线性预测 {pf:.2f} GHz，实测 {c[FREQ]:.3f} GHz，"
                       f"功率 {'' if power is None else format(power, '.3f') + ' GW'}，可行 {r['assessed']['feasible']}，"
                       f"缝长 {p['slot_z2']:g}，腔半径 {p['anode_cavity_r']:g}")
    out += ["", "## 5. 读法", ""] + READINGS
    OUT.write_text(chr(10).join(out), encoding="utf-8")
    print(chr(10).join(out))
    print("\nwritten", OUT)


if __name__ == "__main__":
    main()
