"""逐点 BO 的只读开跑计划。预览和启动都按当前工程、已确认角色与历史重新计算。"""
import logging
import math
from pathlib import Path
from statistics import median

from pydantic import ValidationError

from schemas import OptimizationConfig
from . import precheck, task_reuse
from .bo_cold import COLD_BO_TYPES, ColdBO, validate_cst_targets, validate_fluctuation_pair
from .job_files import check_project_revision


def validate_request(config):
    """所有新建优化任务的通用条件。"""
    if not config.cstPath.strip():
        raise ValueError("CST 项目路径不能为空")
    if not any(p.opt for p in config.paramsList):
        raise ValueError("请至少选择一个优化变量")
    if not config.targetsList:
        raise ValueError("请至少配置一个优化目标")
    if config.algo.nPop < 1 or config.algo.nGen < 1:
        raise ValueError("种群数量和迭代代数必须大于 0")
    if config.algo.type in COLD_BO_TYPES and config.algo.bo is None:
        from schemas import BoConfig
        config.algo.bo = BoConfig()
    if config.algo.type not in COLD_BO_TYPES:
        validate_fluctuation_pair(config.targetsList)
        validate_cst_targets(config.targetsList)
        if config.algo.type not in ("BO", "PSO", "SAEA-GA"):
            raise ValueError("不支持的优化算法")
        from .task_saea import injection_vector, _batch_parameters
        names, bounds, _ = _batch_parameters(config.model_dump())
        if config.algo.type == "SAEA-GA":
            if config.algo.nPop < 2:
                raise ValueError("遗传算法每代至少需要两个个体")
            if config.algo.ga is None:
                from schemas import GaConfig
                config.algo.ga = GaConfig(recCode="xovdp", pc=.7, mutCode="mutuni", pm=.25)
            ga = config.algo.ga
            if not 0 <= ga.pc <= 1 or not 0 <= ga.pm <= 1:
                raise ValueError("交叉和变异概率必须在 0 到 1 之间")
            limits = ga.autoMutRange
            if ga.useAutoMut and (not limits or len(limits) != 2 or not 0 <= limits[0] <= limits[1] <= 100):
                raise ValueError("自动变异阶段须按顺序填写两个 0 到 100 之间的百分数")
        if config.algo.type in ("PSO", "SAEA-GA"):
            injection_vector(config.algo.injectJson, names, bounds)
        validate_batch_targets(config.targetsList)
        if config.algo.bo and config.algo.bo.maxCalls is not None:
            raise ValueError("只有逐点 BO 支持锁定总仿真次数，请移除其他算法的 maxCalls")


def validate_batch_targets(targets):
    """旧批次算法使用软惩罚。把界面约定的频谱默认值写入可保存的实际配置。"""
    from .bo_cold import FREQUENCY_METHODS, required_number
    if not any(t.get("mode") != "display_only" for t in targets):
        raise ValueError("至少需要一个计分目标")
    for target in targets:
        mode = target.get("mode", "maximize")
        if mode == "display_only":
            continue
        name = target["name"]
        if (mode not in ("target", "minimize", "maximize") or not (target.get("path") or "").strip()
                or required_number(target.get("weight", 1), name + "权重") < 0
                or required_number(target.get("reference_scale", 1), name + "参考尺度") <= 0):
            raise ValueError(f"{name} 需填写目标模式、结果路径、正参考尺度及非负权重")
        constraints = target.get("constraints")
        if constraints is None:
            constraints = {}
        if not isinstance(constraints, dict) or not isinstance(constraints.get("enable", False), bool):
            raise ValueError(f"{name} 的约束格式无效")
        method = target.get("extractMethod", "time_mean")
        if constraints.get("enable") and constraints.get("max_fluc") is not None:
            if (method != "time_mean" or constraints.get("fluc_type", "relative") not in ("relative", "absolute")
                    or required_number(constraints["max_fluc"], name + "波动上限") < 0):
                raise ValueError(f"{name} 需要时域均值、有效的波动类型和非负波动上限")
        if mode == "target":
            center = required_number(target.get("target_val"), name + "目标值")
            if method in FREQUENCY_METHODS and center <= 0:
                raise ValueError(f"{name} 的目标频率须大于零")
            width = required_number(target.get("tolerance", 0), name + "容差")
            if width < 0:
                raise ValueError(f"{name} 容差不能为负数")
            if constraints.get("enable"):
                if constraints.get("max_diff") is not None and required_number(
                        constraints["max_diff"], name + "最大偏离") < width:
                    raise ValueError(f"{name} 最大偏离不能小于目标容差")
                if method in FREQUENCY_METHODS:
                    if constraints.get("max_side_ratio") is None:
                        constraints["max_side_ratio"] = 10.0
                    target.setdefault("tolerance", width)
                    soft = required_number(constraints["max_side_ratio"], name + "杂模比上限")
                    hard = constraints.get("max_side_ratio_B")
                    if soft < 0 or (hard is not None and required_number(hard, name + "杂模比失效线") < soft):
                        raise ValueError(f"{name} 杂模比上限须非负且不能大于失效线")
        elif constraints.get("enable"):
            low = required_number(constraints["min"], name + "下限") if constraints.get("min") is not None else -math.inf
            high = required_number(constraints["max"], name + "上限") if constraints.get("max") is not None else math.inf
            if low > high:
                raise ValueError(f"{name} 的下限不能大于上限")


def _policy(config, run_root):
    source = Path(config["cstPath"])
    if source.suffix.lower() != ".cst" or not source.is_file():
        raise ValueError("请选择存在的 .cst 项目文件")
    validate_cst_targets(config["targetsList"])
    # 只读回已确认过的角色。这里不能调用会请求大模型、写暂存报告的 precheck.run。
    precheck.validate_precheck(config, run_root)
    precheck.with_saved_roles(config, run_root)
    return ColdBO(config)


def _budget(policy, limit, *, unknown_history=False):
    # 历史可能在预览之后增多。按用户请求的复验数留位，开跑时再按真实排入的点计数。
    verify = policy.reuse["verify"] if policy.reuse["enabled"] else 0
    fixed = policy.opening_count + policy.confirm_calls + policy.magic_calls
    reserved = fixed + policy.search_calls + verify
    joint = [p for p in policy.initial if p.get("pair")]
    spread = sum(p["label"] in ("铺开", "开局建议") for p in policy.initial)
    return {"opening": policy.opening_count, "search": policy.search_calls,
            "spread_requested": policy.hybrid_random, "spread_actual": spread, "joint_actual": len(joint),
            "spread_skipped": max(0, policy.hybrid_random - spread),
            "joint_pairs": [[policy.names[i] for i in p["pair"]] for p in joint],
            "confirmation": policy.confirm_calls + policy.magic_calls, "verify_requested": verify,
            **({"magic": 1, "cst_confirmation": 0} if policy.magic_calls else {}),
            "verify_used": len(policy.reuse_points), "limit": limit,
            "upper_bound": reserved if unknown_history else policy.total_solves,
            "reserved_total": reserved, "minimum": fixed + verify + 1}


def _check_limit(budget):
    limit = budget["limit"]
    if limit is not None and max(budget["reserved_total"], budget["upper_bound"]) > limit:
        raise ValueError(
            f"总仿真上限为 {limit} 次，开局 {budget['opening']}、搜索 {budget['search']}、"
            f"复核 {budget['confirmation']}、预留历史复验 {budget['verify_requested']}，"
            f"合计 {budget['reserved_total']} 次。搜索至少保留 1 点，请重新核算预算。")


def _adopt(policy, *, db=None, factory=None):
    """只用调用者明确提供的会话或工厂。未授权历史库时严禁回落到默认数据库。"""
    policy.validate_grid_budget()
    if not policy.reuse["enabled"]:
        history = task_reuse.plan(policy)  # 复用关闭时引擎直接返回空计划
        status = "disabled"
    elif db is None and factory is None:
        history = task_reuse.blank(policy, "未提供历史数据库，尚未核验复用和复验点")
        status = "not_checked"
    else:
        try:
            if db is None:
                history = task_reuse.plan(policy, factory=factory)
            else:
                with db.no_autoflush:
                    history = task_reuse.plan(policy, db=db)
            status = "ok" if history["candidates"] else "empty"
        except Exception:
            if factory is not None:
                logging.getLogger(__name__).exception("启动前无法读取可复用历史")
            history = task_reuse.blank(policy, "无法读取可复用历史，未安排复验")
            status = "unavailable"
    policy.adopt_reuse(history)
    return status


def needs_baseline_check(policy):
    """启动时用当前工程复核。能列出路径但抽样提取失败时也要保护剩余预算。"""
    config = policy.config
    if config["algo"]["type"] not in COLD_BO_TYPES:
        return False
    folder = Path(config["cstPath"]).with_suffix("") / "Result"
    if not folder.is_dir() or not any(folder.iterdir()):
        return True
    from .cst_external import preview_cst_results
    try:
        sample = preview_cst_results(config, list(policy.targets.values()), sample_result=True)
    except Exception:
        # 已有结果因占用或版本不匹配而无法抽查时，也不能任由错误路径消耗整轮预算。
        return True
    if sample["missing"]:
        raise ValueError("已保存的 CST 结果树中未找到：" + "、".join(sample["missing"]))
    return not sample.get("runs_checked")


def _estimate(config, db, calls):
    """只统计同源、同版本的有效求解计时。与是否复用设计点无关。"""
    from database import Task, Individual
    key = task_reuse._project_key(config["cstPath"])
    revision = config.get("projectRevision")
    if not revision or db is None or not calls:
        return None
    times = []
    with db.no_autoflush:
        for task in db.query(Task).filter_by(status="completed"):
            saved = task.config_json
            if (not isinstance(saved, dict) or saved.get("projectRevision") != revision
                    or task_reuse._project_key(saved.get("cstPath")) != key
                    or (task.cst_path and task_reuse._project_key(task.cst_path) != key)
                    or saved.get("cstDataset")):
                continue
            samples = db.query(Individual.metrics_json).filter_by(task_id=task.id)
            for (metrics,) in samples:
                meta = metrics.get("_bo") if isinstance(metrics, dict) else None
                if not isinstance(meta, dict) or meta.get("status") not in ("feasible", "infeasible") or meta.get("error"):
                    continue
                seconds = meta.get("seconds")
                if type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0:
                    times.append(seconds)
    if times:
        typical = median(times)
        return {"samples": len(times), "median_seconds": round(typical, 3),
                "calls": calls, "seconds": math.ceil(typical * calls)}


def prepare_start(config, *, factory, run_root=None):
    """在已校验工程摘要的新任务配置上冻结计划。启动只验预算，绝不改动 nGen。"""
    from .cst_wrapper import validate_project_parameters
    validate_project_parameters(config)
    policy = _policy(config, run_root)
    limit = (config["algo"].get("bo") or {}).get("maxCalls")
    if limit is not None:
        _check_limit(_budget(policy, limit, unknown_history=True))
    _adopt(policy, factory=factory)
    _check_limit(_budget(policy, limit))
    config["bo_reuse_plan"] = policy.reuse_report
    config["bo_total_calls"] = policy.max_calls
    if needs_baseline_check(policy):
        config["bo_verify_baseline"] = True


def _history_summary(policy, status):
    history = policy.reuse_report
    candidates = history["candidates"]
    # 整项任务未通过时由 source.reason 说明。逐点排除只带每类计数和一个示例，
    # 避免把整份设计参数表传给浏览器，也不修改启动时保存的复用计划。
    grouped = {}
    for row in history["excluded"]:
        cause = row["cause"]
        group = grouped.setdefault(row["source"], {}).setdefault(cause, {
            "cause": cause, "label": task_reuse.REUSE_CAUSES.get(cause, "其他"),
            "count": 0, "example": row["reason"],
        })
        group["count"] += 1
    sources = [{**t, "exclusion_reasons": list(grouped.get(t["task"], {}).values())}
               for t in history["tasks"]]
    models = [{"key": m["key"], "count": m["count"], "total": m["total"],
               "excluded": len(m["excluded"]), "examples": m["excluded"][:3]} for m in policy.admission([])]
    return {"status": status, "reason": history.get("reason"), "sources": sources,
            "usable": len(candidates), "feasible": sum(bool(c["feasible"]) for c in candidates),
            "excluded": len(history["excluded"]), "duplicates": history["duplicates"], "models": models}


def _check_project(policy, report, sample_result):
    """用已保存的数据核对名称及路径。没有 Result 的首次仿真不能按错误阻断。"""
    from .cst_external import NoSavedResults, preview_cst_results
    from .cst_wrapper import parse_cst_parameters, NoEditableParameters

    source = Path(policy.config["cstPath"])
    errors, warnings = report["errors"], report["warnings"]
    try:
        params = parse_cst_parameters(str(source), require_numeric=True)
    except NoEditableParameters as exc:
        errors.append(str(exc))
        params = {}
    except (OSError, ValueError):
        params = {}
    if not params:
        warnings.append("未读到工程中的可编辑数值参数，请核对变量名称和基准值。")
    else:
        missing = {p["name"] for p in policy.config["paramsList"]}.difference(params)
        if missing:
            errors.append("工程可编辑参数中未找到：" + "、".join(sorted(missing)))
    if policy.config.get("projectParameterStamp"):
        from .project_evidence import parameter_stamp
        if parameter_stamp(source, params) != policy.config["projectParameterStamp"]:
            errors.append("工程参数来源、复制模式或原始数值已改变，请重新读取工程。")
    changed = [p["name"] for p in policy.config["paramsList"]
               if p["name"] in params and p.get("val") != params[p["name"]]]
    if changed:
        warnings.append("以下变量的配置基准与工程原值不同，请确认：" + "、".join(changed))
    conflict = policy.check_project_units(str(source))
    if conflict:
        warnings.append(str(conflict))

    results = report["results"]
    omitted = [t["name"] for t in policy.config["targetsList"] if t["name"] not in policy.targets]
    if omitted:
        warnings.append("以下目标缺少结果路径，不会参与优化：" + "、".join(omitted))
    def pending():
        results["status"] = "missing"
        if policy.config["algo"]["type"] in COLD_BO_TYPES:
            report["needs_baseline_check"] = True
            warnings.append("尚无已保存的结果。首次基准仿真将核验结果路径和读数，计入总次数。读取失败会暂停，可修正路径后继续。")
        else:
            warnings.append("工程尚无可读结果，请先核对路径。")

    folder = source.with_suffix("") / "Result"
    if not folder.is_dir():
        pending()
        return
    try:
        results.update(preview_cst_results(policy.config, list(policy.targets.values()), sample_result=sample_result))
    except NoSavedResults:
        pending()
        return
    except Exception as exc:
        if not any(folder.iterdir()):
            pending()
            return
        results["status"] = "unverified"
        warnings.append(f"无法核实已保存的 CST 结果路径或抽样读数：{exc}")
        if policy.config["algo"]["type"] in COLD_BO_TYPES:
            report["needs_baseline_check"] = True
            warnings.append("首次基准仿真会核验读数，若读取失败，将暂停后续求解。")
        return
    if results["missing"]:
        errors.append("已保存的 CST 结果树中未找到：" + "、".join(results["missing"]))


def preview_bo(config, max_calls=None, *, db, run_root=None, sample_result=False, auto_cold_start=False):
    """返回只读报告。外部 Agent 传只读 SQLAlchemy Session，传 None 表示不查历史。

    有总上限时只在预览副本上反算搜索点，实际启动必须提交确认后的 nGen 和 bo.maxCalls。
    """
    report = {"status": "blocked", "errors": [], "warnings": [],
              "budget": {"opening": None, "search": None, "confirmation": None,
                         "verify_requested": None, "verify_used": None,
                         "upper_bound": None, "reserved_total": None, "minimum": None, "limit": None},
              "history": {"status": "not_checked", "usable": 0, "feasible": 0, "sources": [], "models": []},
              "project": {"revision": None}, "results": {"status": "not_checked"}}
    try:
        request = OptimizationConfig.model_validate(config)
        validate_request(request)
        if request.algo.type not in COLD_BO_TYPES:
            raise ValueError("预览只支持逐点 BO（BO-COLD、BO-ONLINE）")
        cfg = request.model_dump()
        if max_calls is None:
            max_calls = (cfg["algo"].get("bo") or {}).get("maxCalls")
        if max_calls is not None and (type(max_calls) is not int or max_calls < 1):
            raise ValueError("maxCalls 必须是正整数")
        if max_calls is not None and cfg["algo"].get("bo") is not None:
            cfg["algo"]["bo"]["maxCalls"] = max_calls
        report["budget"]["limit"] = max_calls
        cfg["projectRevision"] = report["project"]["revision"] = check_project_revision(cfg)
        policy = _policy(cfg, run_root)
        report["objective"] = policy.objective
        report["project"]["roles"] = {k: policy.named(k) for k in policy.roles if policy.named(k)}
        report["project"]["idle_modules"] = policy.idle_modules()
        if max_calls is not None:
            minimum = _budget(policy, max_calls)["minimum"]
            suggested = max(1, max_calls - minimum + 1)
            if suggested != policy.search_calls:
                cfg["algo"]["nGen"] = suggested
                # 已完成的体检绑定原配置。改预算后不能拿旧体检给新配置放行。
                if (cfg["algo"].get("bo") or {}).get("precheckId"):
                    precheck.validate_precheck(cfg, run_root)
                policy = ColdBO(cfg)
        report["budget"] = _budget(policy, max_calls, unknown_history=True)
        # MCP 可在同一次只读事务里确认零候选后收回预留的复验次数。
        # 网页和启动流程仍严格核验用户提交的预算，不自动调整策略。
        resolve_history = auto_cold_start and policy.reuse["enabled"] and db is not None
        if not resolve_history:
            _check_limit(report["budget"])
        status = _adopt(policy, db=db)
        if resolve_history and status == "empty":
            previous = _history_summary(policy, status)
            requested = policy.reuse["verify"]
            cfg["algo"]["bo"]["reuse"] = {"enabled": False, "verify": 0}
            if max_calls is not None:
                cfg["algo"]["nGen"] = max(1, max_calls - policy.opening_count - policy.confirm_calls - policy.magic_calls)
            policy = _policy(cfg, run_root)
            status = _adopt(policy, db=db)
            report["cold_start"] = {
                "reason": "本次核验可复用设计为 0，已关闭本次历史复用和复验，按总上限重新分配搜索次数。",
                "requested_verify": requested, "screening": previous,
            }
        if resolve_history:
            _check_limit(_budget(policy, max_calls, unknown_history=True))
        unchecked = status in {"unavailable", "not_checked"}
        report["history"] = _history_summary(policy, status)
        report["budget"] = _budget(policy, max_calls, unknown_history=unchecked)
        if unchecked:
            report["warnings"].append(report["history"]["reason"])
        _check_project(policy, report, sample_result)
        if not report["errors"] and db is not None:
            try:
                duration = _estimate(cfg, db, report["budget"]["upper_bound"] - policy.magic_calls)
                if duration:
                    report["duration"] = duration
            except Exception:
                logging.getLogger(__name__).debug("无可用历史耗时", exc_info=True)
        # 避免把读取期间换掉的源工程和前一步的历史/预算误报为同一版。
        check_project_revision(cfg)
    except ValidationError as exc:
        for problem in exc.errors(include_input=False):
            field = ".".join(map(str, problem["loc"]))
            reason = {"missing": "缺少必填值", "int_type": "必须填写整数", "finite_number": "必须填写有限数值",
                      "greater_than_equal": f"不得小于 {problem.get('ctx', {}).get('ge')}"}.get(
                          problem["type"], problem["msg"])
            report["errors"].append(f"请检查配置字段 {field}：{reason}")
    except (TypeError, ValueError, OSError, KeyError, AttributeError, OverflowError) as exc:
        report["errors"].append(str(exc))
    if not report["errors"]:
        report["status"] = "review" if report["warnings"] else "ok"
    return report
