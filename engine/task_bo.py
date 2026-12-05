"""Run a cold BO task against a private CST project and commit each real attempt."""

import asyncio
import json
import logging
from pathlib import Path
import shutil
from time import monotonic

import numpy as np

from database import Checkpoint, Generation, Individual, SessionLocal, Task, Waveform
from . import llm_hooks, lawlib, tube_describe
from .bo_cold import ColdBO, number
from .cst_wrapper import run_single_simulation
from .llm_advisor import LLMAdvisor

try:
    from .optimization_agent import run_agent, get_agent
    _AGENT_AVAILABLE = get_agent()[0] is not None
except ImportError:
    _AGENT_AVAILABLE = False


logger = logging.getLogger(__name__)
ARCHIVE_ROOT = Path(__file__).resolve().parents[1] / "backups" / "bo_runs"
PHASES = {"baseline": "基准", "sensitivity": "敏感度分析", "search": "BO 选点", "confirmation": "复核"}
STATUSES = {"feasible": "达标", "infeasible": "未达标", "unavailable": "指标缺失",
            "solve_error": "求解失败", "interrupted": "中断"}


def _write_checkpoint(db, task_id, policy, state):
    step = len(state["records"])
    kind = policy.config["algo"]["type"]
    row = db.get(Checkpoint, task_id)
    if row is None:
        row = Checkpoint(task_id=task_id, algo_type=kind)
        db.add(row)
    row.gen = step
    # The shared resume route reads the same envelope for the other optimizers.
    row.state_json = {"algo_type": kind, "gen": step, "Chrom": [], "FitnV": [], "cache": [], "bo_state": state}


def _load_state(task_id, policy):
    with SessionLocal() as db:
        row = db.get(Checkpoint, task_id)
        if row is not None:
            return row.state_json["bo_state"]
        state = policy.new_state()
        _write_checkpoint(db, task_id, policy, state)
        db.commit()
        return state


def _persist_proposal(task_id, policy, state):
    with SessionLocal.begin() as db:
        _write_checkpoint(db, task_id, policy, state)


def _curve_data(raw):
    return {name: {axis: [number(value) for value in curve[axis]] for axis in ("x", "y")}
            for name, curve in raw.items() if name.endswith("_curve") and isinstance(curve, dict)
            and curve.get("x") and curve.get("y")}


def _record_attempt(task_id, policy, state, proposal, raw, seconds, status=None):
    observed = policy.observe(state, proposal, raw, seconds, status)
    if proposal["phase"] != "confirmation":
        try:
            policy.score_predictors(state)
        except (ValueError, ArithmeticError, RuntimeError):
            logger.exception("[%s] Predictor scoring failed, resetting error window", task_id)
            state["predictor_errors"] = []
    training = None
    if proposal["phase"] != "confirmation":
        try:
            training = policy.train_online(state)
        except (ValueError, ArithmeticError, RuntimeError) as exc:
            logger.exception("[%s] Online training failed, falling back to GP", task_id)
            state["network"] = None
            training = {"status": f"训练失败，继续使用 GP（{type(exc).__name__}）"}
    if training:
        state["last_training"] = training
        observed["training"] = training

    index = observed["index"]
    best = policy.best(state["records"])
    best_metrics = best["metrics"] if best else {}
    parameters = policy.physical(proposal["x"])
    score = policy.sign * observed["objective"] if observed["feasible"] else None
    curves = _curve_data(raw)
    metrics = {**observed["metrics"], "_bo": {
        "phase": observed["phase"], "label": observed["label"], "status": observed["status"],
        "error": observed["error"], "seconds": observed["seconds"], "constraints": observed["constraints"],
        "strategy": observed.get("strategy"), "model": observed.get("model"),
        "feasibility": observed.get("feasibility"), "prediction": observed.get("prediction"),
    }}
    if "selection_audit" in observed:
        metrics["_bo"]["selection_audit"] = observed["selection_audit"]
    if observed.get("quota"):
        metrics["_bo"]["quota"] = observed["quota"]
    if observed.get("band"):
        # 进带模块的步（拉进带 / 救活）：记下从哪个点出发、改了什么，事后对账用
        metrics["_bo"]["band"] = observed["band"]
    with SessionLocal.begin() as db:
        individual = Individual(task_id=task_id, gen_index=index, ind_index=1, params_json=parameters,
                                score=score, metrics_json=metrics, is_valid=observed["feasible"])
        db.add(individual)
        if curves:
            db.flush()
            db.add(Waveform(individual_id=individual.id, task_id=task_id, gen_index=index,
                            ind_index=1, waves_json=curves))
        db.add(Generation(task_id=task_id, gen_index=index, best_metrics_json=best_metrics,
                          best_score=policy.sign * best["objective"] if best else None))
        _write_checkpoint(db, task_id, policy, state)

    result_label = STATUSES[observed["status"]]
    if proposal["phase"] in {"baseline", "sensitivity"} and observed["status"] in {"feasible", "infeasible"}:
        result_label = "已采样"
    telemetry = {"阶段": PHASES[proposal["phase"]], "结果": result_label,
                 "仿真耗时 (s)": round(seconds, 1), "信赖域半径": state["radius"]}
    if proposal["phase"] == "search":
        telemetry.update({"选点策略": proposal["strategy"], "选点模型": proposal["model"],
                          "候选来源": proposal["label"],
                          "估计可行概率": None if proposal.get("feasibility") is None else round(proposal["feasibility"], 4),
                          "约束 EI": round(proposal["acquisition"], 6) if proposal.get("strategy") == "cEI" else "—"})
        if proposal.get("band"):
            # 进带模块的步：不经采集函数裁决，也不计信赖域。记下从谁出发、改了什么
            step = proposal["band"]
            what = (f"把 {step['variable']} 改到 {step['position']:g}" if step["kind"] == "pullIn"
                    else f"阴极 {step['cathode_r']:g} mm、电压 {step['Va'] / 1e3:g} kV")
            telemetry["进带"] = f"从 #{step['from']} 出发，{what}"
        audit = observed.get("selection_audit") or {}
        if audit.get("tilt"):
            tilt = audit["tilt"]
            telemetry["温和倾斜"] = (f"{tilt['side']}：翻了 {tilt['flipped']} 个覆盖点，反方向一侧 {tilt['wrong_before']} → "
                                     f"{tilt['wrong_after']}（相关：{'、'.join(tilt['relevant'])}）")
        if "anchored_candidates" in audit:
            used = (audit.get("selected_choice") or {}).get("anchored")
            telemetry["锚定预测"] = (f"池内 {audit['anchored_candidates']} 个候选有锚；"
                                     f"选中的点{'用了' if used else '没用'}锚定预测")
        if proposal["strategy"] == "名额":
            # 名额点：不经采集函数裁决。裁判记录 = GP 当时对它的看法（可行概率、名次）和它本来会选谁
            quota = proposal.get("quota") or {}
            judge = (proposal.get("selection_audit") or {}).get("gp_judge") or {}
            role = f" · {quota['role']}" if quota.get("role") else ""
            telemetry.update({"名额": f"第 {quota.get('ordinal')} 个 · {quota.get('proposer')}{role}",
                              "GP 裁判 可行概率": judge.get("feasible_prob"),
                              "GP 裁判 名次/池": f"{judge.get('rank')}/{judge.get('pool')}" if judge.get("rank") else None,
                              "GP 本来会选": judge.get("selected_label")})
            if proposal["label"].startswith("名额·LLM") and quota.get("item"):
                item = quota["item"]
                telemetry["LLM 预期 频率/效率/功率"] = (item.get("expected_freq"), item.get("expected_eff"), item.get("expected_power"))
        if proposal.get("challenger"):
            # 挑战者会话：以被挡的高功率点为中心，找可行且主目标不低于它的点
            session = proposal["challenger"]
            telemetry["挑战者"] = (f"以 #{session['index']}（主目标读数 {session['objective']:.4g}）为中心，"
                                 f"第 {policy.CHALLENGER['steps'] - session['left'] + 1}/{policy.CHALLENGER['steps']} 步")
        if proposal.get("ensemble_weight") is not None:
            errors = state.get("predictor_errors") or []
            telemetry["混合权重(ANN+GP)"] = proposal["ensemble_weight"]
            if errors:
                telemetry["近5点误差 GP/混合"] = (round(float(np.mean([e["gp"] for e in errors])), 4),
                                              round(float(np.mean([e["hybrid"] for e in errors])), 4))
    if policy.online:
        online = state.get("last_training") or {"status": "等待积累有效实算样本"}
        telemetry["在线学习"] = online["status"]
        if "gp_mae" in online:
            telemetry.update({"验证 GP MAE": round(online["gp_mae"], 6),
                              "验证 ANN+GP MAE": round(online["hybrid_mae"], 6), "训练触发样本数": online["samples"]})
    return {
        "type": "progress", "gen": index, "total_gen": policy.max_calls,
        "best_metrics": best_metrics, "telemetry": telemetry,
        "message": f"第 {index} 点 · {PHASES[proposal['phase']]} · {result_label}",
        "batch_logs": [{"No": 1, "Score": score, "metrics": metrics, "params": parameters}],
        "waves_dict": {"1": {**curves, "params": parameters}} if curves else {},
    }


def _start_failure(message):
    """求解器没能启动的几种表现（前端假运行态，重开工程能恢复），区别于求解本身失败。"""
    text = str(message or "")
    return any(s in text for s in ("could not be started", "already running", "未进入求解状态", "拒绝写入参数"))


def prepare_warm_start(policy, work, warm_cfg, task_id):
    """开局提示词里不依赖本次仿真的部分：归档轴向实验表、管型节（含工作比窗口）、方向表、基准点实测。
    只改 warm_cfg，返回归档轴向实验表（没有则 None）。任何一步失败都只是少一块，不阻塞任务。

    先验来源由 warm_cfg 声明（默认都可以用本管归档）：
      archive: False          不碰本管归档：不给归档回归方向表，不查归档里的基准点实测
      windowTubes: [键, ...]  工作比窗口只取这几根别的管子的跨管统计，不读归档；
                              archive 为 False 又没给这个时不带工作比窗口
      afterBaseline: True     基准点仿真之后再调 LLM，基准点实测取本次运行的第 1 个点（这里不查归档）
    """
    from . import archived_slopes, tube_archive
    archive_off = warm_cfg.get("archive", True) is False
    archived = None
    if warm_cfg.get("sensitivitiesFrom"):
        # 三件套之“耦合敏感度”：混合开局没有轴向扰动点，把同一根管子先前任务的轴向斜率交给策略对象，
        # 核先验、方向候选、运行中的 LLM 提示词由此拿到敏感度（读不到就按没有处理）
        try:
            archived = archived_slopes.load_archived_slopes(warm_cfg["sensitivitiesFrom"], policy)
            policy.archived_slopes = archived["slopes"]
            logger.info("[%s] 归档轴向斜率来自 %s：%s%s", task_id, archived["task"],
                        {m: len(t) for m, t in archived["slopes"].items()},
                        f"（固定参数不同 {archived['fixed_diff']}）" if archived.get("fixed_diff") else "")
        except Exception:  # noqa: BLE001 降级：读不到归档斜率不阻塞任务
            logger.exception("[%s] 归档轴向斜率读取失败，跳过", task_id)
    info = {}
    try:
        if warm_cfg.get("structure") == "geometry":
            # 三件套之“知识”：几何级结构描述 + 部件作用 + B-H 阈值推导和 σ 范围
            tube = tube_describe.tube_section(work, policy)
            _text, _model, info = tube_describe.describe(work, policy)
            try:
                # 工作比窗口：按本管归档统计（不够 100 点给跨管统计）。三根管上都成立的规律，
                # 不再经过按变量名匹配的规律库（阴极固定的管子载入不了 L008）
                if archive_off and not warm_cfg.get("windowTubes"):
                    window = None       # 先验来源 = 无、又没指定别的管子：不带
                else:
                    window = tube_archive.working_ratio_window_text(policy, work, info, tubes=warm_cfg.get("windowTubes"))
            except Exception:  # noqa: BLE001
                logger.exception("[%s] 工作比窗口生成失败，管型节不带它", task_id)
                window = None
            warm_cfg["tube"] = tube + (f"\n\n{window}" if window else "")
            if info.get("r_tip") and info.get("n"):
                # 优化过程中的提示词（名额制）要给每个点算工作比：阈值公式的输入放这里，不另读工程
                warm_cfg["bh"] = {"r_a": info["r_tip"],
                                  "r_a_var": info.get("r_tip_expr") if info.get("r_tip_expr") in policy.names else None,
                                  "n": info["n"], "b": float(policy.fixed.get("Bz") or policy.physical(policy.anchor).get("Bz") or 0),
                                  "eff": next((t["name"] for t in policy.targets.values()
                                               if "效率" in t["name"] or "eff" in t["name"].lower()), None)}
        elif warm_cfg.get("modelHistory"):
            # 把工程的建模历史树（参数说明加几何构造步骤）作为管型描述一并给 LLM；读不到就当没有
            warm_cfg["tube"] = llm_hooks.model_history_text(work, policy)
    except Exception:  # noqa: BLE001 读不了工程结构就不带管型，不能让任务死在第一次仿真之前
        logger.exception("[%s] 管型描述生成失败，开局提示词不带管型", task_id)
        warm_cfg.pop("tube", None)
    if archived is not None:
        # 三件套之“耦合敏感度”进提示词：只给方向和实测范围
        try:
            warm_cfg["directions"] = archived_slopes.direction_table_text(archived, policy)
        except Exception:  # noqa: BLE001
            logger.exception("[%s] 方向表生成失败，开局提示词不带方向", task_id)
    elif warm_cfg.get("structure") == "geometry" and not archive_off:
        # 敏感度来源的优先级：自己的轴向实验 > 本管归档在基线附近的局部回归 > 不带；别的管子移植的表不用。
        # 回归表只进提示词，不进 GP 的核先验（观察性的，变量之间相关）
        try:
            regression = tube_archive.regression_slopes(policy, work, info)
            if regression:
                warm_cfg["directions"] = archived_slopes.direction_table_text(regression, policy, "本管归档点")
                logger.info("[%s] 没有轴向实验，方向表来自归档局部回归（有效点 %s）", task_id, regression["n_axis"])
        except Exception:  # noqa: BLE001
            logger.exception("[%s] 归档回归方向表生成失败，开局提示词不带方向", task_id)
    if not warm_cfg.get("context") and not archive_off and not warm_cfg.get("afterBaseline"):
        # 基准点的完整实测：配置里没手写时，从同一根管子先前的任务里找各参数取基准值的记录
        try:
            found = archived_slopes.find_anchor_record(policy, work)
            if found:
                warm_cfg["context"] = llm_hooks.anchor_context_text(policy, found)
        except Exception:  # noqa: BLE001
            logger.exception("[%s] 基准点实测查找失败，开局提示词不带实测", task_id)
    return archived


def apply_warm_points(policy, state, warm_points):
    """LLM 的开局建议点交给策略对象并写进 state（续跑沿用）。初始点表已经生成过时（基准点先仿真的流程）重建它。"""
    policy.warm_points = [list(map(float, x)) for x in warm_points]
    state["warm_points"] = [list(x) for x in policy.warm_points]
    if policy._initial is not None:
        before, after = policy.rebuild_initial()
        logger.info("初始点表按 %d 个开局建议点重建：%d → %d 点", len(policy.warm_points), before, after)
    state["warm_done"] = True


def run_deferred_warm_start(policy, state, advisor, warm_cfg, task_id, emit):
    """afterBaseline 模式：基准点（本次运行的第 1 次仿真）落地后才请 LLM 给开局建议点。
    实测只取这一个点、不查归档；建议点写入 state 并立刻存盘。LLM 任何失败都按纯铺开开局。"""
    info = {}
    cfg = dict(warm_cfg)
    record = next((r for r in state["records"] if r.get("label") == "基准"), state["records"][0])
    if not cfg.get("context"):
        cfg["context"] = llm_hooks.baseline_context_text(policy, record)
        cfg["contextTitle"] = "基准点实测（本次优化的第 1 次仿真，计在本臂预算里）"
    try:
        warm_points = llm_hooks.run_warm_start(policy, advisor, cfg, info)
    except Exception:  # noqa: BLE001 红线：LLM 环节任何异常不阻塞任务
        logger.exception("[%s] LLM warm start failed, degrading", task_id)
        warm_points = []
    apply_warm_points(policy, state, warm_points)
    state["warm_start"] = {k: info.get(k) for k in ("model", "fell_back", "prompt_chars", "designs", "error")}
    _persist_proposal(task_id, policy, state)
    logger.info("[%s] 开局建议点 %d 个（模型 %s%s）", task_id, len(policy.warm_points), info.get("model"),
                "，回退自备用模型" if info.get("fell_back") else "")
    emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
          "best_metrics": {}, "telemetry": {"阶段": "开局编译"},
          "message": f"开局设计：{len(policy.warm_points)} 个 LLM 建议点（{info.get('model') or '无'}"
                     f"{'，备用模型' if info.get('fell_back') else ''}），"
                     f"{policy.hybrid_random - len(policy.warm_points)} 个铺开点，4 个联合扰动点",
          "batch_logs": [], "waves_dict": {}})


def quota_proposal(policy, state, advisor, inrun_cfg):
    """搜索阶段的名额（每 every 个搜索步 1 个）：这一步不经采集函数裁决，直接仿真 proposer 给的点。
    physics 提议者：候选池里物理可行区中离已评估点最远的点；llm 提议者：LLM 读完已评估表和成绩单后的三个候选里按规则取一个。
    返回 (forced, 名额记录)；不是名额步时都是 None。提议者给不出点（候选池里没有物理可行区的点、LLM 失败）时 forced 为 None，
    这一步退回采集函数选点，名额记录里写明原因。"""
    step = policy.quota_step(state)
    if step is None:
        return None, None
    proposer = policy.quota["proposer"]
    entry = {"ordinal": step, "proposer": proposer, "index": len(state["records"]) + 1}
    if proposer == "physics":
        x = policy.physics_quota_point(state)
        if x is not None:
            return (x, "名额·物理", entry), entry
        entry["fallback"] = "候选池里没有物理可行区的点，这一步退回采集函数选点"
    elif advisor is not None and advisor.available:
        try:
            pick = llm_hooks.run_quota_proposal(policy, state, advisor, inrun_cfg, step, entry)
        except Exception:  # noqa: BLE001 红线：LLM 失败绝不阻塞选点
            logger.exception("[%s] LLM quota proposal failed, degrading", entry["index"])
            pick = None
        if pick:
            entry.update(role=pick["role"], target_role=pick["target_role"], item=pick["item"])
            return (pick["x"], pick["label"], {k: entry[k] for k in ("ordinal", "proposer", "role", "target_role", "item")}), entry
        entry.setdefault("fallback", "LLM 没有给出可用的候选，这一步退回采集函数选点")
    else:
        entry["fallback"] = "LLM 不可用，这一步退回采集函数选点"
    return None, entry


def execute_cold_bo(task_id, policy, state, evaluate, emit, is_stopping, advisor=None, llm_cfg=None, reopen=None,
                    deferred_warm=None, inrun_cfg=None):
    """Stop between attempts or at the CST interrupt, preserving a single row per attempt.
    deferred_warm：可调用，基准点落地后请 LLM 给开局建议点（afterBaseline 模式）；没有就跳过。
    inrun_cfg：名额的 LLM 提议者用的提示词上下文（管型节、规律、B-H 输入、思考预算）。"""
    initial_calls = len(policy.initial)
    pause_after_initial = policy.pause_after_sensitivity and len(state["records"]) < initial_calls
    llm_cfg = llm_cfg or {}
    policy_interval = llm_cfg.get("policyInterval")
    pending = state["pending"]
    if pending is not None:
        emit(_record_attempt(task_id, policy, state, pending, {"error": "上次运行在仿真提交后退出"},
                             0, "interrupted"))
    consecutive_errors = 0
    while not is_stopping():
        # 软暂停：点间隙等待用户/Agent 指令（CST 保持打开，state 可被 agent 工具实时修改）
        _pause_file = ARCHIVE_ROOT / task_id / "pause_requested"
        if _pause_file.exists():
            emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
                  "best_metrics": {}, "telemetry": {"阶段": "已暂停"},
                  "message": "优化已暂停（点间隙），可通过 AI 助手调整参数后恢复",
                  "batch_logs": [], "waves_dict": {}})
            logger.info("[%s] Soft pause engaged", task_id)
            import time as _time
            while _pause_file.exists() and not is_stopping():
                _time.sleep(5)
            if is_stopping():
                break
            emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
                  "best_metrics": {}, "telemetry": {"阶段": "已恢复"},
                  "message": f"优化已恢复，信赖域半径={state['radius']:.3f}",
                  "batch_logs": [], "waves_dict": {}})
            logger.info("[%s] Soft pause released, radius=%.3f", task_id, state["radius"])

        if pause_after_initial and len(state["records"]) == initial_calls:
            return "sensitivity_paused"
        if deferred_warm is not None and state["records"] and not state.get("warm_done"):
            # 基准点已经落地：现在才请 LLM 给开局建议点（afterBaseline 模式，实测取本次运行的第 1 个点）。
            # 失败按纯铺开开局，不重试
            try:
                deferred_warm()
            except Exception:  # noqa: BLE001 红线：LLM 环节任何异常不阻塞任务
                logger.exception("[%s] deferred LLM warm start failed, degrading", task_id)
            state["warm_done"] = True
        # LLM-2 候选注入：同步阻塞式——选点步骤内完成（或超时降级）才提交仿真，杜绝时序错位
        extra_candidates = []
        knowledge = None
        if (advisor is not None and advisor.available
                and llm_hooks.should_inject(policy, state, llm_cfg)):
            try:
                extra_candidates, llm_diagnosis, knowledge = llm_hooks.run_candidates(
                    policy, state, advisor, use_kb=llm_cfg.get("useKb", False))
            except Exception:  # noqa: BLE001 红线：LLM 失败绝不阻塞选点
                logger.exception("[%s] LLM candidate injection failed, degrading", task_id)
                extra_candidates = []
            if extra_candidates:
                logger.info("[%s] LLM 注入 %d 个候选（%s）", task_id, len(extra_candidates),
                            str(llm_diagnosis)[:80])
        forced, quota_entry = quota_proposal(policy, state, advisor, inrun_cfg)
        if quota_entry is not None:
            state.setdefault("quota_log", []).append(quota_entry)
            logger.info("[%s] 名额 %s：%s", task_id, quota_entry["ordinal"],
                        "退回采集函数（" + quota_entry["fallback"] + "）" if "fallback" in quota_entry
                        else forced[1])
        proposal = policy.propose(state, extra_candidates, forced=forced)
        if proposal is None:
            return "completed"
        # 知识块随 proposal 进入 observe -> selection_audit，事后可查这次 LLM 看到了什么、用了什么
        if knowledge is not None:
            proposal["knowledge"] = knowledge
        if is_stopping():
            break
        state["pending"] = proposal
        _persist_proposal(task_id, policy, state)
        start = monotonic()
        try:
            raw = evaluate(policy.physical(proposal["x"]))
            if "error" in raw and reopen is not None and _start_failure(raw.get("error")) and not is_stopping():
                # 启动失败是前端状态问题，不是这个设计的仿真结果：不记录，重开工程后把同一个点再跑一次
                logger.warning("[%s] 求解器没能启动（%s），重开工程后重试一次", task_id, str(raw["error"])[:80])
                reopen()
                raw = evaluate(policy.physical(proposal["x"]))
        except InterruptedError as exc:
            emit(_record_attempt(task_id, policy, state, proposal, {"error": str(exc)},
                                 monotonic() - start, "interrupted"))
            return "stopped"
        emit(_record_attempt(task_id, policy, state, proposal, raw, monotonic() - start))
        consecutive_errors = consecutive_errors + 1 if "error" in raw else 0
        if consecutive_errors >= 2:
            raise RuntimeError(f"CST 连续两次求解失败，已保存断点。最近一次错误为 {raw['error']}")
        # LLM-3 元策略建议：纯建议制，只推送不改 state
        if (advisor is not None and advisor.available and policy_interval
                and proposal["phase"] == "search" and "error" not in raw):
            done_search = len(state["records"]) - initial_calls
            if done_search > 0 and done_search % policy_interval == 0:
                try:
                    advice = llm_hooks.run_policy_advice(policy, state, advisor)
                except Exception:  # noqa: BLE001
                    logger.exception("[%s] LLM policy advice failed", task_id)
                    advice = None
                if advice:
                    suggestion = advice["json"]
                    emit({"type": "progress", "gen": len(state["records"]),
                          "total_gen": policy.max_calls, "best_metrics": {},
                          "telemetry": {"阶段": "LLM 元策略建议",
                                        "建议": suggestion.get("suggestion"),
                                        "幅度": suggestion.get("magnitude")},
                          "message": (f"LLM 元策略建议：{suggestion.get('suggestion')}——"
                                      f"{str(suggestion.get('reason'))[:80]}（仅建议，不自动执行）"),
                          "batch_logs": [], "waves_dict": {}})
    return "stopped"


def _write_json(path, payload):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _write_summary(folder, policy, state, status):
    records = state["records"]
    best = policy.best(records)
    search_end = len(policy.initial) + policy.search_calls
    candidate = policy.best(records[:search_end])
    repeats = [r for r in records[search_end:] if r["label"] == "最佳候选复算"]
    parameters = {str(r["index"]): policy.physical(r["x"]) for r in records}
    _write_json(folder / "summary.json", {
        "status": status, "source": policy.config["cstPath"], "kind": policy.config["algo"]["type"],
        "completed": len(records), "budget": policy.max_calls, "objective": policy.objective,
        "constraints": [{"metric": b.metric, "min": b.low if b.low != -float("inf") else None,
                         "max": b.high if b.high != float("inf") else None} for b in policy.limits],
        "best_feasible": best, "pre_confirmation_candidate": candidate,
        "candidate_confirmed": all(r["feasible"] for r in repeats) if repeats and status == "completed" else None,
        "sensitivity_per_normalized_range": policy.sensitivity_report(records),
        "variable_names": policy.names, "parameters_by_point": parameters, "records": records,
        "online_training": state.get("last_training"),
        "warm_start": state.get("warm_start"), "quota_log": state.get("quota_log"),
    })
    if state["network"]:
        _write_json(folder / "online_model.json", {
            "variable_names": policy.names, "lower_bounds": policy.low.tolist(), "upper_bounds": policy.high.tolist(),
            "objective": policy.objective, "snapshot": state["network"],
        })


def run_cold_bo_task(task_id, config_dict, ws_manager, loop, task_status_flags):
    def emit(payload):
        asyncio.run_coroutine_threadsafe(ws_manager.send_to_task(json.dumps(payload, ensure_ascii=False), task_id), loop)

    def is_stopping():
        return task_status_flags.get(task_id) in {"stopping", "stopped"}

    status, message = "error", "CST 贝叶斯优化 BO 未完成"
    env = project = policy = state = None
    holder = {}                                  # 当前打开的 CST 工程和环境；求解器启动失败时会重开并替换
    advisor, llm_cfg = None, {}
    folder = ARCHIVE_ROOT / task_id
    try:
        policy = ColdBO(config_dict)
        state = _load_state(task_id, policy)
        if is_stopping():
            status, message = "stopped", "BO 已停止，断点已保存"
        else:
            llm_cfg = (config_dict.get("algo", {}).get("bo") or {}).get("llmAssist") or {}
            advisor = LLMAdvisor(task_id=task_id, run_root=ARCHIVE_ROOT) if llm_cfg.get("enabled") else None
            if advisor is not None and advisor.available and llm_cfg.get("precheck", True):
                try:
                    precheck = llm_hooks.run_precheck(policy, advisor)
                except Exception:  # noqa: BLE001 红线：LLM 环节任何异常不阻塞任务
                    logger.exception("[%s] LLM precheck failed", task_id)
                    precheck = None
                if precheck:
                    findings = precheck["json"].get("findings") or []
                    emit({"type": "progress", "gen": 0, "total_gen": policy.max_calls,
                          "best_metrics": {}, "telemetry": {"阶段": "LLM 配置体检",
                          "风险等级": precheck["json"].get("risk_level")},
                          "message": f"LLM 配置体检：风险 {precheck['json'].get('risk_level')}，"
                                     f"{len(findings)} 项发现（详见任务归档 llm/）",
                          "batch_logs": [], "waves_dict": {}})

            from cst.interface import DesignEnvironment

            source = Path(config_dict["cstPath"])
            folder.mkdir(parents=True, exist_ok=True)
            work = folder / source.name
            if not work.exists():
                partial = work.with_suffix(".copying")
                shutil.copy2(source, partial)
                partial.replace(work)

            env = DesignEnvironment.new()
            env.set_quiet_mode(True)
            project = env.open_project(str(work))
            holder = {"env": env, "project": project}
            cfg = {**config_dict["env"], "task_id": task_id, "jobName": task_id, "requireFreshResults": True}
            if policy.parameter_decimals is not None:
                names = [*policy.names, "slot_z1"] if policy.centered_slot else policy.names
                cfg["parameterPrecision"] = dict.fromkeys(names, policy.parameter_decimals)

            def evaluate(parameters):
                return run_single_simulation(holder["project"], parameters, list(policy.targets.values()), cfg, str(work), holder["env"])

            def reopen_project():
                """求解器没能启动时 CST 前端会卡在“运行中”的假状态（没有求解器进程，工程也关不掉），只有关掉重开才能清掉。
                换到长历史树的工程（C_260515，556 步）第一次就会撞上；12-03 加。"""
                import time as _t
                try:
                    holder["project"].model3d.abort_solver()
                except Exception:  # noqa: BLE001
                    pass
                for key in ("project", "env"):
                    resource = holder.pop(key, None)
                    if resource is not None:
                        try:
                            resource.close()
                        except Exception:  # noqa: BLE001
                            logger.exception("[%s] CST close failed during reopen", task_id)
                lock = work.with_suffix("") / "Model.lok"
                waited = 0.0
                while lock.exists() and waited < 90.0:
                    _t.sleep(3.0)
                    waited += 3.0
                new_env = DesignEnvironment.new()
                new_env.set_quiet_mode(True)
                holder["env"] = new_env
                holder["project"] = new_env.open_project(str(work))

            warm_cfg = dict(llm_cfg.get("warmStart") or {})
            if advisor is not None and advisor.available and not warm_cfg.get("laws"):
                # agent 语义绑定与配对提案（缓存在规律库；初始设计惰性求值会读到）。
                # 规律由配置显式给出的试验不做绑定：那些规律不来自库，也不让库的 agent 改写它们
                lawlib.agent_bind(policy.names, advisor, values=policy.physical(policy.anchor))
            # 续跑：开局建议点随检查点保存，直接沿用。不沿用时 initial 列表里 LLM 的位置会变成铺开点，
            # 还没仿真的建议点被静默顶掉（propose 按记录数取 initial[count]）。
            policy.warm_points = [list(x) for x in (state.get("warm_points") or [])]
            wants_warm = bool(advisor is not None and advisor.available and warm_cfg
                              and policy.init_design == "hybrid")
            # 需要组装提示词的情形：全新任务；afterBaseline 模式下建议点还没定（含续跑时补做）；
            # 或者名额的提议者是 LLM 而提示词上下文还没组装（续跑时 warm_cfg 是空的）
            quota_llm = bool(policy.quota and policy.quota["proposer"] == "llm" and advisor is not None and advisor.available)
            needs_warm = wants_warm and (not state["records"]
                                         or (warm_cfg.get("afterBaseline") and not state.get("warm_done")))
            needs_inrun = quota_llm and warm_cfg.get("structure") == "geometry" and not warm_cfg.get("tube")
            if needs_warm or needs_inrun:
                prepare_warm_start(policy, work, warm_cfg, task_id)
            deferred_warm = None
            # 名额的 LLM 提议者复用开局的提示词上下文（管型节、规律、B-H 输入）；固定要三个角色的候选，思考预算由 llmAssist.quota 给
            inrun_cfg = ({**warm_cfg, "count": 3, **(llm_cfg.get("quota") or {})} if quota_llm else None)
            if needs_warm:
                if warm_cfg.get("afterBaseline"):
                    # 基准点仿真之后再问 LLM：真正的调用在 execute_cold_bo 的循环里，基准点落地后
                    def deferred_warm():
                        return run_deferred_warm_start(policy, state, advisor, warm_cfg, task_id, emit)
                else:
                    # 混合开局：仿真开始前请 LLM 给出开局建议点，替换部分铺开点。任何失败都按纯铺开开局。
                    info = {}
                    try:
                        warm_points = llm_hooks.run_warm_start(policy, advisor, warm_cfg, info)
                    except Exception:  # noqa: BLE001 红线：LLM 环节任何异常不阻塞任务
                        logger.exception("[%s] LLM warm start failed, degrading", task_id)
                        warm_points = []
                    apply_warm_points(policy, state, warm_points)
                    # 留痕：实际使用的模型、是否回退到备用模型、LLM 原始设计（预期值和理由）
                    state["warm_start"] = {k: info.get(k) for k in ("model", "fell_back", "prompt_chars", "designs", "error")}
                    logger.info("[%s] 开局建议点 %d 个（模型 %s%s）", task_id, len(policy.warm_points), info.get("model"),
                                "，回退自备用模型" if info.get("fell_back") else "")
                    emit({"type": "progress", "gen": 0, "total_gen": policy.max_calls,
                          "best_metrics": {}, "telemetry": {"阶段": "开局编译"},
                          "message": f"开局设计：{len(policy.warm_points)} 个 LLM 建议点（{info.get('model') or '无'}"
                                     f"{'，备用模型' if info.get('fell_back') else ''}），"
                                     f"{policy.hybrid_random - len(policy.warm_points)} 个铺开点，4 个联合扰动点",
                          "batch_logs": [], "waves_dict": {}})
            status = execute_cold_bo(task_id, policy, state, evaluate, emit, is_stopping,
                                     advisor=advisor, llm_cfg=llm_cfg, reopen=reopen_project,
                                     deferred_warm=deferred_warm, inrun_cfg=inrun_cfg)
            best = policy.best(state["records"])
            if status == "sensitivity_paused":
                audit_note = ""
                if advisor is not None and advisor.available and llm_cfg.get("spaceAudit", True):
                    # 优先走 LangGraph agent（带工具调用+对话记忆），降级走旧路径
                    agent_result = None
                    if _AGENT_AVAILABLE:
                        try:
                            agent_result = run_agent(
                                task_id, policy, state,
                                "敏感度阶段刚完成。请用工具查看任务状态和灵敏度数据，"
                                "判断可行域是否在当前参数范围内（in_bounds/out_of_bounds/contradictory），"
                                "并给出具体建议。如有需要可查询知识库获取设计公式支撑。",
                                permission=llm_cfg.get("permission", "report_only"))
                        except Exception:
                            logger.exception("[%s] Agent space audit failed, falling back", task_id)

                    if agent_result and not agent_result.get("error"):
                        _persist_proposal(task_id, policy, state)
                        audit_note = f" AI 审计：{agent_result['reply'][:120]}"
                        emit({"type": "progress", "gen": len(state["records"]),
                              "total_gen": policy.max_calls, "best_metrics": {},
                              "telemetry": {"阶段": "AI 空间审计",
                                            "工具调用": [a["tool"] for a in agent_result.get("actions", [])]},
                              "message": agent_result["reply"][:200],
                              "batch_logs": [], "waves_dict": {}})
                    else:
                        try:
                            audit = llm_hooks.run_space_audit(policy, state, advisor)
                        except Exception:  # noqa: BLE001
                            logger.exception("[%s] LLM space audit failed", task_id)
                            audit = None
                        if audit:
                            verdict = audit["json"].get("verdict")
                            proposals = audit["json"].get("proposals") or []
                            _persist_proposal(task_id, policy, state)
                            audit_note = (f" LLM 空间审计：{verdict}"
                                          + (f"，{len(proposals)} 条边界修正提案（详见归档 llm/）" if proposals else "")
                                          + "。")
                            emit({"type": "progress", "gen": len(state["records"]),
                                  "total_gen": policy.max_calls, "best_metrics": {},
                                  "telemetry": {"阶段": "LLM 空间审计", "判定": verdict},
                                  "message": f"LLM 空间审计判定：{verdict}",
                                  "batch_logs": [], "waves_dict": {}})
                status = "stopped"
                message = ("基准和敏感度阶段已结束，断点已保存。可在数据中心恢复任务，进入 BO 选点。"
                           + audit_note)
            elif status == "stopped":
                message = "BO 已停止，断点已保存"
            elif best:
                message = f"已完成 {len(state['records'])} 次尝试。当前已实算最优达标点为第 {best['index']} 点"
            else:
                message = f"已完成 {len(state['records'])} 次尝试，本轮未找到满足全部约束的点"
    except Exception as exc:
        logger.exception("[%s] Cold BO failed", task_id)
        status, message = "error", str(exc)
    finally:
        for resource in (holder.get("project", project), holder.get("env", env)):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    logger.exception("[%s] CST close failed", task_id)
        if state is not None and folder.is_dir():
            try:
                # In case a database write failed, export only the durable checkpoint.
                _write_summary(folder, policy, _load_state(task_id, policy), status)
            except Exception:
                logger.exception("[%s] BO summary could not be written", task_id)
                message += "。summary.json 写入失败，实算记录仍在任务库中"
        if policy is not None and state is not None and llm_cfg.get("lawWriteback", True):
            # 规律库收尾回写：配对探针交互项 + 单调律符号一致性（内部全降级，不影响任务）。
            # llmAssist.lawWriteback 为 False 时不写：对照试验期间不让某一臂的结果改写规律库
            lawlib.writeback_task_outcomes(task_id, policy, _load_state(task_id, policy)["records"])
        with SessionLocal.begin() as db:
            db.query(Task).filter(Task.id == task_id).update({"status": status})
            if status == "completed":
                db.query(Checkpoint).filter(Checkpoint.task_id == task_id).delete()
        task_status_flags[task_id] = status
        payload = {"type": "finish" if status == "completed" else status, "message": message}
        if status == "completed":
            payload["total_gen"] = len(state["records"])
        emit(payload)
        # LLM-5 复盘与机制报告：任务终态后运行，产物落归档目录，不阻塞任务状态
        if (advisor is not None and advisor.available and state is not None and policy is not None
                and llm_cfg.get("report", True) and status in {"completed", "stopped"}
                and policy.best(state["records"]) is not None
                and len(state["records"]) > len(policy.initial)):
            # 优先走 LangGraph agent（能查知识库+引用出处），降级走旧路径
            agent_review = None
            if _AGENT_AVAILABLE:
                try:
                    agent_review = run_agent(
                        task_id, policy, state,
                        "优化任务已完成。请用工具查看最终任务状态和灵敏度数据，"
                        "然后生成一份复盘报告，重点从物理机制上解释："
                        "(1)优化是否成功，在哪些参数方向上成功 "
                        "(2)为什么这些参数变化带来了指标提升（谐振/场分布/电子群聚/模式竞争角度）"
                        "(3)失败模式与下一轮建议。请查询知识库获取手册公式支撑你的解释。",
                        permission=llm_cfg.get("permission", "report_only"))
                except Exception:
                    logger.exception("[%s] Agent review failed, falling back", task_id)

            if agent_review and not agent_review.get("error"):
                review_text = agent_review["reply"]
                (folder / "llm" / "review.json").write_text(
                    json.dumps({"agent_reply": review_text,
                                "tool_calls": agent_review.get("actions", [])},
                               ensure_ascii=False, indent=2), encoding="utf-8")
                emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
                      "best_metrics": {}, "telemetry": {"阶段": "AI 复盘报告",
                      "工具调用": [a["tool"] for a in agent_review.get("actions", [])]},
                      "message": f"AI 复盘报告已生成（详见任务归档 llm/review.json）：{review_text[:150]}",
                      "batch_logs": [], "waves_dict": {}})
            else:
                try:
                    review = llm_hooks.run_review(policy, state, advisor)
                except Exception:  # noqa: BLE001
                    logger.exception("[%s] LLM review failed", task_id)
                    review = None
                if review:
                    summary = str(review["json"].get("summary") or "")[:120]
                    (folder / "llm" / "review.json").write_text(
                        json.dumps(review["json"], ensure_ascii=False, indent=2), encoding="utf-8")
                    emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
                          "best_metrics": {}, "telemetry": {"阶段": "LLM 复盘报告"},
                          "message": f"LLM 复盘与机制报告已生成：{summary}（详见任务归档 llm/review.json）",
                          "batch_logs": [], "waves_dict": {}})
