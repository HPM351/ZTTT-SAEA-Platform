"""Bounded MCP views and recommendations. Never alter decisions or the solver's policy."""

from collections import Counter

from draft import Strategy


def normalized(path):
    return path.casefold().replace("/", "\\")


def compact_project(data):
    paths = data["paths"]
    names = {"eff", "efficiency", "avgpower", "fft", "power", "current"}
    selected = [path for path in paths if normalized(path).rsplit("\\", 1)[-1] in names]
    for target in data.get("reference", {}).get("targets", []):
        if target.get("path") in paths and target["path"] not in selected:
            selected.append(target["path"])
    counts = Counter(normalized(path).split("\\", 1)[0] for path in paths)
    # Keep complete facts server-side for field validation and analysis.
    out = {k: v for k, v in data.items() if k not in ("paths", "observedRanges", "parameterInfo")}
    out.update(paths=selected[:12], path_count=len(paths), path_groups=dict(counts.most_common(10)),
               paths_truncated=len(paths) > len(selected[:12]),
               details="search_result_paths 按关键字查完整结果树，analyze_variables 查注释、范围与候选项。")
    return out


def field_index(schema):
    """Compact hints, not a second schema. Derive names, types and defaults from Pydantic."""
    def kind(row):
        if "$ref" in row:
            return row["$ref"].rsplit("/", 1)[-1]
        if "enum" in row:
            return "|".join(map(str, row["enum"]))
        if "anyOf" in row:
            return "|".join(kind(v) for v in row["anyOf"])
        if "items" in row:
            return "[" + kind(row["items"]) + "]"
        return row.get("type", "object")

    def fields(record):
        result = {}
        for name, row in record.get("properties", {}).items():
            if name in record.get("required", []):
                name += "*"
            value = kind(row)
            if row.get("default") is not None:
                value += "=" + str(row["default"]).lower()
            result[name] = value
        return result
    return {"decision": fields(schema), **{k: fields(v) for k, v in schema.get("$defs", {}).items()}}


LABELS = {
    "llm": "内置 LLM", "history": "历史复用", "joint_perturbation": "开局联合扰动",
    "round_to_2": "两位小数", "centered_slot": "耦合缝居中", "band": "进带搜索",
    "pull_in": "拉进带", "rescue": "起振修复", "lock": "锁频", "challengers": "挑战者",
    "challenge_margin_pct": "挑战者门槛（%）", "working_ratio": "工作比软约束",
    "control": "对照试验", "seed": "随机种子", "precheck": "LLM 体检", "report": "LLM 复盘",
    "after_spread": "铺开后建议", "warm_count": "LLM 开局名额", "quota": "LLM 搜索名额",
    "quota_count": "LLM 搜索总名额", "quota_every": "LLM 搜索间隔",
}
# The web editor starts with LLM enabled. Agent clients always need an explicit choice.
DEFAULTS = {k: True if k == "llm" else Strategy.model_fields[k].default for k in LABELS}


def recommend(parts, evidence, history_enabled, llm):
    performance = evidence.get("performance", {})
    trial = evidence.get("simulate", {})
    current = trial.get("current") or {}
    band = parts["constraints"].frequency is not None
    base = performance.get("matches_baseline") is True and performance.get("status") == "ok"
    reliable = base and performance.get("frequency_reliable") is True
    notes, cases = [], []
    suggested = {"llm": llm, "challengers": DEFAULTS["challengers"], "history": history_enabled,
                 "control": False, "centered_slot": False, "joint_perturbation": True}
    if not band:
        suggested.update(band=False, lock=False, working_ratio=False)
        notes.append("没有频带要求，关闭进带、锁频和工作比。")
    else:
        suggested.update(band=True, lock=True, rescue=False, working_ratio=False)
        notes.append("保留进带和锁频。物理角色、腔数和适用性未核实时，先关闭起振修复与工作比。")
        if not base:
            notes.append("没有核实与当前参数匹配的基准，不能据此判断基准是否在带内。")
        elif not reliable:
            notes.append("基准主峰可信度不足或未知，先核对频谱路径、主峰及单位。")
        elif performance.get("frequency_in_band") is False:
            cases.append("A")
            notes.append("基准在带外，先检查可调范围能否覆盖目标频带，再分配进带和性能搜索名额。")
        elif performance.get("frequency_in_band") is True:
            notes.append("基准已在带内，核对其余约束后再决定是否增加性能搜索名额。")
    if base and performance.get("baseline_feasible") is True:
        cases.append("D")
        notes.append("基准满足本次约束，保留独立复核机会，优先比较可行点的主目标。")
    elif base and performance.get("baseline_feasible") is False:
        notes.append("先检查没有通过的约束，再决定改善可行性所需的预算。")
    if llm is False:
        cases.append("C")
        notes.append("按要求关闭内置模型。其他搜索策略独立于该选项。")
    if llm is None:
        notes.append("内置 LLM 使用意愿待确认，不能直接提交 null。")
    if not history_enabled:
        notes.append("连接未授权查库，无法判断点数。确认不用历史后再关闭复用，复验填 0。")
    elif current.get("usable") == 0:
        notes.append("当前试算无可复用设计。可保留复用请求，最终核验确定为零时自动收回复验名额。")
    elif current.get("usable"):
        cases.append("E")
        notes.append("检查可复用点的覆盖范围、达标数和逐模型准入，再调整铺开名额。")
    if trial.get("added_usable"):
        cases.append("E")
        notes.append("试算新增点仅在数据集确认入库并通过核验后才能参与训练。")
    if llm is True:
        cases.append("B")
    return dict(defaults=DEFAULTS, suggested=suggested, considerations=notes,
                cases=list(dict.fromkeys(cases)), current_usable=current.get("usable"),
                projected_additional=trial.get("added_usable"),
                instruction="先核实工程依据和用户许可，按需用 get_guide 读案例。偏离默认值请在 deviation_reasons 或 basis 说明。")


def review(parts, report):
    """Distinguish choices from switches gated off by a missing parent."""
    strategy = parts["strategy"]
    actual = strategy.model_dump()
    inactive = set()
    automatic = {}
    if not parts["constraints"].frequency:
        for key in ("band", "lock", "working_ratio"):
            if actual[key]:
                automatic[key] = "本次不设频带。"
            actual[key] = False
    if not actual["band"]:
        inactive.update(("pull_in", "rescue"))
    if not strategy.challengers:
        inactive.add("challenge_margin_pct")
    if not strategy.llm:
        inactive.update(("precheck", "report", "control", "warm_count", "after_spread", "quota"))
    if not strategy.llm or not strategy.quota:
        inactive.update(("quota_count", "quota_every"))
    if strategy.llm and parts["budget"].spread < strategy.warm_count:
        actual["warm_count"] = parts["budget"].spread
        automatic["warm_count"] = "开局建议不多于总铺开名额。"
    if report.get("cold_start"):
        actual["history"] = False
        automatic["history"] = "核验确定可复用点为零，本次自动关闭复用。"
    changes = []
    for key, default in DEFAULTS.items():
        if key in inactive or actual[key] == default:
            continue
        reason = automatic.get(key) or strategy.deviation_reasons.get(key)
        changes.append(dict(field=key, label=LABELS[key], default=default, selected=actual[key],
                            reason=reason or "见策略总体依据", automatic=key in automatic))
    return changes
