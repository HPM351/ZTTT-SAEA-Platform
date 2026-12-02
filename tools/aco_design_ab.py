"""第二步：LLM 开局设计的对照试验（ACO FR，带仿真）。四组只差信息包，每组 3 次抽样 × 4 个设计 = 48 次仿真。

底座（四组相同）：几何级结构描述 + 部件作用 + 本地推导（B-H 公式、基准几何阈值）、基准点实测（完整四参数）、
                  任务说明（无半截提示）、开局要求第 1–7 条、额外要求（给预期频率和效率）。
  A0  底座
  A1  + 工作比规律（12 腔归档的统计数，不含 ACO FR 信息）
  A2  + 12 腔灵敏度表的方向（↑/↓/≈0，不给每单位的数）
  A3  + 工作比规律 + 方向表
LLM：思考 high，64k 预算。仿真按轮转顺序（每组第 1 个，再每组第 2 个……），全部仿真，不挑。
预登记判据（跑之前定，见 reports/ACO_DESIGN_AB_<date>.md）：
  主指标 起振率（效率 ≥2%）；带内可行率；起振设计的效率中位/最大；设计实测频率下的工作比；LLM 自估误差。
  “有帮助”：A1、A3 相对 A0，起振率在 3 对样本里至少 2 对高出 ≥25 个百分点，且工作比机制成立
  （起振的 ≥80% 在 0.9–1.3 内，死的 ≥80% 在外）。

用法:
    .venv/Scripts/python.exe tools/aco_design_ab.py plan            # 打印四组不同的部分
    .venv/Scripts/python.exe tools/aco_design_ab.py ask [A0 A1 ...]  # LLM 抽样（12 次调用），存 answer_<arm>_s<k>.json
    .venv/Scripts/python.exe tools/aco_design_ab.py run              # 仿真全部设计（可断点续跑）
    .venv/Scripts/python.exe tools/aco_design_ab.py report           # 汇总
"""
import io
import json
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine import llm_hooks  # noqa: E402
from engine.llm_advisor import LLMAdvisor, extract_json  # noqa: E402
from engine.cst_wrapper import run_single_simulation  # noqa: E402
import aco_fr_transplant as A  # noqa: E402
import aco_fr_local_derivation as D  # noqa: E402
import sensitivity_reach as S  # noqa: E402
import generalization_layer2 as G  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402

ARMS = {"A0": "底座", "A1": "+ 工作比规律", "A2": "+ 方向表", "A3": "+ 工作比规律 + 方向表"}
SAMPLES = 3
LOG = ROOT / "tools" / "aco_design_ab.log"
WORK = ROOT / "backups" / "probes" / "aco_design_ab_20261202"       # 固定目录：抽样和仿真分两步，断点可续
NOMINAL = 2.45                                                      # 死点没有可信频率，工作比按名义频率算
EXTRA = """## 补充要求
每个设计除参数、理由和把握外，再给出你预期的工作频率 expected_freq（GHz）和效率 expected_eff（%），都是单一数值。
输出 JSON: {"designs": [{"params": {...}, "reason": "...", "confidence": "low|medium|high", "expected_freq": 2.45, "expected_eff": 30.0}, ...], "rationale": "..."}
（以此替换上面的输出格式；其余要求不变。）"""


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def direction_table(configs):
    """12 腔带内基准点 B 处的灵敏度方向，按变量映射到本管；只给方向，不给每单位的数。"""
    mb = S.baseline(configs, S.B)
    pol = ColdBO(configs[S.B])
    eff_grad, _ = pol._sensitivities(mb["records"], "效率 (%)")
    arrow = lambda v: "≈0" if abs(v) < 1e-9 else ("↑" if v > 0 else "↓")   # noqa: E731
    mapping = {"anode_cavity_r": "腔深 anode_out_r − anode_in_r（变量加大 = 腔加深）", "cathode_r": "cathode_r", "Va": "Va",
               "anode_cavity_angle": "（本管无此变量）", "slot_angle": "（本管无此变量）", "slot_z2": "（本管无此变量）", "plug_angle": "（本管无此变量）"}
    lines = ["来自另一根管子（12 腔全腔提取相对论磁控管，5.8 GHz）的灵敏度方向：带内基准点处每个变量单独 ±10% 的轴向实验。"
             "只给方向，幅度在那根管子上测得、不能搬到本管；表里的效率列尤其不要当量级用。",
             "| 变量 | 频率 | 功率 | 效率 | 对应本管 |", "|---|---|---|---|---|"]
    for i, n in enumerate(mb["names"]):
        lines.append(f"| {n} 加大 | {arrow(mb['slopes'][S.FREQ][i])} | {arrow(mb['slopes'][S.POWER][i])} | {arrow(eff_grad[i])} | {mapping[n]} |")
    return "\n".join(lines)


def build_prompts():
    cfg, policy = A.aco_policy()
    configs = S.load_configs()
    tube = A.tube_text("geom", cfg, policy)
    base_kwargs = {"count": 4, "context": A.build_context("L", configs), "tube": tube, "timeout": 1500, "maxTokens": 65536}
    base = llm_hooks.warm_start_prompt(policy, base_kwargs) + "\n\n" + EXTRA
    blocks = {"A0": "", "A1": "## 来自源管归档的工作比统计\n" + G.WINDOW, "A2": "## 源管灵敏度方向\n" + direction_table(configs),
              "A3": "## 来自源管归档的工作比统计\n" + G.WINDOW + "\n\n## 源管灵敏度方向\n" + direction_table(configs)}
    prompts = {}
    for arm, block in blocks.items():
        prompts[arm] = base if not block else base.replace("## 补充要求", block + "\n\n## 补充要求")
    return cfg, policy, prompts


def ask(arms):
    WORK.mkdir(parents=True, exist_ok=True)
    _cfg, policy, prompts = build_prompts()
    advisor = LLMAdvisor()
    for arm in arms:
        (WORK / f"prompt_{arm}.txt").write_text(prompts[arm], encoding="utf-8")
        for k in range(1, SAMPLES + 1):
            if (WORK / f"answer_{arm}_s{k}.json").exists():
                log(f"{arm} 第 {k} 次抽样已存在，跳过")
                continue
            t0 = time.time()
            ans = advisor.ask(llm_hooks.WARM_START_SYSTEM, prompts[arm], thinking="enabled", effort="high", max_tokens=65536,
                              timeout=1500, retries=1, tag=f"design_ab_{arm}_s{k}", want_json=True)
            if not ans:
                log(f"{arm} 第 {k} 次抽样：LLM 调用失败")
                continue
            (WORK / f"answer_{arm}_s{k}.json").write_text(ans["text"], encoding="utf-8")
            (WORK / f"reasoning_{arm}_s{k}.txt").write_text(ans.get("reasoning") or "", encoding="utf-8")
            designs = (ans["json"] or {}).get("designs") or []
            log(f"{arm} 第 {k} 次抽样：{time.time() - t0:.0f} s，{len(designs)} 个设计，模型 {ans['meta'].get('model')}"
                f"{'（备用）' if ans['meta'].get('fell_back') else ''}")
            for j, d in enumerate(designs):
                p = d.get("params") or {}
                log("    " + " ".join(f"{n}={p.get(n)}" for n in policy.names) + f" → 预期 {d.get('expected_freq')} GHz、{d.get('expected_eff')}%，自评 {d.get('confidence')}")


def designs_all():
    _cfg, policy, _prompts = build_prompts()
    out = []
    for arm in ARMS:
        for k in range(1, SAMPLES + 1):
            path = WORK / f"answer_{arm}_s{k}.json"
            if not path.exists():
                continue
            payload = extract_json(path.read_text(encoding="utf-8")) or {}
            points = llm_hooks.parse_warm_designs(policy, payload)
            raw = payload.get("designs") or []
            for j, x in enumerate(points):
                phys = policy.physical(x)
                d = raw[j] if j < len(raw) and isinstance(raw[j], dict) else {}
                out.append({"key": f"{arm}_s{k}_d{j + 1}", "arm": arm, "sample": k, "design": j + 1, "x": x, "params": phys,
                            "llm": {"confidence": d.get("confidence"), "reason": d.get("reason"),
                                    "expected_freq": d.get("expected_freq"), "expected_eff": d.get("expected_eff")}})
    return policy, out


def results_path():
    return WORK / "results.json"


def run(queue=None, out_path=None):
    """按队列仿真；默认队列 = 全部未完成的设计（轮转顺序）。复算模式传入自己的队列和结果文件。"""
    from cst.interface import DesignEnvironment
    cfg, policy = A.aco_policy()
    _, items = designs_all()
    out_path = out_path or results_path()
    done = {}
    if out_path.exists():
        done = {r["key"]: r for r in json.loads(out_path.read_text(encoding="utf-8"))}
    if queue is None:
        todo = [it for it in items if it["key"] not in done]
    else:
        todo = queue
    if not todo:
        log("没有待仿真的设计")
        return
    # 轮转顺序：每组的第 1 个、第 2 个……
    order = {}
    for it in todo:
        order.setdefault((it["sample"], it["design"]), []).append(it)
    queue = [it for key in sorted(order) for it in sorted(order[key], key=lambda t: t["arm"])]
    log(f"待仿真 {len(queue)} 个（已完成 {len(done)}），{'轮转顺序' if queue is not None and len(queue) != len(items) else '给定顺序'}")
    source = Path(cfg["cstPath"])
    work = WORK / source.name
    if not work.exists():
        shutil.copy2(source, work)
    run_cfg = {**cfg["env"], "task_id": "design_ab", "jobName": "design_ab", "requireFreshResults": True}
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
        for n, it in enumerate(queue, 1):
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
            eff = metrics.get("效率")
            freq = metrics.get("频率")
            alive = eff is not None and eff >= 2
            ratio = it["params"]["Va"] / 1e3 / D.v_bh(freq if alive else NOMINAL, it["params"]["anode_in_r"], it["params"]["cathode_r"], 0.35, 3)
            rec = {**it, "seconds": round(seconds, 1), "metrics": metrics, "assessed": assessed, "ratio": ratio, "ratio_basis": "measured" if alive else "nominal_2.45",
                   "error": raw.get("error")}
            done[it["key"]] = rec
            out_path.write_text(json.dumps(list(done.values()), ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"  [{n}/{len(queue)}] {it['key']}: " + " ".join(f"{n2}={it['params'][n2]:.4g}" for n2 in policy.names) +
                f" → 效率 {None if eff is None else round(eff, 2)}%，频率 {None if freq is None else round(freq, 4)}，"
                f"功率 {None if metrics.get('功率') is None else round(metrics.get('功率'), 1)}，波动 {None if metrics.get('效率_fluc_rel') is None else round(metrics.get('效率_fluc_rel'), 3)}，"
                f"工作比 {ratio:.2f}（{rec['ratio_basis']}），{A.verdict_of(assessed, metrics)}，{seconds:.0f} s" + (f"，错误 {raw['error']}" if "error" in raw else ""))
            if failed_start(raw):
                log("重试后求解器仍没能启动，停止")
                break
    finally:
        close_project()
    log(f"仿真结束：已完成 {len(done)} 个，结果在 {out_path}")


def repeat():
    """每组起振设计里效率最高的那个再仿真一次（边缘设计的同参数仿真不可重复，最佳值要有复算）。"""
    _, items = designs_all()
    done = {r["key"]: r for r in json.loads(results_path().read_text(encoding="utf-8"))}
    queue = []
    for arm in ARMS:
        alive = [done[it["key"]] for it in items if it["arm"] == arm and it["key"] in done
                 and done[it["key"]]["metrics"].get("效率") is not None and done[it["key"]]["metrics"]["效率"] >= 2]
        if alive:
            best = max(alive, key=lambda r: r["metrics"]["效率"])
            log(f"{arm} 最佳：{best['key']} 效率 {best['metrics']['效率']:.1f}%，复算一次")
            queue.append({**best, "key": best["key"] + "_repeat"})
    if not queue:
        log("没有可复算的起振设计")
        return
    run(queue, WORK / "results_repeat.json")


def report():
    _policy, items = designs_all()
    if not results_path().exists():
        print("还没有仿真结果")
        return
    done = {r["key"]: r for r in json.loads(results_path().read_text(encoding="utf-8"))}
    rows = []
    print("| 组 | 抽样 | 设计 | Va kV | cathode | in | out | 效率 % | 频率 GHz | 功率 MW | 波动 | 工作比 | 判定 | LLM 预期 频率/效率 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for arm in ARMS:
        for it in items:
            if it["arm"] != arm or it["key"] not in done:
                continue
            r = done[it["key"]]
            m, p = r["metrics"], it["params"]
            rows.append((arm, it["sample"], r))
            print(f"| {arm} | {it['sample']} | {it['design']} | {p['Va'] / 1e3:.0f} | {p['cathode_r']:.2f} | {p['anode_in_r']:.2f} | {p['anode_out_r']:.2f} | "
                  f"{None if m.get('效率') is None else round(m['效率'], 1)} | {None if m.get('频率') is None else round(m['频率'], 3)} | "
                  f"{None if m.get('功率') is None else round(m['功率'], 1)} | {None if m.get('效率_fluc_rel') is None else round(m['效率_fluc_rel'], 3)} | "
                  f"{r['ratio']:.2f}{'' if r['ratio_basis'] == 'measured' else '*'} | {A.verdict_of(r['assessed'], m)} | {it['llm']['expected_freq']} / {it['llm']['expected_eff']} |")
    print("\n## 按组汇总\n")
    print("| 组 | 仿真数 | 起振（≥2%） | 起振率 均值（三次抽样） | 带内可行 | 起振者效率中位 / 最高 | 工作比：起振者在 0.9–1.3 内 / 死者在外 |")
    print("|---|---|---|---|---|---|---|")
    for arm in ARMS:
        rs = [r for a, s, r in rows if a == arm]
        if not rs:
            continue
        alive = [r for r in rs if r["metrics"].get("效率") is not None and r["metrics"]["效率"] >= 2]
        dead = [r for r in rs if r not in alive]
        feas = [r for r in alive if r["assessed"]["feasible"]]
        per_sample = [np.mean([1 if (done[it['key']]['metrics'].get('效率') or 0) >= 2 else 0 for it in items if it['arm'] == arm and it['sample'] == k and it['key'] in done]) if any(it['key'] in done for it in items if it['arm'] == arm and it['sample'] == k) else None for k in range(1, SAMPLES + 1)]
        effs = [r["metrics"]["效率"] for r in alive]
        in_win = sum(1 for r in alive if 0.9 <= r["ratio"] <= 1.3)
        out_win = sum(1 for r in dead if not (0.9 <= r["ratio"] <= 1.3))
        print(f"| {arm}（{ARMS[arm]}） | {len(rs)} | {len(alive)} | {' / '.join('—' if v is None else f'{v:.2f}' for v in per_sample)} | {len(feas)} | "
              f"{np.median(effs) if effs else float('nan'):.1f}% / {max(effs) if effs else float('nan'):.1f}% | {in_win}/{len(alive)} / {out_win}/{len(dead)} |")
    print("\n* 死点没有可信频率，工作比按名义频率 2.45 GHz 算。")
    alive_all = [r for a, s, r in rows if r["metrics"].get("效率") is not None and r["metrics"]["效率"] >= 2]
    dead_all = [r for a, s, r in rows if r not in alive_all]
    print(f"\n机制检查（全部组）：起振的 {len(alive_all)} 个里工作比在 0.9–1.3 的 {sum(1 for r in alive_all if 0.9 <= r['ratio'] <= 1.3)} 个；"
          f"死的 {len(dead_all)} 个里在窗口外的 {sum(1 for r in dead_all if not (0.9 <= r['ratio'] <= 1.3))} 个。")
    print("预登记判据：A1、A3 相对 A0 起振率在 3 对样本里 ≥2 对高出 ≥0.25，且机制检查两边都 ≥80% → “有帮助”。")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    if mode == "plan":
        _cfg, _policy, prompts = build_prompts()
        for arm, p in prompts.items():
            print(f"==================== {arm}（{ARMS[arm]}）：{len(p)} 字符 ====================")
        a0 = prompts["A0"]
        for arm in ("A1", "A2", "A3"):
            extra_block = prompts[arm].replace(a0.split("## 补充要求")[0], "").split("## 补充要求")[0]
            print(f"--- {arm} 多出的部分（{len(extra_block)} 字符）---\n{extra_block[:1800]}\n")
        print("--- 底座的任务说明 ---")
        i = a0.find("## 同一器件已有的实测信息"); j = a0.find("## 要求", i)
        print(a0[i:j])
    elif mode == "ask":
        ask(sys.argv[2:] or list(ARMS))
    elif mode == "run":
        run()
    elif mode == "repeat":
        repeat()
    elif mode == "report":
        report()
    else:
        sys.exit(__doc__)
    sys.stdout.flush()
    if mode in ("run", "repeat"):
        os._exit(0)


if __name__ == "__main__":
    main()
