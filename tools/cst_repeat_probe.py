"""同参数重复性探针：同一个设计连续跑 N 次，每次抓 CST 的 Model.log / output.txt、参数字符串、网格统计和原始曲线，
用来回答“同参数为什么会是硬币”——是网格/参数变了，还是求解器本身不确定。

用法:
  .venv/Scripts/python.exe -u tools/cst_repeat_probe.py <plan 里的提议名> [次数]     # 设计取自 inrun_shadow 的 plan.json
  环境变量 PRECISION=2 时按实机任务的方式写两位小数的字符串参数；INTERLUDE=1 时在两次之间插一个别的设计（触发重建）
"""
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine.bo_cold import ColdBO  # noqa: E402
from engine.cst_wrapper import run_single_simulation  # noqa: E402
import inrun_shadow as S  # noqa: E402

WORK = ROOT / "backups" / "probes" / "cst_repeat_probe_20261202"
LOG = ROOT / "tools" / "cst_repeat_probe.log"


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def mesh_facts(model_log):
    """从 Model.log 抓网格与求解统计：网格单元数、阶梯单元、发射点、时间步长、步数、线程、GPU。"""
    def grab(pattern, cast=str):
        m = re.search(pattern, model_log)
        return cast(m.group(1).strip()) if m else None
    return {
        "mesh_cells": grab(r"Number of mesh cells:\s*([\d]+)", int),
        "staircase_cells": grab(r"(\d+) mesh cells are represented in staircase", int),
        "emission_points": grab(r"Number of emission points:\s*(\d+)", int),
        "dt_ns": grab(r"used:\s*([\d.e+-]+) ns", float),
        "time_steps": grab(r"Maximum number of time steps:\s*(\d+)", int),
        "domains": grab(r"Number of calculation domains used:\s*(\d+)", int),
        "cpu_threads": grab(r"Number of CPU threads:\s*(\d+)", int),
        "gpu": "CUDA GPU solver" in model_log,
        "components": grab(r"Number of components in total:\s*(\d+)", int),
    }


def main():
    from cst.interface import DesignEnvironment
    key = sys.argv[1]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    precision = os.environ.get("PRECISION")
    interlude = os.environ.get("INTERLUDE") == "1"
    cfg, policy, _records, _archived, _inrun = S.setup()
    plan = json.loads((S.WORK / "plan.json").read_text(encoding="utf-8"))
    item = next(p for p in plan if p["key"] == key)
    params = item["params"]
    other = next(p for p in plan if p["key"] != key)["params"]
    WORK.mkdir(parents=True, exist_ok=True)
    source = Path(cfg["cstPath"])
    work = WORK / source.name
    if not work.exists():
        shutil.copy2(source, work)
    run_cfg = {**cfg["env"], "task_id": "cst_repeat_probe", "jobName": "cst_repeat_probe", "requireFreshResults": True}
    if precision:
        run_cfg["parameterPrecision"] = dict.fromkeys(list(policy.names) + ["slot_z1"], int(precision))
    env = DesignEnvironment.new()
    env.set_quiet_mode(True)
    project = env.open_project(str(work))
    holder = {"env": env, "project": project}
    out_path = WORK / f"{key}{'_p' + precision if precision else ''}{'_i' if interlude else ''}.json"
    runs = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else []
    log(f"{key}：参数 {params}，共 {n} 次，已有 {len(runs)} 次，precision={precision}，interlude={interlude}")
    try:
        for k in range(len(runs) + 1, n + 1):
            if interlude and k > 1:
                raw = run_single_simulation(holder["project"], other, list(policy.targets.values()), run_cfg, str(work), holder["env"])
                log(f"  [{k}] 插入别的设计：效率 {raw.get('效率 (%)')}")
            t0 = time.time()
            raw = run_single_simulation(holder["project"], params, list(policy.targets.values()), run_cfg, str(work), holder["env"])
            seconds = time.time() - t0
            m = holder["project"].model3d
            idx = {m.GetParameterName(i): i for i in range(m.GetNumberOfParameters())}
            strings = {name: m.GetParameterSValue(idx[name]) for name in list(params) + ["slot_z1"] if name in idx}
            result_dir = work.with_suffix("") / "Result"
            model_log = (result_dir / "Model.log").read_text(encoding="utf-8", errors="replace")
            (WORK / f"{key}_run{k}_Model.log").write_text(model_log, encoding="utf-8")
            shutil.copy2(result_dir / "output.txt", WORK / f"{key}_run{k}_output.txt")
            assessed = policy.assess(raw)
            rec = {"run": k, "seconds": round(seconds, 1), "params": params, "param_strings": strings,
                   "metrics": {kk: v for kk, v in raw.items() if not kk.endswith("_curve")},
                   "curves": {kk: v for kk, v in raw.items() if kk.endswith("_curve")},
                   "assessed": assessed, "mesh": mesh_facts(model_log), "error": raw.get("error")}
            runs.append(rec)
            out_path.write_text(json.dumps(runs, ensure_ascii=False, indent=1), encoding="utf-8")
            mm = rec["metrics"]
            log(f"  [{k}/{n}] 效率 {mm.get('效率 (%)'):.1f}%，频率 {mm.get('频率 (GHz)')}，功率 {mm.get('功率 (GW)'):.3f} GW，"
                f"可行 {assessed['feasible']}，网格 {rec['mesh']['mesh_cells']} 单元 / dt {rec['mesh']['dt_ns']:.6e} / 发射点 {rec['mesh']['emission_points']}，"
                f"参数串 {strings.get('anode_cavity_r')!r}/{strings.get('slot_angle')!r}，{seconds:.0f} s")
    finally:
        try:
            holder["project"].model3d.abort_solver()
        except Exception:  # noqa: BLE001
            pass
        try:
            holder["project"].close()
        except Exception:  # noqa: BLE001
            pass
        env.close()
    log(f"结束：{len(runs)} 次，结果在 {out_path}")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
