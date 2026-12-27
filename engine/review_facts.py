"""收尾复盘的事实输入与复核（12-23）。

复盘只出报告：不改配置、不阻断任务。它看到的数值和事后核对用的是同一份事实——全部来自确定性评价
（Limit、ColdBO.assess、逐模型准入账本）、逐点记录和配置里写明的东西，大模型只读不改。

三条规矩：
1. 每一项都带出处：本次仿真、历史复验、历史重判、选点时的预测、手动指定、管型描述、配置。
   出处没留档的写“未留档”，读不出来的写“没读到”，不补零，也不按参数名猜物理量。
2. 判定沿用引擎的口径（Limit.violation、assess、准入账本、task_bo 的阶段与状态叫法），这里不另立一套。
3. 核对只纠错和标不确定：对不上事实的地方逐条写出来，不改写模型的文字，也不替它补数值。
"""

import re
from math import isfinite

from .bo_cold import ROLE_LABELS, UNIT_SCALES, metric_label, number, ratio_conflict
from .signal_diagnosis import KIND_LABELS, SIGNAL_SUFFIX
from .tube_archive import metric_definition

# 与 task_bo.PHASES / STATUSES 一致（tests/test_review_facts.py 钉住），复盘里的叫法不能和任务记录两样
PHASE_LABELS = {"baseline": "基准", "sensitivity": "开局设计", "reuse": "历史复验",
                "search": "BO 选点", "confirmation": "复核"}
STATUS_LABELS = {"feasible": "达标", "infeasible": "未达标", "unavailable": "指标缺失",
                 "solve_error": "求解失败", "interrupted": "中断"}
# 一条记录是哪来的（出处）：复用结论里的 origin 与本次自己的记录分开
ORIGIN_LABELS = {"reuse": "本次真实仿真的历史复验点", "confirmation": "本次复核", None: "本次运行"}

def _fmt(value):
    return "—" if value is None else f"{float(value):.12g}"


def _role_units():
    """物理角色在引擎公式里的单位（tube_describe 的 _ROLE_TERMS 第二列）。读不到就当没声明。"""
    from . import tube_describe
    return {role: terms[1] for role, terms in getattr(tube_describe, "_ROLE_TERMS", {}).items()}


def _param_span(policy, name, unit):
    """一个参数在任务里的样子（引擎的物理单位）：固定参数给它的值，优化变量给范围和基准值。"""
    suffix = f" {unit}" if unit else ""
    if name in policy.fixed:
        return f"固定参数 {_fmt(policy.fixed[name])}{suffix}"
    index = policy.names.index(name)
    return (f"优化变量 {_fmt(policy.low[index])}–{_fmt(policy.high[index])}{suffix}，"
            f"基准 {_fmt(policy.physical(policy.anchor)[name])}")


def _role_source(policy, role, name, precheck):
    """这个角色对应到的参数是从哪来的：体检留了档就照它，没留档就说是配置里的、来源未留档。"""
    staged = {row.get("role"): row for row in ((precheck or {}).get("roles") or []) if isinstance(row, dict)}
    source = (staged.get(role) or {}).get("source")
    if source:
        return source, False
    from .bo_cold import DEFAULT_ROLES
    options = (policy.config.get("algo") or {}).get("bo") or {}
    if (options.get("roles") or {}).get(role) == name:
        # 体检认出来的角色也回填进配置的角色对应表，没有体检留档就分不清是手动还是识别的
        return "配置角色表，未留档", True
    if options.get("roleMode") != "project" and DEFAULT_ROLES.get(role) == name:
        return "默认名（仅兼容旧配置）", False
    return "配置角色表，未留档", True


def role_rows(policy, precheck=None):
    """物理角色表：角色 → 哪个参数、是优化变量还是固定参数、什么单位、这个对应是从哪来的。
    本工程没有这个参数时 name 是 None 并写明原因（不按旧模板的名字顶替）。"""
    units = _role_units()
    known = set(policy.names) | set(policy.fixed)
    rows = []
    for role, label in ROLE_LABELS.items():
        name = policy.named(role)
        if not name:
            rows.append({"role": role, "label": label, "name": None, "source": None, "kind": None,
                         "unit": units.get(role), "reason": "没有对应到本工程的参数"})
            continue
        source, unrecorded = _role_source(policy, role, name, precheck)
        rows.append({"role": role, "label": label, "name": name, "source": source, "unrecorded": unrecorded,
                     "kind": "优化变量" if name in policy.names else "固定参数",
                     "unit": units.get(role), "span": _param_span(policy, name, units.get(role))})
    return rows


def parameter_rows(policy):
    """参数表：每个参数是什么角色、优化变量还是固定参数、范围和基准值、声明的单位。
    单位只在角色认出来时才有（引擎的公式单位）；没有角色的写“未声明”，不猜。"""
    units = _role_units()
    by_role = {}
    for row in role_rows(policy):
        if row["name"]:
            by_role[row["name"]] = row
    rows = []
    anchor = policy.physical(policy.anchor)
    for i, name in enumerate(policy.names):
        role = by_role.get(name)
        rows.append({"name": name, "kind": "优化变量", "role": (role or {}).get("role"),
                     "role_label": (role or {}).get("label"), "unit": (role or {}).get("unit"),
                     "low": float(policy.low[i]), "high": float(policy.high[i]), "base": float(anchor[name]),
                     "declared": "按物理角色" if role else "未声明"})
    for name, value in policy.fixed.items():
        role = by_role.get(name)
        rows.append({"name": name, "kind": "固定参数", "role": (role or {}).get("role"),
                     "role_label": (role or {}).get("label"), "unit": (role or {}).get("unit"),
                     "value": float(value), "declared": "按物理角色" if role else "未声明"})
    return rows


def _unit_notes(policy):
    """单位的口径说明：任务读数单位、量纲倍率、工程单位冲突。全部来自配置与策略对象。"""
    lines = []
    for name, target in policy.targets.items():
        unit = target.get("outputUnit") or target.get("unit")
        if unit:
            lines.append(f"{name} 的任务读数单位是 {unit}。")
    for metric, unit in (("eff", "%"), ("pw", "GW")):
        name, scale = metric_definition(policy, metric)
        if name and scale:
            lines.append(f"{name} 的任务读数乘以 {scale:.12g} 后为 {unit}。")
    if policy.frequency:
        lines.append(f"频率目标 {policy.frequency} 的任务读数乘以 "
                     f"{policy.frequency_to_ghz(1):.12g} 后为 GHz。")
    required = {ROLE_LABELS[role]: unit for role, unit in _role_units().items()
                if policy.named(role) and unit}
    if required:
        lines.append("物理角色对应的参数一律按引擎的单位读：" + "、".join(f"{k} {v}" for k, v in required.items())
                     + "。工程声明的单位与它不一致时以本条为准，并见下面的冲突。")
    for key in ("unit_conflict", "voltage_conflict", "field_conflict", "radius_conflict"):
        value = getattr(policy, key, None)
        if value:
            lines.append(str(value))
    return lines


def _dropped_custom_roles(policy):
    """用户填了、但参数表里没有的补充角色：照实列出来，说明没被收（换了管子的旧配置里常见）。"""
    known = set(policy.names) | set(policy.fixed)
    items = ((policy.config.get("algo") or {}).get("bo") or {}).get("customRoles") or []
    return [f"{item.get('name')}（{item.get('param')}）" for item in items
            if isinstance(item, dict) and str(item.get("param") or "").strip() not in known]


def review_scope(policy, state):
    """复盘和 summary 共用的记录分组。预算追加后，旧复核可能位于两轮搜索之间。"""
    records = list((state or {}).get("records") or [])
    own, reuse, confirmations = [], [], []
    prior_count = getattr(policy, "prior_confirmations", 0)
    by_index = {}
    for record in records:
        if record.get("phase") == "confirmation":
            candidate = by_index.get(record.get("candidate_index"))
            basis = "recorded" if candidate is not None else "unknown"
            if candidate is None and record.get("candidate_index") is None:
                # 旧档没有关联点号时，只允许相同参数的当时最佳点作补证。
                prior = policy.best(own)
                if prior is not None:
                    if policy._point_key(prior["x"]) == policy._point_key(record["x"]):
                        candidate, basis = prior, "matched"
                    else:
                        basis = "different"
            same = candidate is not None and policy._point_key(candidate["x"]) == policy._point_key(record["x"])
            confirmations.append({"index": record["index"], "candidate_index": (candidate or {}).get("index"),
                                  "prior": len(confirmations) < prior_count,
                                  "same_parameters": same, "basis": basis, "feasible": bool(record.get("feasible"))})
        elif record.get("origin") == "reuse" or record.get("phase") == "reuse":
            reuse.append(record)
        else:
            own.append(record)
            by_index[record["index"]] = record
    best = policy.best(records)
    baseline = next((r for r in own if r.get("phase") == "baseline" or r.get("label") == "基准"), None)
    if baseline is None and own and not own[0].get("phase"):
        baseline = own[0]  # 旧档首点没有阶段字段
    counts = {"total": len(records), "own": len(own), "reused": len(reuse), "confirmation": len(confirmations),
              "feasible": sum(bool(r.get("feasible")) for r in records),
              "own_feasible": sum(bool(r.get("feasible")) for r in own),
              "reuse_feasible": sum(bool(r.get("feasible")) for r in reuse),
              "confirmation_feasible": sum(r["feasible"] for r in confirmations),
              "errors": sum(1 for r in records if r.get("error") or r.get("status") == "solve_error"),
              "missing": sum(1 for r in records if r.get("status") in {"unavailable", "interrupted"}),
              "best": (best or {}).get("index")}
    return {"best": best, "own_best": policy.best(own), "reuse_best": policy.best(reuse),
            "baseline": baseline, "confirmations": confirmations, "counts": counts}


def bundle(policy, state, *, precheck=None):
    """这次运行到收尾为止的全部可核实事实。返回的每一项都是 JSON 可序列化的，直接进 review.json。"""
    records = list((state or {}).get("records") or [])
    scope = review_scope(policy, state)
    best, baseline = scope["best"], scope["baseline"]
    roles = role_rows(policy, precheck)
    unit_notes = _unit_notes(policy)
    gaps = []
    if any(row.get("unrecorded") for row in roles):
        gaps.append("角色的来源没有留档：这次启动前没有可核对的体检报告，"
                    "只能说明它来自配置里的角色对应表。")
    if policy.cavities is None and not (policy.band.get("cavities")):
        gaps.append("腔数没有读到：手填的和管型描述给的都是空，工作比与起振修复的推导都不成立。")
    gaps += [str(value) for key in ("unit_conflict", "voltage_conflict", "field_conflict", "radius_conflict")
             if (value := getattr(policy, key, None))]
    points = [_point_row(policy, record, records) for record in records]
    by_index = {row["index"]: row for row in points}
    return {
        "project": {"source": policy.config.get("cstPath"), "algo": policy.config["algo"].get("type"),
                    "role_mode": ((policy.config.get("algo") or {}).get("bo") or {}).get("roleMode") or None,
                    "objective": policy.objective,
                    "direction": "最大化" if policy.sign > 0 else "最小化",
                    "budget": policy.max_calls},
        "roles": roles,
        **({"magic_review": state["magic_review"]} if (state or {}).get("magic_review") else {}),
        "parameters": parameter_rows(policy),
        "custom_roles": [list(item) for item in (getattr(policy, "custom_roles", None) or [])],
        "custom_roles_dropped": _dropped_custom_roles(policy),
        "cavities": {"value": policy.band.get("cavities"),
                     "source": (getattr(policy, "tube_sources", {}) or {}).get("cavities")},
        "unit_notes": unit_notes,
        "unit_conflict": policy.unit_conflict,
        "units": {"required": {ROLE_LABELS[role]: unit for role, unit in _role_units().items()
                               if policy.named(role) and unit}},
        "frequency": policy.frequency,
        "objective": {"metric": policy.objective,
                      "direction": "最大化" if policy.sign > 0 else "最小化",
                      "unit": _task_unit(policy, policy.objective)},
        "constraints": [_constraint(policy, bound) for bound in policy.limits],
        "points": points,
        **{key: by_index.get((scope[key] or {}).get("index"))
           for key in ("best", "baseline", "own_best", "reuse_best")},
        "confirmations": scope["confirmations"],
        "changes": _changes(policy, best, baseline),
        "own_changes": _changes(policy, scope["own_best"], baseline),
        "reuse": _reuse(policy, records),
        "counts": scope["counts"],
        "evidence": _evidence(policy, records),
        "gaps": gaps,
    }


def _task_unit(policy, name):
    target = policy.targets.get(name) or {}
    unit = target.get("outputUnit") or target.get("unit")
    if unit:
        return unit
    # 旧任务有时只在标签括号中写单位。频率还可由原始轴单位和倍率明确换算。
    suffix = re.search(r"[（(\[]([^()（）\[\]]+)[）)\]]\s*$", name)
    if suffix and suffix[1].strip() in _UNIT_TABLE:
        return suffix[1].strip()
    if name == policy.frequency:
        scale = policy.frequency_to_ghz(1)
        return next((u for u, f in UNIT_SCALES["frequency"].items() if abs(scale / f - 1.) < 1e-9), None)
    return None


def _constraint(policy, bound):
    unit, note = _task_unit(policy, bound.parent), None
    if bound.metric != bound.parent:
        if bound.metric.endswith(("_fluc_rel", "_side_ratio")):
            unit, note = "1", "无量纲比例，乘以 100 后为百分数"
        elif bound.metric.endswith("_is_extremum"):
            unit, note = None, "无量纲标记，取值 0 或 1"
    return {"metric": bound.metric, "label": metric_label(bound.metric).strip() or bound.metric,
            "low": None if bound.low == float("-inf") else float(bound.low),
            "high": None if bound.high == float("inf") else float(bound.high),
            "unit": unit, "unit_note": note, "required": bool(bound.required_for_objective),
            "parent": bound.parent}


def _verdict(bound, value):
    """一项实测判定。边界上算达标（Limit.violation 的闭区间口径），超限时写出超了多少、超在哪一侧。"""
    if value is None:
        return {"verdict": "缺读数", "reason": "这条记录没有该读数"}
    gap = bound.violation(value)
    if gap > 0:
        side = "下限" if value < bound.low else "上限"
        return {"verdict": "超限", "reason": f"越过{side} {_fmt(gap)}"}
    edges = [edge for edge in (bound.low, bound.high) if isfinite(edge)]
    on_edge = any(abs(value - edge) <= 1e-9 * max(1.0, abs(edge)) for edge in edges)
    return {"verdict": "达标", "reason": "落在限值内" + ("（正好在边界上）" if on_edge else "")}


def _signal(record, parent):
    """这条读数的信号诊断（任务 4 的口径）：可信不可信、为什么、什么时候起振。没有诊断时返回 None。"""
    diagnosis = (record.get("metrics") or {}).get(parent + SIGNAL_SUFFIX)
    if not isinstance(diagnosis, dict):
        return None
    onset = diagnosis.get("onset") if isinstance(diagnosis.get("onset"), dict) else {}
    peaks = diagnosis.get("peaks") if isinstance(diagnosis.get("peaks"), dict) else {}
    return {"kind": diagnosis.get("kind"), "label": KIND_LABELS.get(diagnosis.get("kind"), diagnosis.get("kind")),
            "reasons": list(diagnosis.get("reasons") or []), "onset": onset.get("time"),
            "peaks": {key: peaks.get(key) for key in ("main", "in_band", "side_ratio", "out_of_band_valid")
                      if peaks.get(key) is not None}}


def _evidence(policy, records):
    """这次运行有没有能支撑机理说法的证据。没有就是没有，不拿物理常识顶替。"""
    signals = [_signal(record, policy.frequency) for record in records if policy.frequency]
    kinds = [item.get("kind") for item in signals if item]
    return {"oscillating": any(kind == "oscillating" for kind in kinds),
            "onset": any(item.get("onset") is not None for item in signals if item),
            # 峰比是频谱观测，不能独立证明工作模式或模式竞争。
            "modes": False,
            "peak_ratio_points": [r["index"] for r in records if any(
                k.endswith("_side_ratio") and number(value) is not None
                for k, value in (r.get("constraints") or {}).items())],
            "physics_inputs": bool(policy._tube_inputs_ready() and not ratio_conflict(policy))}


def _predictions(record):
    """这个点被评估之前的预测（选点时的 GP 与逐模型账本），和它的实测分开记。"""
    audit = record.get("selection_audit") or {}
    models = {}
    for item in audit.get("models") or []:
        if isinstance(item, dict) and number(item.get("predicted")) is not None:
            models[str(item.get("metric") or item.get("key"))] = number(item["predicted"])
    objective = number(record.get("prediction"))
    return {"objective": objective, "models": models} if objective is not None or models else None


def _point_row(policy, record, records):
    """一个已评估的点：出处、逐项判定、信号可信度、预测对实测。records 用来判活点。"""
    if record is None:
        return None
    metrics = record.get("metrics") or {}
    measured = record.get("constraints") or {}
    verdicts = [{"metric": bound.metric, "value": number(measured.get(bound.metric)), **_verdict(bound, measured.get(bound.metric))}
                for bound in policy.limits]
    origin = record.get("origin") or ("reuse" if record.get("phase") == "reuse" else None)
    if record.get("phase") == "confirmation":
        origin = "confirmation"
    physical = policy.physical(record["x"])
    return {
        "index": record.get("index"), "phase": record.get("phase"),
        "phase_label": PHASE_LABELS.get(record.get("phase"), record.get("phase")),
        "label": record.get("label"), "origin": origin, "origin_label": ORIGIN_LABELS.get(origin, origin),
        "status": record.get("status"), "status_label": STATUS_LABELS.get(record.get("status"), record.get("status")),
        "feasible": bool(record.get("feasible")), "error": record.get("error"),
        "objective": number(record.get("objective")), "reading": number(policy._value(record)),
        "verdicts": verdicts, "signals": [{"metric": bound.parent, **_signal(record, bound.parent)}
                                          for bound in policy.limits if _signal(record, bound.parent)],
        "parameters": {name: float(physical[name]) for name in policy.names},
        "prediction": _predictions(record),
        "alive": bool(policy.is_alive(record, records)),
    }


def _changes(policy, best, baseline):
    """最优点相对基准点的参数变化（引擎的物理单位）。两个点都在时才给。"""
    if best is None or baseline is None:
        return []
    top, base = policy.physical(best["x"]), policy.physical(baseline["x"])
    return [{"name": name, "from": float(base[name]), "to": float(top[name]),
             "delta": float(top[name] - base[name])} for name in policy.names]


def _reuse(policy, records):
    """历史重判与本次复验的分开记：重判只读不占预算，复验点是本次真实仿真。"""
    report = getattr(policy, "reuse_report", None)
    if not isinstance(report, dict):
        return None
    budget = report.get("budget") or {}
    return {"reason": report.get("reason"), "tasks": [item.get("task") for item in report.get("tasks") or []],
            "candidates": len(report.get("candidates") or []),
            "excluded": [{"cause": item.get("cause"), "reason": item.get("reason")}
                         for item in report.get("excluded") or []],
            "budget": {key: budget.get(key) for key in ("verify", "verify_used", "verify_dropped", "total")
                       if budget.get(key) is not None},
            "reused_points": sum(1 for r in records if (r.get("origin") or r.get("phase")) == "reuse")}


def _named(metric):
    """指标的写法：中文名和原名不同时两个都给（派生指标才有中文名）。"""
    label = metric_label(metric).strip()
    return metric if not label or label == metric else f"{metric}（{label}）"


def facts_text(bundle):
    """提示词里的“事实清单”一节。措辞和 review.json 里存的是同一份，界面和归档因此对得上。"""
    facts = bundle
    project = facts["project"]
    lines = ["## 事实清单（引擎按本次运行算出，数值以这一节为准；出处写在每一项后面）", "",
             f"工程 {project['source']}，算法 {project['algo']}"
             + (f"，角色模式 {project['role_mode']}" if project.get("role_mode") else "")
             + f"，本次预算 {project['budget']} 次仿真。", "",
             "### 物理角色与参数（单位是引擎公式的单位）"]
    for row in facts["roles"]:
        if row["name"]:
            lines.append(f"- {row['label']} → {row['name']}（{row['span']}；来源 {row['source']}）")
        else:
            lines.append(f"- {row['label']}：{row['reason']}")
    for row in facts["parameters"]:
        if not row.get("role"):
            span = (f"优化变量 {_fmt(row['low'])}–{_fmt(row['high'])}，基准 {_fmt(row['base'])}"
                    if row["kind"] == "优化变量" else f"固定参数 {_fmt(row.get('value'))}")
            lines.append(f"- {row['name']}：{span}（没有对应到物理角色，单位未声明）")
    if facts["custom_roles"]:
        lines.append("用户补充的角色（用户自己写的说明，只作参考、不是约束）：")
        lines += [f"- {name}（{param}）：{note}" for name, param, note in facts["custom_roles"]]
        unknown = [item for item in facts.get("custom_roles_dropped") or []]
        if unknown:
            lines.append("  其中 " + "、".join(unknown) + " 不在参数表里，没有收。")
    cavities = facts["cavities"] or {}
    lines.append(f"- 腔数 N = {_fmt(cavities.get('value'))}"
                 + (f"（{cavities['source']}）" if cavities.get("source") else "（没有读到）"))
    lines += ["", "### 目标与约束（任务读数单位）",
              f"- 主目标：{facts['objective']['direction']} {facts['objective']['metric']}"
              + (f"，任务读数单位 {facts['objective']['unit']}" if facts["objective"].get("unit") else "")]
    for row in facts["constraints"]:
        if row["low"] is not None and row["high"] is not None:
            span = f"∈ [{_fmt(row['low'])}, {_fmt(row['high'])}]"
        else:
            span = f"≥ {_fmt(row['low'])}" if row["low"] is not None else f"≤ {_fmt(row['high'])}"
        note = row.get("unit_note") or (f"任务读数单位 {row['unit']}" if row.get("unit") else "")
        lines.append(f"- 约束 {_named(row['metric'])} {span}" + (f"（{note}）" if note else ""))
    lines += _unit_section(facts)
    lines += _points_section(facts)
    if facts.get("gaps"):
        lines += ["", "### 这次没说清的地方（不要在这些地方补写）"]
        lines += [f"- {gap}" for gap in facts["gaps"]]
    return "\n".join(lines)


def _unit_section(facts):
    lines = ["", "### 单位口径"]
    lines += [f"- {note}" for note in facts["unit_notes"]] or ["- 单位没有额外的换算说明。"]
    return lines


def _scope_lines(facts):
    """两条复盘路径和归档摘要逐字共用最优、基准与实际复核关系。"""
    counts = facts["counts"]
    confirmation = "CST 末尾复算" if facts.get("magic_review") else "复核"
    lines = [f"本次 {counts['own']} 条（达标 {counts['own_feasible']}），"
             f"历史复验 {counts['reused']} 条（达标 {counts['reuse_feasible']}），"
             f"{confirmation} {counts['confirmation']} 条（达标 {counts['confirmation_feasible']}）。"
             "本次仅计自主设计，全部最优含历史复验，复核记录不参与排名。"]
    baseline = facts.get("baseline")
    if baseline:
        lines.append(f"基准点 #{baseline['index']} 主目标 {_fmt(baseline['objective'])}，达标={baseline['feasible']}。")
    else:
        lines.append("没有可比的基准点，不能据此说提升。")
    if not facts.get("best"):
        lines.append("还没有满足全部约束的可行点，不要宣称提升或最优。")
    metric = _named(facts["objective"]["metric"])
    for scope, key in (("全部", "best"), ("本次", "own_best"), ("复验", "reuse_best")):
        best = facts.get(key)
        if best is not None:
            lines.append(f"{scope}最佳可行点 #{best['index']}（{best['origin_label']}），"
                         f"{metric} 读数 {_fmt(best['reading'])}。")
        elif scope == "本次" or (scope == "复验" and counts["reused"]):
            lines.append(f"{scope}无可行点。")
    own_best = (facts.get("own_best") or {}).get("index")
    if own_best is not None:
        lines.append(f"本次复算前最优可行点 #{own_best}。")
    repeated = set()
    for row in facts["confirmations"]:
        candidate = row["candidate_index"]
        prior = row.get("prior")
        if row["same_parameters"]:
            if not prior:
                repeated.add(candidate)
            label = "最优点同参数复算" if candidate == own_best and not prior else "先前候选同参数复算"
        else:
            label = ("不同参数的确认阶段记录" if candidate is not None or row.get("basis") == "different"
                     else "确认阶段记录")
        target = f"，复核对象 #{candidate}" if candidate is not None else ""
        if row.get("basis") == "matched":
            target += "（按当时最佳点同参匹配，原记录缺候选点号）"
        elif candidate is None:
            target += "，复核对象未留档"
        lines.append(("追加前 " if prior else "") + f"#{row['index']} {label}，可行={row['feasible']}{target}。")
    magic = facts.get("magic_review")
    if magic:
        lines.append("本轮未安排 CST 末尾复算。MAGIC 独立复核记录为 " + str(magic["message"]))
        lines.append(magic["note"])
        if magic["status"] == "completed":
            table = magic["magic"]["table"]
            lines.append(f"MAGIC 实际观测窗 {table['actual_window_ns']} ns。以下为有符号时间均值。")
            for row in table["readings"].values():
                peak = row.get("peak")
                lines.append(f"MAGIC {row['label']} {row['mean']:.8g} {row['unit']}" +
                             (f"，局部场谱峰 {peak['GHz']:.8g} GHz" if peak else ""))
    elif own_best is None or own_best not in repeated:
        lines.append("本轮未提供最优点同参数复算记录，当前候选本轮未复核。" if own_best is not None
                     else "本次没有复核候选，未复核。")
    if facts["best"] and facts["best"]["index"] != own_best:
        lines.append(f"历史复验点 #{facts['best']['index']} 未复核。")
    return lines


def _points_section(facts):
    counts = facts["counts"]
    lines = ["", f"### 逐点实测判定（共 {counts['total']} 条，"
                 f"达标 {counts['feasible']} 条，求解失败 {counts['errors']} 条，"
                 f"指标缺失 {counts['missing']} 条）"]
    if not facts["points"]:
        return lines + ["- 还没有任何记录。"]
    for point in facts["points"]:
        head = (f"- #{point['index']} [{point['phase_label']}｜{point.get('label') or '无标签'}"
                f"｜{point['origin_label']}] 状态 {point['status_label']}，"
                f"主目标读数 {_fmt(point['reading'])}")
        parts = []
        for verdict in point["verdicts"]:
            parts.append(f"{_named(verdict['metric'])} {_fmt(verdict['value'])} {verdict['verdict']}"
                         f"（{verdict['reason']}）")
        lines.append(head + "；" + "；".join(parts))
        if point.get("error"):
            lines.append(f"    求解异常：{point['error']}")
        for signal in point.get("signals") or []:
            lines.append(f"    信号诊断 {signal['metric']}：{signal.get('label') or signal.get('kind')}"
                         + (f"（{'；'.join(signal['reasons'])}）" if signal.get("reasons") else ""))
        predicted = point.get("prediction") or {}
        if predicted.get("objective") is not None or predicted.get("models"):
            gap = "，".join(f"{k} 预测 {_fmt(v)}" for k, v in list(predicted.get("models", {}).items())[:4])
            lines.append(f"    选点时的预测（不是观测）：主目标 {_fmt(predicted.get('objective'))}"
                         + (f"；{gap}" if gap else ""))
        lines.append("    参数 " + "，".join(f"{k} {_fmt(v)}" for k, v in point["parameters"].items()))
    lines += ["", "### 可行点与真实变化"]
    lines += ["- " + line for line in _scope_lines(facts)]
    for label, field in (("全部", "changes"), ("本次", "own_changes")):
        if facts[field]:
            lines.append(f"- {label}最优相对基准的参数变化：" + "，".join(
                f"{c['name']} {_fmt(c['from'])} → {_fmt(c['to'])}（{_fmt(c['delta'])}）" for c in facts[field]))
    reuse = facts.get("reuse")
    if reuse:
        lines += ["", "### 历史重判与本次复验",
                  f"- 同一工程的历史观测只读重判了 {reuse['candidates']} 个设计"
                  + (f"（来源 {'、'.join(t for t in reuse['tasks'] if t)}）" if any(reuse["tasks"]) else "")
                  + f"；其中 {reuse['reused_points']} 个作为复验点在本次真实仿真。",
                  f"- 预算：{reuse['budget']}。重判不占预算，复验点占。"]
        if reuse.get("excluded"):
            lines.append("- 排除：" + "；".join(
                f"{item['cause']}：{item['reason']}" for item in reuse["excluded"][:6]))
    return lines


# ==================== 核对：模型的回复对着事实核一遍 ====================
# 只纠错误与缺证据，不改写它的文字，也不替它补数值。每条结论都指得回事实清单里的某一行。

_POINT_REF = re.compile(r"#\s*(\d+)|第\s*(\d+)\s*(?:个)?\s*点")
_BEST_WORDS = ("最佳", "最优")
_SNAKE_NAME = re.compile(r"(?<![A-Za-z0-9_])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![A-Za-z0-9_])")
_ENGINE_WORDS = {"time_fft", "freq_peak", "time_mean", "freq_point", "bandwidth", "side_ratio", "fluc_rel",
                 "fluc_abs", "is_extremum", "actual_freq", "extremum_val", "extremum_freq", "start_freq",
                 "end_freq", "center_freq", "signal_kind", "next_run"}
_UNIT_GROUPS = {
    **UNIT_SCALES,
    "voltage": {"V": 1., "kV": 1e3, "MV": 1e6, "mV": 1e-3},
    "field": {"T": 1., "mT": 1e-3, "Gs": 1e-4, "G": 1e-4},
    "current": {"A": 1., "mA": 1e-3, "kA": 1e3},
    "length": {"m": 1., "cm": .01, "mm": 1e-3, "μm": 1e-6, "um": 1e-6, "nm": 1e-9},
    "angle": {"°": 1., "deg": 1.},
}
_UNIT_TABLE = {u: (dimension, factor) for dimension, entries in _UNIT_GROUPS.items()
               for u, factor in entries.items()}
_UNIT_TABLE["％"] = _UNIT_TABLE["%"]
_UNIT_TABLE["ratio"] = _UNIT_TABLE["1"]
# 只读指标或参数名紧跟着的值，避免吃到同句中其他指标、点号或量纲的数字。
_VALUE = re.compile(
    r"\s*(?:的\s*)?(?P<edge>上限|下限|最大值|最小值|阈值|限值)?\s*"
    r"(?:实测值?|观测值?|读数|数值|结果|保持|从|提到|调到|取值)?\s*"
    r"(?P<op>不超过|不低于|小于等于|大于等于|<=|>=|[≤≥<>]|[=＝:：是为约])?\s*"
    r"(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)"
    r"(?:\s*(?P<unit>[%％°]|[a-zA-Zμ]+)(?![A-Za-z0-9_]|\s*[=＝:：]))?")
_CONFIRM_STATUS = re.compile(
    r"(?:复核|复算)(?:结果)?(?:为)?(?P<after>未通过|通过|未达标|达标|失败)|(?P<before>未通过|通过)(?:复核|复算)")
_VERDICT = re.compile(
    r"(?P<missing>缺读数|缺失|没有读数|无读数|没读到)|"
    r"(?P<fail>不可行|未达标|不达标|没有达标|没达标|不满足|未满足|没满足|未通过|超限|出带)|"
    r"(?P<pass>达标|可行|满足全部约束|满足约束|通过约束)")


def _token(name):
    """ASCII 标识符须完整命中，中文名称仍允许紧邻中文谓语。"""
    return ((r"(?<![A-Za-z0-9_])" if re.match("[A-Za-z0-9_]", name) else "")
            + re.escape(name)
            + (r"(?![A-Za-z0-9_])" if re.search("[A-Za-z0-9_]$", name) else ""))


def _metric_names(facts):
    """别名只在唯一指向某个已声明指标时可用。"""
    objective = facts["objective"]
    metrics = {row["metric"] for row in facts.get("constraints") or []} | {objective["metric"]}
    names = {}
    for metric in metrics:
        aliases = {metric, metric_label(metric).strip(),
                   re.sub(r"\s*[（(\[][^()（）\[\]]+[）)\]]\s*$", "", metric)}
        if metric == facts.get("frequency"):
            aliases.add("频率")
        if metric == objective["metric"]:
            aliases.add("主目标")
        if metric.endswith("_side_ratio"):
            aliases.update(("杂模比", "带外峰值幅度比"))
        elif metric.endswith("_fluc_rel"):
            aliases.update(("相对波动", "相对波动率"))
        for alias in aliases:
            if alias:
                names.setdefault(alias, set()).add(metric)
    unique = {alias: next(iter(keys)) for alias, keys in names.items() if len(keys) == 1}
    pattern = re.compile("|".join(_token(alias) for alias in sorted(unique, key=len, reverse=True)))
    return pattern, unique


def _converted(match, unit):
    """显式后缀必须量纲相同。省略后缀时按事实清单里的原始读数。"""
    value = number(match["value"])
    given = match["unit"]
    if value is None or not given or given == unit:
        return value
    if given not in _UNIT_TABLE or unit not in _UNIT_TABLE:
        return None
    source, factor = _UNIT_TABLE[given]
    target, scale = _UNIT_TABLE[unit]
    return number(value * factor / scale) if source == target else None


def _clauses(text):
    """按句读切开：一个分句里的点号、指标和数值才互相对照，跨句的对照没有意义。"""
    out = []
    for line in str(text or "").splitlines():
        for part in re.split(r"[，。；;、\n]", line):
            if part.strip():
                out.append(part.strip())
    return out


def _referenced(clause):
    found = {int(group) for match in _POINT_REF.finditer(clause) for group in match.groups() if group}
    return sorted(found)


def _verdicts(clause, pattern, names):
    """每个判定只绑定同一分句中最近的指标，‘整点’与‘全部约束’按整点核对。"""
    clause = _CONFIRM_STATUS.sub("", clause)  # 复核结果和被复核点的原始结果分开查
    start = 0
    for claim in _VERDICT.finditer(clause):
        prefix = clause[start:claim.start()]
        start = claim.end()
        if prefix.endswith(("是否", "能否", "有无")) or clause[start:].startswith(("率", "数", "情况")):
            continue
        metric = next((names[m[0]] for m in reversed(list(pattern.finditer(prefix)))), None)
        if "整点" in prefix or "整体" in prefix or "全部约束" in claim[0]:
            metric = None
        yield metric, claim.lastgroup, claim[0]


def _reply_text(reply, payload=None):
    """不带工具的复盘回的是 JSON，带工具的 agent 回的是一段文字。两条路都取得出正文。"""
    if isinstance(reply, str) and reply.strip():
        return reply
    if isinstance(payload, dict):
        parts = [str(payload.get(key) or "") for key in ("summary", "mechanism")]
        for item in payload.get("failure_modes") or []:
            parts.append("；".join(f"{key} {value}" for key, value in item.items()) if isinstance(item, dict)
                         else str(item))
        parts += [str(item) for item in payload.get("next_run_advice") or []]
        return "\n".join(part for part in parts if part.strip())
    return ""


def check(facts, reply="", payload=None):
    """模型这份复盘对着事实核一遍，返回 [{kind, text}]。没有对不上的地方就是空列表。

    核的是四件事：点号与判定（错误达标、虚构最优）、参数名与物理角色（错配、参数表里没有的名字）、
    数值与上下限（覆写了读数、超出范围）、机理的证据（没有证据的说法要标成推断）。"""
    if not facts or not facts.get("objective"):
        return [{"kind": "unavailable", "text": "事实清单不可用，原回复未核对。"}]
    text = _reply_text(reply, payload)
    if not text.strip():
        return []
    by_index = {point["index"]: point for point in facts.get("points") or []}
    notes = _point_claims(facts, text, by_index) + _name_claims(facts, text) + _role_claims(facts, text)
    notes += _number_claims(facts, text, by_index) + _mechanism_claims(facts, text)
    notes += _aggregate_claims(facts, text)
    return _dedupe(notes)


def _dedupe(notes):
    seen, out = set(), []
    for note in notes:
        if note["text"] in seen:
            continue
        seen.add(note["text"])
        out.append(note)
    return out


def _point_claims(facts, text, by_index):
    total = (facts.get("counts") or {}).get("total") or 0
    pattern, names = _metric_names(facts)
    notes, seen = [], {}
    for clause in _clauses(text):
        indexes = _referenced(clause)
        if not indexes:
            continue
        for n in indexes:
            point = by_index.get(n)
            if point is None:
                notes.append({"kind": "point", "text": f"第 {n} 点在记录里没有：这次运行只有 {total} 条记录。"})
                continue
            if len(indexes) == 1:
                notes.extend(_selection_claims(facts, clause, n))
            verdicts = {v["metric"]: v for v in point["verdicts"]}
            for metric, flag, word in _verdicts(clause, pattern, names):
                if metric is None:
                    actual = "pass" if point["feasible"] else (
                        "missing" if point["status"] in {"unavailable", "interrupted", "solve_error"} else "fail")
                    status = point["status_label"]
                    missed = "；".join(f"{_named(v['metric'])} {v['reason']}" for v in point["verdicts"]
                                      if v["verdict"] != "达标")
                elif metric in verdicts:
                    row = verdicts[metric]
                    status, missed = row["verdict"], row["reason"]
                    actual = {"达标": "pass", "超限": "fail", "缺读数": "missing"}[status]
                else:
                    continue  # 主目标若未设约束，不能自行判为某项达标或不达标
                subject = f"第 {n} 点" + (f"的 {_named(metric)}" if metric else "")
                flags = seen.setdefault((n, metric), set())
                flags.add(flag)
                if len(flags) > 1:
                    notes.append({"kind": "contradiction", "text": f"{subject}的判定前后矛盾，实测是{status}。"})
                if flag == actual or (metric is None and flag == "fail" and actual == "missing"
                                      and word in {"不可行", "未达标", "不达标"}):
                    continue
                stated = "达标" if flag == "pass" else word
                notes.append({"kind": "verdict", "text": f"{subject}被说成{stated}，实测是{status}"
                              + (f"（{missed}）" if missed else "") + "。"})
    return notes


def _selection_claims(facts, clause, n):
    notes = []
    if (any(word in clause for word in _BEST_WORDS)
            and not re.search(r"(?:相比|比起|相对|接近|优于|劣于|不如|对比|距|追平|是否|可能|无法确定).{0,10}(?:最优|最佳)", clause)):
        negated = bool(re.search(r"(?:不(?:是|为|再是|属于)|并非|非|未成为)\s*(?:本次|本轮|全局|全部)?\s*(?:最佳|最优)", clause))
        if "全部" in clause or "全局" in clause:
            scope, key = "全部", "best"
        elif "复验" in clause:
            scope, key = "复验", "reuse_best"
        elif "本次" in clause or "自主" in clause:
            scope, key = "本次", "own_best"
        else:
            scope, key = "全部", "best"
        best = facts.get(key)
        if negated:
            if best and n == best["index"]:
                notes.append({"kind": "best", "text": f"第 {n} 点被否认为最优，实际是{scope}范围的最优可行点。"})
        elif best is None:
            notes.append({"kind": "best", "text": f"说了最优点（第 {n} 点），但{scope}范围内"
                          "没有满足全部约束的可行点，最优没有出处。"})
        elif n != best["index"]:
            notes.append({"kind": "best", "text": f"{scope}最优点写成了第 {n} 点，引擎的复算前最优可行点是第 "
                          f"{best['index']} 点（主目标 {_fmt(best['objective'])}）。"})
    baseline = (facts.get("baseline") or {}).get("index")
    if "基准点" in clause and n != baseline:
        actual = f"基准点为第 {baseline} 点" if baseline is not None else "没有可核对的基准点"
        notes.append({"kind": "baseline", "text": f"第 {n} 点被当作基准，实际{actual}。"})
    status = _CONFIRM_STATUS.search(clause)
    if status or re.search(r"复核对象|复算对象|(?:已|已经|未|没有)(?:同参数)?(?:复核|复算)", clause):
        target = "复核对象" in clause or "复算对象" in clause
        is_record = not target and any(row.get("index") == n for row in facts.get("confirmations") or [])
        rows = [row for row in facts.get("confirmations") or []
                if (row.get("index") == n if is_record else
                    row.get("candidate_index") == n and (target or row["same_parameters"]))
                and ("本轮" not in clause or not row.get("prior"))
                and ("追加前" not in clause or row.get("prior"))]
        negative = re.search(r"(?:未|没有)(?:同参数)?(?:复核|复算)", clause)
        if status:
            passed = (status["before"] or status["after"]) in {"通过", "达标"}
            if not rows or all(row["feasible"] for row in rows) != passed:
                n_pass = sum(row["feasible"] for row in rows)
                subject = "作为复算记录" if is_record else "同参数复核"
                notes.append({"kind": "confirmation", "text": f"第 {n} 点{subject} {len(rows)} 次，"
                              f"达标 {n_pass} 次，不能据此写成「{status[0]}」。"})
        elif bool(rows) == bool(negative):
            actual = "有" if rows else "没有"
            detail = "作为复核对象的记录" if target else "同参数复核记录"
            notes.append({"kind": "confirmation", "text": f"第 {n} 点实际{actual}{detail}。"})
    return notes


def _name_claims(facts, text):
    known = {row["name"] for row in facts.get("parameters") or []}
    metrics = {row["metric"] for row in facts.get("constraints") or []} | {facts["objective"]["metric"]}
    notes = []
    for token in sorted(set(_SNAKE_NAME.findall(text))):
        if token in known or token in metrics or token in _ENGINE_WORDS:
            continue
        notes.append({"kind": "name", "text": f"「{token}」不是参数表里的名字"
                      + (f"（参数表是 {'、'.join(sorted(known))}）。" if known else "。")})
    return notes


def _role_claims(facts, text):
    rows = [row for row in facts.get("roles") or [] if row.get("name")]
    by_name = {row["name"]: row for row in rows}
    names = [row["name"] for row in facts.get("parameters") or []]
    notes = []
    for clause in _clauses(text):
        # “电压 Va = 450000 V”中末尾的 V 是单位。
        named = _VALUE.sub(lambda m: m[0][:m.start("unit") - m.start()]
                           if m["unit"] in _UNIT_TABLE else m[0], clause)
        for row in rows:
            if row["label"] not in clause:
                continue
            for name in names:
                if name == row["name"] or not re.search(_token(name), named):
                    continue
                other = by_name.get(name)
                notes.append({"kind": "role", "text": f"{row['label']}对应的是 {row['name']}"
                              + (f"，{name} 是{other['label']}" if other else f"，{name} 没有对应到物理角色") + "。"})
    return notes


def _number_claims(facts, text, by_index):
    """按指标核对观测、上限与下限，指标之间没有可互相借用的数值。"""
    objective = facts["objective"]
    bounds = {row["metric"]: row for row in facts.get("constraints") or []}
    pattern, names = _metric_names(facts)
    notes = []
    # 明确的独立点号主语可以和后面紧邻的数值子句连读，跨点号则不继承。
    text = re.sub(r"((?:第\s*\d+\s*个?\s*点|#\s*\d+))\s*[，,]\s*(?!第|#)", r"\1的", text)
    for clause in _clauses(text):
        indexes = _referenced(clause)
        point = by_index.get(indexes[0]) if len(indexes) == 1 else None
        for token in pattern.finditer(clause):
            match = _VALUE.match(clause, token.end())
            if not match:
                continue
            metric = names[token[0]]
            row = bounds.get(metric) or objective
            value = _converted(match, row.get("unit"))
            edge = match["edge"] or match["op"]
            if edge in {"上限", "最大值", "不超过", "小于等于", "<=", "≤", "<"}:
                kind, expected = "上限", [row.get("high")]
            elif edge in {"下限", "最小值", "不低于", "大于等于", ">=", "≥", ">"}:
                kind, expected = "下限", [row.get("low")]
            elif edge in {"阈值", "限值"}:
                kind, expected = "限值", [row.get("low"), row.get("high")]
            elif point is None:
                continue
            else:
                kind = "实测"
                reading = next((v["value"] for v in point["verdicts"] if v["metric"] == metric), None)
                if metric == objective["metric"]:
                    reading = point.get("reading") if point.get("reading") is not None else point.get("objective")
                expected = [reading]
            values = [v for v in expected if v is not None]
            if value is not None and any(abs(value - v) <= 1e-6 * max(1., abs(v)) for v in values):
                continue
            shown = " 或 ".join(_fmt(v) for v in values) or "未提供"
            if values and row.get("unit") and row["unit"] != "1":
                shown += " " + row["unit"]
            prefix = f"第 {indexes[0]} 点的 " if point else ""
            notes.append({"kind": "number", "text": f"{prefix}{_named(metric)}{kind}写成 "
                          f"{match['value']}{match['unit'] or ''}，事实清单里是 {shown}。"})
    return notes + _bound_claims(facts, text)


def _bound_claims(facts, text):
    """参数值先按物理角色声明的单位换算，再核对这个参数的上下限。"""
    parameters = {row["name"]: row for row in facts.get("parameters") or [] if row.get("kind") == "优化变量"}
    notes = []
    for clause in _clauses(text):
        for name, row in parameters.items():
            for token in re.finditer(_token(name), clause):
                match = _VALUE.match(clause, token.end())
                if not match:
                    continue
                value = _converted(match, row.get("unit"))
                if value is None or not row["low"] - 1e-9 <= value <= row["high"] + 1e-9:
                    notes.append({"kind": "bound", "text": f"{name} 写成 {match['value']}{match['unit'] or ''}，"
                                  f"这个优化变量的范围是 {_fmt(row['low'])}–{_fmt(row['high'])} "
                                  f"{row.get('unit') or '（单位未声明）'}。"})
    return notes


def _mechanism_claims(facts, text):
    """机理的说法要有证据：没有的那几条要写成推断，并说明缺的是哪一样。"""
    evidence = facts.get("evidence") or {}
    notes = []
    for sentence in re.split(r"[。；;\n]", text):
        match = re.search(r"模式竞争|模竞争|谐振模式", sentence)
        if not match or re.search(r"没有观察到|未观察到|无证据|不足以|不能确认|无法确定|不能据此|无法证明|尚无", sentence):
            continue
        if (re.search(r"可能|待验证|推测|假设|推断", sentence)
                and re.search(r"需|建议|可通过|验证方法|待检|进一步", sentence)):
            continue
        refs = _referenced(sentence)
        prefix = "、".join(f"第 {n} 点" for n in refs) if refs else "本次运行"
        held = any(n in evidence.get("peak_ratio_points", []) for n in refs)
        limit = "仅有峰比不能证明模式" if held else "没有可核实的模式诊断"
        notes.append({"kind": "mechanism", "text": f"{prefix}提到了「{match[0]}」，{limit}，须标为推断并说明验证办法。"})
    for words, what, held in (
            (("电子群聚", "群聚"), "场或电子的诊断（这次运行没有采）", False),
            (("起振",), "信号诊断为“有效振荡”的记录", evidence.get("oscillating")),
            (("Buneman", "B-H", "工作比"), "齐全的管型输入", evidence.get("physics_inputs"))):
        found = next((word for word in words if word in text), None)
        if found and not held:
            notes.append({"kind": "mechanism", "text": f"提到了「{found}」，但这次运行没有{what}，"
                        "须写成待验证的推断并说明缺哪一样。"})
    return notes


def _aggregate_claims(facts, text):
    """‘列出全部点’只是数据范围。明确声称全部达标或全未达标时才查分组计数。"""
    counts = facts["counts"]
    notes = []
    for match in re.finditer(r"(本次|历史复验|复验|复核)?(?:全部|所有|每个)点(?:均|都|全)?"
                             r"(未达标|不达标|不可行|达标|可行|满足全部约束|满足约束)(?!率|数|情况)", text):
        scope = match[1] or "全部"
        total_key, passed_key = {"全部": ("total", "feasible"), "本次": ("own", "own_feasible"),
                                 "复核": ("confirmation", "confirmation_feasible")}.get(
                                     scope, ("reused", "reuse_feasible"))
        total, passed = counts[total_key], counts[passed_key]
        if passed != (0 if match[2] in {"未达标", "不达标", "不可行"} else total):
            notes.append({"kind": "contradiction", "text": f"声称「{match[0]}」，"
                          f"事实是{scope} {total} 个点里有 {passed} 个达标。"})
    return notes


def notes_text(notes):
    """核对结论给任务库和页面看的一段文字。没有要说的返回空串。"""
    notes = notes or []
    if not notes:
        return ""
    if notes[0].get("kind") == "unavailable":
        return notes[0]["text"]
    return (f"对照事实清单核了 {len(notes)} 处（对不上的和没有证据的，原文不改）：\n"
            + "\n".join(f"- {note['text']}" for note in notes))


def summary_line(facts):
    """一句话的可核实摘要：不靠模型的文字。复盘写得再差，归档里也留着这次跑到哪、最佳是哪个点、哪里没说清。"""
    if not facts:
        return "事实清单不可用，原回复未核对。"
    counts = facts["counts"]
    confirmations = f"、复核 {counts['confirmation']}" if counts["confirmation"] else ""
    parts = [f"本次 {counts['total']} 条记录（本次 {counts['own']}、历史复验 {counts['reused']}{confirmations}），"
             f"达标 {counts['feasible']} 条，求解失败 {counts['errors']} 条，指标缺失 {counts['missing']} 条"]
    parts.extend(line.rstrip("。") for line in _scope_lines(facts))
    gaps = facts.get("gaps") or []
    if gaps:
        parts.append("没说清的 " + str(len(gaps)) + " 处：" + "；".join(str(gap) for gap in gaps[:3]))
    return "。".join(parts) + "。"
