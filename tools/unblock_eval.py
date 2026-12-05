"""临时脚本（只读）：评估“把数直接给 LLM”之后的回放设计。取 unblock_replay.py 写进 llm_log.jsonl 的最后几条名额调用
（只认新提示词，含“进带优先”），对每个候选给出：
  - 本臂 GP（C 自己在该检查点之前的记录）的频率 / 功率预测；
  - 大 GP（五条轨迹的起振点一起拟合）的频率预测；
  - 离它最近的已仿真点（五条轨迹 + 12-04 探针的 7 个设计）及其结果。
探针结果只在这里做离线评估用，不进任何提示词。
用法：.venv/Scripts/python.exe tools/unblock_eval.py
"""
import io
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import launch_r3  # noqa: E402
from engine import llm_hooks  # noqa: E402
from engine.llm_advisor import extract_json  # noqa: E402
from engine.bo_cold import ColdBO, gp  # noqa: E402

F, P, E, S, EF = "频率 (GHz)", "功率 (GW)", "效率 (%)", "频率 (GHz)_side_ratio", "效率 (%)_fluc_rel"
RUNS = [("A", "sim_5ed73d56b731"), ("B", "sim_063c3f9c85cd"), ("B′", "sim_5543529085ec"), ("C", "sim_fb8036800c63"),
        ("R1", "sim_51929fc1a9c2")]
SHORT = {"anode_cavity_r": "腔", "anode_cavity_angle": "腔角", "cathode_r": "阴极", "slot_angle": "缝角", "slot_z2": "缝长",
         "plug_angle": "挡板", "Va": "Va"}
ORDER = list(SHORT)
policy = ColdBO(launch_r3.build_config("C"))


def fmt(x):
    p = policy.physical(x)
    return " ".join(f"{SHORT[n]} {p[n] / 1e3:.0f}" if n == "Va" else f"{SHORT[n]} {p[n]:.2f}" for n in policy.names)


def load(tag, tid):
    return json.loads((ROOT / "backups" / "bo_runs" / tid / "summary.json").read_text(encoding="utf-8"))["records"]


records = load(*RUNS[3])
pool, big_X, big_y = [], [], []
for tag, tid in RUNS:
    recs = load(tag, tid)
    for r in recs:
        if not r.get("error"):
            pool.append((tag, r, np.array(r["x"])))
    for r in policy._alive(recs):
        if r["constraints"].get(F) is not None:
            big_X.append(r["x"])
            big_y.append(r["constraints"][F])
for it in json.loads((ROOT / "backups" / "probes" / "trust_probe_20261204" / "results.json").read_text(encoding="utf-8")):
    x = (np.array(it["values"]) - policy.low) / policy.width
    pool.append(("探针 " + it["key"], {"index": "-", "constraints": {F: it["metrics"].get(F), P: it["metrics"].get(P)},
                                       "metrics": it["metrics"], "feasible": it["assessed"]["feasible"]}, x))
big = gp(np.array(big_X), np.array(big_y))
print(f"大 GP：{len(big_y)} 个起振点；可比的已仿真点 {len(pool)} 个")


def outcome(r):
    c, m = r.get("constraints") or {}, r.get("metrics") or {}
    if c.get(P) is None:
        return "无读数"
    return (f"{c[P]:.2f} GW / {c.get(F) if c.get(F) is None else round(c[F], 3)} GHz / 效率 {m.get(E, float('nan')):.0f}%"
            f" / 杂模比 {m.get(S, float('nan')):.2f}{'，可行' if r.get('feasible') else ''}")


rows = [json.loads(line) for line in io.open(ROOT / "tools" / "lit_init" / "unblock_replay" / "llm" / "llm_log.jsonl", encoding="utf-8")
        if line.strip()]
fresh = [r for r in rows if r.get("tag") == "quota" and "进带优先" in (r.get("prompt") or "")][-2:]                                                    # 只看最近两条（重采样中位数的那一轮）
fresh = [r for r in fresh if "对已评估点重采样 24 次取中位数" in (r.get("prompt") or "")]
print(f"日志里共 {len(rows)} 条调用，新提示词的 {len(fresh)} 条\n")
for rec in fresh:
    ordinal = int(rec["prompt"].split("这一次是你的名额（第 ")[1].split(" 个")[0])
    cut = {1: 20, 2: 26, 3: 30, 4: 35}[ordinal]
    hist = records[:cut]
    freq_rows = [r for r in hist if r["constraints"].get(F) is not None]
    arm_f = gp(np.array([r["x"] for r in freq_rows]), np.array([r["constraints"][F] for r in freq_rows]))
    obj_rows = [r for r in hist if r["objective"] is not None]
    arm_p = gp(np.array([r["x"] for r in obj_rows]), np.array([r["objective"] for r in obj_rows]))
    print(f"===== 第 {cut + 1} 步之前（名义第 {ordinal} 个名额；模型 {rec.get('model')}，思考 {rec.get('thinking')}，"
          f"{rec.get('latency_s', 0):.0f} s，推理 {((rec.get('usage') or {}).get('completion_tokens_details') or {}).get('reasoning_tokens')} token）=====")
    payload = extract_json(rec["response"]) or {}
    print("诊断:", payload.get("diagnosis"))
    for c in payload.get("candidates") or []:
        x = llm_hooks._landing(policy, c.get("params"))
        if x is None:
            print(f"  [{c.get('role')}] 落不了地: {c.get('params')}")
            continue
        x = np.array(x)
        fm, fs = arm_f.predict(x[None, :], return_std=True)
        pm = arm_p.predict(x[None, :])[0]
        bm, bs = big.predict(x[None, :], return_std=True)
        d, tag, nr = min(((float(np.max(np.abs(xx - x))), t, r) for t, r, xx in pool), key=lambda t: t[0])
        print(f"  [{c.get('role')}] {fmt(x)}")
        print(f"      LLM 预期 {c.get('expected_freq')} GHz / {c.get('expected_eff')}% / {c.get('expected_power')} GW；"
              f"把握 {c.get('feasible')}，把握度 {c.get('confidence')}，工作比 {c.get('working_ratio')}")
        print(f"      本臂 GP：频率 {fm[0]:.3f} ± {fs[0]:.3f}，功率 {pm:.2f} GW；大 GP：频率 {bm[0]:.3f} ± {bs[0]:.3f}")
        print(f"      最近的已仿真点：{tag} #{nr['index']}（距离 {d:.3f}）→ {outcome(nr)}")
        print(f"      理由：{(c.get('reason') or '')[:500]}")
    print()
