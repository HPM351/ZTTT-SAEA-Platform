"""影子评估第一步：在 R2（12 腔宽框混合开局，sim_0b7822db30fa）的轨迹上取检查点，让三件套在优化过程中提设计，
同时让当时的 GP 给这些设计打分（裁判记录），再挑一部分跑 CST 拿真值。不改动 R2 的轨迹，不占优化预算。

检查点：第 16、20、25、30、35 个点之后（信赖域 0.35 / 0.175 / 0.0875 / 0.04375 / 重启前），每个 3 次抽样（思考 high）。
GP 裁判记两份：三件套配置（带归档轴向斜率）和 R2 当时的配置（没有）。

用法:
  .venv/Scripts/python.exe -u tools/inrun_shadow.py ask [t ...]      # LLM 提议 + GP 裁判记录；SHADOW_ONLY=k 只跑第 k 次抽样
  .venv/Scripts/python.exe tools/inrun_shadow.py plan                # 选要跑 CST 的子集
  .venv/Scripts/python.exe -u tools/inrun_shadow.py run              # 跑 CST（断点续跑）
  .venv/Scripts/python.exe tools/inrun_shadow.py report              # 汇总
"""
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine import archived_slopes, llm_hooks, tube_describe  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
from engine.llm_advisor import LLMAdvisor  # noqa: E402
from engine.tube_describe import v_bh  # noqa: E402
import working_ratio_12cav as W  # noqa: E402

TASK = "sim_0b7822db30fa"
SLOPES_FROM = "sim_908fb5b4e621"
CHECKPOINTS = [16, 20, 25, 30, 35]
SAMPLES = 3
WORK = ROOT / "backups" / "probes" / "inrun_shadow_20261202"
LOG = ROOT / "tools" / "inrun_shadow.log"
BAND = (5.72, 5.88)
CST_BUDGET = 24


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def setup():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (TASK,)).fetchone()[0])
    db.close()
    policy = ColdBO(cfg)
    records = json.loads((ROOT / "backups" / "bo_runs" / TASK / "summary.json").read_text(encoding="utf-8"))["records"]
    archived = archived_slopes.load_archived_slopes(SLOPES_FROM, policy)
    _text, _model, params = tube_describe.describe(cfg["cstPath"], policy)
    eff = next((t["name"] for t in policy.targets.values() if "效率" in t["name"] or "eff" in t["name"].lower()), None)
    inrun_cfg = {"count": 3, "tube": tube_describe.tube_section(cfg["cstPath"], policy),
                 "directions": archived_slopes.direction_table_text(archived, policy),
                 "bh": {"r_a": params["r_tip"], "r_a_var": params.get("r_tip_expr") if params.get("r_tip_expr") in policy.names else None,
                        "n": params["n"], "b": float(policy.fixed.get("Bz") or policy.physical(policy.anchor).get("Bz") or 0), "eff": eff},
                 "effort": "high", "maxTokens": 65536, "timeout": 1500}
    return cfg, policy, records, archived, inrun_cfg


def state_at(policy, records, t):
    """第 t 个点之后的状态：记录截到 t，信赖域半径和重启标志取下一步提案时用的值。"""
    state = ColdBO.new_state()
    state["records"] = records[:t]
    state["radius"] = records[t]["radius"]
    state["restart"] = bool(records[t].get("restart"))
    return state


def ask(ts):
    cfg, policy, records, archived, inrun_cfg = setup()
    only = int(os.environ.get("SHADOW_ONLY", "0"))
    advisor = LLMAdvisor()
    for t in ts:
        state = state_at(policy, records, t)
        for k in ([only] if only else range(1, SAMPLES + 1)):
            path = WORK / f"ask_t{t}_s{k}.json"
            if path.exists():
                print(f"t={t} s={k} 已存在"); continue
            WORK.mkdir(parents=True, exist_ok=True)
            (WORK / f"prompt_t{t}_s{k}.txt").write_text(llm_hooks.inrun_prompt(policy, state, inrun_cfg), encoding="utf-8")
            info, t0 = {}, time.time()
            props = llm_hooks.run_inrun_proposals(policy, state, advisor, inrun_cfg, info)
            (WORK / f"reasoning_t{t}_s{k}.txt").write_text(info.get("reasoning") or "", encoding="utf-8")
            # 当时的 GP 怎么看这些提议：两份裁判记录
            xs = [x for x, _ in props]
            judge_kit, judge_r2 = [], []
            policy.archived_slopes = archived["slopes"]
            if xs:
                policy._search(state, xs, judge_kit)
            policy.archived_slopes = {}
            if xs:
                policy._search(state, xs, judge_r2)
            proposals = []
            for (x, item), jk, jr in zip(props, judge_kit, judge_r2):
                physical = policy.physical(x)
                key = policy._point_key(x)
                hit = next((r for r in records if policy._point_key(r["x"]) == key), None)
                proposals.append({"x": list(map(float, x)), "params": {n: float(physical[n]) for n in W.VARS},
                                  "llm": item, "judge_kit": jk, "judge_r2": jr,
                                  "archive_truth": None if hit is None else {"index": hit["index"], "metrics": hit["metrics"], "feasible": hit["feasible"], "objective": hit["objective"]}})
            rec = {"t": t, "sample": k, "model": info.get("model"), "fell_back": info.get("fell_back"), "seconds": round(time.time() - t0),
                   "prompt_chars": info.get("prompt_chars"), "payload": info.get("payload"), "proposals": proposals,
                   "next_actual": {"index": records[t]["index"], "metrics": records[t]["metrics"], "feasible": records[t]["feasible"], "objective": records[t]["objective"], "label": records[t]["label"]}}
            path.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"t={t} s={k}: {len(proposals)} 个提议，{rec['seconds']} s，模型 {rec['model']}{'（备用）' if rec['fell_back'] else ''}")


def load_all():
    out = []
    for t in CHECKPOINTS:
        for k in range(1, SAMPLES + 1):
            path = WORK / f"ask_t{t}_s{k}.json"
            if path.exists():
                out.append(json.loads(path.read_text(encoding="utf-8")))
    return out


def plan():
    """CST 子集，两层：每个 (检查点, 抽样) 里 LLM 最有把握的一个（看 LLM 的命中率），再用 GP 和 LLM 分歧最大的补满
    （GP 判不可行、LLM 判可行——看 GP 的误判）。去掉归档里已有真值的，封顶 CST_BUDGET。"""
    order = {"yes": 3, "likely": 2, "no": 1}
    conf = {"high": 3, "medium": 2, "low": 1}
    tier1, tier2, seen = [], [], set()

    def fresh(p):
        return p["archive_truth"] is None and not p["judge_kit"].get("duplicate") and tuple(np.round(p["x"], 10)) not in seen

    def take(rec, p, tag):
        seen.add(tuple(np.round(p["x"], 10)))
        idx = next(i for i, q in enumerate(rec["proposals"]) if q is p)
        return {"key": f"t{rec['t']}_s{rec['sample']}_{idx + 1}_{p['llm'].get('role', 'x')}", "t": rec["t"], "sample": rec["sample"], "tag": tag,
                **{k: p[k] for k in ("x", "params", "llm", "judge_kit", "judge_r2")}}

    for rec in load_all():
        props = [p for p in rec["proposals"] if fresh(p)]
        if not props:
            continue
        top = max(props, key=lambda p: (order.get(str(p["llm"].get("feasible")).lower(), 0), conf.get(str(p["llm"].get("confidence")).lower(), 0)))
        tier1.append(take(rec, top, "最有把握"))
    pool = []
    for rec in load_all():
        for p in rec["proposals"]:
            if fresh(p):
                pool.append((p["judge_kit"].get("feasible_prob", 1.0) - order.get(str(p["llm"].get("feasible")).lower(), 0) / 3, rec, p))
    for _score, rec, p in sorted(pool, key=lambda t: t[0]):
        if len(tier1) + len(tier2) >= CST_BUDGET:
            break
        if fresh(p):
            tier2.append(take(rec, p, "分歧最大"))
    chosen = tier1 + tier2
    (WORK / "plan.json").write_text(json.dumps(chosen, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"计划 {len(chosen)} 次 CST（最有把握 {len(tier1)}，分歧最大 {len(tier2)}）：", "，".join(f"{c['key']}({c['tag']})" for c in chosen))


def run(repeat_keys=None):
    """跑 plan.json 里的子集；repeat_keys 给定时同参数复算，记为 <key>_rep1，不覆盖原记录。"""
    from cst.interface import DesignEnvironment
    from engine.cst_wrapper import run_single_simulation
    cfg, policy, _records, _archived, _inrun = setup()
    plan_path = WORK / "plan.json"
    items = json.loads(plan_path.read_text(encoding="utf-8")) if plan_path.exists() else []
    results_path = WORK / "results.json"
    done = {r["key"]: r for r in json.loads(results_path.read_text(encoding="utf-8"))} if results_path.exists() else {}
    if repeat_keys:
        todo = []
        for it in items:
            if it["key"] in repeat_keys:
                n = 1 + sum(1 for k in done if k.startswith(it["key"] + "_rep"))
                todo.append({**it, "key": f"{it['key']}_rep{n}", "repeat_of": it["key"]})
    else:
        todo = [it for it in items if it["key"] not in done]
    if not todo:
        log("没有待仿真的提议"); return
    source = Path(cfg["cstPath"])
    work = WORK / source.name
    if not work.exists():
        shutil.copy2(source, work)
    run_cfg = {**cfg["env"], "task_id": "inrun_shadow", "jobName": "inrun_shadow", "requireFreshResults": True}
    if policy.parameter_decimals is not None:                       # 与实机任务一致：按两位小数的字符串写参数
        run_cfg["parameterPrecision"] = dict.fromkeys([*policy.names, "slot_z1"], policy.parameter_decimals)
    log(f"待仿真 {len(todo)} 个（已完成 {len(done)}），工程副本 {work}")
    holder = {}

    def open_project():
        env = DesignEnvironment.new(); holder["env"] = env; env.set_quiet_mode(True)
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
            time.sleep(3.0); waited += 3.0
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
            metrics = {k: v for k, v in raw.items() if not k.endswith("_curve")}
            p = it["params"]
            eff = metrics.get("效率 (%)")
            freq = metrics.get("频率 (GHz)") if (eff is not None and eff >= 2) else BAND[0] + (BAND[1] - BAND[0]) / 2
            rec = {**it, "seconds": round(seconds, 1), "metrics": metrics, "assessed": assessed,
                   "ratio_measured": p["Va"] / 1e3 / v_bh(freq, 21.0, p["cathode_r"], 0.54, 6), "error": raw.get("error")}
            done[it["key"]] = rec
            results_path.write_text(json.dumps(list(done.values()), ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"  [{n}/{len(todo)}] {it['key']}: " + " ".join(f"{k2}={p[k2]:.4g}" for k2 in W.VARS)
                + f" → 效率 {None if eff is None else round(eff, 1)}%，频率 {None if metrics.get('频率 (GHz)') is None else round(metrics.get('频率 (GHz)'), 4)}，"
                f"功率 {None if metrics.get('功率 (GW)') is None else round(metrics.get('功率 (GW)'), 3)} GW，工作比 {rec['ratio_measured']:.2f}，{'可行' if assessed['feasible'] else '不可行'}，{seconds:.0f} s"
                + (f"，错误 {raw['error']}" if "error" in raw else ""))
            if failed_start(raw):
                log("重试后求解器仍没能启动，停止"); break
    finally:
        close_project()
    log(f"仿真结束：已完成 {len(done)} 个，结果在 {results_path}")


def report():
    recs = load_all()
    results = {r["key"]: r for r in json.loads((WORK / "results.json").read_text(encoding="utf-8"))} if (WORK / "results.json").exists() else {}
    print("## 提议与裁判记录（全部）\n")
    print("| 检查点 | 抽样 | 角色 | Va kV | cav | cath | slot_ang | z2 | plug | LLM 预期 频率/效率/功率 | LLM 可行 | GP(三件套) 频率±sd / 主目标 / 可行概率 | 名次/池 | GP(R2) 可行概率 | 归档真值 | CST 真值 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for rec in recs:
        for p in rec["proposals"]:
            q, jk, jr = p["params"], p["judge_kit"], p["judge_r2"]
            l = p["llm"]
            truth = p["archive_truth"]
            cst = results.get(next((k for k, v in results.items() if v["x"] == p["x"]), ""), None)
            fmt_truth = lambda m, f: (f"{m.get('效率 (%)'):.0f}%/{m.get('频率 (GHz)'):.3f}/{'可行' if f else '不可行'}" if m else "—")
            print(f"| {rec['t']} | {rec['sample']} | {l.get('role')} | {q['Va'] / 1e3:.0f} | {q['anode_cavity_r']:.2f} | {q['cathode_r']:.1f} | {q['slot_angle']:.1f} | {q['slot_z2']:.1f} | {q['plug_angle']:.1f} | "
                  f"{l.get('expected_freq')}/{l.get('expected_eff')}/{l.get('expected_power')} | {l.get('feasible')} | "
                  f"{jk.get('predicted_frequency', float('nan')):.3f}±{jk.get('frequency_sd', float('nan')):.3f} / {jk.get('predicted_objective') or 0:.2f} / {jk.get('feasible_prob', 0):.2f} | {jk.get('rank')}/{jk.get('pool')} | {jr.get('feasible_prob', 0):.2f} | "
                  f"{fmt_truth(truth['metrics'], truth['feasible']) if truth else ''} | {fmt_truth(cst['metrics'], cst['assessed']['feasible']) if cst else ''} |")


def analyze():
    """CST 真值出来后的账：LLM 的三层命中、GP 当时的误判（按名次，不按 0.5 的可行概率）、2×2、和 BO 实际选的点比、复算。"""
    recs = {(r["t"], r["sample"]): r for r in load_all()}
    all_results = json.loads((WORK / "results.json").read_text(encoding="utf-8")) if (WORK / "results.json").exists() else []
    results = [r for r in all_results if not r.get("repeat_of")]
    repeats = [r for r in all_results if r.get("repeat_of")]
    if not results:
        print("还没有 CST 结果"); return
    order = {"yes": 3, "likely": 2, "no": 1}
    by_key = {r["key"]: r for r in results}
    rows = []
    for r in results:
        m, l, jk = r["metrics"], r["llm"], r["judge_kit"]
        eff, freq, pw = m.get("效率 (%)"), m.get("频率 (GHz)"), m.get("功率 (GW)")
        truth_feasible = bool(r["assessed"]["feasible"])
        alive = eff is not None and eff >= 2
        llm_feasible = order.get(str(l.get("feasible")).lower(), 0) >= 2
        gp_rank = jk.get("rank")
        nxt = recs[(r["t"], r["sample"])]["next_actual"]
        better = truth_feasible and ((not nxt["feasible"]) or (pw or 0) > (nxt["objective"] or 0))   # 主目标是功率
        rows.append({"key": r["key"], "t": r["t"], "tag": r["tag"], "role": l.get("role"), "alive": alive, "truth": truth_feasible,
                     "llm": llm_feasible, "gp_p": jk.get("feasible_prob"), "rank": gp_rank, "pool": jk.get("pool"),
                     "eff": eff, "freq": freq, "pw": pw, "va": r["params"]["Va"] / 1e3, "ratio": r.get("ratio_measured"),
                     "f_llm": abs((freq or 0) - float(l.get("expected_freq") or 0)) if alive else None,
                     "f_gp": abs((freq or 0) - float(jk.get("predicted_frequency") or 0)) if alive else None,
                     "p_llm": abs((pw or 0) - float(l.get("expected_power") or 0)) if truth_feasible else None,
                     "p_gp": abs((pw or 0) - float(jk.get("predicted_objective") or 0)) if truth_feasible else None,
                     "better": better, "next": nxt, "osc": str(l.get("oscillate")).lower(), "selected_label": jk.get("selected_label")})
    n = len(rows)
    alive = [k for k in rows if k["alive"]]
    feas = [k for k in rows if k["truth"]]
    infeas = [k for k in rows if not k["truth"]]
    print(f"\n## 影子评估：{n} 个 LLM 提议的 CST 真值\n")
    print("| 指标 | 数值 |")
    print("|---|---|")
    print(f"| 起振（效率 ≥ 2%） | {len(alive)}/{n} |")
    print(f"| 可行（满足全部约束） | {len(feas)}/{n} |")
    llm_yes = [k for k in rows if k["llm"]]
    print(f"| LLM 判可行（yes/likely）的提议里实测可行 | {sum(1 for k in llm_yes if k['truth'])}/{len(llm_yes)} |")
    print(f"| 实测可行的提议在 GP 候选池里的名次 | {sorted(k['rank'] for k in feas)} |")
    print(f"| 实测不可行的提议在 GP 候选池里的名次（中位） | {int(np.median([k['rank'] for k in infeas]))}（最高 {min(k['rank'] for k in infeas)}） |")
    top10 = [k for k in rows if k["rank"] <= 10]
    print(f"| GP 名次前 10 的提议里实测可行 | {sum(1 for k in top10 if k['truth'])}/{len(top10)} |")
    low = [k for k in rows if k["rank"] > 100]
    print(f"| GP 名次 100 以后的提议里实测可行 —— GP 实质否决掉的 | {sum(1 for k in low if k['truth'])}/{len(low)} |")
    print(f"| 比 BO 实际选的下一点更好（可行且主目标更高，或实际点不可行） | {sum(1 for k in rows if k['better'])}/{n} |")
    fl = [k["f_llm"] for k in alive if k["f_llm"] is not None]; fg = [k["f_gp"] for k in alive if k["f_gp"] is not None]
    print(f"| 频率误差中位（起振者）：LLM 预期 / GP 预测 | {np.median(fl):.3f} / {np.median(fg):.3f} GHz |")
    bias_l = [(k["freq"] or 0) - float(by_key[k["key"]]["llm"].get("expected_freq") or 0) for k in alive]
    print(f"| 频率偏差（实测−LLM 预期）中位 / 偏低的个数 | {np.median(bias_l):+.3f} GHz / {sum(1 for b in bias_l if b < 0)}/{len(alive)} |")
    pl = [k["p_llm"] for k in feas if k["p_llm"] is not None]; pg = [k["p_gp"] for k in feas if k["p_gp"] is not None]
    if pl:
        print(f"| 功率误差中位（可行者）：LLM 预期 / GP 预测 | {np.median(pl):.2f} / {np.median(pg):.2f} GW |")
    dead = [k for k in rows if not k["alive"]]
    dead_text = ", ".join("%.0f kV(%.2f)" % (k["va"], k["ratio"]) for k in dead)
    print(f"| 不起振的提议：电压 / 工作比 | {dead_text} |")
    print("\n按检查点：\n")
    print("| 检查点 | 提议数 | 可行 | 可行点的功率 GW | BO 实际下一点 | GP 当时选中的候选来源 |")
    print("|---|---|---|---|---|---|")
    for t in sorted({k["t"] for k in rows}):
        ks = [k for k in rows if k["t"] == t]
        f = [k for k in ks if k["truth"]]
        nxt = ks[0]["next"]
        power_text = ", ".join("%.2f" % k["pw"] for k in f) or "—"
        print(f"| 第 {t} 个点之后 | {len(ks)} | {len(f)} | {power_text} | #{nxt['index']} {'可行' if nxt['feasible'] else '不可行'} "
              f"{'' if nxt['objective'] is None else round(nxt['objective'], 2)} | {ks[0]['selected_label']} |")
    print("\n2×2（行：LLM 判可行？；列：GP 名次是否在前 10；格内：实测可行 / 总数）\n")
    print("| | GP 名次前 10 | GP 名次 10 以后 |")
    print("|---|---|---|")
    for llm_flag, name in ((True, "LLM 判可行"), (False, "LLM 判不可行")):
        cells = []
        for top in (True, False):
            cell = [k for k in rows if k["llm"] == llm_flag and (k["rank"] <= 10) == top]
            cells.append(f"{sum(1 for k in cell if k['truth'])} / {len(cell)}" if cell else "—")
        print(f"| {name} | {cells[0]} | {cells[1]} |")
    if repeats:
        print("\n## 复算\n")
        print("| 提议 | 轮次 | 效率 % | 频率 GHz | 功率 GW | 波动 | 杂模比 | 可行 |")
        print("|---|---|---|---|---|---|---|---|")
        for r in sorted(repeats, key=lambda r: r["repeat_of"]):
            for rec in (by_key.get(r["repeat_of"]), r):
                if rec is None:
                    continue
                m = rec["metrics"]
                print(f"| {r['repeat_of']} | {'复算' if rec is r else '首次'} | {m['效率 (%)']:.1f} | {m['频率 (GHz)']:.4f} | {m['功率 (GW)']:.3f} | {m['效率 (%)_fluc_rel']:.3f} | {m['频率 (GHz)_side_ratio']:.3f} | {'可行' if rec['assessed']['feasible'] else '不可行'} |")
    print("\n逐条：\n")
    print("| 提议 | 角色 | 类别 | Va kV | cav | cath | 实测 效率/频率/功率 | 工作比 | 可行 | LLM 预期 频率/功率 | GP 可行概率/频率/主目标 | 名次 | 比 BO 下一点好 | BO 实际下一点 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for k, r in zip(rows, results):
        p, l = r["params"], r["llm"]
        print(f"| {k['key']} | {k['role']} | {k['tag']} | {p['Va'] / 1e3:.0f} | {p['anode_cavity_r']:.2f} | {p['cathode_r']:.1f} | "
              f"{None if k['eff'] is None else round(k['eff'], 1)}% / {None if k['freq'] is None else round(k['freq'], 3)} / {None if k['pw'] is None else round(k['pw'], 2)} | {k['ratio']:.2f} | "
              f"{'是' if k['truth'] else '否'} | {l.get('expected_freq')} / {l.get('expected_power')} | "
              f"{k['gp_p']:.2f} / {r['judge_kit'].get('predicted_frequency'):.3f} / {r['judge_kit'].get('predicted_objective') or 0:.2f} | {k['rank']}/{k['pool']} | "
              f"{'是' if k['better'] else '否'} | #{k['next']['index']} {'可行' if k['next']['feasible'] else '不可行'} {'' if k['next']['objective'] is None else round(k['next']['objective'], 2)} |")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "report"
    if mode == "ask":
        ts = [int(a) for a in sys.argv[2:]] or CHECKPOINTS
        ask(ts)
        sys.stdout.flush()
        import os as _os
        _os._exit(0)
    elif mode == "plan":
        plan()
    elif mode == "run":
        run()
        sys.stdout.flush()
        import os as _os
        _os._exit(0)
    elif mode == "repeat":
        run(repeat_keys=sys.argv[2:])
        sys.stdout.flush()
        import os as _os
        _os._exit(0)
    elif mode == "analyze":
        analyze()
    else:
        report()


if __name__ == "__main__":
    main()
