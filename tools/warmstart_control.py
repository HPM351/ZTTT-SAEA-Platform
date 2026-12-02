"""对照 C1：LLM 开局建议不给灵敏度表。

与 R2 的开局建议调用完全相同的提示词，只把"基准点处的轴向灵敏度"那几行拿掉，保留任务卡、规律库条目
和基准点的实测响应。LLM 给 4 个设计，各仿真一次（用 R2 任务的工程副本，同一条仿真路径）。
结果不写任务库，追加到 backups/probes/warmstart_control_<日期>/result.json 和 tools/warmstart_control.log。

用法: .venv/Scripts/python.exe tools/warmstart_control.py [调用次数，默认 1]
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
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from engine import llm_hooks  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
from engine.cst_wrapper import run_single_simulation  # noqa: E402
from engine.llm_advisor import LLMAdvisor  # noqa: E402
import launch_r2  # noqa: E402

SOURCE_TASK = "sim_0b7822db30fa"          # R2：借用它的配置和工程副本
OUT_DIR = ROOT / "backups" / "probes" / f"warmstart_control_{time.strftime('%Y%m%d')}"
LOG = ROOT / "tools" / "warmstart_control.log"
FREQ, EFL, PFL, SIDE = "频率 (GHz)", "效率 (%)_fluc_rel", "功率 (GW)_fluc_rel", "频率 (GHz)_side_ratio"


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def main():
    draws = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (SOURCE_TASK,)).fetchone()[0])
    db.close()
    cfg = json.loads(json.dumps(cfg))
    policy = ColdBO(cfg)
    warm = cfg["algo"]["bo"]["llmAssist"]["warmStart"]
    lines = warm["context"].splitlines()
    cut = next(i for i, line in enumerate(lines) if line.startswith("基准点处的轴向灵敏度"))
    kept = lines[:cut]
    warm["context"] = chr(10).join(kept)
    log("对照 C1 开始：不给灵敏度表，保留 -> " + " | ".join(kept))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "prompt.txt").write_text(llm_hooks.warm_start_prompt(policy, warm), encoding="utf-8")

    from cst.interface import DesignEnvironment
    work = ROOT / "backups" / "bo_runs" / SOURCE_TASK / Path(cfg["cstPath"]).name
    env = DesignEnvironment.new()
    env.set_quiet_mode(True)
    project = env.open_project(str(work))
    run_cfg = {**cfg["env"], "task_id": "warmstart_control", "jobName": "warmstart_control", "requireFreshResults": True}
    if policy.parameter_decimals is not None:
        names = [*policy.names, "slot_z1"] if policy.centered_slot else policy.names
        run_cfg["parameterPrecision"] = dict.fromkeys(names, policy.parameter_decimals)
    advisor = LLMAdvisor()
    results = []
    try:
        for draw in range(1, draws + 1):
            started = time.time()
            answer = advisor.ask(llm_hooks.WARM_START_SYSTEM, llm_hooks.warm_start_prompt(policy, warm),
                                 thinking=warm.get("thinking", "enabled"), max_tokens=32768, timeout=300, retries=1,
                                 tag="warm_start_control", want_json=True)
            if not answer:
                log(f"第 {draw} 次调用失败或无法解析")
                continue
            (OUT_DIR / f"answer_{draw}.json").write_text(answer["text"], encoding="utf-8")
            points = llm_hooks.parse_warm_designs(policy, answer["json"])
            designs = (answer["json"] or {}).get("designs") or []
            log(f"第 {draw} 次调用：{answer['meta']['latency_s']} s，{len(points)} 个设计通过校验")
            for k, x in enumerate(points):
                parameters = policy.physical(x)
                t0 = time.time()
                raw = run_single_simulation(project, parameters, list(policy.targets.values()), run_cfg, str(work), env)
                seconds = time.time() - t0
                assessed = policy.assess(raw)
                c = assessed["constraints"]
                item = {"draw": draw, "x": x, "parameters": parameters, "seconds": round(seconds, 1),
                        "llm_confidence": designs[k].get("confidence") if k < len(designs) else None,
                        "llm_reason": designs[k].get("reason") if k < len(designs) else None,
                        "assessed": assessed, "metrics": {key: v for key, v in raw.items() if not key.endswith("_curve")}}
                results.append(item)
                with open(OUT_DIR / "result.json", "w", encoding="utf-8") as handle:
                    json.dump(results, handle, ensure_ascii=False, indent=1)
                power = assessed["objective"]
                log(f"  设计 {k + 1}（LLM 自评 {item['llm_confidence']}）: " +
                    " ".join(f"{n}={parameters[n]:.4g}" for n in policy.names))
                log(f"    实测: {assessed['status']}，功率 {None if power is None else round(power, 4)} GW，"
                    f"频率 {c.get(FREQ)} GHz，效率波动 {c.get(EFL)}，功率波动 {c.get(PFL)}，杂模比 {c.get(SIDE)}，"
                    f"可行 {assessed['feasible']}，{seconds:.0f} s" + (f"，错误 {raw['error']}" if "error" in raw else ""))
    finally:
        for resource in (project, env):
            try:
                resource.close()
            except Exception:  # noqa: BLE001
                pass
    feasible = sum(1 for r in results if r["assessed"]["feasible"])
    log(f"对照 C1 结束：{len(results)} 个设计，可行 {feasible} 个，结果在 {OUT_DIR / 'result.json'}")


if __name__ == "__main__":
    main()
