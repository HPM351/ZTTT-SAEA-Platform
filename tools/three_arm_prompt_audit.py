"""临时脚本（泄露审计，只读）：按 task_bo 的真实路径组装 12 腔三臂试验里 C 臂的开局提示词，落到文件逐节检查。
不改引擎、不调用 LLM、不跑仿真。用法：python tools/three_arm_prompt_audit.py
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from engine import archived_slopes, llm_hooks, tube_archive, tube_describe  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402

TASK = "sim_0b7822db30fa"          # R2 的任务：宽框、混合开局
db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (TASK,)).fetchone()[0])
db.close()
policy = ColdBO(cfg)
work = Path(cfg["cstPath"])
print("工程:", work, "| 存在:", work.exists())
print("变量:", policy.names)
print("固定:", {k: policy.physical(policy.anchor)[k] for k in policy.names})
bo = cfg["algo"]["bo"]
print("R2 的 llmAssist:", json.dumps(bo.get("llmAssist"), ensure_ascii=False)[:300])

out = {}
out["00_变量与基准"] = json.dumps({"names": list(policy.names), "anchor_physical": policy.physical(policy.anchor),
                              "low": policy.physical(policy.low), "high": policy.physical(policy.high),
                              "fixed": dict(policy.fixed), "limits": [(b.metric, b.low, b.high) for b in policy.limits]},
                             ensure_ascii=False, indent=1, default=float)

# ---- 1. 规律库：按变量名匹配后实际会载入的规律 ----
from engine import lawlib  # noqa: E402
laws = lawlib.load_laws(policy.names, values=policy.physical(policy.anchor))
out["01_规律库_载入"] = "\n".join(f"[{l['law_id']} 可信度{l['cred']:.0%} {l['status']} 绑定={l['bound']}] {l['statement']}" for l in laws) or "(没有载入规律)"
try:
    coupling, ids = llm_hooks._coupling_context(policy, [])
except Exception as exc:  # noqa: BLE001
    coupling, ids = f"(错误 {exc})", []
out["02_提示词里的_耦合与规律节"] = coupling or "(空)"

# ---- 2. 管型节 ----
try:
    tube = tube_describe.tube_section(work, policy)
    text, model, info = tube_describe.describe(work, policy)
except Exception as exc:  # noqa: BLE001
    tube, info, text = f"(错误 {exc})", {}, ""
out["03_管型节_tube_section"] = tube
out["04_管型节_describe"] = text
out["05_describe_info"] = json.dumps(info, ensure_ascii=False, default=float)

# ---- 3. 工作比窗口（本管归档统计）----
try:
    window = tube_archive.working_ratio_window_text(policy, work, info)
except Exception as exc:  # noqa: BLE001
    window = f"(错误 {exc})"
out["06_工作比窗口"] = window

# ---- 4. 方向表：不配 sensitivitiesFrom 时引擎自动走的归档回归 ----
try:
    reg = tube_archive.regression_slopes(policy, work, info)
    directions = archived_slopes.direction_table_text(reg, policy, "本管归档点") if reg else "(没有回归表)"
    src = f"归档回归：有效点 {reg['n_axis'] if reg else 0}，任务 {reg['task'] if reg else ''}"
except Exception as exc:  # noqa: BLE001
    directions, src = f"(错误 {exc})", ""
out["07_方向表_归档回归"] = directions
out["08_方向表_来源"] = src

# ---- 5. 基准点实测：引擎自动从归档找 ----
try:
    found = archived_slopes.find_anchor_record(policy, work)
    context = llm_hooks.anchor_context_text(policy, found) if found else "(没有找到)"
    src = found["task"] if found else ""
except Exception as exc:  # noqa: BLE001
    context, src = f"(错误 {exc})", ""
out["09_基准点实测_来源_" + src] = context

# ---- 6. 拼成完整提示词 ----
warm_cfg = {"count": 4, "structure": "geometry", "tube": tube + (f"\n\n{window}" if window else ""),
            "directions": directions, "context": context}
prompt = llm_hooks.warm_start_prompt(policy, warm_cfg)
out["10_完整开局提示词"] = prompt
out["11_系统提示词"] = llm_hooks.WARM_START_SYSTEM

folder = ROOT / "tools" / "lit_init" / "prompt_audit"
folder.mkdir(parents=True, exist_ok=True)
for name, content in out.items():
    (folder / f"{name}.txt").write_text(str(content), encoding="utf-8")
    print(f"  {name}: {len(str(content))} 字")
print("完整提示词", len(prompt), "字；节：", [l for l in prompt.splitlines() if l.startswith("## ")])
