"""工作比规律的反向对照试验：12 腔当目标管，考题从 12 腔归档抽（结果不告诉 LLM），四组只差给什么信息。
全部开思考 high，每个调用 4 个设计。只用 LLM 调用，不用仿真。

组：
  none    结构描述 + 基准点实测 + 本地推导（B-H 公式和基准几何下的阈值）
  window  none + 从 ACO FR 归档总结的工作比统计（不含任何 12 腔的信息）
  physics none + 教科书式的物理表述（手册：工作电压只比门槛电压高百分之几；HPM 教材：峰值功率接近 B-H 电压，
          工作区在相邻模式的 B-H 线之内），带本管 n = 5 的阈值，不带任何管子的统计数
  table   none + 12 腔自己的灵敏度表

用法: L2_THINKING=high .venv/Scripts/python.exe -u tools/generalization_layer2_12cav.py [none window physics table]
"""
import io
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine import llm_hooks  # noqa: E402
from engine.llm_advisor import LLMAdvisor  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
import sensitivity_reach as S  # noqa: E402
import aco_fr_local_derivation as D  # noqa: E402
import tube_describe as TD  # noqa: E402
import working_ratio_12cav as W  # noqa: E402

ARMS = {"none": "什么都不给", "window": "+ ACO FR 归档总结的工作比", "physics": "+ 教科书式的物理表述", "table": "+ 12 腔自己的灵敏度表",
        "all": "综合：物理表述 + ACO FR 工作比统计 + 自己的灵敏度表"}
ASK = """## 任务：预测 12 个已经仿真过的设计的结果（结果不告诉你）
下面每个设计给出七个优化变量的取值。请只依据上面的结构描述、基准点实测和给你的信息，对每个设计预测：
(a) 能否起振（效率 ≥ 2%）；
(b) 工作频率，GHz；
(c) 效率，%。
不要给区间，给单一数值。只输出 JSON：
{"predictions": [{"id": 1, "oscillates": true, "freq": 5.8, "eff": 30.0}, ...]}
"""
PHYSICS = ("工作电压窗口的物理表述（来自《磁控管设计手册》第二章和 HPM 教材第七章，不是某根管子的统计数）："
           "磁控管的工作电压必须高于 π 模的 Buneman-Hartree 门槛电压，低于它电子云与高频场不同步、不起振；"
           "普通磁控管工作电压只比门槛电压高出工作电压的百分之几；相对论磁控管（A6）的峰值功率出现在接近 Buneman-Hartree 电压处，"
           "工作区位于相邻角向模式的 Buneman-Hartree 线之内，电压超过相邻模式的阈值后相邻模式也能被激发，出现模式竞争。"
           "每个模式各有自己的阈值：n 模的阈值随 1/n 变化，本管 12 腔，π 模 n = 6，相邻模式 n = 5 的阈值约为 π 模的 6/5 = 1.2 倍。"
           "阈值要按每个设计预期的工作频率和它自己的阴极半径计算。")


def load_rows():
    rows = W.load_12()
    for r in rows:
        r["ratio_pi"] = W.ratio(21.0, r["p"]["cathode_r"], 0.54, max(r["freq"], 0.5), 6, r["p"]["Va"])
    return rows


def pick(rows, seed=11):
    rng = np.random.default_rng(seed)
    base = np.array([28.6, 16.0, 11.0, 10.0, 33.0, 18.0, 500000.0])
    rng_box = np.array([7.0, 10.0, 6.0, 8.0, 12.0, 9.0, 220000.0])
    def far(r):
        return np.linalg.norm((np.array([r["p"][v] for v in W.VARS]) - base) / rng_box) > 0.2
    strata = [(lambda e: e < 2, 4), (lambda e: 5 <= e < 20, 2), (lambda e: 20 <= e < 40, 2), (lambda e: 40 <= e < 55, 2), (lambda e: e >= 55, 2)]
    chosen = []
    for cond, n in strata:
        pool = [r for r in rows if cond(r["eff"]) and far(r) and r["freq"] > 1.0]
        idx = rng.choice(len(pool), size=min(n, len(pool)), replace=False)
        chosen += [pool[i] for i in idx]
    rng.shuffle(chosen)
    return chosen


def table_text(configs, mb):
    pol = ColdBO(configs[S.B])
    eff_grad, _ = pol._sensitivities(mb["records"], "效率 (%)")
    unit = {"anode_cavity_r": ("mm", 1.0), "anode_cavity_angle": ("度", 1.0), "cathode_r": ("mm", 1.0), "slot_angle": ("度", 1.0),
            "slot_z2": ("mm", 1.0), "plug_angle": ("度", 1.0), "Va": ("kV", 1000.0)}
    lines = ["本管的灵敏度表（带内基准点处的 19 点轴向实验，每个变量单独 ±10%；每个变量单独变、其余不动）：",
             "| 变量 | 频率 (GHz/单位) | 功率 (GW/单位) | 效率 (%/单位) |", "|---|---|---|---|"]
    for i, n in enumerate(mb["names"]):
        u, f = unit[n]
        lines.append(f"| {n}（每 {u}） | {mb['slopes'][S.FREQ][i] * f:+.4g} | {mb['slopes'][S.POWER][i] * f:+.4g} | {eff_grad[i] / pol.width[i] * f:+.4g} |")
    return "\n".join(lines)


def window_text():
    aco = [{"p": r[0], "eff": r[1], "freq": r[2], "fluc": r[3]} for r in D.load_archive()]
    for r in aco:
        r["ratio_pi"] = W.ratio(r["p"]["anode_in_r"], r["p"]["cathode_r"], 0.35, max(r["freq"], 0.5), 3, r["p"]["Va"])
        r["ratio_n2"] = W.ratio(r["p"]["anode_in_r"], r["p"]["cathode_r"], 0.35, max(r["freq"], 0.5), 2, r["p"]["Va"])
    stable = lambda r: r["eff"] >= 5 and r["fluc"] is not None and r["fluc"] <= 0.1   # noqa: E731
    def stat(lo, hi):
        sel = [r for r in aco if lo <= r["ratio_pi"] < hi]
        a = [r["eff"] for r in sel if stable(r)]
        d = sum(1 for r in sel if r["eff"] < 2)
        return len(sel), len(a), d, (float(np.median(a)) if a else None)
    bins = [(0, 0.8), (0.8, 0.9), (0.9, 1.0), (1.0, 1.1), (1.1, 1.2), (1.2, 1.3), (1.3, 1.5), (1.5, 9)]
    parts = []
    for lo, hi in bins:
        n, a, d, med = stat(lo, hi)
        if n:
            parts.append(f"{lo}–{hi if hi < 9 else '以上'}：{n} 个点里稳定起振 {a} 个、不起振 {d} 个" + (f"，稳定点效率中位 {med:.0f}%" if med is not None else ""))
    over = [r for r in aco if r["ratio_n2"] >= 1.0]
    over_alive = sum(1 for r in over if stable(r))
    return ("来自另一根管子（S 波段 6 腔，π 模 n = 3，相邻模式 2π/3 即 n = 2）的归档统计，共 161 个去重的仿真点。"
            "工作比 = Va ÷ π 模 Buneman-Hartree 阈值，阈值按各点实际频率和各自的阴极半径算。按工作比分档：" + "；".join(parts) + "。"
            f"另外，Va 超过相邻模式（n = 2）阈值的设计共 {len(over)} 个，其中稳定起振的只有 {over_alive} 个。"
            "这根管子的信息与本管无关，只是另一个例子。")


def prompt_for(arm, quiz, common, extra):
    parts = ["## 器件", common["bounds"], "", common["tube"]]
    if arm in ("table", "all"):               # 综合组在底座之上同时加三样，其余与单加的组完全相同
        parts += ["", extra["table"]]
    if arm in ("window", "all"):
        parts += ["", extra["window"]]
    if arm in ("physics", "all"):
        parts += ["", PHYSICS]
    parts += ["", "## 基准点实测（本管）：" + common["baseline"]]
    parts += ["", ASK]
    parts += ["| id | " + " | ".join(W.VARS) + " |", "|" + "---|" * (len(W.VARS) + 1)]
    for k, r in enumerate(quiz):
        parts.append(f"| {k + 1} | " + " | ".join(f"{r['p'][v]:.4g}" for v in W.VARS) + " |")
    return "\n".join(parts)


def wide_policy_at(anchor_cfg, base_vals):
    """宽框策略（R2 的范围，覆盖归档里所有点），基准点挪到 B：结构描述按 B 的几何算，范围用宽框。
    第一遍用了窄框范围，考题里有窄框外的点，LLM 推理里写了“超出范围的往往是坏点”，是泄漏。"""
    cfg = json.loads(json.dumps(anchor_cfg))
    for p_ in cfg["paramsList"]:
        if p_["name"] in base_vals:
            p_["val"] = base_vals[p_["name"]]
    return ColdBO(cfg)


def build_common(configs, mb):
    pol_b = ColdBO(configs[S.B])
    base_vals = pol_b.physical(pol_b.anchor)
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    wide_cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id='sim_0b7822db30fa'").fetchone()[0])
    db.close()
    pol = wide_policy_at(wide_cfg, {v: base_vals[v] for v in W.VARS})
    project = configs[S.B].get("cstPath")
    if not project or not Path(project).exists():
        project = r"F:\HPM_opt_Web\backups\bo_runs\sim_0b7822db30fa\5.8-12cavity_with cold"
    text, _model, _params = TD.describe(project, pol)
    parameters, history = TD.read_project(project)
    solids, _ = TD.build_model(history, TD.parameter_values(parameters, pol))
    base_phys = pol.physical(pol.anchor)
    m = mb["records"][0]["metrics"]
    b0 = mb["records"][0]["x"]
    base_x = np.array(b0)
    f0, b = m["频率 (GHz)"], 0.54
    r_a, r_c = 21.0, base_phys["cathode_r"]
    v_pi = D.v_bh(f0, r_a, r_c, b, 6)
    v_n5 = D.v_bh(f0, r_a, r_c, b, 5)
    deriv = (f"本地推导：r_a = anode_inner_r = {r_a:g} mm（固定，叶片顶端半径），r_c = cathode_r（基准 {r_c:g} mm），N = 12，π 模 n = 6，相邻模式 n = 5，"
             f"B = {b} T。互作用间隙 {r_a - r_c:g} mm。Buneman-Hartree 阈值电压（Andreev 2019 式 2）："
             "eV/(m0 c^2) = e B w_n (r_a^2 − r_c^2) / (2 m0 c^2 n) − [1 − sqrt(1 − (r_a w_n/(c n))^2)]，w_n = 2π f。"
             f"按基准频率 {f0:g} GHz 和基准阴极半径：π 模阈值 {v_pi:.0f} kV，n = 5 模阈值 {v_n5:.0f} kV；基准电压 {base_phys['Va'] / 1e3:.0f} kV。"
             "阈值随频率和阴极半径变化，改 cathode_r 或预期频率不同时要按公式重算，不要凭印象报数。")
    tube = text + "\n" + "\n".join(TD.roles_text(solids)) + "\n\n" + deriv
    bounds = "优化变量（物理单位）:\n" + llm_hooks._bounds_table(pol)
    baseline = (f"效率 {m['效率 (%)']:.1f}%，频率 {f0:.4f} GHz，功率 {m['功率 (GW)']:.3f} GW，效率相对波动 {m['效率 (%)_fluc_rel']:.3f}；"
                f"参数 " + "，".join(f"{v} {base_phys[v] / 1e3:.1f} kV" if v == "Va" else f"{v} {base_phys[v]:.3g}" for v in W.VARS) +
                f"；工作比 Va/π 模阈值 = {base_phys['Va'] / 1e3 / v_pi:.2f}。它起振且稳定，效率较高，频率在 5.8 GHz 附近。")
    return {"tube": tube, "bounds": bounds, "baseline": baseline}


def spearman(a, b):
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def main():
    arms = sys.argv[1:] or list(ARMS)
    mode = os.environ.get("L2_THINKING", "high")
    batch = 4 if mode else 12
    configs = S.load_configs()
    mb = S.baseline(configs, S.B)
    rows = load_rows()
    quiz = pick(rows)
    common = build_common(configs, mb)
    extra = {"table": table_text(configs, mb), "window": window_text()}
    out_dir = ROOT / "backups" / "probes" / f"generalization_12cav_{(mode + '_wide_') if mode else ''}{time.strftime('%Y%m%d_%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "quiz.json").write_text(json.dumps([{"id": k + 1, "params": r["p"], "eff": r["eff"], "freq": r["freq"], "fluc": r["fluc"], "ratio": r["ratio_pi"]} for k, r in enumerate(quiz)], ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "common.txt").write_text(json.dumps(common, ensure_ascii=False, indent=1) + "\n\n" + extra["window"] + "\n\n" + extra["table"], encoding="utf-8")
    base_m = mb["records"][0]["metrics"]
    base_f, base_e = base_m["频率 (GHz)"], base_m["效率 (%)"]
    alive = [k for k, r in enumerate(quiz) if r["eff"] >= 2]
    print("考题（结果不进提示词）：")
    for k, r in enumerate(quiz):
        print(f"  {k + 1:2d}: " + " ".join(f"{v}={r['p'][v] / 1e3:.0f}" if v == "Va" else f"{v}={r['p'][v]:.2f}" for v in W.VARS) + f" → 效率 {r['eff']:.1f}%，频率 {r['freq']:.3f} GHz，工作比 {r['ratio_pi']:.2f}")
    print("\n" + extra["window"] + "\n")
    advisor = LLMAdvisor()
    results = {}
    for arm in arms:
        prompt = prompt_for(arm, quiz, common, extra)
        (out_dir / f"prompt_{arm}.txt").write_text(prompt, encoding="utf-8")
        t0 = time.time()
        preds, texts, reasons = {}, "", ""
        for start in range(0, len(quiz), batch):
            part_prompt = prompt_for(arm, quiz[start:start + batch], common, extra)
            ans = advisor.ask("你是高功率微波器件（相对论磁控管）的 PIC 仿真顾问。只依据给出的信息做定量预测。只输出 JSON。", part_prompt,
                              thinking="enabled" if mode else "disabled", effort=mode or None, max_tokens=65536 if mode else 4096,
                              timeout=1500 if mode else 300, retries=1, tag=f"l2_12cav_{mode}_{arm}", want_json=True)
            if not ans:
                print(f"[{arm}] 第 {start // batch + 1} 批 LLM 调用失败")
                continue
            texts += ans["text"] + "\n"
            reasons += (ans.get("reasoning") or "") + "\n\n"
            for p in (ans["json"] or {}).get("predictions", []):
                if isinstance(p, dict) and "id" in p:
                    preds[int(p["id"]) + start] = p
            print(f"[{arm}] 第 {start // batch + 1} 批完成，LLM {time.time() - t0:.0f} s，模型 {ans['meta'].get('model')}{'（备用）' if ans['meta'].get('fell_back') else ''}，用量 {ans['meta'].get('usage', {}).get('completion_tokens')}")
        if not preds:
            print(f"[{arm}] 没有拿到预测")
            continue
        (out_dir / f"answer_{arm}.json").write_text(texts, encoding="utf-8")
        (out_dir / f"reasoning_{arm}.txt").write_text(reasons, encoding="utf-8")
        results[arm] = preds
        print(f"\n[{arm}] {ARMS[arm]}：提示词 {len(prompt)} 字符，模式 {mode or '不开思考'}，LLM {time.time() - t0:.0f} s")
        print("| id | 实测效率/频率/工作比 | 预测起振 | 实测起振 | 预测频率 | 预测效率 |")
        print("|---|---|---|---|---|---|")
        for k, r in enumerate(quiz):
            p = preds.get(k + 1, {})
            print(f"| {k + 1} | {r['eff']:.1f}% / {r['freq']:.3f} / {r['ratio_pi']:.2f} | {p.get('oscillates')} | {r['eff'] >= 2} | {p.get('freq')} | {p.get('eff')} |")

    print("\n## 汇总（频率、效率的误差只在实测起振的点上算）\n")
    print("| 组 | 起振判断正确 | 频率 MAE (GHz) | 效率 MAE (%点) | 频率变化方向正确 | 效率变化方向正确 | 效率秩相关 |")
    print("|---|---|---|---|---|---|---|")
    for arm, preds in results.items():
        f_err, e_err, fd, ed = [], [], [], []
        for k in alive:
            r = quiz[k]; p = preds.get(k + 1)
            if not p or not isinstance(p.get("freq"), (int, float)) or not isinstance(p.get("eff"), (int, float)):
                continue
            f_err.append(abs(p["freq"] - r["freq"])); e_err.append(abs(p["eff"] - r["eff"]))
            if abs(r["freq"] - base_f) > 0.1:
                fd.append(np.sign(p["freq"] - base_f) == np.sign(r["freq"] - base_f))
            if abs(r["eff"] - base_e) > 10:
                ed.append(np.sign(p["eff"] - base_e) == np.sign(r["eff"] - base_e))
        osc_ok = sum(1 for k, r in enumerate(quiz) if k + 1 in preds and bool(preds[k + 1].get("oscillates")) == (r["eff"] >= 2))
        pe = [preds.get(k + 1, {}).get("eff") for k in alive]
        rho = spearman([quiz[k]["eff"] for k in alive], pe) if all(isinstance(v, (int, float)) for v in pe) else float("nan")
        print(f"| {arm}（{ARMS[arm]}） | {osc_ok}/12 | {np.mean(f_err) if f_err else float('nan'):.3f} | {np.mean(e_err) if e_err else float('nan'):.1f} | {sum(fd)}/{len(fd)} | {sum(ed)}/{len(ed)} | {rho:.2f} |")
    print(f"\n文件在 {out_dir}")


if __name__ == "__main__":
    main()
