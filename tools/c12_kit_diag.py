"""诊断三件套 12 腔设计（c12_kit_sims 的 K3）仿真的频率误差和死点来源。

对每个设计比较四个频率：LLM 自报的预期、从归档轴向实验基准点 B 出发的线性外推（sim_908fb5b4e621 的斜率）、
从 R2 锚点出发的线性外推（同一组斜率）、12 腔归档最近 3 个点的实测频率（宽框归一化坐标）。
用法: .venv/Scripts/python.exe tools/c12_kit_diag.py
"""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine import archived_slopes, tube_describe  # noqa: E402
import c12_kit_offline as C  # noqa: E402
import c12_kit_sims as S  # noqa: E402
import working_ratio_12cav as W  # noqa: E402

STABLE = 0.3     # 效率相对波动不超过这个值的点才拿来比频率


def main():
    _cfg, policy, slopes, _context = C.setup()
    base_b = np.array([28.6, 16, 11, 10, 33, 18, 500e3])        # sim_908fb5b4e621 轴向实验的基准点（窄框）
    f_b = slopes["baseline"]["频率 (GHz)"]
    anchor = policy.physical(policy.anchor)
    a = np.array([anchor[n] for n in W.VARS]); f_a = 5.325
    s_f = np.array([slopes["slopes"]["频率 (GHz)"][n] for n in W.VARS])
    arc = C.archive()
    arc_x = np.array([p[0] for p in arc]); arc_f = np.array([p[2] for p in arc]); arc_e = np.array([p[1] for p in arc])
    done = {r["key"]: r for r in json.loads(S.results_path().read_text(encoding="utf-8")) if not r["key"].endswith("_rep1")}
    arm = sys.argv[1] if len(sys.argv) > 1 else "K3"
    print("#### 组", arm)
    print("| 设计 | 阴极 | 效率 % | 波动 | 实测频率 | LLM 预期 | 误差 | 线性外推(B) | 误差 | 线性外推(锚点) | 误差 | 归档最近 3 点频率 | 距离 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    rows = []
    _policy, items = S.designs([arm])
    for it in items:
        r = done.get(it["key"])
        if r is None:
            continue
        p = it["params"]; x = np.array([p[n] for n in W.VARS]); m = r["metrics"]
        fl = m.get("效率 (%)_fluc_rel")
        ef = it["llm"]["expected_freq"]
        lin_b = f_b + float(s_f @ (x - base_b)); lin_a = f_a + float(s_f @ (x - a))
        d = np.linalg.norm(arc_x - (x - C.WIDE[0]) / (C.WIDE[1] - C.WIDE[0]), axis=1); near = np.argsort(d)[:3]
        stable = fl is not None and fl <= STABLE
        rows.append((it["key"], stable, m["频率 (GHz)"], ef, lin_b, lin_a, float(np.mean(arc_f[near])), d[near[0]], p["cathode_r"], m["效率 (%)"]))  # 0 key,1 稳定,2 实测,3 LLM,4 线性B,5 线性锚,6 近邻,7 距离,8 阴极,9 效率
        print(f"| {it['key']} | {p['cathode_r']:.1f} | {m['效率 (%)']:.1f} | {fl:.3f}{'*' if stable else ''} | {m['频率 (GHz)']:.4f} | {ef} | {m['频率 (GHz)'] - ef:+.3f} | {lin_b:.3f} | {m['频率 (GHz)'] - lin_b:+.3f} | {lin_a:.3f} | {m['频率 (GHz)'] - lin_a:+.3f} | "
              + ", ".join(f"{arc_f[i]:.3f}({arc_e[i]:.0f}%)" for i in near) + f" | {d[near[0]]:.2f} |")
    print(f"\n* 波动 ≤ {STABLE} 的点。误差 = 实测 − 预测。")
    for label, sel in (("全部", lambda k: True), ("波动 ≤ 0.3", lambda k: k[1])):
        rs = [k for k in rows if sel(k)]
        if not rs:
            continue
        for name, idx in (("LLM 预期", 3), ("线性外推(B)", 4), ("线性外推(锚点)", 5), ("归档最近 3 点", 6)):
            err = np.array([k[2] - k[idx] for k in rs])
            print(f"{name}：{label} n={len(rs)}，偏差（实测−预测）中位 {np.median(err):+.3f}，|误差| 中位 {np.median(np.abs(err)):.3f}，≤0.08 GHz 的比例 {np.mean(np.abs(err) <= 0.08):.2f}")
    print("\n按阴极：")
    for lo, hi in ((8, 10), (10.5, 11.5), (11.5, 15)):
        rs = [k for k in rows if lo <= k[8] < hi]
        if rs:
            print(f"  阴极 {lo}–{hi} mm：{len(rs)} 个，效率 {[round(k[9], 1) for k in rs]}，到最近归档点距离 {[round(k[7], 2) for k in rs]}")
    print("\n锚点自身：从 B 线性外推", round(f_b + float(s_f @ (a - base_b)), 3), "实测 5.325")
    print("归档斜率（频率，GHz/单位）：", {n: round(float(v), 4) for n, v in zip(W.VARS, s_f)})


if __name__ == "__main__":
    main()
