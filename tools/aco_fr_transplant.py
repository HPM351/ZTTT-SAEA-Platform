"""换管子测试：把 12 腔的灵敏度表移植到 ACO FR（S 波段六腔 ACO），看 LLM 结合规律库能否给出可用的初始设计。

用户的主张：敏感度的方向是物理规律，换一根管子也成立；幅度会不对，但方向对就行。
检验：同样的开局提示词，一组注入 12 腔的灵敏度表（标明变量对应关系、幅度来自另一根管子），一组不注入；
      两组都给基准点的实测响应、规律库和本工程的建模历史树（与 12 腔 R2 的口径一致）。LLM 各给 4 个设计，各仿真一次。

本管的任务（用户 12-01 定）：效率优先，频率锚定在 2.45 GHz。频率带 2.45 ± 0.1 GHz（用户 12-01 放宽：原 0.02 太严），
即 2.35–2.55 GHz；带内越接近 2.45 越好（引擎选项 targetPull，只影响 BO 搜索阶段的打分，这里只用来在提示词里标注）。
效率 ≥2%、效率相对波动 ≤0.1；功率和主模只记录。
基准点：归档里起振、稳定、效率不高的一个点（BASELINE），范围沿用 4 月的任务。
管型：两组都带本工程的 CST 建模历史树（参数说明加几何构造步骤，llm_hooks.model_history_text，用户 12-01 提出）。
      参数表里优化变量给的是本次任务的基准值，不是工程文件里残留的值。
标准（运行前按归档定）：可行 = 满足全部约束；可行且效率 ≥33.5%（归档 75% 分位）为好；可行且 ≥9.9%（中位）为可用。
归档里频率落在 2.43–2.47 的稳定点效率最高只有 9.8%；放宽到 2.35–2.55 后有 2 个 ≥33.5%，最高 50.8%（2.544 GHz）。

数据与工程：任务配置来自 sim_106444；工程 F:\\cst files\\ACO for report\\ACO FR.cst，每次运行复制到 backups/probes 下再跑，不碰源工程。
流程：先调 LLM 拿到设计，再开 CST 并立即仿真；启动失败时重开工程重试一次，再失败则本组停止。
用法:
    .venv/Scripts/python.exe tools/aco_fr_transplant.py plan       # 打印两组提示词，不调 LLM 不开 CST
    .venv/Scripts/python.exe tools/aco_fr_transplant.py ask T|L [vba|summary|geom]   # 只调 LLM；管型表述用 VBA 原文、本地结构表或几何级描述，回答存到 backups/probes/aco_fr_ask_<表述>_<时间>/，并打印本地检查
    .venv/Scripts/python.exe tools/aco_fr_transplant.py run T|L <answer.json>   # 用已有的回答跑 4 次仿真
    .venv/Scripts/python.exe tools/aco_fr_transplant.py run T|L    # 调 LLM 并仿真
"""
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # 原地重设编码；新建包装会让被替换的那层关闭底层缓冲

from engine import llm_hooks  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402
from engine.cst_wrapper import run_single_simulation  # noqa: E402
from engine.llm_advisor import LLMAdvisor, extract_json  # noqa: E402
import sensitivity_reach as S  # noqa: E402
import tube_summary as TS  # noqa: E402
import tube_describe as TD  # noqa: E402
import aco_fr_local_derivation as D  # noqa: E402

ACO_TASK = "sim_106444"
OUT = ROOT / "backups" / "probes" / f"aco_fr_transplant_{time.strftime('%Y%m%d_%H%M')}"   # 每次运行一个新副本目录
LOG = ROOT / "tools" / "aco_fr_transplant.log"
GOOD, DECENT = 33.5, 9.9                        # 归档 222 个有效点的 75% 分位、中位
TOLERANCE = 0.1                                 # 用户 12-01：2.45 ± 0.1 GHz 可以接受
BAND = (2.45 - TOLERANCE, 2.45 + TOLERANCE)
PULL = {"weight": 0.5}                          # 带内靠近偏好的权重（提示词里据此标注“越接近越好”）
LLM_TIMEOUT = 600                               # 带了建模历史树，思考时间更长
LLM_MAX_TOKENS = int(os.environ.get("LLM_MAX_TOKENS", 32768))   # 推理和正文共用；提示词加长后 32k 会烧空（12-01 L 组）
REPRS = {"vba": "建模历史树 VBA 原文",
         "summary": "本地解析的结构表 + 本地推导（tools/tube_summary.py）",
         "geom": "几何级描述：空间采样、剖面图、开口判断、波段估计、部件作用 + 本地推导（tools/tube_describe.py）"}
ARMS = {"T": "移植 12 腔灵敏度表", "L": "只给规律库"}
UNITS = {"anode_cavity_r": ("mm", 1.0), "anode_cavity_angle": ("度", 1.0), "cathode_r": ("mm", 1.0),
         "slot_angle": ("度", 1.0), "slot_z2": ("mm", 1.0), "plug_angle": ("度", 1.0), "Va": ("kV", 1000.0)}
# 归档 sim_106444 第 7 代第 3 个：起振、稳定、效率不高、位置居中
BASELINE = {"Va": 206922.607421875, "cathode_r": 8.369140625, "anode_out_r": 32.5543212890625, "anode_in_r": 15.918701171875}
BASELINE_METRICS = {"eff": 6.956643823585153, "freq": 2.48, "power": 123.67266009303896, "fluc": 0.025104619074204342}


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def aco_policy():
    db = sqlite3.connect(f"file:{ROOT / 'saea_data.db'}?mode=ro", uri=True)
    cfg = json.loads(db.execute("SELECT config_json FROM tasks WHERE id=?", (ACO_TASK,)).fetchone()[0])
    db.close()
    cfg = json.loads(json.dumps(cfg))
    for p in cfg["paramsList"]:             # 基准点换成归档里那个点；范围不变
        if p["name"] in BASELINE:
            p["val"] = BASELINE[p["name"]]
    for target in cfg["targetsList"]:       # 4 月的配置是给遗传算法用的，没有按 BO 引擎的规则校验过
        if target["name"] == "频率":        # 频率锚定：目标 2.45、容差 0.1；杂模比和波动只记录不约束
            target["mode"] = "target"
            target["tolerance"] = TOLERANCE
            target["constraints"] = {"enable": True, "min": None, "max": None, "max_diff": None,
                                     "max_fluc": None, "max_side_ratio": None}
        elif target.get("mode") == "display_only":
            target["constraints"] = {"enable": False}
    cfg["algo"]["bo"] = {**(cfg["algo"].get("bo") or {}), "targetPull": PULL}
    return cfg, ColdBO(cfg)


def task_note():
    m = BASELINE_METRICS
    # 12-01 诊断后删掉了“高效区在阴极 6–6.7 mm、电压 232–250 kV”这句：它只给了两个变量，LLM 拿基准几何去补了另外两个，
    # 四个设计全落在死区。实测点要么给全参数，要么不给（见 llm_hooks 开局要求第 5–7 条）。
    lines = ["本管的任务是效率优先、频率锚定：主目标是效率，频率必须落在约束给出的带内，带内越接近 2.45 GHz 越好；"
             "功率和主模只作记录，不是约束。"
             "这根管子先前的仿真里，频率落在本带内的稳定点效率中位只有 8%；效率高的点也有，但它们的完整参数不在本次提供的信息里，"
             "不要猜它们在哪儿。",
             f"基准点实测（这根管子先前的仿真）：效率 {m['eff']:.1f}%，频率 {m['freq']:.3f} GHz，功率 {m['power']:.1f} MW，"
             f"效率相对波动 {m['fluc']:.3f}。它起振且稳定，效率偏低，频率在带内、离中心 0.03 GHz。"]
    return chr(10).join(lines)


def transplanted_table(configs):
    mb = S.baseline(configs, S.B)
    policy_b = ColdBO(configs[S.B])
    eff_grad, _ = policy_b._sensitivities(mb["records"], "效率 (%)")
    lines = ["来自另一根管子的灵敏度表（12 腔全腔提取相对论磁控管，5.8 GHz，带内基准点处的 19 点轴向实验，每个变量单独 ±10%）。"
             "幅度是那根管子的，这根管子上会不同；方向可以参考。变量对应：cathode_r 对应本管的 cathode_r；Va 对应 Va；"
             "anode_cavity_r 是那根管子的阳极腔深度（阳极内半径固定），对应本管的腔深 anode_out_r − anode_in_r；"
             "其余四个变量本管没有对应量，仅供参考。",
             f"那根管子的基准点：{mb['freq']:.3f} GHz，功率 {mb['power']:.3f} GW。",
             "| 变量 | 频率 (GHz/单位) | 功率 (GW/单位) | 效率 (%/单位) |", "|---|---|---|---|"]
    for i, n in enumerate(mb["names"]):
        unit, factor = UNITS[n]
        lines.append(f"| {n}（每 {unit}） | {mb['slopes'][S.FREQ][i] * factor:+.4g} | "
                     f"{mb['slopes'][S.POWER][i] * factor:+.4g} | {eff_grad[i] / policy_b.width[i] * factor:+.4g} |")
    return chr(10).join(lines)


def build_context(arm, configs):
    parts = [task_note()]
    if arm == "T":
        parts.append(transplanted_table(configs))
    return (chr(10) * 2).join(parts)


def tube_text(repr_name, cfg, policy):
    """管型在提示词里的表述：vba 是历史原文；summary 是本地解析的结构表加本地推导（用户 12-01 提的表述方式实验）。"""
    if repr_name == "vba":
        return llm_hooks.model_history_text(cfg["cstPath"], policy)
    base = policy.physical(policy.anchor)
    if repr_name == "geom":
        text, _model, _params = TD.describe(cfg["cstPath"], policy)
        parameters, history = TD.read_project(cfg["cstPath"])
        solids, _ = TD.build_model(history, TD.parameter_values(parameters, policy))
        copies = TS.rotate_copies(cfg["cstPath"])
        n_cav = next((c for name_, c in copies.items() if "cavity" in name_ or "slot" in name_), None)
        derived = D.derivation_text(base, 2.45, float(base.get("Bz", 0.35)), n_cav or 6)
        return text + "\n" + "\n".join(TD.roles_text(solids)) + "\n\n" + derived
    copies = TS.rotate_copies(cfg["cstPath"])
    n_cav = next((n for name, n in copies.items() if "cavity" in name or "slot" in name), None)
    return TS.tube_summary(cfg["cstPath"], policy) + "\n\n" + D.derivation_text(
        base, 2.45, float(base.get("Bz", 0.35)), n_cav or 6)


def prompt_cfg(arm, cfg, configs, policy, repr_name="vba"):
    return {"count": 4, "context": build_context(arm, configs),
            "tube": tube_text(repr_name, cfg, policy), "timeout": LLM_TIMEOUT, "maxTokens": LLM_MAX_TOKENS}


def ask_llm(prompt, arm):
    advisor = LLMAdvisor()
    answer = advisor.ask(llm_hooks.WARM_START_SYSTEM, prompt, thinking="enabled", max_tokens=LLM_MAX_TOKENS,
                         timeout=LLM_TIMEOUT, retries=1, tag=f"warm_start_aco_fr_{arm}", want_json=True)
    if not answer:
        log("LLM 调用失败或无法解析")
    return answer


def show_designs(answer, policy):
    """把 LLM 的回答按物理单位打印出来。"""
    payload = answer["json"] or {}
    for k, item in enumerate(payload.get("designs") or []):
        item = item or {}
        params = item.get("params") or {}
        values = []
        for n in policy.names:
            try:
                values.append(f"{n}={float(params[n]):.4g}")
            except (KeyError, TypeError, ValueError):
                values.append(f"{n}=?")
        log(f"  设计 {k + 1}（LLM 自评 {item.get('confidence')}）: " + " ".join(values))
        reason = str(item.get("reason") or "")
        log("    理由: " + (reason[:600] + "…" if len(reason) > 600 else reason))
    rationale = str(payload.get("rationale") or "")
    if rationale:
        log("  总体判断: " + (rationale[:800] + "…" if len(rationale) > 800 else rationale))


def verdict_of(assessed, metrics):
    eff = metrics.get("效率")
    if not assessed["feasible"]:
        return "不可行" if eff is not None and eff >= 2 else "不起振"
    return "好" if eff >= GOOD else ("可用" if eff >= DECENT else "可行但效率低")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    cfg, policy = aco_policy()
    configs = S.load_configs()
    repr_name = "vba"                               # 管型的表述方式：vba 原文，或 summary（本地解析的结构表加本地推导）
    if mode == "plan" and len(sys.argv) > 2 and sys.argv[2] in REPRS:
        repr_name = sys.argv[2]
    if mode == "plan":
        for arm in ARMS:
            prompt = llm_hooks.warm_start_prompt(policy, prompt_cfg(arm, cfg, configs, policy, repr_name))
            print(f"==================== 组 {arm}（{ARMS[arm]}）提示词，管型表述 {REPRS[repr_name]}，{len(prompt)} 字符 ====================")
            print(prompt)
        print("\n策略对象：目标", policy.objective, "| 变量", policy.names,
              "| 约束", [(b.metric, b.low, b.high) for b in policy.limits])
        return
    if mode not in {"ask", "run"} or len(sys.argv) < 3 or sys.argv[2] not in ARMS:
        sys.exit(__doc__)
    arm = sys.argv[2]
    if mode == "ask" and len(sys.argv) > 3:
        if sys.argv[3] not in REPRS:
            sys.exit(__doc__)
        repr_name = sys.argv[3]
    reuse = Path(sys.argv[3]) if mode == "run" and len(sys.argv) > 3 else None   # 可选：复用 ask 存下的回答
    prompt = llm_hooks.warm_start_prompt(policy, prompt_cfg(arm, cfg, configs, policy, repr_name))
    if mode == "ask":                      # 只调 LLM，不开 CST
        out = ROOT / "backups" / "probes" / f"aco_fr_ask_{repr_name}_{time.strftime('%Y%m%d_%H%M%S')}"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"prompt_{arm}.txt").write_text(prompt, encoding="utf-8")
        log(f"组 {arm}（{ARMS[arm]}）：只调 LLM，管型表述 {REPRS[repr_name]}，提示词 {len(prompt)} 字符")
        answer = ask_llm(prompt, arm)
        if not answer:
            return
        saved = out / f"answer_{arm}.json"
        saved.write_text(answer["text"], encoding="utf-8")
        log(f"LLM 调用 {answer['meta']['latency_s']} s（模型 {answer['meta']['model']}），回答存在 {saved}")
        reasoning = answer.get("reasoning") or ""
        if reasoning:                     # 思考模式的推理过程（用户 12-01：拿回来分析迁移为什么出问题）
            (out / f"reasoning_{arm}.txt").write_text(reasoning, encoding="utf-8")
            log(f"思考过程 {len(reasoning)} 字符，用量 {answer['meta'].get('usage')}，存在 {out / f'reasoning_{arm}.txt'}")
        show_designs(answer, policy)
        points = llm_hooks.parse_warm_designs(policy, answer["json"])
        log(f"校验通过的设计 {len(points)} 个")
        # 本地检查：推导量和已知点里的最近邻居（只打印，不替 LLM 做决定）
        known = D.known_points()
        log(f"已知点 {len(known)} 个（归档 + 换管子脚本各轮结果）；每个设计的本地检查：")
        for k, x in enumerate(points):
            params = policy.physical(x)
            log(D.check_text(f"设计 {k + 1}", params, known))
        return

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"prompt_{arm}.txt").write_text(prompt, encoding="utf-8")
    log(f"组 {arm}（{ARMS[arm]}）开始")
    if reuse is not None:
        text = reuse.read_text(encoding="utf-8")
        answer = {"text": text, "json": extract_json(text), "meta": {"latency_s": 0.0, "model": f"复用 {reuse.name}"}}
        log(f"复用 {reuse} 里的 LLM 回答")
    else:
        answer = ask_llm(prompt, arm)
        if not answer:
            return
        (OUT / f"answer_{arm}.json").write_text(answer["text"], encoding="utf-8")
    designs = (answer["json"] or {}).get("designs") or []
    points = llm_hooks.parse_warm_designs(policy, answer["json"])
    log(f"LLM 调用 {answer['meta']['latency_s']} s，{len(points)} 个设计通过校验（模型 {answer['meta']['model']}）")

    # 先拿到设计再开 CST：工程打开后要马上启动求解器（打开后闲置几分钟再启动，三次里失败两次）
    from cst.interface import DesignEnvironment
    source = Path(cfg["cstPath"])
    work = OUT / source.name
    if not work.exists():
        shutil.copy2(source, work)
    run_cfg = {**cfg["env"], "task_id": f"aco_fr_{arm}", "jobName": f"aco_fr_{arm}", "requireFreshResults": True}
    holder = {}

    def open_project():
        env = DesignEnvironment.new()
        holder["env"] = env            # 先记下再打开：打开失败时也能在 finally 里关掉
        env.set_quiet_mode(True)
        holder["project"] = env.open_project(str(work))

    def close_project():
        project = holder.get("project")
        if project is not None:               # 失败的启动会让前端停在“求解器运行中”，不先中止工程关不掉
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
        lock = work.with_suffix("") / "Model.lok"   # 等 CST 真正释放工程（否则重开会报“已在另一个实例中打开”）
        waited = 0.0
        while lock.exists() and waited < 90.0:
            time.sleep(3.0)
            waited += 3.0
        return waited

    def failed_start(raw):
        return "error" in raw and ("could not be started" in raw["error"] or "未进入求解状态" in raw["error"])

    results = []
    try:
        open_project()
        for k, x in enumerate(points):
            physical = policy.physical(x)
            parameters = {**policy.fixed, **{n: physical[n] for n in policy.names}}
            raw, seconds = None, 0.0
            for attempt in (1, 2):
                t0 = time.time()
                raw = run_single_simulation(holder["project"], parameters, list(policy.targets.values()), run_cfg, str(work), holder["env"])
                seconds += time.time() - t0
                if not failed_start(raw):
                    break
                if attempt == 1:          # 启动失败：重开一次工程再试同一个设计
                    waited = close_project()
                    log(f"  设计 {k + 1} 求解器没能启动，关闭工程（等锁释放 {waited:.0f} s）后重开重试一次")
                    open_project()
            assessed = policy.assess(raw)
            metrics = {key: v for key, v in raw.items() if not key.endswith("_curve")}
            item = {"arm": arm, "design": k + 1, "x": x, "parameters": parameters, "seconds": round(seconds, 1),
                    "llm_confidence": designs[k].get("confidence") if k < len(designs) else None,
                    "llm_reason": designs[k].get("reason") if k < len(designs) else None,
                    "assessed": assessed, "metrics": metrics}
            results.append(item)
            with open(OUT / f"result_{arm}.json", "w", encoding="utf-8") as handle:
                json.dump(results, handle, ensure_ascii=False, indent=1)
            eff = metrics.get("效率")
            log(f"  设计 {k + 1}（LLM 自评 {item['llm_confidence']}）: " + " ".join(f"{n}={parameters[n]:.4g}" for n in policy.names))
            log(f"    实测: 效率 {None if eff is None else round(eff, 2)}%，频率 {metrics.get('频率')} GHz，功率 {metrics.get('功率')}，"
                f"效率波动 {metrics.get('效率_fluc_rel')}，杂模比 {metrics.get('频率_side_ratio')}，判为 {verdict_of(assessed, metrics)}，"
                f"{seconds:.0f} s" + (f"，错误 {raw['error']}" if "error" in raw else ""))
            if failed_start(raw):
                log("重试后求解器仍没能启动，本组停止")
                break
    finally:
        close_project()
    good = sum(1 for r in results if verdict_of(r["assessed"], r["metrics"]) == "好")
    decent = sum(1 for r in results if verdict_of(r["assessed"], r["metrics"]) in ("好", "可用"))
    feasible = sum(1 for r in results if r["assessed"]["feasible"])
    log(f"组 {arm} 结束：{len(results)} 个设计，可行 {feasible} 个，效率 ≥{GOOD}% 的 {good} 个，≥{DECENT}% 的 {decent} 个，结果在 {OUT}")
    if reuse is not None or designs:
        # cst.interface 的后台线程会让解释器在 main 返回后不退出（12-01 一个跑完的 L 组进程挂了三个多小时）；
        # 结果此时已全部落盘，直接退出进程
        sys.stdout.flush()
        os._exit(0)


if __name__ == "__main__":
    main()
