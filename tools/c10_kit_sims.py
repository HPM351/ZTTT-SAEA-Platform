"""真机仿真三件套全给（K3）在 C_260515（C 波段 10 腔）上的 12 个开局设计（c10_offline.py 的 open K3，3 次 × 4 个）。
用 7 月 19 日版工程的副本和 GA 时代的仿真设置（sim_140576 的目标表：EFF / FFT / AVGpower / current，稳定窗 20 ns）。
只跑这 12 个，不复算（用户 12-03 指示）。源工程 F:\\cst files\\20260518\\C_260515.cst 不动。

用法:
    .venv/Scripts/python.exe -u tools/c10_kit_sims.py run      # 仿真（可断点续跑）
    .venv/Scripts/python.exe tools/c10_kit_sims.py report
"""
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine.cst_wrapper import run_single_simulation  # noqa: E402
from engine.tube_describe import v_bh  # noqa: E402
import c10_offline as C  # noqa: E402

SOURCE = Path(C.PROJECT)
WORK = ROOT / "backups" / "probes" / "c10_kit_sims_20261203"
LOG = ROOT / "tools" / "c10_kit_sims.log"
F_TARGET, F_TOL = C.F_TARGET, C.F_TOL


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def designs():
    """K3 的 12 个设计；两次抽样给出完全相同的参数时只算一个设计（同参数跑两次就是复算，用户说别的不跑）。"""
    out, seen = [], {}
    for s in (1, 2, 3):
        data = json.loads((C.WORK / f"open_K3_s{s}.json").read_text(encoding="utf-8"))
        for j, d in enumerate(data["designs"], 1):
            key = f"K3_s{s}_d{j}"
            sig = tuple(round(d["params"][n], 6) for n in C.NAMES)
            if sig in seen:
                seen[sig].setdefault("also", []).append(key)
                continue
            item = {"key": key, "sample": s, "design": j, "params": d["params"],
                    "llm": {k: d["llm"].get(k) for k in ("confidence", "expected_freq", "expected_eff", "reason")}}
            seen[sig] = item
            out.append(item)
    return out


def ga_settings():
    """GA 时代的目标表和固定参数（sim_140576 的配置，hf = 0）。"""
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id='sim_140576'").fetchone()[0])
    db.close()
    fixed = {p["name"]: p["val"] for p in cfg["paramsList"] if not p.get("opt", True)}
    return cfg["targetsList"], fixed, cfg["env"]


def judge(metrics):
    eff, freq, pw = metrics.get("效率"), metrics.get("频率"), (metrics.get("功率") or 0) / 1000     # 功率存的是 MW
    efluc, pfluc = metrics.get("效率_fluc_rel"), metrics.get("功率_fluc_rel")
    alive = bool(eff is not None and eff >= 2)                                                        # numpy 的 bool_ 不能进 JSON
    stable = bool(alive and (efluc is None or efluc <= 0.2) and (pfluc is None or pfluc <= 0.2))
    inband = bool(freq is not None and abs(freq - F_TARGET) <= F_TOL)
    return {"alive": alive, "stable": stable, "inband": inband, "feasible": bool(stable and inband and pw >= 0.2), "pw_gw": float(pw)}


def results_path():
    return WORK / "results.json"


def run():
    from cst.interface import DesignEnvironment
    targets, fixed, env = ga_settings()
    items = designs()
    done = {r["key"]: r for r in json.loads(results_path().read_text(encoding="utf-8"))} if results_path().exists() else {}
    todo = [it for it in items if it["key"] not in done]
    if not todo:
        log("没有待仿真的设计"); return
    WORK.mkdir(parents=True, exist_ok=True)
    work = WORK / SOURCE.name
    if not work.exists():
        shutil.copy2(SOURCE, work)
    run_cfg = {**env, "task_id": "c10_kit", "jobName": "c10_kit", "requireFreshResults": True,
               "parameterPrecision": dict.fromkeys(C.NAMES, 2),          # 与实机任务一致：两位小数的字符串写参数
               "rebuildSettle": 30.0, "restartWait": 20.0}             # 这个工程历史树 556 步，重建慢；第一次 3 s 后启动报“could not be started”
    log(f"待仿真 {len(todo)} 个（已完成 {len(done)}），工程副本 {work}，设置 {env}，目标 5.8 ± 0.2 GHz")
    holder = {}

    def open_project():
        env_ = DesignEnvironment.new()
        holder["env"] = env_
        env_.set_quiet_mode(True)
        holder["project"] = env_.open_project(str(work))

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
            time.sleep(3.0); waited += 3.0
        return waited

    def failed_start(raw):
        # 启动失败的三种表现：“could not be started”、“already running”（前端假运行态，只有重开工程能清掉）、没进入求解状态
        err = raw.get("error") or ""
        return "error" in raw and ("could not be started" in err or "already running" in err or "未进入求解状态" in err or "拒绝写入参数" in err)

    try:
        open_project()
        for n, it in enumerate(todo, 1):
            raw, seconds = None, 0.0
            for attempt in (1, 2):
                t0 = time.time()
                raw = run_single_simulation(holder["project"], {**fixed, **it["params"]}, list(targets), run_cfg, str(work), holder["env"])
                seconds += time.time() - t0
                if not failed_start(raw):
                    break
                if attempt == 1:
                    waited = close_project()
                    log(f"  {it['key']} 求解器没能启动，关闭工程（等锁 {waited:.0f} s）后重开重试一次")
                    open_project()
            metrics = {k: (v.item() if hasattr(v, "item") else v) for k, v in raw.items() if not k.endswith("_curve") and k != "主模波形"}
            verdict = judge(metrics)
            p = it["params"]
            wr = p["Va"] / 1e3 / v_bh(metrics["频率"] if verdict["alive"] else F_TARGET, p["anode_in_r"], C.R_C, p["Bz"], C.N // 2)
            rec = {**it, "seconds": round(seconds, 1), "metrics": metrics, "verdict": verdict, "wr": wr, "wr_basis": "measured" if verdict["alive"] else "nominal",
                   "error": raw.get("error")}
            done[it["key"]] = rec
            results_path().write_text(json.dumps(list(done.values()), ensure_ascii=False, indent=1), encoding="utf-8")
            m = metrics
            log(f"  [{n}/{len(todo)}] {it['key']}: Va {p['Va'] / 1e3:.0f} Bz {p['Bz']:.3f} in {p['anode_in_r']:.2f} out {p['anode_out_r']:.2f} 角 {p['anode_cavity_angle']:.1f} "
                f"plug {p['plug_angle']:.1f}/{p['plug_in_r']:.1f} h {p['anode_h']:.1f} cap {p['endcap_r']:.1f} → 效率 {None if m.get('效率') is None else round(m['效率'], 1)}%，"
                f"频率 {None if m.get('频率') is None else round(m['频率'], 4)}，功率 {verdict['pw_gw']:.3f} GW，电流 {None if m.get('电流') is None else round(m['电流'])} A，"
                f"波动 {None if m.get('效率_fluc_rel') is None else round(m['效率_fluc_rel'], 3)}，工作比 {wr:.2f}，{'可行' if verdict['feasible'] else ('起振但不可行' if verdict['alive'] else '不起振')}，{seconds:.0f} s"
                + (f"，错误 {raw['error']}" if "error" in raw else ""))
            if failed_start(raw):
                log("重试后求解器仍没能启动，停止"); break
    finally:
        close_project()
    log(f"仿真结束：已完成 {len(done)} 个，结果在 {results_path()}")


def report():
    items = designs()
    if not results_path().exists():
        print("还没有仿真结果"); return
    done = {r["key"]: r for r in json.loads(results_path().read_text(encoding="utf-8"))}
    print("| 设计 | Va kV | Bz | anode_in | anode_out | 腔角 | plug 角/半径 | anode_h | endcap | 效率 % | 频率 GHz | 功率 GW | 波动 | 工作比 | 判定 | LLM 预期 频率/效率 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    rows = []
    for it in items:
        if it["key"] not in done:
            continue
        r = done[it["key"]]; m, p, v = r["metrics"], it["params"], r["verdict"]
        rows.append(r)
        print(f"| {it['key']}{'（与 ' + '、'.join(it['also']) + ' 参数相同）' if it.get('also') else ''} | {p['Va'] / 1e3:.0f} | {p['Bz']:.3f} | {p['anode_in_r']:.2f} | {p['anode_out_r']:.2f} | {p['anode_cavity_angle']:.1f} | {p['plug_angle']:.1f}/{p['plug_in_r']:.1f} | {p['anode_h']:.1f} | {p['endcap_r']:.1f} | "
              f"{None if m.get('效率') is None else round(m['效率'], 1)} | {None if m.get('频率') is None else round(m['频率'], 4)} | {v['pw_gw']:.3f} | "
              f"{None if m.get('效率_fluc_rel') is None else round(m['效率_fluc_rel'], 3)} | {r['wr']:.2f}{'' if r['wr_basis'] == 'measured' else '*'} | "
              f"{'可行' if v['feasible'] else ('起振但不可行' if v['alive'] else '不起振')} | {it['llm']['expected_freq']} / {it['llm']['expected_eff']} |")
    alive = [r for r in rows if r["verdict"]["alive"]]; feas = [r for r in rows if r["verdict"]["feasible"]]
    effs = [r["metrics"]["效率"] for r in alive]
    print(f"\n仿真 {len(rows)} 个：起振 {len(alive)}，稳定带内且功率 ≥ 0.2 GW {len(feas)}；起振者效率中位 {np.median(effs) if effs else float('nan'):.1f}%，最高 {max(effs) if effs else float('nan'):.1f}%；"
          f"功率最高 {max((r['verdict']['pw_gw'] for r in feas), default=0):.3f} GW。每次抽样的可行数："
          + " / ".join(f"{sum(1 for r in rows if r['sample'] == k and r['verdict']['feasible'])}/{sum(1 for r in rows if r['sample'] == k)}" for k in (1, 2, 3)))
    fb = [r["metrics"]["频率"] - float(r["llm"]["expected_freq"]) for r in alive if r["llm"]["expected_freq"] is not None]
    eb = [r["metrics"]["效率"] - float(r["llm"]["expected_eff"]) for r in alive if r["llm"]["expected_eff"] is not None]
    if fb:
        print(f"LLM 预期偏差（起振者）：频率 实测 − 预期 中位 {np.median(fb):+.3f} GHz（偏低 {sum(1 for x in fb if x < 0)}/{len(fb)}）；效率 中位 {np.median(eb):+.1f} 点")
    print("约束：效率 ≥ 2% 起振；稳定 = 效率/功率相对波动 ≤ 0.2；带内 = |f − 5.8| ≤ 0.2；功率 ≥ 0.2 GW。* 死点工作比按 5.8 GHz 算。")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        run()
        sys.stdout.flush()
        import os
        os._exit(0)
    report()
