"""规律与灵敏度的泛用性评估，第一层：方向能不能迁移（不经过 LLM，不用仿真）。

A. 用目标管（ACO FR）归档里基准点附近的点做局部线性拟合，得到本管在基准点处的斜率，和源管（12 腔）的灵敏度表比符号。
   拟合用归一化坐标下最近的 k 个点做最小二乘，自助重采样给出符号的稳定度。
B. 归档里"只差一个变量"的天然对照：同一组其它变量、只变一个量的点对，看目标量怎么变，直接检验每条规律的方向。

用法: .venv/Scripts/python.exe tools/generalization_layer1.py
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

import sensitivity_reach as S  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402

NAMES = ["Va", "cathode_r", "anode_out_r", "anode_in_r"]
RANGE = np.array([90e3, 4.0, 10.0, 8.0])
BASE = np.array([206922.607421875, 8.369140625, 32.5543212890625, 15.918701171875])
BASE_M = {"eff": 6.96, "freq": 2.48, "power": 0.1237}
UNIT = {"Va": 1e3, "cathode_r": 1.0, "anode_out_r": 1.0, "anode_in_r": 1.0, "depth": 1.0}
# 源管（12 腔带内基准点 B）的灵敏度表，按换管子脚本的映射换到本管变量：单位每 kV / 每 mm
SOURCE = {"freq": {"Va": 0.0, "cathode_r": -0.0625, "depth": -0.4063},
          "power": {"Va": 0.02021, "cathode_r": 0.7572, "depth": 0.6332},
          "eff": {"Va": -0.04848, "cathode_r": -80.1, "depth": -0.4187}}


def load():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    pts = {}
    for tid in ("sim_106444", "sweep_139748"):
        for p_json, m_json in db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id=?", (tid,)):
            p, m = json.loads(p_json), json.loads(m_json)
            if not all(n in p for n in NAMES):
                continue
            eff = m.get("效率", m.get("Efficiency")); fr = m.get("频率", m.get("Frequency"))
            pw = m.get("功率", m.get("Power")); fl = m.get("效率_fluc_rel", m.get("Efficiency_fluc_rel"))
            if eff is None or fr is None:
                continue
            key = tuple(round(p[n], 2) for n in NAMES)
            pts.setdefault(key, (np.array([p[n] for n in NAMES]), eff, fr, (pw or 0) / 1e3, fl))   # 功率 GW
    db.close()
    return list(pts.values())


def local_slopes(rows, k=30, boot=200):
    """基准点处每个目标对每个变量的斜率（每单位），自助重采样给出符号稳定度和相对基准的符号。"""
    X = np.array([(r[0] - BASE) / RANGE for r in rows])
    out = {}
    for target, idx, alive in (("freq", 2, True), ("power", 3, False), ("eff", 1, False)):
        sel = [i for i, r in enumerate(rows) if (r[1] >= 2 if alive else True)]
        d = np.linalg.norm(X[sel], axis=1)
        order = np.argsort(d)[:k]
        near = [sel[i] for i in order]
        Xn, y = X[near], np.array([rows[i][idx] for i in near])
        A = np.hstack([np.ones((len(near), 1)), Xn])
        coef = np.linalg.lstsq(A, y, rcond=None)[0][1:]
        signs = []
        rng = np.random.default_rng(0)
        for _ in range(boot):
            idx_b = rng.integers(0, len(near), len(near))
            try:
                signs.append(np.sign(np.linalg.lstsq(A[idx_b], y[idx_b], rcond=None)[0][1:]))
            except np.linalg.LinAlgError:
                pass
        signs = np.array(signs)
        out[target] = {"slope": coef / RANGE * np.array([UNIT["Va"], UNIT["cathode_r"], UNIT["anode_out_r"], UNIT["anode_in_r"]]),
                       "stability": np.mean(signs == np.sign(coef), axis=0), "n": len(near),
                       "radius": float(np.max(d[order]))}
    # 腔深 = out − in：沿 (out +δ, in −δ) 方向的斜率之和
    return out


def single_variable_contrasts(rows, tol):
    """只差一个变量的点对：其它三个变量在容差内相同。"""
    pairs = {"Va": [], "cathode_r": [], "anode_out_r": [], "anode_in_r": []}
    n = len(rows)
    for i in range(n):
        for j in range(i + 1, n):
            diff = np.abs(rows[i][0] - rows[j][0]) / RANGE
            changed = np.where(diff > tol)[0]
            if len(changed) == 1 and np.all(np.delete(diff, changed) <= tol * 0.5):
                k = NAMES[changed[0]]
                a, b = (rows[i], rows[j]) if rows[i][0][changed[0]] < rows[j][0][changed[0]] else (rows[j], rows[i])
                pairs[k].append(a)
                pairs[k].append(b)
    return pairs


def main():
    rows = load()
    print(f"ACO FR 归档去重后 {len(rows)} 个有效点。基准点：Va {BASE[0] / 1e3:.1f} kV，cathode {BASE[1]:.2f}，out {BASE[2]:.2f}，in {BASE[3]:.2f}；"
          f"实测效率 {BASE_M['eff']}%，频率 {BASE_M['freq']} GHz，功率 {BASE_M['power']} GW。")
    print("\n## A. 基准点处的局部斜率（最近 k 个点做线性拟合，200 次自助重采样）与源管表的符号对照\n")
    print("| 目标 | 变量 | 源管表（每 kV 或每 mm） | 本管局部斜率 | 符号一致 | 符号稳定度 | 用的点数 |")
    print("|---|---|---|---|---|---|---|")
    summary = []
    for k in (20, 40):
        res = local_slopes(rows, k=k)
        for target in ("freq", "power", "eff"):
            for v in ("Va", "cathode_r", "anode_out_r"):
                i = NAMES.index(v)
                slope = res[target]["slope"][i]
                src = SOURCE[target].get(v if v != "anode_out_r" else "depth")
                agree = "—" if abs(src) < 1e-9 or abs(slope) < 1e-12 else ("是" if np.sign(src) == np.sign(slope) else "否")
                if k == 20:
                    summary.append((target, v, agree, res[target]["stability"][i]))
                print(f"| {target}（k={k}） | {v}{'（对应源的腔深）' if v == 'anode_out_r' else ''} | {src:+.4g} | {slope:+.4g} | {agree} | {res[target]['stability'][i]:.2f} | {res[target]['n']} |")
    print("\n源管的 Va 对频率斜率记为 0（表里是 +0），不参与符号比较。")
    agree_cnt = sum(1 for t, v, a, s in summary if a == "是")
    disagree = [(t, v) for t, v, a, s in summary if a == "否"]
    print(f"\nk=20 时可比的 {sum(1 for t, v, a, s in summary if a in '是否')} 项里符号一致 {agree_cnt} 项；不一致的：{disagree}")
    stable = [(t, v, a, s) for t, v, a, s in summary if s >= 0.8]
    print(f"符号稳定度 ≥0.8 的 {len(stable)} 项里一致的 {sum(1 for t, v, a, s in stable if a == '是')} 项。")

    print("\n## B. 归档里只差一个变量的天然对照（其它变量相差小于量程的 1%）\n")
    pairs = single_variable_contrasts(rows, 0.05)
    for v in NAMES:
        i = NAMES.index(v)
        items = pairs[v]
        if not items:
            print(f"- {v}：没有合格的对照")
            continue
        ups = downs = 0
        lines = []
        for a, b in zip(items[0::2], items[1::2]):
            if b[1] < 2 and a[1] < 2:
                continue
            df, de = b[2] - a[2], b[1] - a[1]
            if b[1] >= 2 and a[1] >= 2:
                ups += df > 0; downs += df < 0
            lines.append(f"{a[0][i] / UNIT[v]:.4g}→{b[0][i] / UNIT[v]:.4g}（其余 Va {a[0][0] / 1e3:.0f} cathode {a[0][1]:.2f} out {a[0][2]:.2f} in {a[0][3]:.2f}）："
                         f"效率 {a[1]:.1f}%→{b[1]:.1f}%，频率 {a[2]:.2f}→{b[2]:.2f} GHz"
                         + ("" if a[1] >= 2 and b[1] >= 2 else "（有一端不起振）"))
        print(f"- {v}：{len(lines)} 对；两端都起振的里面，变量增大时频率升高 {ups} 对、降低 {downs} 对")
        for l in lines[:14]:
            print("    - " + l)
    print("\n注：a→b 是该变量从小到大；功率单位 GW；'有一端不起振'的对照只看方向不看幅度。")


if __name__ == "__main__":
    main()
