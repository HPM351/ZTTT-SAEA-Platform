"""Run a cold BO task against a private CST project and commit each real attempt."""

import asyncio
import json
import logging
import os
import subprocess
import threading
from pathlib import Path
from time import monotonic, sleep

from database import Checkpoint, Generation, Individual, SessionLocal, Task, Waveform
from . import llm_hooks, llm_store, lawlib, precheck, tube_describe
from .bo_cold import ColdBO, NOISE_SOURCES, number
from .cst_wrapper import run_single_simulation
from .job_files import remove_working_project, working_project, remember_work_revision
from .llm_advisor import LLMAdvisor
from .task_runtime import waiting_at_pause

try:
    from .optimization_agent import run_agent, get_agent
except ImportError:                 # LangGraph / LangChain 没装：复盘只走不带工具的那一条
    run_agent = get_agent = None


from project_config import get_bo_runs_dir

logger = logging.getLogger(__name__)
ARCHIVE_ROOT = get_bo_runs_dir()
# sensitivity 是键名，沿用；这个阶段现在跑的是铺开点、LLM 开局设计和联合扰动，所以对外叫“开局设计”
PHASES = {"baseline": "基准", "sensitivity": "开局设计", "search": "BO 选点", "confirmation": "复核"}
STATUSES = {"feasible": "达标", "infeasible": "未达标", "unavailable": "指标缺失",
            "solve_error": "求解失败", "interrupted": "中断"}


def _bo_binding(policy):
    """坐标和观测值需要与创建它们的工程及量纲、约束定义对应。"""
    cfg = policy.config
    options = cfg["algo"].get("bo") or {}
    return {"source": cfg["cstPath"], "parameters": cfg["paramsList"],
            **({"projectRevision": cfg["projectRevision"]} if cfg.get("projectRevision") else {}),
            **({"roleMode": options["roleMode"]} if options.get("roleMode") else {}),
            **({"gpAlpha": policy.gp_alpha} if policy.gp_alpha is not None else {}),
            "targets": cfg["targetsList"], "env": cfg.get("env"),
            "objective": policy.objective, "frequency": policy.frequency,
            "search_calls": policy.search_calls,
            "options": {k: options.get(k) for k in (
                "parameterDecimals", "centeredSlot", "slotParameters", "roles", "cavities", "physics",
                "confirmationCount", "hybridRandom", "jointPerturbation", "seed", "band", "lock", "trust",
                "anchor", "perturbation", "discernible")}}


def validate_resume(policy, envelope):
    """新断点核对工程定义，旧断点至少检查结构、约束名和坐标。只读，出错前不改变任务状态。"""
    state = envelope.get("bo_state")
    if (envelope.get("algo_type") != policy.config["algo"]["type"] or not isinstance(state, dict)
            or ("bo_binding" in envelope and envelope["bo_binding"] != _bo_binding(policy))):
        raise ValueError("BO 断点与工程、参数或目标配置不一致，已保留历史记录")
    rows = state.get("records")
    if (not isinstance(rows, list) or envelope.get("gen") != len(rows)
            or not {"pending", "radius", "restart", "failures", "successes"}.issubset(state)
            or not 0 < (number(state.get("radius")) or 0) <= 1):
        raise ValueError("BO 断点的进度或搜索状态无效")

    def check_x(x):
        if (not isinstance(x, list) or len(x) != len(policy.names)
                or any(not isinstance(v, (int, float)) or number(v) is None or not 0 <= v <= 1 for v in x)):
            raise ValueError("BO 断点中的参数坐标与当前变量范围不一致")

    def check_point(point):
        if not isinstance(point, dict) or point.get("phase") not in PHASES:
            raise ValueError("BO 断点中的阶段记录无效")
        check_x(point.get("x"))

    expected = {b.metric for b in policy.limits}
    for i, row in enumerate(rows, 1):
        check_point(row)
        values = row.get("constraints")
        if (row.get("index") != i or not isinstance(values, dict) or set(values) != expected
                or not isinstance(row.get("feasible"), bool) or "objective" not in row
                or any(v is not None and number(v) is None for v in values.values())
                or ((row["objective"] is not None or row["feasible"]) and number(row["objective"]) is None)):
            raise ValueError(f"BO 断点第 {i} 次的约束或目标记录不一致")
    if state["pending"] is not None:
        check_point(state["pending"])
    session = state.get("challenger")
    if session is not None and (not isinstance(session, dict)
            or session.get("index") not in range(1, len(rows) + 1)
            or number(session.get("objective")) is None):
        raise ValueError("BO 断点中的挑战者与已算记录不符")
    plan = state.get("opening_plan")
    if plan is not None:
        if (not isinstance(plan, dict) or not isinstance(plan.get("points"), list)
                or not plan["points"] or not {"warm_last", "warm_reserve"}.issubset(plan)):
            raise ValueError("BO 断点的开局点表不完整")
        for point in plan["points"]:
            check_point(point)
    for x in state.get("warm_points") or []:
        check_x(x)
    return state


def _write_checkpoint(db, task_id, policy, state):
    step = len(state["records"])
    # 开局表是惰性生成的。首次提案前不提前生成，取得建议并重建表后和游标、待完成点一起提交。
    if policy._initial is not None:
        state["opening_plan"] = {"points": policy.initial, "warm_last": policy.warm_last,
                                 "warm_reserve": policy.warm_reserve}
    kind = policy.config["algo"]["type"]
    row = db.get(Checkpoint, task_id)
    if row is None:
        row = Checkpoint(task_id=task_id, algo_type=kind)
        db.add(row)
    row.gen = step
    # The shared resume route reads the same envelope for the other optimizers.
    row.state_json = {"algo_type": kind, "gen": step, "Chrom": [], "FitnV": [], "cache": [],
                      "bo_binding": _bo_binding(policy), "bo_state": state}


def _load_state(task_id, policy):
    with SessionLocal() as db:
        row = db.get(Checkpoint, task_id)
        if row is not None:
            return validate_resume(policy, row.state_json)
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
        # 选点时算出来的信赖域半径，和这一步是不是重启步（半径缩到下限后放开全域的那一步），存下来供事后查看
        "radius": proposal.get("radius"), "restart": bool(proposal.get("restart")),
    }}
    if proposal.get("challenger"):
        # 会话的步：记下以哪个点为中心、中心是现成的被挡高价值点还是大模型换片区的落点
        metrics["_bo"]["challenger"] = {"index": int(proposal["challenger"]["index"]),
                                        "objective": float(proposal["challenger"]["objective"]),
                                        "source": proposal["challenger"].get("source", "blocked")}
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
                    else f"阴极 {step['cathode_radius']:g} mm、电压 {step['voltage'] / 1e3:g} kV")
            telemetry["进带"] = f"从 #{step['from']} 出发，{what}"
        audit = observed.get("selection_audit") or {}
        gp_info = audit.get("gp") or {}
        if gp_info:
            objective = gp_info["objective"]
            count = objective["count"]
            telemetry["主目标 GP"] = (f"{objective['name']} · 入模 {count}/{index - 1} 点"
                                     + (f" · 标准化 α={objective['alpha']:g}" if count else " · 未拟合"))
            if objective.get("noise_source") in NOISE_SOURCES:
                telemetry["主目标 GP"] += " · " + NOISE_SOURCES[objective["noise_source"]]
            telemetry["约束 GP 入模点数"] = "，".join(
                f"{name} {item['count']}" for name, item in gp_info["constraints"].items()) or "无"
            if count <= len(policy.names):
                telemetry["模型提示"] = f"{len(policy.names)} 个变量，主目标样本较少，预测可能接近均值"
        if "anchored_candidates" in audit:
            used = (audit.get("selected_choice") or {}).get("anchored")
            telemetry["锚定预测"] = (f"池内 {audit['anchored_candidates']} 个候选有锚；"
                                     f"选中的点{'用了' if used else '没用'}锚定预测")
        if proposal["strategy"] == "名额":
            # 名额点：不经采集函数裁决。裁判记录 = GP 当时对它的看法（可行概率、名次）和它本来会选谁
            quota = proposal.get("quota") or {}
            judge = (proposal.get("selection_audit") or {}).get("gp_judge") or {}
            role = f" · {llm_hooks.ROLE_CN.get(quota['role'], quota['role'])}" if quota.get("role") else ""
            telemetry.update({"名额": f"第 {quota.get('ordinal')} 个 · {quota.get('proposer')}{role}",
                              "GP 裁判 可行概率": judge.get("feasible_prob"),
                              "GP 裁判 名次/池": f"{judge.get('rank')}/{judge.get('pool')}" if judge.get("rank") else None,
                              "GP 本来会选": judge.get("selected_label")})
            if proposal["label"].startswith("名额·LLM") and quota.get("item"):
                item = quota["item"]
                telemetry["LLM 预期 频率/效率/功率"] = (item.get("expected_freq"), item.get("expected_eff"), item.get("expected_power"))
        elif proposal["strategy"] == "换片区":
            # 卡住后换片区的落点：大模型给的新片区的点，直接仿真，不经采集函数裁决。裁判记录同名额点
            quota = proposal["quota"]
            judge = (proposal.get("selection_audit") or {}).get("gp_judge") or {}
            telemetry.update({"换片区": (f"连续 {quota.get('stuck')} 个 GP 步没刷新最佳，第 {quota.get('attempt')} 次换片区"
                                        + (f"；同时是第 {quota['ordinal']} 个名额" if quota.get("ordinal") else "")),
                              "GP 裁判 可行概率": judge.get("feasible_prob"),
                              "GP 裁判 名次/池": f"{judge.get('rank')}/{judge.get('pool')}" if judge.get("rank") else None,
                              "GP 本来会选": judge.get("selected_label")})
            if quota.get("item"):
                item = quota["item"]
                telemetry["LLM 预期 频率/效率/功率"] = (item.get("expected_freq"), item.get("expected_eff"), item.get("expected_power"))
        if proposal.get("challenger"):
            # 会话：以被挡的高读数点或大模型换片区的落点为中心，找可行且主目标不低于它的点
            session = proposal["challenger"]
            origin = "大模型换片区的落点" if session.get("source") == "llm" else "读数更高但差一点可行"
            telemetry["挑战者"] = (f"以 #{session['index']}（{origin}，主目标读数 {session['objective']:.4g}）为中心，"
                                 f"第 {policy.challenger['steps'] - session['left'] + 1}/{policy.challenger['steps']} 步")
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


def _llm_wait_report(what, emit, gen, total):
    """等大模型的时候给页面报进度：调用之前报一次，之后每满一分钟更新一次“已等几分钟”。
    返回的函数交给 advisor.ask 的 on_wait（它每 30 秒调一次）。12-11：换片区的调用回了乱码，页面 30 分钟没有任何动静。"""
    def say(seconds):
        minutes = int(seconds) // 60
        waited = f"（已等 {minutes} 分钟）" if minutes else ""
        emit({"type": "progress", "gen": gen, "total_gen": total, "best_metrics": {},
              "message": f"正在等大模型{what}{waited}…", "batch_logs": [], "waves_dict": {}})

    say(0)
    shown = [0]

    def on_wait(seconds):
        if int(seconds) // 60 > shown[0]:
            shown[0] = int(seconds) // 60
            say(seconds)

    return on_wait


CST_CLOSE_TIMEOUT = 120.0      # 关工程、断开环境各最多等这么久；超过就结束这个任务自己起的 CST 进程


def _system_tool(name):
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name)


def _cst_image(pid):
    """这个进程号现在是什么程序（小写的程序名，不带路径）。进程已经不在返回空串；查不了（tasklist 没跑起来、
    没有输出）返回 None——调用方要分清“没了”和“不知道”。只查，不动。"""
    try:
        out = subprocess.run([_system_tool("tasklist.exe"), "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not (out or "").strip():
        return None
    for line in out.splitlines():              # 有这个进程时第一列是程序名；没有时是一句“没有匹配的任务”（随系统语言变）
        if line.strip().startswith('"'):
            return line.strip().split('","')[0].strip('"').lower()
    return ""


def _kill_cst(pid, task_id):
    """结束这个任务自己起的 CST 进程，连同它带的求解器。只在关工程卡住时用。
    动手之前先确认这个进程号还是 CST 的程序（进程号会被别的程序重新占用；查不清就不动）。
    进程确实没了返回 True。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    name = _cst_image(pid)
    if name is None:
        logger.warning("[%s] 查不到进程 %d 是什么程序，不动它", task_id, pid)
        return False
    if name == "":
        return True
    if not name.startswith("cst"):
        logger.warning("[%s] 进程 %d 现在是 %s，不是 CST，不动它", task_id, pid, name)
        return False
    logger.warning("[%s] 关工程超时，结束 CST 进程 %d（%s）", task_id, pid, name)
    try:
        subprocess.run([_system_tool("taskkill.exe"), "/PID", str(pid), "/T", "/F"],
                       capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        logger.exception("[%s] 结束 CST 进程 %d 没成功", task_id, pid)
        return False
    for _ in range(10):
        if _cst_image(pid) == "":
            return True
        sleep(1.0)
    return False


def _close_cst(resource, task_id, what, pid=None):
    """关工程或者断开环境，最多等 CST_CLOSE_TIMEOUT 秒。
    CST 的接口对象只在当前线程用，所以关是在当前线程关，另起一个线程盯着：到时间没关完，就结束这个任务自己起的
    CST 进程（_kill_cst），卡住的 close() 随之报错返回。12-11：点了终止，求解器还在跑时去关工程，close() 一直不返回。
    返回 "closed"（关上了，或者 close 报了错但进程还在）、"killed"（进程被结束了）、"hung"（没关上，也没有可结束的进程号）。"""
    done, outcome = threading.Event(), ["closed"]

    def watch():
        if done.wait(CST_CLOSE_TIMEOUT):
            return
        outcome[0] = "hung"
        if pid and _kill_cst(pid, task_id):
            outcome[0] = "killed"

    watcher = threading.Thread(target=watch, daemon=True, name="cst-close-watch")
    watcher.start()
    try:
        resource.close()
    except Exception:  # noqa: BLE001
        if outcome[0] == "closed":
            logger.exception("[%s] CST %s close failed", task_id, what)
        else:
            logger.warning("[%s] CST %s close failed（进程被结束之后带出来的报错）", task_id, what)
    finally:
        done.set()
    if outcome[0] != "closed":
        watcher.join(60.0)                  # 结束进程那边的结论要等到
    return outcome[0]


def _drop_stale_lock(work, task_id):
    """CST 进程是被结束的：工作副本里的锁文件不会自己消失，下次打开工程会被占着。只动本任务归档目录里的这一个文件。"""
    lock = work.with_suffix("") / "Model.lok"
    try:
        if lock.is_file() and ARCHIVE_ROOT.resolve() in lock.resolve().parents:
            lock.unlink()
            logger.warning("[%s] CST 进程被结束后，清掉工作副本里的锁文件 %s", task_id, lock)
    except OSError:
        logger.exception("[%s] 工作副本的锁文件 %s 清不掉，下次打开工程可能提示被占用", task_id, lock)


def prepare_warm_start(policy, work, warm_cfg, task_id):
    """开局提示词里不依赖本次仿真的部分：管型节（含工作比窗口）、归档回归方向表；同时把管型描述里读到的管子参数
    （腔数、阳极内半径、磁场）交给策略对象，救活和工作比约束要用。只改 warm_cfg 和策略对象，返回归档轴向实验表（没有则 None）。
    任何一步失败都只是少一块，不阻塞任务。

    先验来源由 warm_cfg 声明（默认都可以用本管归档）：
      archive: False          不碰本管归档：不给归档回归方向表
      windowTubes: [键, ...]  工作比窗口只取这几根别的管子的跨管统计，不读归档；
                              archive 为 False 又没给这个时不带工作比窗口
    基准点实测固定取本次运行的第 1 个点（基准点仿真之后再问 LLM），不查归档，也不用配置里手写的。
    """
    from . import archived_slopes, tube_archive
    if policy.check_project_units(work):
        warm_cfg.pop("tube", None)
        warm_cfg.pop("directions", None)
        return None
    archive_off = warm_cfg.get("archive", True) is False
    archived = None
    if not archive_off and warm_cfg.get("sensitivitiesFrom"):
        # 三件套之“耦合敏感度”：混合开局没有轴向扰动点，把同一根管子先前任务的轴向斜率交给策略对象，
        # 方向候选、运行中的 LLM 提示词由此拿到敏感度（读不到就按没有处理）
        try:
            archived = archived_slopes.load_archived_slopes(warm_cfg["sensitivitiesFrom"], policy)
            policy.archived_slopes = archived["slopes"]
            policy.archived_slope_source = {"task": archived["task"], "fixed_diff": archived.get("fixed_diff")}
            logger.info("[%s] 归档轴向斜率来自 %s：%s%s", task_id, archived["task"],
                        {m: len(t) for m, t in archived["slopes"].items()},
                        f"（固定参数不同 {archived['fixed_diff']}）" if archived.get("fixed_diff") else "")
        except Exception:  # noqa: BLE001 降级：读不到归档斜率不阻塞任务
            logger.exception("[%s] 归档轴向斜率读取失败，跳过", task_id)
    info = {}
    described = None
    geometry = warm_cfg.get("structure") == "geometry"
    if geometry or policy.uses_tube_physics():
        # 不带 LLM、物理参数已填齐时也要核对工程建模历史中的场定义和半径。
        try:
            described = tube_describe.describe(work, policy)
            _text, _model, info = described
            info = info or {}
            # 几何说明、归档表和后续逐点提示须共同尊重已识别的冲突。
            policy.field_conflict = bool(info.get("field_conflict"))
            policy.radius_conflict = bool(info.get("radius_conflict"))
        except tube_describe.IncompatibleTubeUnits as exc:
            policy.disable_tube_physics(exc)
            warm_cfg.pop("tube", None)
            warm_cfg.pop("directions", None)
            return None
        except Exception:  # noqa: BLE001 读不了工程结构不能让任务死在第一次仿真之前：管子参数改按“物理角色”取，管型节换成要点
            logger.exception("[%s] 管型描述没读出来：没有读工程结构，阳极内半径、阴极半径、磁场按“物理角色”对应的参数取，腔数用手填的", task_id)
        # 管子参数交给策略对象：救活要腔数，工作比约束要阳极内半径、磁场、腔数、阴极半径。管型描述读到的优先，
        # 配置里显式给了的不覆盖；没读到的按“物理角色”对应的参数取（固定参数取它的值，优化变量取基准值），腔数用手填的
        policy.set_tube_parameters(
            cavities=info.get("n"), anode_inner_radius=info.get("r_tip"),
            anode_inner_radius_variable=info.get("r_tip_expr"), cathode_radius=info.get("cathode_r"))
        if geometry:
            try:
                if described is not None:
                    tube = tube_describe.tube_section(work, policy, described=described)
                else:
                    # 读不出工程结构：按“物理角色”和腔数给一段要点（缺数时是空的，那就还是不带）
                    tube = tube_describe.tube_facts(policy)
                    info = tube_describe.tube_info(policy) or info
                # 工程几何不可读时，只传已确认角色及用户说明，避免把旧模板的同名推断当作本管事实。
                confirmed = {role: policy.named(role) for role in policy.explicit_roles}
                notes = tube_describe.role_text(policy) if tube else tube_describe.role_text(policy, confirmed)
                if notes:
                    tube = "\n\n".join(part for part in (tube, notes) if part)
                window = None
                if tube:
                    try:
                        # 工作比窗口仅使用本管归档，显式指定 windowTubes 才参考其他管。
                        if archive_off and not warm_cfg.get("windowTubes"):
                            window = None       # 先验来源 = 无、又没指定别的管子：不带
                        else:
                            window = tube_archive.working_ratio_window_text(policy, work, info, tubes=warm_cfg.get("windowTubes"))
                    except Exception:  # noqa: BLE001
                        logger.exception("[%s] 工作比窗口生成失败，管型节不带它", task_id)
                        window = None
                    warm_cfg["tube"] = tube + (f"\n\n{window}" if window else "")
                else:
                    warm_cfg.pop("tube", None)
            except Exception:  # noqa: BLE001
                logger.exception("[%s] 管型节生成失败：提示词不带管型", task_id)
                warm_cfg.pop("tube", None)
    if archived is not None:
        # 三件套之“耦合敏感度”进提示词：只给方向和实测范围
        try:
            warm_cfg["directions"] = archived_slopes.direction_table_text(archived, policy)
        except Exception:  # noqa: BLE001
            logger.exception("[%s] 方向表生成失败，开局提示词不带方向", task_id)
    elif geometry and not archive_off:
        # 敏感度来源的优先级：自己的轴向实验 > 本管归档在基线附近的局部回归 > 不带；别的管子移植的表不用。
        # 回归表只进提示词，不进 GP（观察性的，变量之间相关）
        try:
            regression = tube_archive.regression_slopes(policy, work, info)
            if regression:
                warm_cfg["directions"] = archived_slopes.direction_table_text(regression, policy, "本管归档点")
                logger.info("[%s] 没有轴向实验，方向表来自归档局部回归（有效点 %s）", task_id, regression["n_axis"])
        except Exception:  # noqa: BLE001
            logger.exception("[%s] 归档回归方向表生成失败，开局提示词不带方向", task_id)
    return archived


def _skip_incompatible_warm_points(policy, state):
    """仅在单位明确冲突时撤回尚未提交的物理建议。已提交的 pending 仍由执行循环按中断记账。"""
    state["warm_done"] = True
    if not state.get("warm_points") and policy._initial is None:
        policy.warm_last, policy.warm_reserve = False, 0
        return
    points = policy.initial
    consumed = len(state["records"]) + int(state.get("pending") is not None)
    replace = {i for i, p in enumerate(points) if i >= consumed and p.get("label") == "开局建议"}
    policy.warm_points = []
    state["warm_points"] = []
    if not replace:
        return
    # 同一 seed 下重新生成没有建议的铺开点。只替换未提交建议，其余开局点保持原顺序。
    seen = {policy._point_key(p["x"]) for i, p in enumerate(points) if i not in replace}
    seen.update(policy._point_key(r["x"]) for r in state["records"])
    if state.get("pending") is not None:
        seen.add(policy._point_key(state["pending"]["x"]))
    spread = (p for p in policy._initial_points()
              if p.get("label") == "铺开" and policy._point_key(p["x"]) not in seen)
    # 离散网格已经耗尽时不重复仿真。
    policy._initial = [point for i, p in enumerate(points)
                       if (point := next(spread, None) if i in replace else p) is not None]


def startup_reminder(policy, advisor, warm_cfg=None):
    """开跑前的提醒（只提醒，不改任何行为，12-07）：配置里开着、这次却不生效的功能，和大模型没配置。没有可说的返回 None。
    引擎里本来就是静默跳过；难做稳的功能不硬做，把话说清楚，由用户自己判断要不要停下来改配置。
    warm_cfg 给了敏感度来源却没读进来时也说一声（选错了任务、归档记录不在），否则提示词里悄悄少了方向表。"""
    reminders = policy.idle_modules()
    if advisor is not None and not advisor.available:
        # 体检不在这里说：它在建任务之前跑（见 main.py 的 precheck_config），没有大模型时脚本核查那部分照跑
        reminders.append("大模型（后端没有配置：开局设计、名额、复盘都会跳过）")
    source = (warm_cfg or {}).get("sensitivitiesFrom")
    if source and warm_cfg.get("archive", True) is not False and not policy.archived_slopes:
        reminders.append(f"敏感度来源 {source}（读不进它的轴向实验记录，方向表不带）")
    if not reminders:
        return None
    return "提醒：以下功能开着、这次不生效，照常按没有它们来跑：" + "；".join(reminders)


def apply_warm_points(policy, state, warm_points):
    """LLM 的开局建议点交给策略对象并写进 state（续跑沿用）。初始点表已经生成过时（基准点先仿真的流程）重建它。"""
    policy.warm_points = [list(map(float, x)) for x in warm_points]
    state["warm_points"] = [list(x) for x in policy.warm_points]
    if policy._initial is not None:
        before, after = policy.rebuild_initial()
        logger.info("初始点表按 %d 个开局建议点重建：%d → %d 点", len(policy.warm_points), before, after)
    state["warm_done"] = True


def run_deferred_warm_start(policy, state, advisor, warm_cfg, task_id, emit):
    """轮到开局建议点了才请 LLM 给。默认是基准点（本次运行的第 1 次仿真）落地之后，实测只取这一个点；
    建议点排在铺开点和联合扰动点之后时（policy.warm_last），实测是到这时为止已评估的全部点。都不查归档；
    建议点写入 state 并立刻存盘。LLM 任何失败都按纯铺开开局。"""
    info = {}
    cfg = dict(warm_cfg)
    records = state["records"]
    if policy.warm_last:
        cfg["context"] = llm_hooks.opening_context_text(policy, records)
        cfg["contextTitle"] = f"开局已评估的点（本次优化的第 1–{len(records)} 次仿真，计在本臂预算里）"
        cfg["evaluated"] = True
    else:
        record = next((r for r in records if r.get("label") == "基准"), records[0])
        cfg["context"] = llm_hooks.baseline_context_text(policy, record)
        cfg["contextTitle"] = "基准点仿真读数（本次优化的第 1 次仿真，计在本臂预算里）"
    try:
        on_wait = _llm_wait_report("给开局设计", emit, len(records), policy.max_calls)
        warm_points = llm_hooks.run_warm_start(policy, advisor, cfg, info, on_wait=on_wait)
    except Exception:  # noqa: BLE001 红线：LLM 环节任何异常不阻塞任务
        logger.exception("[%s] LLM warm start failed, degrading", task_id)
        warm_points = []
    apply_warm_points(policy, state, warm_points)
    state["warm_start"] = {k: info.get(k) for k in ("model", "fell_back", "prompt_chars", "designs", "error")}
    _persist_proposal(task_id, policy, state)
    # 结果怎么被采用（哪个设计排进了第几个点、哪个被丢弃或换回了铺开点）补到任务库里这次调用的记录上
    text, point, meta = llm_hooks.warm_start_explanation(policy, info, policy.initial)
    llm_store.explain(info.get("call_id"), point, text, meta)
    logger.info("[%s] 开局建议点 %d 个（模型 %s%s）", task_id, len(policy.warm_points), info.get("model"),
                "，回退自备用模型" if info.get("fell_back") else "")
    joint = sum(1 for p in policy.initial if p.get("pair"))       # 联合扰动关了是 0 个
    emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
          "best_metrics": {}, "telemetry": {"阶段": "开局编译"},
          "message": f"开局设计：{len(policy.warm_points)} 个 LLM 建议点（{info.get('model') or '无'}"
                     f"{'，备用模型' if info.get('fell_back') else ''}），"
                     f"{policy.hybrid_random - len(policy.warm_points)} 个铺开点，{joint} 个联合扰动点",
          "batch_logs": [], "waves_dict": {}})


def quota_proposal(policy, state, advisor, inrun_cfg, emit=None):
    """搜索阶段由 LLM 直接设计的步，不经采集函数裁决：
      周期名额  每 every 个搜索步 1 个：LLM 读完已评估表和成绩单后给的三个候选里，按 quota_target_role 的规则取一个；
      换片区    卡住时（policy.jump_wanted）请 LLM 换一片区域，取它“探索”候选里离当前中心和之前的落点都够远的那一个。
    两者落在同一步时只调一次：按换片区问，没有够远的候选再按这一步原本的名额角色取。换片区的落点也算一次 LLM 设计，
    周期名额的间隔从它重新数（policy.quota_step）。
    返回 (forced, 记录)；这一步轮不到时都是 None。LLM 给不出点（LLM 不可用、失败、全部落不了地）时 forced 为 None，
    这一步退回采集函数选点，记录里写明原因。
    emit 给了的话，调大模型之前在页面上报一声“正在等”，等的过程中报已等了多久，拿到候选后报用了多久。"""
    step = policy.quota_step(state)
    jump = policy.jump_wanted(state) and advisor is not None and advisor.available
    if step is None and not jump:
        return None, None
    entry = {"ordinal": step, "proposer": "llm", "index": len(state["records"]) + 1}
    periodic = llm_hooks.quota_target_role(policy, state, step) if step is not None else None
    if jump:
        entry.update(trigger="stuck", stuck=int(policy.challenger["stall"]),
                     attempt=int(state.get("sessions_failed") or 0) + 1)
    if advisor is not None and advisor.available:
        on_wait = None
        if emit is not None:
            # 这类调用开着思考，正常也要两到八分钟；不报的话页面这段时间没有任何动静
            what = "换片区" if jump else f"给第 {step} 个名额的候选"
            on_wait = _llm_wait_report(what, emit, len(state["records"]), policy.max_calls)
        try:
            pick = llm_hooks.run_quota_proposal(policy, state, advisor, inrun_cfg, step, entry,
                                                role="jump" if jump else None, fallback=periodic, on_wait=on_wait)
        except Exception:  # noqa: BLE001 红线：LLM 失败绝不阻塞选点
            logger.exception("[%s] LLM quota proposal failed, degrading", entry["index"])
            pick = None
        if not pick:
            entry.setdefault("fallback", "LLM 没有给出可用的候选，这一步退回采集函数选点")
        if jump and (not pick or pick["role"] != "jump"):
            # 没换成片区（LLM 没给点，或者候选都不够远、改按这一步的周期名额取了）：算一场没换成的
            policy.jump_failed(state)
        if pick and emit is not None:
            took = entry.get("latency_s")
            emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
                  "best_metrics": {},
                  "message": ("换片区：大模型给出了新片区的落点" if pick["role"] == "jump"
                              else f"第 {step} 个名额：大模型给出了候选")
                  + f"（{entry.get('model') or '大模型'}"
                  + (f"，用时 {took:.0f} 秒" if isinstance(took, (int, float)) else "") + "）",
                  "batch_logs": [], "waves_dict": {}})
        # 结果怎么被采用（采纳了哪个角色的候选、落到了第几个点；没采纳的原因）补到任务库里这次调用的记录上
        text, point, meta = llm_hooks.quota_explanation(
            policy, {**entry, "target_role": (pick or {}).get("target_role") or ("jump" if jump else periodic)}, pick, step)
        llm_store.explain(entry.pop("call_id", None), point, text, meta)
        if pick:
            entry.update(role=pick["role"], target_role=pick["target_role"], item=pick["item"])
            info = {k: entry[k] for k in ("ordinal", "proposer", "role", "target_role", "item", "trigger", "stuck", "attempt")
                    if k in entry}
            return (pick["x"], pick["label"], info), entry
    else:
        entry["fallback"] = "LLM 不可用，这一步退回采集函数选点"
    return None, entry


def execute_cold_bo(task_id, policy, state, evaluate, emit, is_stopping, advisor=None, reopen=None,
                    deferred_warm=None, inrun_cfg=None):
    """Stop between attempts or at the CST interrupt, preserving a single row per attempt.
    deferred_warm：可调用，基准点落地后请 LLM 给开局建议点；没有就跳过。
    inrun_cfg：名额的 LLM 提议者用的提示词上下文（管型节、规律、思考预算）。"""
    pending = state["pending"]
    if pending is not None:
        emit(_record_attempt(task_id, policy, state, pending, {"error": "上次运行在仿真提交后退出"},
                             0, "interrupted"))
    consecutive_errors = 0
    while not is_stopping():
        # 软暂停：点间隙等待用户/Agent 指令（CST 保持打开，state 可被 agent 工具实时修改）
        _pause_file = ARCHIVE_ROOT / task_id / "pause_requested"
        if _pause_file.exists():
            with waiting_at_pause(task_id):
                emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
                      "best_metrics": {}, "telemetry": {"阶段": "已暂停"},
                      "message": "优化已暂停（当前这个点算完后停下）。点页面上的“继续运行”接着算",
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

        if deferred_warm is not None and not state.get("warm_done") and policy.warm_pending(len(state["records"])):
            # 轮到开局建议点了：现在才请 LLM。默认在基准点落地之后，实测取本次运行的第 1 个点；建议点排在最后时在铺开点和
            # 联合扰动点之后，实测取到这时为止的全部点。失败按纯铺开开局，不重试
            try:
                deferred_warm()
            except Exception:  # noqa: BLE001 红线：LLM 环节任何异常不阻塞任务
                logger.exception("[%s] deferred LLM warm start failed, degrading", task_id)
            state["warm_done"] = True
        forced, quota_entry = quota_proposal(policy, state, advisor, inrun_cfg, emit)
        if quota_entry is not None:
            state.setdefault("quota_log", []).append(quota_entry)
            if quota_entry.get("trigger") == "stuck":
                logger.info("[%s] 换片区：%s", task_id, forced[1] if forced else
                            "没换成，退回采集函数（" + quota_entry.get("fallback", "") + "）")
            else:
                logger.info("[%s] 名额 %s：%s", task_id, quota_entry["ordinal"],
                            "退回采集函数（" + quota_entry["fallback"] + "）" if "fallback" in quota_entry
                            else forced[1])
            if "fallback" in quota_entry:
                # 提醒：这一步没拿到大模型的点，照常由采集函数选（只提醒，不改流程）
                what = "卡住后的换片区" if quota_entry.get("trigger") == "stuck" else f"第 {quota_entry['ordinal']} 个名额"
                emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
                      "best_metrics": {},
                      "message": f"提醒：{what}没生效（{quota_entry['fallback']}）",
                      "batch_logs": [], "waves_dict": {}})
        proposal = policy.propose(state, forced=forced)
        if proposal is None:
            return "completed"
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
        "projectRevision": policy.config.get("projectRevision"),
        "completed": len(records), "budget": policy.max_calls, "objective": policy.objective,
        "constraints": [{"metric": b.metric, "min": b.low if b.low != -float("inf") else None,
                         "max": b.high if b.high != float("inf") else None} for b in policy.limits],
        "best_feasible": best, "pre_confirmation_candidate": candidate,
        "candidate_confirmed": all(r["feasible"] for r in repeats) if repeats and status == "completed" else None,
        "sensitivity_per_normalized_range": policy.sensitivity_report(records),
        "variable_names": policy.names, "parameters_by_point": parameters, "records": records,
        "warm_start": state.get("warm_start"), "quota_log": state.get("quota_log"),
    })


def run_cold_bo_task(task_id, config_dict, ws_manager, loop, task_status_flags, *, resume_revision=None):
    def emit(payload):
        asyncio.run_coroutine_threadsafe(ws_manager.send_to_task(json.dumps(payload, ensure_ascii=False), task_id), loop)

    def is_stopping():
        return task_status_flags.get(task_id) in {"stopping", "stopped"}

    status, message = "error", "CST 贝叶斯优化 BO 未完成"
    env = project = policy = state = None
    work = None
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
            warm_cfg = dict(llm_cfg.get("warmStart") or {})
            # 开局建议点排在铺开点和联合扰动点之后（warmStart.afterSpread，12-09）：先给最后几个铺开槽位留位，轮到时再请 LLM，
            # 那时它能看到这些点的实测。仿真次数和调用次数都不变。要在第一次读开局点表之前定下来
            plan = state.get("opening_plan")
            if plan:
                # 续跑以存档的有序点表为准。已提交点由 pending 处理，其余从 len(records) 接着取。
                policy._initial = plan["points"]
                policy.warm_last = plan["warm_last"]
                policy.warm_reserve = plan["warm_reserve"]
            elif warm_cfg.get("afterSpread") and (state.get("warm_done") or (advisor is not None and advisor.available)):
                # 旧断点没有完整点表，已取过建议时仍按原配置恢复顺序。
                policy.warm_last = True
                try:
                    policy.warm_reserve = max(1, int(warm_cfg.get("count", 4)))
                except (TypeError, ValueError):
                    policy.warm_reserve = 4
            # 这次启动之前做过开跑前体检、用户确认过角色对应表：角色表按工程存下来，结果和用户的选择记进任务记录
            # （开跑前的体检本身在建任务之前跑，见 engine/precheck.py）
            decision = (config_dict.get("algo", {}).get("bo") or {}).get("precheckDecision")
            if decision and not state["records"]:
                try:
                    precheck.record_in_task(task_id, config_dict, decision, ARCHIVE_ROOT)
                except Exception:  # noqa: BLE001 红线：体检记录写不进去不挡任务
                    logger.exception("[%s] 体检记录写进任务失败", task_id)

            from cst.interface import DesignEnvironment

            source = Path(config_dict["cstPath"])
            folder.mkdir(parents=True, exist_ok=True)
            # 这个任务打开的 .cst：设置页“工程副本”选了复制，就是副本目录里的那一份（默认在本任务的归档目录，
            # 填了副本目录就在那里），续跑时沿用；选了不复制就是源工程本身。见 engine/job_files.py
            work = Path(working_project(task_id, source, ARCHIVE_ROOT,
                                        expected_revision=resume_revision or config_dict.get("projectRevision")))

            env = DesignEnvironment.new()
            env.set_quiet_mode(True)
            try:
                holder["pid"] = int(env.pid())       # 关工程卡住时要结束的就是这个进程
            except Exception:  # noqa: BLE001 拿不到进程号就不做这一层保险
                pass
            project = env.open_project(str(work))
            holder["env"], holder["project"] = env, project
            cfg = {**config_dict["env"], "task_id": task_id, "jobName": task_id, "requireFreshResults": True}
            if policy.parameter_decimals is not None:
                names = [*policy.names, policy.slot_start] if policy.centered_slot else policy.names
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
                killed = False
                for key, what in (("project", "工程"), ("env", "环境")):
                    # 进程已经被结束时不再去断开环境：接口对象已经失效，只会报错
                    resource = holder.pop(key, None)
                    if resource is not None and not killed:
                        killed = _close_cst(resource, task_id, what, holder.get("pid")) == "killed"
                if killed:
                    _drop_stale_lock(work, task_id)
                lock = work.with_suffix("") / "Model.lok"
                waited = 0.0
                while lock.exists() and waited < 90.0:
                    _t.sleep(3.0)
                    waited += 3.0
                new_env = DesignEnvironment.new()
                new_env.set_quiet_mode(True)
                holder["env"] = new_env
                try:
                    holder["pid"] = int(new_env.pid())
                except Exception:  # noqa: BLE001
                    pass
                holder["project"] = new_env.open_project(str(work))

            # 腔数、半径和磁场都手填时不需要几何描述，仍须检查实际打开工程声明的单位。
            if policy.check_project_units(work):
                advisor = None
            if advisor is not None and advisor.available and warm_cfg.get("laws") is None and not decision:
                # agent 语义绑定（规律里说的参数是哪一个，缓存在规律库；初始设计惰性求值会读到）。
                # 规律由配置显式给出的试验不做绑定：那些规律不来自库，也不让库的 agent 改写它们。
                # 这次启动之前做过开跑前体检的，绑定已经在体检里做完，不再调一次
                lawlib.agent_bind(policy.names, advisor, values=policy.physical(policy.anchor),
                                  scope=config_dict)
            # 续跑：开局建议点随检查点保存，直接沿用。不沿用时 initial 列表里 LLM 的位置会变成铺开点，
            # 还没仿真的建议点被静默顶掉（propose 按记录数取 initial[count]）。
            policy.warm_points = [list(x) for x in (state.get("warm_points") or [])]
            wants_warm = bool(advisor is not None and advisor.available and warm_cfg)
            # 需要组装提示词上下文的情形：全新任务，或者续跑时建议点还没定（基准点落地后的 LLM 还没问）；
            # 或者名额的提议者是 LLM 而提示词上下文还没组装（续跑时 warm_cfg 是空的）。
            # 不带 LLM 的任务也要读一次管型：救活和工作比约束等着管型描述里的管子参数
            # LLM 可用时，搜索阶段有两种步由它直接设计：周期名额（配了的话）和卡住后的换片区，共用开局的提示词上下文
            llm_designs = advisor is not None and advisor.available
            # 无可用模型时按表中现有点执行。此后即使模型重新可用，也不能回头替换已用过的槽位。
            if not wants_warm:
                state["warm_done"] = True
            needs_warm = wants_warm and not state.get("warm_done")
            needs_inrun = llm_designs and warm_cfg.get("structure") == "geometry" and not warm_cfg.get("tube")
            if needs_warm or needs_inrun or policy.uses_tube_physics():
                prepare_warm_start(policy, work, warm_cfg, task_id)
            if policy.unit_conflict:
                advisor, needs_warm, llm_designs = None, False, False
                _skip_incompatible_warm_points(policy, state)
                logger.warning("[%s] %s，跳过起振修复、工作比及大模型建议", task_id, policy.unit_conflict)
            reminder = startup_reminder(policy, advisor, warm_cfg)
            if reminder:
                emit({"type": "progress", "gen": 0, "total_gen": policy.max_calls, "best_metrics": {},
                      "message": reminder, "batch_logs": [], "waves_dict": {}})
            deferred_warm = None
            # LLM 直接设计的步复用开局的提示词上下文（管型节、规律）；固定要三个角色的候选，思考预算由 llmAssist.quota 给
            inrun_cfg = {**warm_cfg, "count": 3, **(llm_cfg.get("quota") or {})} if llm_designs else None
            if needs_warm:
                # 基准点仿真之后再问 LLM：真正的调用在 execute_cold_bo 的循环里，基准点落地后。
                # 实测只取本次运行的第 1 个点；不查归档，也不用配置里手写的
                def deferred_warm():
                    return run_deferred_warm_start(policy, state, advisor, warm_cfg, task_id, emit)
            status = execute_cold_bo(task_id, policy, state, evaluate, emit, is_stopping,
                                     advisor=advisor, reopen=reopen_project,
                                     deferred_warm=deferred_warm, inrun_cfg=inrun_cfg)
            best = policy.best(state["records"])
            if status == "stopped":
                message = "BO 已停止，断点已保存"
            elif best:
                message = f"已完成 {len(state['records'])} 次尝试。当前已实算最优达标点为第 {best['index']} 点"
            else:
                message = f"已完成 {len(state['records'])} 次尝试，本轮未找到满足全部约束的点"
    except Exception as exc:
        logger.exception("[%s] Cold BO failed", task_id)
        status, message = "error", str(exc)
    finally:
        # 关工程、断开环境，带着超时：求解器还在跑、或者前端卡住时 close() 一直不返回（12-11 点了终止，CST 不退出，
        # 后端一直停在 stopping）。到时间就结束这个任务自己起的 CST 进程，任务照常收尾。
        killed = False
        for resource, what in ((holder.get("project", project), "工程"), (holder.get("env", env), "环境")):
            # 进程已经被结束时不再去断开环境：接口对象已经失效，只会报错
            if resource is not None and not killed:
                killed = _close_cst(resource, task_id, what, holder.get("pid")) == "killed"
        if killed and work is not None:
            _drop_stale_lock(work, task_id)
        if state is not None and folder.is_dir():
            try:
                # In case a database write failed, export only the durable checkpoint.
                _write_summary(folder, policy, _load_state(task_id, policy), status)
            except Exception:
                logger.exception("[%s] BO summary could not be written", task_id)
                message += "。summary.json 写入失败，实算记录仍在任务库中"
        # 任务已经结束，没解除的软暂停请求作废：不然下次从断点续跑，一上来就停在点间隙
        pause_file = ARCHIVE_ROOT / task_id / "pause_requested"
        if pause_file.exists():
            try:
                pause_file.unlink()
            except OSError:
                logger.exception("[%s] pause flag could not be removed", task_id)
        with SessionLocal.begin() as db:
            db.query(Task).filter(Task.id == task_id).update({"status": status})
            if status == "completed":
                db.query(Checkpoint).filter(Checkpoint.task_id == task_id).delete()
            elif state is not None:
                remember_work_revision(db.get(Checkpoint, task_id), work)
        task_status_flags[task_id] = status
        payload = {"type": "finish" if status == "completed" else status, "message": message}
        if status == "completed":
            payload["total_gen"] = len(state["records"])
        emit(payload)
        # LLM-5 复盘与机制报告：任务终态后运行，产物落归档目录，不阻塞任务状态
        if status in {"completed", "stopped"}:
            try:
                closing_review(task_id, policy, state, advisor, llm_cfg, folder, emit)
            except Exception:  # noqa: BLE001 红线：复盘只是报告，写不出来也不能从收尾里抛出去
                logger.exception("[%s] closing review failed", task_id)
        # 工程副本：设置页选了“复制，成功后删除”时，跑完的任务不留副本（停下的留着给续跑）。放在最后一步，
        # 前面的收尾都不再需要工程文件夹
        if status == "completed":
            remove_working_project(task_id, config_dict["cstPath"], ARCHIVE_ROOT)


REVIEW_REQUEST = (
    "优化任务已完成。先用工具查最终任务状态和灵敏度数据（每个工具一次调用就返回全部内容），"
    "然后复盘可行性、指标与参数变化，分别列出搜索结果和最优点同参数复算结果。未复算或结果不一致要说明。"
    "缺少可比的可行基准时不得宣称提升。区分仿真错误和不满足约束，提出下一轮建议。"
    "解释机制时查询知识库，只引用有出处且条件相符的材料。机制假设标注推断和验证办法，"
    "无诊断证据时不能声称观察到模式竞争、电子群聚或场分布改变。资料不足就明确说明。"
    "这次运行已经结束，只写报告：不要提议或执行调整信赖域这类操作。"
)


def closing_review(task_id, policy, state, advisor, llm_cfg, folder, emit):
    """收尾复盘（_closing_review），做完把查知识库用的向量模型卸掉：它只在这里用，常驻在后端进程里约 2.7 GB，
    下一个任务的 CST 会报内存紧张（12-11）。"""
    try:
        _closing_review(task_id, policy, state, advisor, llm_cfg, folder, emit)
    finally:
        release_rag_model()


def release_rag_model():
    """卸掉收尾复盘加载的向量模型；卸不掉不影响别的。"""
    try:
        from . import rag_local
        rag_local.unload_model()
    except Exception:  # noqa: BLE001 红线：复盘只是报告，卸载失败也不能从收尾里抛出去
        logger.exception("rag model unload failed")


def _closing_review(task_id, policy, state, advisor, llm_cfg, folder, emit):
    """收尾复盘：任务终态后运行，产物落归档目录，不阻塞任务状态。
    优先走带工具的 agent（查得到这次运行的状态、灵敏度和知识库）；它不可用、出错、或者没写出回复时，
    走不带工具的复盘（llm_hooks.run_review，使用同一资料审查规则）。两条都不出报告时什么都不写。"""
    if not (advisor is not None and advisor.available and policy is not None and state is not None
            and llm_cfg.get("report", True) and policy.best(state["records"]) is not None
            and len(state["records"]) > len(policy.initial)):
        return
    agent_review = None
    try:
        # agent 现在用不用得上现在才判断：后端启动时还没配置大模型的话，导入时判断会一直是“不可用”
        if get_agent is not None and get_agent()[0] is not None:
            agent_review = run_agent(task_id, policy, state, REVIEW_REQUEST,
                                     permission=llm_cfg.get("permission", "report_only"))
    except Exception:  # noqa: BLE001
        logger.exception("[%s] Agent review failed, falling back", task_id)

    if agent_review and not agent_review.get("error"):
        review_text = agent_review["reply"]
        (folder / "llm").mkdir(parents=True, exist_ok=True)
        (folder / "llm" / "review.json").write_text(
            json.dumps({"agent_reply": review_text,
                        "tool_calls": agent_review.get("actions", [])},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        # 这次复盘里模型的调用（我们发了什么、它怎么想、调了什么工具、工具返回了什么）记进任务库
        llm_store.record_agent_turn(task_id, agent_review.get("messages"), agent_review.get("actions"))
        emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
              "best_metrics": {}, "telemetry": {"阶段": "AI 复盘报告",
              "工具调用": [a["tool"] for a in agent_review.get("actions", [])]},
              "message": f"AI 复盘报告已生成（在“任务记录”里看）：{review_text[:150]}",
              "batch_logs": [], "waves_dict": {}})
        return
    try:
        review = llm_hooks.run_review(policy, state, advisor)
    except Exception:  # noqa: BLE001
        logger.exception("[%s] LLM review failed", task_id)
        review = None
    if review:
        summary = str(review["json"].get("summary") or "")[:120]
        (folder / "llm").mkdir(parents=True, exist_ok=True)
        (folder / "llm" / "review.json").write_text(
            json.dumps(review["json"], ensure_ascii=False, indent=2), encoding="utf-8")
        llm_store.explain((review.get("meta") or {}).get("call_id"), None,
                          "收尾复盘报告：任务结束后生成，只出报告、不改配置。",
                          {"summary": review["json"].get("summary")})
        emit({"type": "progress", "gen": len(state["records"]), "total_gen": policy.max_calls,
              "best_metrics": {}, "telemetry": {"阶段": "LLM 复盘报告"},
              "message": f"LLM 复盘与机制报告已生成：{summary}（在“任务记录”里看）",
              "batch_logs": [], "waves_dict": {}})
