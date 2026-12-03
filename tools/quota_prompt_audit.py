"""临时脚本（干跑 + 泄露审计，只读）：v0.4.0 的两件事在真机之前各走一遍真实代码路径。
不调 LLM（用假 advisor 截下提示词）、不跑仿真、不改数据库。

  1. C 臂的名额提示词：按 task_bo 的真实路径组装（prepare_warm_start → inrun_prompt），拿 B 臂轨迹的真实记录当“已评估点”，
     逐节扫描本管归档的痕迹。产物在 tools/lit_init/prompt_audit/quota_*.txt
  2. B 臂的物理名额点：在 A、B 轨迹的 5 个名额步上，物理提议者会选哪个点、GP 本来会选谁（只是看一眼选出来的东西长什么样）
用法：python tools/quota_prompt_audit.py
"""
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(ROOT / "tools"))
import launch_r3  # noqa: E402
from engine import llm_hooks, task_bo  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402

F, P, E = "频率 (GHz)", "功率 (GW)", "效率 (%)"
BANNED = ["归档", "L001", "L002", "L003", "L004", "L005", "L006", "L007", "L008", "sim_", "12 腔 C 波段", "本管", "规律库",
          "已验证物理规律", "轴向", "斜率", "先前", "2.306", "12.14", "0.476"]
folder = ROOT / "tools" / "lit_init" / "prompt_audit"
folder.mkdir(parents=True, exist_ok=True)


def records_of(tid):
    return json.load(io.open(ROOT / "backups" / "bo_runs" / tid / "summary.json", encoding="utf-8"))["records"]


def state_from(records, radius, restart):
    return {"records": records, "pending": None, "radius": radius, "restart": restart, "successes": 0, "failures": 0,
            "training_seen": 0, "network": None, "predictor_errors": []}


# ---------- 1. C 臂的名额提示词 ----------
cfg = launch_r3.build_config("C")
policy = ColdBO(cfg)
work = Path(cfg["cstPath"])
print("C 臂工程:", work, "| 存在:", work.exists())
warm_cfg = dict(cfg["algo"]["bo"]["llmAssist"]["warmStart"])
task_bo.prepare_warm_start(policy, work, warm_cfg, "dryrun")
print("提示词上下文的键:", sorted(warm_cfg), "| bh:", warm_cfg.get("bh"))
records = records_of("sim_063c3f9c85cd")            # B 臂轨迹当替身
state = state_from([dict(r) for r in records[:19]], records[19]["radius"], records[19]["restart"])
# 开局 4 个点标成 LLM 的开局设计，成绩单才有东西可对（预期值是编的，只看格式）
for k, r in enumerate(state["records"][1:5]):
    r["label"] = "开局建议"
state["warm_start"] = {"designs": [
    {"params": policy.physical(r["x"]), "expected_freq": 5.85 + 0.03 * k, "expected_eff": 30 + 5 * k, "expected_power": 1.0 + 0.2 * k}
    for k, r in enumerate(state["records"][1:5])]}
inrun_cfg = {**warm_cfg, "count": 3, **cfg["algo"]["bo"]["llmAssist"]["quota"]}
captured = {}


def fake_ask(system, prompt, **kwargs):
    captured.update(system=system, prompt=prompt, kwargs=kwargs)
    anchor = policy.physical(policy.anchor)
    return {"json": {"diagnosis": "干跑", "candidates": [
        {"role": role, "params": {**anchor, "anode_cavity_r": 27.0 + 0.3 * k}, "expected_freq": 5.8, "expected_eff": 40,
         "expected_power": 1.5, "oscillate": "likely", "feasible": "likely", "confidence": "medium", "working_ratio": 1.0, "reason": "干跑"}
        for k, role in enumerate(("improve", "repair", "explore"))]}, "meta": {"model": "fake"}}


entry = {}
pick = llm_hooks.run_quota_proposal(policy, state, SimpleNamespace(available=True, ask=fake_ask), inrun_cfg, 1, entry)
print(f"名额 1：有可行点 = {policy.best(state['records']) is not None}，规则角色 = {pick['target_role']}，执行 = {pick['label']}")
print("调用参数:", {k: captured["kwargs"][k] for k in ("thinking", "effort", "max_tokens", "timeout", "retries", "tag")})
prompt = captured["prompt"]
(folder / "quota_1_系统提示词.txt").write_text(captured["system"], encoding="utf-8")
(folder / "quota_2_名额提示词.txt").write_text(prompt, encoding="utf-8")
(folder / "quota_3_管型节.txt").write_text(warm_cfg["tube"], encoding="utf-8")
(folder / "quota_4_成绩单.txt").write_text(llm_hooks.quota_transcript_text(policy, state), encoding="utf-8")
print(f"名额提示词 {len(prompt)} 字；节：", [l for l in prompt.splitlines() if l.startswith("## ")])
hits = [(b, prompt.count(b)) for b in BANNED if b in prompt]
print("禁用词命中:", hits or "无")
for b, _ in hits:
    for line in prompt.splitlines():
        if b in line:
            print(f"    [{b}] {line[:160]}")
    break
# 没有可行点时的规则
state0 = state_from([dict(r) for r in records[:19]], records[19]["radius"], records[19]["restart"])
for r in state0["records"]:
    r["feasible"] = False
entry0 = {}
pick0 = llm_hooks.run_quota_proposal(policy, state0, SimpleNamespace(available=True, ask=fake_ask), inrun_cfg, 1, entry0)
print(f"没有可行点时：规则角色 = {pick0['target_role']}，执行 = {pick0['label']}")
print("全部与已评估点重复时:", llm_hooks.run_quota_proposal(
    policy, state, SimpleNamespace(available=True, ask=lambda s, p, **k: {"json": {"candidates": [
        {"role": role, "params": policy.physical(records[3]["x"])} for role in ("improve", "repair", "explore")]}}), inrun_cfg, 1, {}))

# ---------- 2. B′ 臂的物理名额点 ----------
cfg_bp = launch_r3.build_config("BP")
policy_bp = ColdBO(cfg_bp)
print("\nB′ 的物理名额点（在 A、B 轨迹的名额步上，物理提议者选谁 / GP 本来选谁）：")
for tag, tid, n_init in (("A", "sim_5ed73d56b731", 15), ("B", "sim_063c3f9c85cd", 15)):
    recs = records_of(tid)
    for step in (5, 10, 15, 20, 25):
        target = next(r for r in recs if r["phase"] == "search" and r["index"] == n_init + step)
        state = state_from(recs[:n_init + step - 1], target["radius"], target["restart"])
        x = policy_bp.physics_quota_point(state)
        gp = policy_bp._search(state)
        done = np.array([r["x"] for r in state["records"]])
        dist = float(np.min(np.max(np.abs(done - x), axis=1)))
        phys, phys_gp = policy_bp.physical(x), policy_bp.physical(gp["x"])
        print(f"  {tag} 第 {step:2d} 步 | 物理: 阴极 {phys['cathode_r']:.2f} Va {phys['Va'] / 1e3:.0f} 腔 {phys['anode_cavity_r']:.2f} "
              f"缝长 {phys['slot_z2']:.1f} 工作比 {policy_bp.working_ratio_at(x):.2f} 离已评估点 {dist:.2f}"
              f" | GP 本来选: {gp['label']} 阴极 {phys_gp['cathode_r']:.2f} Va {phys_gp['Va'] / 1e3:.0f} 工作比 {policy_bp.working_ratio_at(gp['x']):.2f}")
