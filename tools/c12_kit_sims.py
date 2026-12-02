"""仿真三件套在 12 腔上的 LLM 开局设计（c12_kit_offline.py 的 K3，3 次抽样 × 4 个），用 R2 的工程副本和仿真设置。

用法:
    .venv/Scripts/python.exe -u tools/c12_kit_sims.py run K3 [K0 K1]     # 仿真（可断点续跑）
    .venv/Scripts/python.exe -u tools/c12_kit_sims.py repeat K3_s3_d3 ...  # 同参数复算，记为 <key>_rep1
    .venv/Scripts/python.exe tools/c12_kit_sims.py report [K3 ...]
"""
import io
import json
import shutil
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine.cst_wrapper import run_single_simulation  # noqa: E402
from engine import llm_hooks  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
from engine.llm_advisor import extract_json  # noqa: E402
from engine.tube_describe import v_bh  # noqa: E402
import c12_kit_offline as C  # noqa: E402

WORK = ROOT / "backups" / "probes" / "c12_kit_sims_20261202"
LOG = ROOT / "tools" / "c12_kit_sims.log"
BAND = (5.72, 5.88)


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def designs(arms):
    _cfg, policy, _slopes, _context = C.setup()
    out = []
    for arm in arms:
        for k in range(1, C.SAMPLES + 1):
            path = C.WORK / f"answer_{arm}_s{k}.json"
            if not path.exists():
                continue
            payload = extract_json(path.read_text(encoding="utf-8")) or {}
            points = llm_hooks.parse_warm_designs(policy, payload)
            raw = payload.get("designs") or []
            for j, x in enumerate(points):
                d = raw[j] if j < len(raw) and isinstance(raw[j], dict) else {}
                out.append({"key": f"{arm}_s{k}_d{j + 1}", "arm": arm, "sample": k, "design": j + 1, "x": x,
                            "params": policy.physical(x), "llm": {"confidence": d.get("confidence"), "reason": d.get("reason"),
                                                                   "expected_freq": d.get("expected_freq"), "expected_eff": d.get("expected_eff")}})
    return policy, out


def results_path():
    return WORK / "results.json"


def run(arms, repeat_keys=None):
    from cst.interface import DesignEnvironment
    cfg = C.setup()[0]
    policy, items = designs(arms)
    done = {}
    if results_path().exists():
        done = {r["key"]: r for r in json.loads(results_path().read_text(encoding="utf-8"))}
    if repeat_keys:
        todo = []                                                  # 复算：同参数再跑一次，记为 <key>_repN，不覆盖原记录
        for it in items:
            if it["key"] in repeat_keys:
                n = 1 + sum(1 for k in done if k.startswith(it["key"] + "_rep"))
                todo.append({**it, "key": f"{it['key']}_rep{n}", "repeat_of": it["key"]})
    else:
        todo = [it for it in items if it["key"] not in done]
    if not todo:
        log("没有待仿真的设计")
        return
    WORK.mkdir(parents=True, exist_ok=True)
    source = Path(cfg["cstPath"])
    work = WORK / source.name
    if not work.exists():
        shutil.copy2(source, work)
    run_cfg = {**cfg["env"], "task_id": "c12_kit", "jobName": "c12_kit", "requireFreshResults": True}
    if policy.parameter_decimals is not None:                       # 与实机任务一致：按两位小数的字符串写参数
        run_cfg["parameterPrecision"] = dict.fromkeys([*policy.names, "slot_z1"], policy.parameter_decimals)
    log(f"待仿真 {len(todo)} 个（已完成 {len(done)}），工程副本 {work}")
    holder = {}

    def open_project():
        env = DesignEnvironment.new()
        holder["env"] = env
        env.set_quiet_mode(True)
        holder["project"] = env.open_project(str(work))

    def close_project():
        project = holder.get("project")
        if project is not None:
            try:
                project.model3d.abort_solver()
            except Exception:  # noqa: BLE001
                pass
        for key in ("project", "env"):
            resource = holder.pop(key, None)
            if resource is not None:
                try:
                    resource.close()
                except Exception:  # noqa: BLE001
                    pass
        lock = work.with_suffix("") / "Model.lok"
        waited = 0.0
        while lock.exists() and waited < 90.0:
            time.sleep(3.0)
            waited += 3.0
        return waited

    def failed_start(raw):
        return "error" in raw and ("could not be started" in raw["error"] or "未进入求解状态" in raw["error"])

    try:
        open_project()
        for n, it in enumerate(todo, 1):
            raw, seconds = None, 0.0
            for attempt in (1, 2):
                t0 = time.time()
                raw = run_single_simulation(holder["project"], it["params"], list(policy.targets.values()), run_cfg, str(work), holder["env"])
                seconds += time.time() - t0
                if not failed_start(raw):
                    break
                if attempt == 1:
                    waited = close_project()
                    log(f"  {it['key']} 求解器没能启动，关闭工程（等锁 {waited:.0f} s）后重开重试一次")
                    open_project()
            assessed = policy.assess(raw)
            metrics = {key: v for key, v in raw.items() if not key.endswith("_curve")}
            eff, freq = metrics.get("效率 (%)"), metrics.get("频率 (GHz)")
            alive = eff is not None and eff >= 2
            ratio = it["params"]["Va"] / 1e3 / v_bh(freq if alive else 5.8, 21.0, it["params"]["cathode_r"], 0.54, 6)
            rec = {**it, "seconds": round(seconds, 1), "metrics": metrics, "assessed": assessed, "ratio": ratio,
                   "ratio_basis": "measured" if alive else "nominal_5.8", "error": raw.get("error")}
            done[it["key"]] = rec
            results_path().write_text(json.dumps(list(done.values()), ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"  [{n}/{len(todo)}] {it['key']}: " + " ".join(f"{k2}={it['params'][k2]:.4g}" for k2 in C.W.VARS) +
                f" → 效率 {None if eff is None else round(eff, 1)}%，频率 {None if freq is None else round(freq, 4)}，功率 {None if metrics.get('功率 (GW)') is None else round(metrics.get('功率 (GW)'), 3)} GW，"
                f"波动 {None if metrics.get('效率 (%)_fluc_rel') is None else round(metrics.get('效率 (%)_fluc_rel'), 3)}，杂模比 {None if metrics.get('频率 (GHz)_side_ratio') is None else round(metrics.get('频率 (GHz)_side_ratio'), 3)}，"
                f"工作比 {ratio:.2f}（{rec['ratio_basis']}），{'可行' if assessed['feasible'] else '不可行'}，{seconds:.0f} s" + (f"，错误 {raw['error']}" if "error" in raw else ""))
            if failed_start(raw):
                log("重试后求解器仍没能启动，停止")
                break
    finally:
        close_project()
    log(f"仿真结束：已完成 {len(done)} 个，结果在 {results_path()}")


def report(arms):
    _policy, items = designs(arms)
    if not results_path().exists():
        print("还没有仿真结果")
        return
    done = {r["key"]: r for r in json.loads(results_path().read_text(encoding="utf-8"))}
    reps = [r for k, r in done.items() if k.endswith("_rep1") or "_rep" in k]
    if reps:
        print("## 复算\n")
        print("| 设计 | 轮次 | 效率 % | 频率 GHz | 功率 GW | 波动 | 杂模比 | 判定 |")
        print("|---|---|---|---|---|---|---|---|")
        for r in sorted(reps, key=lambda r: r["repeat_of"]):
            for rec in (done.get(r["repeat_of"]), r):
                m = rec["metrics"]
                print(f"| {r['repeat_of']} | {'复算' if rec is r else '首次'} | {m['效率 (%)']:.1f} | {m['频率 (GHz)']:.4f} | {m['功率 (GW)']:.3f} | {m['效率 (%)_fluc_rel']:.3f} | {m['频率 (GHz)_side_ratio']:.3f} | {'可行' if rec['assessed']['feasible'] else '不可行'} |")
        print()
    print("| 组 | 抽样 | 设计 | Va kV | cav_r | angle | cathode | slot_angle | slot_z2 | plug | 效率 % | 频率 GHz | 功率 GW | 波动 | 杂模比 | 工作比 | 判定 | LLM 预期 频率/效率 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    rows = []
    for arm in arms:
        for it in items:
            if it["arm"] != arm or it["key"] not in done:
                continue
            r = done[it["key"]]; m, p = r["metrics"], it["params"]
            rows.append((arm, it["sample"], r))
            print(f"| {arm} | {it['sample']} | {it['design']} | {p['Va'] / 1e3:.0f} | {p['anode_cavity_r']:.2f} | {p['anode_cavity_angle']:.1f} | {p['cathode_r']:.2f} | {p['slot_angle']:.1f} | {p['slot_z2']:.1f} | {p['plug_angle']:.1f} | "
                  f"{None if m.get('效率 (%)') is None else round(m['效率 (%)'], 1)} | {None if m.get('频率 (GHz)') is None else round(m['频率 (GHz)'], 4)} | {None if m.get('功率 (GW)') is None else round(m['功率 (GW)'], 3)} | "
                  f"{None if m.get('效率 (%)_fluc_rel') is None else round(m['效率 (%)_fluc_rel'], 3)} | {None if m.get('频率 (GHz)_side_ratio') is None else round(m['频率 (GHz)_side_ratio'], 3)} | {r['ratio']:.2f}{'' if r['ratio_basis'] == 'measured' else '*'} | {'可行' if r['assessed']['feasible'] else ('起振但不可行' if (m.get('效率 (%)') or 0) >= 2 else '不起振')} | {it['llm']['expected_freq']} / {it['llm']['expected_eff']} |")
    print("\n## 按组\n")
    print("| 组 | 仿真数 | 起振（≥2%） | 带内可行 | 效率中位 / 最高（起振者） | 功率最高 GW | 三次抽样的可行数 |")
    print("|---|---|---|---|---|---|---|")
    for arm in arms:
        rs = [r for a, s, r in rows if a == arm]
        if not rs:
            continue
        alive = [r for r in rs if (r["metrics"].get("效率 (%)") or 0) >= 2]
        feas = [r for r in rs if r["assessed"]["feasible"]]
        effs = [r["metrics"]["效率 (%)"] for r in alive]
        per = []
        for k in (1, 2, 3):
            ks = [r for a, s, r in rows if a == arm and s == k]
            per.append(f"{sum(1 for r in ks if r['assessed']['feasible'])}/{len(ks)}" if ks else "—")
        pws = [r["metrics"].get("功率 (GW)") or 0 for r in feas]
        print(f"| {arm} | {len(rs)} | {len(alive)} | {len(feas)} | {np.median(effs) if effs else float('nan'):.1f}% / {max(effs) if effs else float('nan'):.1f}% | {max(pws) if pws else 0:.3f} | {' / '.join(per)} |")
    print("\n* 死点工作比按名义频率 5.8 GHz 算。约束：效率波动 ≤ 0.2、频率 5.72–5.88、杂模比 ≤ 0.8、功率 ≥ 0.2 GW、功率波动 ≤ 0.25。")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "report"
    arms = [a for a in sys.argv[2:] if a in C.ARMS] or ["K3"]
    if mode in ("run", "repeat"):
        keys = [a for a in sys.argv[2:] if a not in C.ARMS]
        if keys:                                                   # 复算：臂名从设计名里取（K3b_s1_d4 → K3b）
            arms = sorted({k.split("_s")[0] for k in keys}) or arms
        run(arms, repeat_keys=keys or None)
        sys.stdout.flush()
        import os
        os._exit(0)
    else:
        report(arms)


if __name__ == "__main__":
    main()
