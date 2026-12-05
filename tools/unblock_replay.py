"""临时脚本（只读，调 LLM，不跑仿真）：“拉进带”角色的离线回放。在 C 臂的真实检查点上（第 21、31 步之前）组装名额提示词
（新增“被挡住的高功率点”一节），请 LLM 给候选，再到全部真实数据里找最近的已仿真点看结果。
产物在 tools/lit_init/prompt_audit/unblock_*.txt，LLM 日志在 tools/lit_init/unblock_replay/llm/。
用法：python tools/unblock_replay.py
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
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import launch_r3  # noqa: E402
from engine import llm_hooks, task_bo  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
from engine.llm_advisor import LLMAdvisor  # noqa: E402

F, P, E = "频率 (GHz)", "功率 (GW)", "效率 (%)"
FOLDER = ROOT / "tools" / "lit_init" / "prompt_audit"
FOLDER.mkdir(parents=True, exist_ok=True)
RUNS = [("A", "sim_5ed73d56b731"), ("B", "sim_063c3f9c85cd"), ("B′", "sim_5543529085ec"), ("C", "sim_fb8036800c63"),
        ("R1", "sim_51929fc1a9c2")]
BANNED = ["L001", "L002", "L003", "L004", "L005", "L006", "L007", "L008", "sim_", "12 腔 C 波段", "已验证物理规律库"]

cfg = launch_r3.build_config("C")
policy = ColdBO(cfg)
policy.trust.update(deadCenters=True, challengers=True)
work = Path(cfg["cstPath"])
warm_cfg = dict(cfg["algo"]["bo"]["llmAssist"]["warmStart"])
task_bo.prepare_warm_start(policy, work, warm_cfg, "dryrun")
inrun_cfg = {**warm_cfg, "count": 3, **cfg["algo"]["bo"]["llmAssist"]["quota"]}
records = json.load(io.open(ROOT / "backups" / "bo_runs" / "sim_fb8036800c63" / "summary.json", encoding="utf-8"))["records"]
warm_start = json.load(io.open(ROOT / "backups" / "bo_runs" / "sim_fb8036800c63" / "summary.json", encoding="utf-8")).get("warm_start")

db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
pool = []
for tag, tid in RUNS:
        c = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (tid,)).fetchone()[0])
        for r in json.load(io.open(ROOT / "backups" / "bo_runs" / tid / "summary.json", encoding="utf-8"))["records"]:
            if not r.get("error"):
                pool.append((tag, r, np.array(r["x"])))
db.close()
SHORT = {"anode_cavity_r": "腔", "anode_cavity_angle": "腔角", "cathode_r": "阴极", "slot_angle": "缝角", "slot_z2": "缝长",
         "plug_angle": "挡板", "Va": "Va"}


def fmt(x):
    p = policy.physical(x)
    return " ".join(f"{SHORT[n]} {p[n] / 1e3:.0f}" if n == "Va" else f"{SHORT[n]} {p[n]:.2f}" for n in policy.names)


def outcome(r):
    c, m = r.get("constraints") or {}, r.get("metrics") or {}
    if c.get(P) is None:
        return "无读数"
    return f"{c[P]:.2f} GW / {c.get(F):.3f} GHz / 效率 {m.get(E, float('nan')):.0f}%{'，可行' if r.get('feasible') else ''}"


def nearest(x):
    return min(((float(np.max(np.abs(xx - x))), tag, r) for tag, r, xx in pool), key=lambda t: t[0])


advisor = LLMAdvisor(task_id="unblock_replay", run_root=ROOT / "tools" / "lit_init")
print("LLM:", advisor.model, "| 可用:", advisor.available)
original_ask = advisor.ask
CHECKPOINTS = {20: 1, 30: 3, 26: 2, 35: 4}
for cut in [int(a) for a in sys.argv[1:]] or [20, 30]:
    ordinal = CHECKPOINTS[cut]
    target = records[cut]
    state = {"records": [dict(r) for r in records[:cut]], "pending": None, "radius": target["radius"],
             "restart": target["restart"], "successes": 0, "failures": 0, "training_seen": 0, "network": None,
             "predictor_errors": [], "warm_start": warm_start}
    best = policy.best(state["records"])
    print(f"\n===== 第 {cut + 1} 步之前（半径 {target['radius']}，最佳可行 #{best['index']} {best['objective']:.3f} GW）=====")
    print("被挡住的高功率点:\n" + llm_hooks.blocked_points_text(policy, state["records"]))
    captured = {}

    def ask(system, prompt, **kwargs):
        captured["prompt"] = prompt
        return original_ask(system, prompt, **kwargs)
    advisor.ask = ask
    try:
        info = {}
        t = time.time()
        pick = llm_hooks.run_quota_proposal(policy, state, advisor, inrun_cfg, ordinal, info)
    finally:
        advisor.ask = original_ask
    print(f"规则角色 = {llm_hooks.quota_target_role(policy, state, ordinal)}，模型 {info.get('model')}，提示词 {info.get('prompt_chars')} 字，"
          f"耗时 {time.time() - t:.0f} s，错误 {info.get('error')}")
    (FOLDER / f"unblock_{cut + 1}_提示词.txt").write_text(captured.get("prompt", ""), encoding="utf-8")
    hits = [b for b in BANNED if b in captured.get("prompt", "")]
    print("禁用词命中:", hits or "无")
    print("诊断:", (info.get("diagnosis") or "")[:400])
    for c in info.get("candidates") or []:
        x = llm_hooks._landing(policy, c.get("params"))
        if x is None:
            print(f"  [{c.get('role')}] 落不了地: {c.get('params')}")
            continue
        d, tag, nr = nearest(np.array(x))
        print(f"  [{c.get('role')}] {fmt(x)} | 预期 {c.get('expected_freq')} GHz / {c.get('expected_eff')}% / {c.get('expected_power')} GW"
              f" | 最近的已仿真点 {tag} #{nr['index']}（距离 {d:.3f}）→ {outcome(nr)}")
        print(f"      理由: {(c.get('reason') or '')[:300]}")
    print("执行:", pick and pick["label"])
