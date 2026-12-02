"""硬币点邻域探针：以一个设计为中心，只把 Va 微调 ±10 kV，三点（−10 / 0 / +10）各跑 N 轮，轮转进行。
三点几何相同，只有端口电压不同，所以全部运行共用同一份网格——结局的差异只能来自电压和求解器本身。

用法: .venv/Scripts/python.exe -u tools/cst_step_probe.py <plan 里的提议名> [轮数] [步长 kV]
"""
import json
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import cst_repeat_probe as R  # noqa: E402  log / mesh_facts
import inrun_shadow as S  # noqa: E402


def main():
    from cst.interface import DesignEnvironment
    from engine.cst_wrapper import run_single_simulation
    key = sys.argv[1]
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    step_kv = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0
    cfg, policy, _records, _archived, _inrun = S.setup()
    plan = json.loads((S.WORK / "plan.json").read_text(encoding="utf-8"))
    base = next(p for p in plan if p["key"] == key)["params"]
    variants = [("Va-10", -step_kv), ("Va0", 0.0), ("Va+10", step_kv)]
    points = {tag: {**base, "Va": base["Va"] + delta * 1e3} for tag, delta in variants}
    work_dir = R.WORK
    work_dir.mkdir(parents=True, exist_ok=True)
    source = Path(cfg["cstPath"])
    work = work_dir / source.name
    if not work.exists():
        shutil.copy2(source, work)
    run_cfg = {**cfg["env"], "task_id": "cst_step_probe", "jobName": "cst_step_probe", "requireFreshResults": True}
    if policy.parameter_decimals is not None:
        run_cfg["parameterPrecision"] = dict.fromkeys([*policy.names, "slot_z1"], policy.parameter_decimals)
    env = DesignEnvironment.new()
    env.set_quiet_mode(True)
    project = env.open_project(str(work))
    out_path = work_dir / f"step_{key}.json"
    runs = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else []
    done = {(r["tag"], r["round"]) for r in runs}
    R.log(f"{key} 邻域：{ {t: p['Va'] / 1e3 for t, p in points.items()} } kV，{rounds} 轮，已有 {len(runs)} 次")
    try:
        for k in range(1, rounds + 1):
            for tag, _delta in variants:
                if (tag, k) in done:
                    continue
                t0 = time.time()
                raw = run_single_simulation(project, points[tag], list(policy.targets.values()), run_cfg, str(work), env)
                seconds = time.time() - t0
                result_dir = work.with_suffix("") / "Result"
                model_log = (result_dir / "Model.log").read_text(encoding="utf-8", errors="replace")
                assessed = policy.assess(raw)
                rec = {"tag": tag, "round": k, "seconds": round(seconds, 1), "params": points[tag],
                       "metrics": {kk: v for kk, v in raw.items() if not kk.endswith("_curve")},
                       "curves": {kk: v for kk, v in raw.items() if kk.endswith("_curve")},
                       "assessed": assessed, "mesh": R.mesh_facts(model_log), "error": raw.get("error")}
                runs.append(rec)
                out_path.write_text(json.dumps(runs, ensure_ascii=False, indent=1), encoding="utf-8")
                mm = rec["metrics"]
                eff = mm.get("效率 (%)")
                R.log(f"  轮 {k} {tag} Va {points[tag]['Va'] / 1e3:.0f} kV → 效率 {None if eff is None else round(eff, 1)}%，"
                      f"频率 {None if mm.get('频率 (GHz)') is None else round(mm.get('频率 (GHz)'), 4)}，功率 {None if mm.get('功率 (GW)') is None else round(mm.get('功率 (GW)'), 3)} GW，"
                      f"可行 {assessed['feasible']}，网格 {rec['mesh']['mesh_cells']} / dt {rec['mesh']['dt_ns']:.6e}，{seconds:.0f} s")
    finally:
        try:
            project.model3d.abort_solver()
        except Exception:  # noqa: BLE001
            pass
        try:
            project.close()
        except Exception:  # noqa: BLE001
            pass
        env.close()
    R.log(f"结束：{len(runs)} 次，结果在 {out_path}")
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
