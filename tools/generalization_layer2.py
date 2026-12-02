"""规律与灵敏度的泛用性评估，第二层：LLM 拿着这些信息，对目标管没见过的设计预测得准不准（只用 LLM 调用，不用仿真）。

考题：从 ACO FR 归档里按效率分层抽 12 个已仿真的设计（4 个不起振、8 个起振），结果不告诉 LLM。
对照：none 什么都不给；laws 只给规律库；table 只给源管的灵敏度表。结构描述和基准点实测三组都给。
指标：起振判断正确率、频率和效率的平均绝对误差、相对基准点的变化方向正确率、效率的秩相关。

用法: .venv/Scripts/python.exe tools/generalization_layer2.py [none laws table]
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
import aco_fr_transplant as A  # noqa: E402
import aco_fr_local_derivation as D  # noqa: E402

NAMES = ["Va", "cathode_r", "anode_out_r", "anode_in_r"]
BASE_M = {"eff": 6.956643823585153, "freq": 2.48, "power": 0.1237}
ARMS = {"none": "什么都不给", "laws": "只给规律库", "table": "只给源管灵敏度表",
        "window": "只给源管灵敏度表 + 源管的工作比规律", "all": "综合：源管灵敏度表 + 源管工作比规律 + 教科书物理表述"}
PHYSICS = ("工作电压窗口的物理表述（来自《磁控管设计手册》第二章和 HPM 教材第七章，不是某根管子的统计数）："
           "磁控管的工作电压必须高于 π 模的 Buneman-Hartree 门槛电压，低于它电子云与高频场不同步、不起振；"
           "普通磁控管工作电压只比门槛电压高出工作电压的百分之几；相对论磁控管（A6）的峰值功率出现在接近 Buneman-Hartree 电压处，"
           "工作区位于相邻角向模式的 Buneman-Hartree 线之内，电压超过相邻模式的阈值后相邻模式也能被激发，出现模式竞争。"
           "每个模式各有自己的阈值：n 模的阈值随 1/n 变化，本管 6 腔，π 模 n = 3，相邻模式 2π/3（n = 2）的阈值约为 π 模的 1.5 倍。"
           "阈值要按每个设计预期的工作频率和它自己的阴极半径计算。")
WINDOW = ("来自源管（12 腔）的工作比规律：在它 138 个起振点里，Va 除以 π 模 Buneman-Hartree 阈值（阈值按各点实际频率算）"
          "落在 0.9–1.1 的 82 个点效率中位 53%、最高 79%；落在 1.1–1.3 的 53 个点效率中位 44%；落在 0.9 以下的 3 个点效率约 10%；"
          "没有任何起振点的工作比超过 1.3。也就是说那根管子的高效区在阈值上方 0.9–1.2 倍，离阈值越远效率越低，"
          "而不是电压比阈值高得越多效率越高。源管表里没有的信息不要凭它猜。")
ASK = """## 任务：预测 12 个已经仿真过的设计的结果（结果不告诉你）
下面每个设计给出四个优化变量的取值。请只依据上面的结构描述、基准点实测和给你的信息，对每个设计预测：
(a) 能否起振（效率 ≥ 2%）；
(b) 工作频率，GHz；
(c) 效率，%。
不要给区间，给单一数值。只输出 JSON：
{"predictions": [{"id": 1, "oscillates": true, "freq": 2.5, "eff": 20.0}, ...]}
"""


def load():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    pts = {}
    for tid in ("sim_106444", "sweep_139748"):
        for p_json, m_json in db.execute("SELECT params_json, metrics_json FROM individuals WHERE task_id=?", (tid,)):
            p, m = json.loads(p_json), json.loads(m_json)
            if not all(n in p for n in NAMES):
                continue
            eff = m.get("效率", m.get("Efficiency")); fr = m.get("频率", m.get("Frequency"))
            fl = m.get("效率_fluc_rel", m.get("Efficiency_fluc_rel"))
            if eff is None or fr is None:
                continue
            pts.setdefault(tuple(round(p[n], 2) for n in NAMES), (p, eff, fr, fl))
    db.close()
    return list(pts.values())


def pick(rows, seed=7):
    rng = np.random.default_rng(seed)
    base = np.array(list(A.BASELINE.values()))
    def far(r):
        return np.linalg.norm((np.array([r[0][n] for n in NAMES]) - base) / np.array([90e3, 4.0, 10.0, 8.0])) > 0.15
    strata = [(lambda e: e < 2, 4), (lambda e: 2 <= e < 12, 2), (lambda e: 12 <= e < 30, 2), (lambda e: 30 <= e < 45, 2), (lambda e: e >= 45, 2)]
    chosen = []
    for cond, n in strata:
        pool = [r for r in rows if cond(r[1]) and far(r) and r[2] > 0.5]
        idx = rng.choice(len(pool), size=min(n, len(pool)), replace=False)
        chosen += [pool[i] for i in idx]
    chosen = sorted(chosen, key=lambda r: -r[1])
    rng.shuffle(chosen)
    return chosen


def prompt_for(arm, quiz, cfg, policy, configs):
    parts = ["## 器件", llm_hooks._bounds_table(policy)]
    parts += ["", A.tube_text("geom", cfg, policy)]
    if arm == "laws":
        coupling, _ = llm_hooks._coupling_context(policy, [])
        parts += ["", coupling]
    if arm in ("table", "window", "all"):
        parts += ["", A.transplanted_table(configs)]
    if arm == "window":
        parts += ["", WINDOW]
    if arm == "all":                          # 综合组：表 + 工作比规律 + 物理表述
        parts += ["", WINDOW, "", PHYSICS]
    parts += ["", "## 基准点实测（本管）：效率 7.0%，频率 2.480 GHz，功率 124 MW，效率相对波动 0.025；"
              f"参数 Va {A.BASELINE['Va'] / 1e3:.1f} kV，cathode_r {A.BASELINE['cathode_r']:.2f}，anode_out_r {A.BASELINE['anode_out_r']:.2f}，anode_in_r {A.BASELINE['anode_in_r']:.2f}。"]
    parts += ["", ASK]
    parts += ["| id | Va kV | cathode_r | anode_out_r | anode_in_r |", "|---|---|---|---|---|"]
    for k, r in enumerate(quiz):
        parts.append(f"| {k + 1} | {r[0]['Va'] / 1e3:.1f} | {r[0]['cathode_r']:.2f} | {r[0]['anode_out_r']:.2f} | {r[0]['anode_in_r']:.2f} |")
    return "\n".join(parts)


def spearman(a, b):
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def main():
    arms = sys.argv[1:] or list(ARMS)
    cfg, policy = A.aco_policy()
    configs = D.S.load_configs() if hasattr(D, "S") else __import__("sensitivity_reach").load_configs()
    quiz = pick(load())
    mode = os.environ.get("L2_THINKING", "")
    out_dir = ROOT / "backups" / "probes" / f"generalization_layer2_{(mode + '_') if mode else ''}{time.strftime('%Y%m%d_%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "quiz.json").write_text(json.dumps([{"id": k + 1, "params": r[0], "eff": r[1], "freq": r[2], "fluc": r[3]} for k, r in enumerate(quiz)], ensure_ascii=False, indent=1), encoding="utf-8")
    alive = [k for k, r in enumerate(quiz) if r[1] >= 2]
    print("考题（结果不进提示词）：")
    for k, r in enumerate(quiz):
        print(f"  {k + 1:2d}: Va {r[0]['Va'] / 1e3:.0f} cathode {r[0]['cathode_r']:.2f} out {r[0]['anode_out_r']:.2f} in {r[0]['anode_in_r']:.2f} → 效率 {r[1]:.1f}%，频率 {r[2]:.3f} GHz")
    advisor = LLMAdvisor()
    results = {}
    mode = os.environ.get("L2_THINKING", "")            # 设成 high 就开思考模式（effort=high），每个调用只预测 4 个设计
    batch = 4 if mode else len(quiz)
    for arm in arms:
        prompt = prompt_for(arm, quiz, cfg, policy, configs)
        (out_dir / f"prompt_{arm}.txt").write_text(prompt, encoding="utf-8")
        t0 = time.time()
        preds, texts, reasons = {}, "", ""
        for start in range(0, len(quiz), batch):
            part_prompt = prompt_for(arm, quiz[start:start + batch], cfg, policy, configs)
            if mode:
                ans = advisor.ask("你是高功率微波器件（相对论磁控管）的 PIC 仿真顾问。只依据给出的信息做定量预测。只输出 JSON。", part_prompt,
                                  thinking="enabled", effort=mode, max_tokens=65536, timeout=1500, retries=1,
                                  tag=f"layer2_{mode}_{arm}", want_json=True)
            else:
                ans = advisor.ask("你是高功率微波器件（相对论磁控管）的 PIC 仿真顾问。只依据给出的信息做定量预测。只输出 JSON。", part_prompt,
                                  thinking="disabled", max_tokens=4096, timeout=300, retries=1, tag=f"layer2_{arm}", want_json=True)
            if not ans:
                print(f"[{arm}] 第 {start // batch + 1} 批 LLM 调用失败")
                continue
            texts += ans["text"] + "\n"
            reasons += (ans.get("reasoning") or "") + "\n\n"
            for p in (ans["json"] or {}).get("predictions", []):
                if isinstance(p, dict) and "id" in p:
                    preds[int(p["id"]) + start] = p          # 批内编号换回全局编号
            print(f"[{arm}] 第 {start // batch + 1} 批完成，LLM {time.time() - t0:.0f} s，模型 {ans['meta'].get('model')}{'（备用）' if ans['meta'].get('fell_back') else ''}，用量 {ans['meta'].get('usage')}")
        if not preds:
            print(f"[{arm}] 没有拿到预测")
            continue
        (out_dir / f"answer_{arm}.json").write_text(texts, encoding="utf-8")
        (out_dir / f"reasoning_{arm}.txt").write_text(reasons, encoding="utf-8")
        results[arm] = preds
        print(f"\n[{arm}] {ARMS[arm]}：提示词 {len(prompt)} 字符，模式 {mode or '不开思考'}，LLM {time.time() - t0:.0f} s")
        print("| id | 实测效率/频率 | 预测起振 | 实测起振 | 预测频率 | 预测效率 |")
        print("|---|---|---|---|---|---|")
        for k, r in enumerate(quiz):
            p = preds.get(k + 1, {})
            print(f"| {k + 1} | {r[1]:.1f}% / {r[2]:.3f} | {p.get('oscillates')} | {r[1] >= 2} | {p.get('freq')} | {p.get('eff')} |")

    print("\n## 汇总（频率、效率的误差只在实测起振的 8 个上算）\n")
    print("| 组 | 起振判断正确 | 频率 MAE (GHz) | 效率 MAE (%点) | 频率变化方向正确 | 效率变化方向正确 | 效率秩相关 |")
    print("|---|---|---|---|---|---|---|")
    for arm, preds in results.items():
        f_err, e_err, fd, ed = [], [], [], []
        for k in alive:
            r = quiz[k]; p = preds.get(k + 1)
            if not p or not isinstance(p.get("freq"), (int, float)) or not isinstance(p.get("eff"), (int, float)):
                continue
            f_err.append(abs(p["freq"] - r[2])); e_err.append(abs(p["eff"] - r[1]))
            fd.append(np.sign(p["freq"] - BASE_M["freq"]) == np.sign(r[2] - BASE_M["freq"]) if abs(r[2] - BASE_M["freq"]) > 0.03 else None)
            ed.append(np.sign(p["eff"] - BASE_M["eff"]) == np.sign(r[1] - BASE_M["eff"]) if abs(r[1] - BASE_M["eff"]) > 2 else None)
        osc_ok = sum(1 for k, r in enumerate(quiz) if k + 1 in preds and bool(preds[k + 1].get("oscillates")) == (r[1] >= 2))
        pe = [preds.get(k + 1, {}).get("eff") for k in alive]
        rho = spearman([quiz[k][1] for k in alive], pe) if all(isinstance(v, (int, float)) for v in pe) else float("nan")
        fdv = [x for x in fd if x is not None]; edv = [x for x in ed if x is not None]
        print(f"| {arm}（{ARMS[arm]}） | {osc_ok}/12 | {np.mean(f_err) if f_err else float('nan'):.3f} | {np.mean(e_err) if e_err else float('nan'):.1f} | "
              f"{sum(fdv)}/{len(fdv)} | {sum(edv)}/{len(edv)} | {rho:.2f} |")
    print(f"\n文件在 {out_dir}")


if __name__ == "__main__":
    main()
