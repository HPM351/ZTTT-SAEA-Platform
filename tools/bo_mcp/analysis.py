"""Read-only BO evidence. Keep engine imports inside the worker-only entry point."""

import math
import re
import sys
from collections import defaultdict
from pathlib import Path


# Hints, never role bindings. Treat operating/solver settings conservatively
# even if one of these constants has varied in a previous CST sweep.
_CATEGORIES = {
    "operating": r"电压|磁场|磁感应|电流|束流|粒子能量|\b(?:voltage|current|magnetic field|flux density)\b",
    "simulation": r"仿真时间|计算时间|终止时间|时间步|网格|求解|迭代|粒子数|\b(?:mesh|timestep|solver|simulation time)\b",
    "angle": r"角度|张角|夹角|偏角|\bangle\b",
    "geometry": r"半径|直径|内径|外径|长度|宽度|厚度|高度|间距|间隙|深度|距离|"
                r"\b(?:radius|diameter|length|width|thickness|height|gap|depth|spacing|distance)\b",
}
_ROLE_TYPES = {"voltage": "operating", "magnetic_field": "operating", "slot_angle": "angle",
               "cathode_radius": "geometry", "anode_inner_radius": "geometry", "cavity_radius": "geometry"}
_UNIT_TYPES = {"geometry": {"mm", "cm", "m", "µm", "μm", "um", "nm", "mil", "in", "毫米"},
               "angle": {"°", "deg", "degree", "rad", "度"},
               "operating": {"v", "kv", "mv", "t", "mt", "gauss", "a", "ka"}}


def variable_interval(row):
    low, high = row.get("min"), row.get("max")
    # Reference JSON may contain a giant integer that cannot be converted to float.
    if all(type(n) in (float, int) and abs(n) <= sys.float_info.max
           for n in (low, high)) and low < high:
        return {"low": low, "high": high}


def analyze_variables(facts):
    """Separate reported evidence from candidate intervals that still need permission."""
    hints = defaultdict(list)
    for group in facts.get("roleHints", []):
        for item in group.get("candidates", []):
            hints[item["name"]].append(dict(role=group["role"], source=item.get("source"),
                                            unit=item.get("unit"), ambiguous=bool(group.get("ambiguous")),
                                            compatible=item.get("compatible")))
    references = defaultdict(list)
    for item in facts.get("reference", {}).get("variables", []):
        if item.get("opt") is True:
            references[item.get("name")].append(item)

    rows = []
    for name, base in facts["parameters"].items():
        info = facts.get("parameterInfo", {}).get(name, {})
        description = (info.get("description") or "")[:180]
        unit = info.get("unit") if isinstance(info.get("unit"), str) else None
        roles = hints[name]
        categories = {_ROLE_TYPES[h["role"]] for h in roles if h["role"] in _ROLE_TYPES}
        caption = name.replace("_", " ") + " " + description
        categories.update(k for k, pattern in _CATEGORIES.items() if re.search(pattern, caption, re.I))
        if unit:
            categories.update(k for k, known in _UNIT_TYPES.items() if unit.strip().casefold() in known)
        ambiguous = any(h["ambiguous"] or h["compatible"] is False for h in roles)
        category = ("conflict" if ambiguous or len(categories) > 1 else next(iter(categories), "unknown"))
        row = dict(name=name, base=base, description=description or None, unit=unit, category=category)
        if roles:
            row["roles"] = roles
        if not unit and category != "conflict":
            if len(roles) == 1 and roles[0]["unit"]:
                row.update(unit=roles[0]["unit"], unit_source="role_hint")
            elif category in ("geometry", "angle") and facts.get("projectUnits", {}).get(category):
                row.update(unit=facts["projectUnits"][category], unit_source="project")
        observed = facts.get("observedRanges", {}).get(name, {})
        if observed:
            row["observed"] = observed
        old = references[name]
        reference = variable_interval(old[0]) if len(old) == 1 else None
        if reference:
            row["reference"] = reference
        previous = facts.get("historicalRanges", {}).get(name, {})
        historical = variable_interval(previous)
        if historical:
            row["historical"] = dict(historical, task=previous.get("task"))
        scanned = variable_interval(observed)
        if category in ("operating", "simulation"):
            row.update(recommendation="keep_fixed", reason="工作条件或求解设置，除非明确许可，保持固定。")
        elif category == "conflict":
            row.update(recommendation="confirm", reason="角色、注释或单位存在歧义，请先核实。")
        elif old and not reference:
            row.update(recommendation="confirm", reason="参考配置的变量边界不完整、无效或重复。")
        elif category in ("geometry", "angle") or reference or historical or scanned:
            row.update(recommendation="candidate")
            interval = reference or historical or scanned
            if interval and interval["low"] <= base <= interval["high"]:
                source = "reference" if reference else "historical" if historical else "observed"
                row["suggested_range"] = dict(interval, source=source, requires_confirmation=True)
            elif interval:
                row.update(recommendation="confirm", reason="既有区间未覆盖当前基准，需重新确认范围。")
        else:
            row.update(recommendation="confirm", reason="缺少用途与范围证据，确认前保持固定。")
        rows.append(row)
    return {"status": "ok", "variables": rows,
            "notice": "候选依据为尺寸线索或既往调整记录，类别、角色与单位需核实。"
                      "范围依次参考同版本配置、同版本历史任务、编号 Run 实测极值。"
                      "单点不推断范围。所有建议均需确认，不代表几何可行、敏感性或许可范围。"}


def _scaled(value, factor=1.0):
    if value is not None:
        result = float(value) * factor
        if math.isfinite(result):
            return result
    return None


def _summarize(policy, run, units):
    from engine.signal_diagnosis import SIGNAL_SUFFIX

    raw = run["metrics"]
    judged = policy.assess(raw)
    metrics, constraints = {}, []
    report = dict(metrics=metrics, constraints=constraints, assessment=judged["status"],
                  feasible=bool(judged["feasible"]), objective=policy.objective,
                  frequency_in_band=None, frequency_reliable=None, frequency_ambiguous=None)
    for name, target in policy.targets.items():
        method = target.get("extractMethod", "time_mean")
        source = target.get("sourceUnit") or units.get(name, {}).get("sourceUnit")
        unit = target.get("outputUnit") or units.get(name, {}).get("outputUnit")
        signal = raw.get(name + SIGNAL_SUFFIX) or {}
        item = dict(method=method, path=target["path"], value=float(raw[name]), unit=unit,
                    source_value=_scaled(raw[name], 1 / target["multiplier"]), source_unit=source,
                    signal=signal.get("kind"))
        metrics[name] = item
        if method == "time_mean":
            item.update(relative_fluctuation_pct=_scaled(raw.get(name + "_fluc_rel"), 100),
                        absolute_fluctuation=_scaled(raw.get(name + "_fluc_abs")))
        if name == policy.frequency:
            item.update(source_unit=source or target.get("sourceFrequencyUnit", "GHz"), unit=unit or "GHz",
                        side_ratio_pct=_scaled(raw.get(name + "_side_ratio"), 100))
            peak = signal.get("peaks") or {}
            # Use BO's actual peak reliability check separately from the in-band test.
            plan = next(p for p in policy.model_plan() if p["metric"] == name and p["kind"] == "constraint")
            cause, note = policy._signal_verdict(plan, {"metrics": raw})
            if cause:
                report["frequency_reliable"] = False
            elif signal.get("kind") not in (None, "unknown") and peak.get("main") is not None:
                report["frequency_reliable"] = True
            if peak.get("ambiguous") is not None:
                report["frequency_ambiguous"] = bool(peak["ambiguous"])
            if note:
                report["frequency_note"] = note

    for bound in policy.limits:
        value = judged["constraints"][bound.metric]
        percent = bound.metric != bound.parent and bound.metric.endswith(("_fluc_rel", "_side_ratio"))
        scale = 100 if percent else 1
        passed = None if value is None else bool(bound.violation(value) == 0)
        constraints.append(dict(metric=bound.metric, parent=bound.parent, value=_scaled(value, scale),
                                unit="%" if percent else metrics[bound.parent]["unit"],
                                low=_scaled(bound.low, scale), high=_scaled(bound.high, scale), passed=passed))
        if bound.metric == policy.frequency:
            report["frequency_in_band"] = passed
    return report


def analyze_performance(config, *, time_unit=None, units=None):
    """Worker only. Measure one real observation using the same extraction and limits as BO."""
    from engine import cst_external
    from engine.bo_cold import ColdBO
    from engine.cst_wrapper import parse_cst_parameters
    from engine.job_files import check_project_revision

    if not config.get("projectRevision"):
        raise ValueError("缺少工程摘要，请重新读取工程。")
    check_project_revision(config)
    baseline = parse_cst_parameters(config["cstPath"])
    if not baseline or baseline != {p["name"]: p["val"] for p in config["paramsList"]}:
        raise ValueError("当前工程参数与草稿基准不一致，请重新读取工程。")
    if not config["env"].get("useStableTime", True) or config["env"].get("stableTime") is None:
        raise ValueError("请先确认统计起点。")
    policy = ColdBO(config)
    project_baseline = baseline
    baseline = policy.physical(policy.anchor)
    result = dict(project_baseline=project_baseline, solver_baseline=baseline,
                  grid_adjustment=cst_external.baseline_differences(project_baseline, baseline),
                  stable_time=config["env"]["stableTime"], time_unit=time_unit, matches_baseline=None,
                  baseline_feasible=None, frequency_in_band=None, frequency_reliable=None, frequency_ambiguous=None)
    folder = Path(config["cstPath"]).with_suffix("") / "Result"
    missing = dict(result, status="missing", reason="尚无已保存的结果，基准表现未知。")
    if not folder.exists():
        return missing
    if not folder.is_dir():
        return dict(result, status="unverified", reason="工程 Result 路径不是目录，请核对配套结果。")
    try:
        run = cst_external.sample_cst_run(config, list(policy.targets.values()), baseline)
    except cst_external.NoSavedResults:
        return missing
    except Exception as exc:
        if not any(folder.iterdir()):
            return missing
        return dict(result, status="unverified", reason=f"已有结果未能核实，请检查结果路径、参数和统计起点。{str(exc)[:240]}")
    check_project_revision(config)
    differences = cst_external.baseline_differences(baseline, run["params"])
    result.update(_summarize(policy, run, units or {}))
    result.update(status="ok", sample_run_id=int(run["run_id"]), matches_baseline=not differences,
                  sample_digest=cst_external.sample_digest(run), skipped=run.get("skipped", []),
                  parameter_differences=differences,
                  notice="仅抽查一条已保存的结果，未入库或求解。指标达标与信号可信度分别判断。")
    if result["grid_adjustment"]:
        result["notice"] += "工程原始参数与实际求解基准不同，已按精度及联动后的参数核验。"
    if differences:
        result["notice"] += "抽样参数与基准不同，不能作为当前基准性能。"
    elif result["assessment"] in ("feasible", "infeasible"):
        result["baseline_feasible"] = result["feasible"]
    return result
