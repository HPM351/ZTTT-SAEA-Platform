"""本地推导原型：用知识库里的公式，从 CST 结构参数算 Buneman-Hartree 阈值与 Hull 截止，再对照 ACO FR 归档。

公式来源（本地知识库 kb_search.py 检索，12-01）：
  - Andreev 相对论磁控管综述 2019 式(2)：
      eV/(m0 c^2) = e B w_n (r_a^2 - r_c^2) / (2 m0 c^2 n) - [1 - sqrt(1 - (r_a w_n / (c n))^2)]
    与 C 波段相对论磁控管论文式(3) 的非相对论形式只差第二个项的相对论修正（这里量级 4%）。
  - Hull 截止（相对论）：V = (m0 c^2/e) [sqrt(1 + (e B r_a/(m0 c))^2 (1 - r_c^2/r_a^2)^2) - 1]
    设计手册 (2.4.3) 的非相对论形式是 e r_a^2 (1 - sigma^2) B^2 / (8 m)，两者差一个因子，都列出来。
  手册公式是 OCR 文本，系数待核对原文。
结构量的取法来自 ACO FR 的建模历史树：r_a = anode_in_r（阳极内半径，即叶片顶端半径），r_c = cathode_r，N = 6，B = Bz = 0.35 T。

用法: .venv/Scripts/python.exe tools/aco_fr_local_derivation.py
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # 原地重设编码；新建包装会让被替换的那层关闭底层缓冲

from engine.llm_advisor import extract_json  # noqa: E402

M0C2_KEV = 510.999          # m0 c^2 / e，kV
C = 2.99792458e8
E_M = 1.758820e11           # e/m0，C kg^-1；e/(m0 c) = E_M / C，e/(m0 c^2) = E_M / C**2


def v_bh(f_ghz, r_a_mm, r_c_mm, b_t, n):
    """Andreev 式(2)：给定频率（第 n 个角向模在该频率）下的 Buneman-Hartree 阈值电压，kV。"""
    w = 2 * np.pi * f_ghz * 1e9
    r_a, r_c = r_a_mm * 1e-3, r_c_mm * 1e-3
    first = E_M / C ** 2 * b_t * w * (r_a ** 2 - r_c ** 2) / (2 * n) * M0C2_KEV
    x = r_a * w / (C * n)
    return first - M0C2_KEV * (1 - np.sqrt(max(1 - x ** 2, 0.0)))


def v_hull(r_a_mm, r_c_mm, b_t):
    """相对论 Hull 截止（kV）和设计手册 (2.4.3) 的非相对论形式（kV）。"""
    r_a, r_c = r_a_mm * 1e-3, r_c_mm * 1e-3
    sigma = r_c / r_a
    rel = M0C2_KEV * (np.sqrt(1 + (E_M / C * b_t * r_a) ** 2 * (1 - sigma ** 2) ** 2) - 1)
    nonrel = M0C2_KEV * 0.5 * (E_M / C * b_t * r_a) ** 2 * (1 - sigma ** 2) / 4
    return rel, nonrel


def derive(p, f_ghz):
    r_a, r_c, b = p["anode_in_r"], p["cathode_r"], 0.35
    return {"V_BH_pi": v_bh(f_ghz, r_a, r_c, b, 3), "V_BH_2pi3": v_bh(f_ghz, r_a, r_c, b, 2),
            "V_BH_pi1": v_bh(f_ghz, r_a, r_c, b, 1), "V_hull": v_hull(r_a, r_c, b)[0],
            "gap": r_a - r_c, "depth": p["anode_out_r"] - r_a}


def load_archive():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    pts = {}
    for tid in ("sim_106444", "sweep_139748"):
        for p_json, m_json in db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id=?", (tid,)):
            p, m = json.loads(p_json), json.loads(m_json)
            if "cathode_r" not in p:
                continue
            eff = m.get("效率", m.get("Efficiency"))
            fr = m.get("频率", m.get("Frequency"))
            fl = m.get("效率_fluc_rel", m.get("Efficiency_fluc_rel"))
            if eff is None or fr is None:
                continue
            pts.setdefault((round(p["Va"]), round(p["cathode_r"], 2), round(p["anode_out_r"], 2), round(p["anode_in_r"], 2)),
                           (p, eff, fr, fl))
    db.close()
    return list(pts.values())


def klass(eff):
    return "不起振(<2%)" if eff < 2 else ("低效(2-20%)" if eff < 20 else "起振高效(>=20%)")


ROUND1 = ("aco_fr_transplant_20261201_0612", "aco_fr_transplant_20261201_0653")


def known_points(extra_folders=None):
    """已知点：(参数, 效率, 频率)。归档两个任务，加上换管子脚本各轮的结果文件（backups/probes/aco_fr_transplant_*/result_*.json）。"""
    known = [(p, eff, fr) for p, eff, fr, _ in load_archive()]
    for path in (ROOT / "backups" / "probes").glob("aco_fr_transplant_*/result_*.json"):
        known += [(i["parameters"], i["metrics"].get("效率"), i["metrics"].get("频率"))
                  for i in json.loads(path.read_text(encoding="utf-8"))]
    return known


def neighbours(p, known, k=4):
    """最近邻检查：按 Va 50 kV、cathode/in/out 各 1 mm 归一化的欧氏距离，返回 (距离, 参数, 效率, 频率) 列表。"""
    v = np.array([p["Va"], p["cathode_r"], p["anode_in_r"], p["anode_out_r"]]) / np.array([5e4, 1.0, 1.0, 1.0])
    scored = sorted(((float(np.linalg.norm(np.array([q["Va"], q["cathode_r"], q["anode_in_r"], q["anode_out_r"]]) / np.array([5e4, 1.0, 1.0, 1.0]) - v)), q, eff, fr)
                     for q, eff, fr in known), key=lambda t: t[0])
    return scored[:k]


def check_text(label, p, known, f_ghz=2.45, k=4):
    """一个设计的本地检查：推导量和最近邻居。"""
    q = derive(p, f_ghz)
    near = neighbours(p, known, k)
    alive = sum(1 for _, _, eff, _ in near if eff is not None and eff >= 2)
    text = [f"{label}: Va {p['Va'] / 1e3:.0f} kV, cathode {p['cathode_r']:.2f}, in {p['anode_in_r']:.2f}, out {p['anode_out_r']:.2f} | "
            f"间隙 {q['gap']:.2f} mm, 腔深 {q['depth']:.2f} mm | V_BH(π) {q['V_BH_pi']:.0f} kV → Va/V_BH {p['Va'] / 1e3 / q['V_BH_pi']:.2f}; "
            f"2π/3 模阈值 {q['V_BH_2pi3']:.0f} kV; Hull {q['V_hull']:.0f} kV | 最近 {k} 个已知点里起振的 {alive} 个"]
    for d, q_, eff, fr in near:
        state = "死" if eff is None or eff < 2 else f"{eff:.0f}%"
        text.append(f"    距离 {d:.2f}: {q_['Va'] / 1e3:.0f}/{q_['cathode_r']:.2f}/{q_['anode_in_r']:.2f}/{q_['anode_out_r']:.2f} → {state}，{fr if fr is None else round(fr, 2)} GHz")
    return chr(10).join(text)


def derivation_text(p, f_ghz=2.45, b_t=0.35, n_cav=6):
    """给 LLM 的本地推导段：由结构表和知识库公式算出的量（按给定的一组参数值）。"""
    q = derive(p, f_ghz)
    return chr(10).join([
        "本地推导（由上面的结构表和知识库里的公式算出；r_a 取 anode_in_r，即叶片顶端半径，r_c 取 cathode_r；"
        f"N = {n_cav}，B = {b_t} T，频率按 {f_ghz} GHz）：",
        f"- 基准几何：互作用间隙 r_a − r_c = {q['gap']:.2f} mm，腔深 anode_out_r − anode_in_r = {q['depth']:.2f} mm。",
        f"- Buneman-Hartree 阈值电压（Andreev 2019 式 2，与 C 波段相对论磁控管论文式 3 一致到相对论修正量级）："
        f"eV/(m0 c^2) = e B w_n (r_a^2 − r_c^2) / (2 m0 c^2 n) − [1 − sqrt(1 − (r_a w_n/(c n))^2)]，w_n = 2π f。"
        f"π 模（n = {n_cav // 2}）{q['V_BH_pi']:.0f} kV，2π/3 模（n = 2）{q['V_BH_2pi3']:.0f} kV，n = 1 模 {q['V_BH_pi1']:.0f} kV。",
        f"- Hull 截止（相对论）：V = (m0 c^2/e)[sqrt(1 + (e B r_a/(m0 c))^2 (1 − r_c^2/r_a^2)^2) − 1] = {q['V_hull']:.0f} kV。",
        "这些量随 r_a、r_c 变化，改 cathode_r 或 anode_in_r 时请按上面的公式重算，不要凭印象报数。"])


def main():
    out = []
    out.append("## 1. 新一轮 8 个设计：本地算的阈值与 LLM 自报的数")
    out.append("")
    out.append("| 组-设计 | Va kV | cathode | in | 本地 V_BH(π) | LLM 自报 π | 本地 V_BH(2π/3) | LLM 自报 2π/3 | 本地 Hull（相对论/手册） | LLM 自报 Hull | Va/V_BH(π) |")
    out.append("|---|---|---|---|---|---|---|---|---|---|---|")
    llm = {"T1": (190, None, None), "T2": (192, None, None), "T3": (194, None, None), "T4": (181, None, None),
           "L1": (196, 265, 460), "L2": (197, 266, 460), "L3": (189, 255, 460), "L4": (190, 258, 460)}
    base = ROOT / "backups" / "probes" / "aco_fr_ask_20261201_104031"
    for arm in ("T", "L"):
        payload = extract_json((base / f"answer_{arm}.json").read_text(encoding="utf-8")) or {}
        for k, d in enumerate(payload.get("designs") or []):
            p = d["params"]
            q = derive(p, 2.45)
            ll = llm[f"{arm}{k + 1}"]
            out.append(f"| {arm}{k + 1} | {p['Va'] / 1e3:.0f} | {p['cathode_r']:.2f} | {p['anode_in_r']:.2f} | {q['V_BH_pi']:.0f} | "
                       f"{ll[0]} | {q['V_BH_2pi3']:.0f} | {ll[1] or '—'} | {q['V_hull']:.0f} | {ll[2] or '—'} | {p['Va'] / 1e3 / q['V_BH_pi']:.2f} |")
    out.append("")
    out.append("频率按 2.45 GHz 算。LLM 自报的数取自它回答里的理由（T 组没报 2π/3 和 Hull）。")
    out.append("")
    out.append("## 2. 归档 161 个去重点：推导量按起振情况分组的中位数")
    out.append("")
    out.append("| 类别 | 点数 | Va/V_BH(π)（按 2.45 GHz） | Va−V_BH(π) kV | 间隙 mm (in−cathode) | 腔深 mm | Va kV |")
    out.append("|---|---|---|---|---|---|---|")
    archive = load_archive()
    rows = [(p, eff, fr, fl, derive(p, 2.45)) for p, eff, fr, fl in archive]
    for label in ("起振高效(>=20%)", "低效(2-20%)", "不起振(<2%)"):
        sel = [r for r in rows if klass(r[1]) == label]
        if not sel:
            continue
        ratio = np.array([r[0]["Va"] / 1e3 / r[4]["V_BH_pi"] for r in sel])
        out.append(f"| {label} | {len(sel)} | {np.median(ratio):.2f}（{ratio.min():.2f}–{ratio.max():.2f}） | "
                   f"{np.median([r[0]['Va'] / 1e3 - r[4]['V_BH_pi'] for r in sel]):.0f} | "
                   f"{np.median([r[4]['gap'] for r in sel]):.1f} | {np.median([r[4]['depth'] for r in sel]):.1f} | "
                   f"{np.median([r[0]['Va'] / 1e3 for r in sel]):.0f} |")
    out.append("")
    out.append("## 3. 小阴极区（cathode ≤ 7.5 mm）的全部归盘点：间隙 × 腔深")
    out.append("")
    small = sorted([r for r in rows if r[0]["cathode_r"] <= 7.5], key=lambda r: (r[4]["gap"], r[4]["depth"]))
    out.append("| Va kV | cathode | in | out | 间隙 | 腔深 | 效率 % | 频率 GHz | 波动 | Va/V_BH(π) | 类别 |")
    out.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for p, eff, fr, fl, q in small:
        out.append(f"| {p['Va'] / 1e3:.0f} | {p['cathode_r']:.2f} | {p['anode_in_r']:.2f} | {p['anode_out_r']:.2f} | {q['gap']:.2f} | "
                   f"{q['depth']:.2f} | {eff:.1f} | {fr:.3f} | {fl if fl is None else round(fl, 3)} | "
                   f"{p['Va'] / 1e3 / q['V_BH_pi']:.2f} | {klass(eff)} |")
    out.append("")
    out.append("## 4. 第一轮 8 个设计（全部没起振）的推导量")
    out.append("")
    out.append("| 组-设计 | Va kV | cathode | in | 间隙 | 腔深 | V_BH(π) | Va/V_BH(π) |")
    out.append("|---|---|---|---|---|---|---|---|")
    for arm, folder in (("T", "aco_fr_transplant_20261201_0612"), ("L", "aco_fr_transplant_20261201_0653")):
        path = ROOT / "backups" / "probes" / folder / f"result_{arm}.json"
        if not path.exists():
            continue
        for k, item in enumerate(json.loads(path.read_text(encoding="utf-8"))):
            p, q = item["parameters"], derive(item["parameters"], 2.45)
            out.append(f"| {arm}{k + 1} | {p['Va'] / 1e3:.0f} | {p['cathode_r']:.2f} | {p['anode_in_r']:.2f} | {q['gap']:.2f} | "
                       f"{q['depth']:.2f} | {q['V_BH_pi']:.0f} | {p['Va'] / 1e3 / q['V_BH_pi']:.2f} |")
    out.append("")
    out.append("## 5. 本地检查：新一轮 8 个设计在已知点里最近的 4 个邻居（归档 161 点 + 第一轮 8 个死点）")
    out.append("")
    out.append("距离是归一化欧氏距离，四维分别按 Va 50 kV、cathode 1 mm、in 1 mm、out 1 mm 计；邻居写成 Va/cathode/in/out。")
    out.append("")
    out.append("| 设计 | Va kV | cathode | in | out | 最近 4 个邻居（越靠左越近）：效率、频率 |")
    out.append("|---|---|---|---|---|---|")
    known = [(r[0], r[1], r[2]) for r in rows]
    for folder in ("aco_fr_transplant_20261201_0612", "aco_fr_transplant_20261201_0653"):
        for path in (ROOT / "backups" / "probes" / folder).glob("result_*.json"):
            known += [(i["parameters"], i["metrics"].get("效率"), i["metrics"].get("频率"))
                      for i in json.loads(path.read_text(encoding="utf-8"))]
    scale = np.array([5e4, 1.0, 1.0, 1.0])
    for arm in ("T", "L"):
        payload = extract_json((base / f"answer_{arm}.json").read_text(encoding="utf-8")) or {}
        for k, d in enumerate(payload.get("designs") or []):
            p = d["params"]
            v = np.array([p["Va"], p["cathode_r"], p["anode_in_r"], p["anode_out_r"]])
            dist = [np.linalg.norm((np.array([q["Va"], q["cathode_r"], q["anode_in_r"], q["anode_out_r"]]) - v) / scale)
                    for q, _, _ in known]
            neigh = "; ".join("%.0f/%.2f/%.2f/%.2f → %s，%s" % (
                known[i][0]["Va"] / 1e3, known[i][0]["cathode_r"], known[i][0]["anode_in_r"], known[i][0]["anode_out_r"],
                "死" if known[i][1] < 2 else "%.0f%%" % known[i][1], "%.2f GHz" % known[i][2]) for i in np.argsort(dist)[:4])
            out.append(f"| {arm}{k + 1} | {p['Va'] / 1e3:.0f} | {p['cathode_r']:.2f} | {p['anode_in_r']:.2f} | "
                       f"{p['anode_out_r']:.2f} | {neigh} |")
    out.append("")
    out.append("## 6. 工作比：稳定高效点按各自实际频率算的 Va/V_BH(π)，与两轮设计（按 2.45 GHz）对比")
    out.append("")
    stable = [(p, eff, fr) for p, eff, fr, fl in archive if eff >= 20 and fl is not None and fl <= 0.1]
    r_actual = np.array([p["Va"] / 1e3 / v_bh(fr, p["anode_in_r"], p["cathode_r"], 0.35, 3) for p, eff, fr in stable])
    out.append(f"稳定高效点 {len(stable)} 个：按实际频率的工作比中位 {np.median(r_actual):.2f}（{r_actual.min():.2f}–{r_actual.max():.2f}）。")
    out.append("")
    out.append("同一几何换电压的对照（阴极 6.0、in 15.8–15.9、out 30）：")
    out.append("")
    out.append("| Va kV | 效率 % | 频率 GHz | 波动 | 工作比（实际频率） | 工作比（2.45 GHz） |")
    out.append("|---|---|---|---|---|---|")
    for p, eff, fr, fl, _q in sorted(rows, key=lambda r: (r[0]["Va"], r[2])):
        if abs(p["cathode_r"] - 6.0) < 0.05 and 15.8 <= p["anode_in_r"] <= 15.95 and p["anode_out_r"] < 30.05:
            out.append(f"| {p['Va'] / 1e3:.0f} | {eff:.1f} | {fr:.3f} | {fl:.3f} | "
                       f"{p['Va'] / 1e3 / v_bh(fr if eff >= 2 else 2.45, p['anode_in_r'], p['cathode_r'], 0.35, 3):.2f} | "
                       f"{p['Va'] / 1e3 / v_bh(2.45, p['anode_in_r'], p['cathode_r'], 0.35, 3):.2f} |")
    out.append("")
    text = "\n".join(out)
    print(text)
    (ROOT / "backups" / "probes" / "aco_fr_local_derivation.md").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
