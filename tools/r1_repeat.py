"""R1 复算：把任务里指定序号的设计，用同一份任务工程副本再仿真若干次。

不写任务库，只把每次的结果追加到 backups/bo_runs/<task>/repeat_<日期>.json 和 tools/r1_repeat.log。
仿真路径与任务运行时相同（engine.cst_wrapper.run_single_simulation，同一份工程副本，同一套环境配置）。

用法: .venv/Scripts/python.exe tools/r1_repeat.py [序号,序号...] [次数]
      默认序号 43,37，各 2 次
"""
import io
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.bo_cold import ColdBO  # noqa: E402
from engine.cst_wrapper import run_single_simulation  # noqa: E402

import os
TASK = os.environ.get("REPEAT_TASK", "sim_51929fc1a9c2")   # 用 REPEAT_TASK 环境变量指定别的任务
LOG = ROOT / "tools" / "r1_repeat.log"
OUT = ROOT / "backups" / "bo_runs" / TASK / f"repeat_{time.strftime('%Y%m%d')}.json"


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def main():
    indices = [int(v) for v in (sys.argv[1].split(",") if len(sys.argv) > 1 else ["43", "37"])]
    repeats = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    summary = json.load(open(ROOT / "backups" / "bo_runs" / TASK / "summary.json", encoding="utf-8"))
    records = {r["index"]: r for r in summary["records"]}
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (TASK,)).fetchone()[0])
    db.close()
    policy = ColdBO(cfg)
    work = ROOT / "backups" / "bo_runs" / TASK / Path(cfg["cstPath"]).name
    if not work.exists():
        raise SystemExit(f"任务工程副本不存在: {work}")
    from cst.interface import DesignEnvironment
    env = DesignEnvironment.new()
    env.set_quiet_mode(True)
    project = env.open_project(str(work))
    run_cfg = {**cfg["env"], "task_id": TASK, "jobName": TASK, "requireFreshResults": True}
    if policy.parameter_decimals is not None:
        names = [*policy.names, "slot_z1"] if policy.centered_slot else policy.names
        run_cfg["parameterPrecision"] = dict.fromkeys(names, policy.parameter_decimals)
    results = []
    try:
        for index in indices:
            record = records[index]
            parameters = policy.physical(record["x"])
            original = record["objective"]
            log(f"第 {index} 次的设计，原测 {original if original is None else round(original, 4)} GW，"
                f"频率 {record['constraints'].get('频率 (GHz)')} GHz | 参数 " +
                " ".join(f"{k}={v:g}" for k, v in parameters.items() if k in policy.names))
            for rep in range(1, repeats + 1):
                start = time.monotonic()
                raw = run_single_simulation(project, parameters, list(policy.targets.values()), run_cfg, str(work), env)
                seconds = time.monotonic() - start
                assessed = policy.assess(raw)
                scalars = {k: v for k, v in raw.items() if not k.endswith("_curve")}
                entry = {"index": index, "repeat": rep, "seconds": round(seconds, 1), "parameters": parameters,
                         "original_objective": original, "assessed": assessed, "metrics": scalars}
                results.append(entry)
                with open(OUT, "w", encoding="utf-8") as handle:
                    json.dump(results, handle, ensure_ascii=False, indent=1)
                constraints = assessed["constraints"]
                power = assessed["objective"]
                log(f"  复算 {rep}/{repeats}: 状态 {assessed['status']}，功率 {None if power is None else round(power, 4)} GW，"
                    f"频率 {constraints.get('频率 (GHz)')} GHz，效率波动 {constraints.get('效率 (%)_fluc_rel')}，"
                    f"功率波动 {constraints.get('功率 (GW)_fluc_rel')}，杂模比 {constraints.get('频率 (GHz)_side_ratio')}，"
                    f"可行 {assessed['feasible']}，{seconds:.0f} s" + (f"，错误 {raw['error']}" if "error" in raw else ""))
    finally:
        for resource in (project, env):
            try:
                resource.close()
            except Exception:  # noqa: BLE001
                pass
        log(f"复算结束，{len(results)} 次，结果在 {OUT}")


if __name__ == "__main__":
    main()
