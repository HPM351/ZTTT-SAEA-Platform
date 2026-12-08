"""LLM 在任务里的三个介入点：混合开局的启动编译（开局建议点）、搜索阶段的名额提议、收尾的复盘报告。
（开跑前的体检不在这里：它在建任务之前跑，见 engine/precheck.py。）

复盘是纯报告：不改配置、不阻断任务，失败降级为 None。开局建议点和名额点失败时降级为空（按铺开开局、退回采集函数）；
解析与校验在 parse_warm_designs / parse_inrun_candidates 里，越界或缺变量的建议直接丢弃。
输入全部来自 ColdBO 策略对象与实算 records，保证建议锚定真实数据。
"""
from math import isfinite

import numpy as np

from .bo_cold import number

AUDIT_SYSTEM = (
    "你是高功率微波器件（相对论磁控管）的PIC仿真优化顾问。"
    "你会看到一次贝叶斯优化的配置或敏感度分析结果。"
    "判断必须锚定给出的数据与磁控管物理（谐振频率与腔体几何、Buneman-Hartree 条件、模式竞争），"
    "不确定时明确说不确定。只输出 JSON。"
)


def _bounds_table(policy):
    names = policy.names
    anchor = policy.physical(policy.anchor)
    return "\n".join(
        f"  - {n}: [{round(policy.low[i], 4)}, {round(policy.high[i], 4)}]，基准 {round(anchor[n], 4)}"
        for i, n in enumerate(names))


def _coupling_context(policy, laws=None):
    """提示词里的“物理规律”一节。任何失败返回 None（提示词不带这一节）。

    laws 给定时是 [[规律 id, 陈述], ...]，直接渲染这几条、不读规律库（对照试验：只给手册陈述，本管归档里总结出来的规律
    一条都不进提示词）；不给时读规律库里适用的规律。
    """
    if laws is not None:
        header = "## 物理规律（本次只给这几条陈述，不含任何实测数据）"
        lines = [f"  - [{item[0]}] {item[1]}" for item in laws
                 if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1]]
    else:
        header = "## 已验证物理规律库（可信度为使用记录的 Beta 后验；candidate 表示待更多证据）"
        try:
            from . import lawlib
            loaded = lawlib.load_laws(policy.names, values=policy.physical(policy.anchor))
        except Exception:
            loaded = []
        lines = [f"  - [{lw['law_id']} {lw['cred']:.0%}" + ("|候选" if lw["status"] == "candidate" else "")
                 + f"] {lw['statement']}" for lw in loaded]
    return "\n".join([header, *lines]) if lines else None


WARM_START_SYSTEM = (
    "你是高功率微波器件（相对论磁控管）的PIC仿真优化顾问。"
    "一次贝叶斯优化即将开始，仿真很贵，你要在开始前给出几个你认为最可能同时满足全部约束的设计，"
    "作为开局的一部分。判断要用磁控管物理（谐振频率随腔体几何、阴极半径与电压对起振和功率的影响、"
    "Buneman-Hartree 条件、模式竞争）和给出的实测信息，不确定时明确说不确定。"
    "深度思考务必从简收敛，优先保证在预算内输出完整 JSON。只输出 JSON。"
)


def warm_start_prompt(policy, cfg):
    """混合开局的启动编译：仿真开始前请 LLM 给出若干它认为能工作的设计（物理单位）。"""
    count = int((cfg or {}).get("count", 4))
    lines = ["## 任务：为一台相对论磁控管的 PIC 仿真优化给出开局设计", "",
             f"主目标: {'最大化' if policy.sign > 0 else '最小化'} {policy.objective}", "约束:"]
    for b in policy.limits:
        low = None if b.low == float("-inf") else round(b.low, 4)
        high = None if b.high == float("inf") else round(b.high, 4)
        lines.append(f"  - {b.metric}: [{low}, {high}]")
    lines += ["优化变量（物理单位，数值必须落在上下限内）:", _bounds_table(policy), ""]
    coupling = _coupling_context(policy, laws=(cfg or {}).get("laws"))
    if coupling:
        lines += [coupling, ""]
    tube = (cfg or {}).get("tube")
    if tube:
        lines += ["## 管型", str(tube), ""]
    directions = (cfg or {}).get("directions")
    if directions:
        lines += [str(directions), ""]
    context = (cfg or {}).get("context")
    if context:
        title = (cfg or {}).get("contextTitle") or "同一器件已有的实测信息（来自先前的仿真，不是本次优化的预算）"
        lines += [f"## {title}", str(context), ""]
    lines += ["## 要求",
              f"1. 给出 {count} 个互不相同的设计；每个设计给出全部优化变量的物理数值。",
              "2. 目标是满足上面列出的全部约束，并尽量提高主目标；没有列出的量不是约束。",
              "3. 有实测灵敏度时可以据此外推，但外推距离远时灵敏度会变，几个设计要分散一些，不要全押在一个外推点上。",
              "4. 说明每个设计的物理依据和你的把握。",
              "5. 灵敏度表和规律只说明方向和相对大小，不包含能不能起振的信息；从已知能工作的点出发，单次改动越大，"
              "离开起振区的风险越高。四个设计中至少有一个只对已知能工作的点做最小改动（只动一两个变量，各改动在 10% 以内），作为保险。",
              "6. 实测信息里没有给出的量，不要默认它等于基准值；把这类假设写出来，并让至少一个设计对它不敏感。",
              "7. Buneman-Hartree 阈值按每个设计自己预期的工作频率计算（磁场或阳极内半径是变量时也按设计自己的值），给出 Va 与 π 模、"
              "相邻模式阈值的比值（相邻模式的 n 看管型节）；不要拿目标频率下的阈值去比在别的频率上工作的实测点。",
              f"8. 除保险设计外，其余设计要分布在至少两个明显不同的区域（用腔尺寸、腔张角、plug / 挡板角、缝长这类几何变量的组合区分），"
              "不要全部挤在同一个局部最优附近；后面的贝叶斯优化需要全局信息。电压、磁场、阴极半径这类有规律的变量按规律联合调整，"
              "不要拿它们制造“不同区域”；管型节给了阴-阳极直径比的范围时，阴极不要出这个范围。"
              "灵敏度方向只在该变量标注的实测范围内有效，取值出了范围就是外推，要在 reason 里写明。", "",
              "输出 JSON: {\"designs\": [{\"params\": {\"变量名\": 数值}, \"reason\": \"...\", \"confidence\": \"low|medium|high\", "
              "\"expected_freq\": 预期工作频率(GHz), \"expected_eff\": 预期效率(%)}], \"rationale\": \"...\"}"]
    return "\n".join(lines)


def _landing(policy, values):
    """一组物理数值 → 归一化坐标（clip 到框、网格量化）。数值差了三个量级（把 V 写成 kV、mm 写成 m）时按 ×1000 修正。
    缺变量、非数值、修正后仍越界返回 None。"""
    if not isinstance(values, dict) or any(name not in values for name in policy.names):
        return None
    try:
        physical = np.array([float(values[name]) for name in policy.names])
    except (TypeError, ValueError):
        return None
    tolerance = 1e-2 * policy.width
    low, high = policy.low - tolerance, policy.high + tolerance
    # 逐个变量：低于下限且 ×1000 后落在框内的，认为单位差了三个量级
    for i in range(physical.size):
        if physical[i] > 0 and physical[i] < low[i] and low[i] <= physical[i] * 1e3 <= high[i]:
            physical[i] *= 1e3
    if np.any(physical < low) or np.any(physical > high):
        return None
    physical = np.clip(physical, policy.low, policy.high)
    return np.clip(policy._snap((physical - policy.low) / policy.width), 0.0, 1.0)


def parse_warm_designs(policy, payload):
    """把 LLM 的开局建议变成归一化坐标的点。缺变量、非数值、越界的建议丢弃，重复的只留一个。"""
    points, seen = [], set()
    for item in (payload or {}).get("designs") or []:
        x = _landing(policy, (item or {}).get("params") if isinstance(item, dict) else None)
        if x is None:
            continue
        key = policy._point_key(x)
        if key in seen or key == policy._point_key(policy.anchor):
            continue
        seen.add(key)
        points.append(x.tolist())
    return points


def _measured_point_text(policy, metrics, physical):
    """一个实测点的完整文本：主指标、波动、杂模比（带内外标注）和全部参数，不做任何挑选。"""
    parts = []
    for name in [t["name"] for t in policy.targets.values()] + [k for k in metrics if k.endswith(("_fluc_rel", "_side_ratio"))]:
        value = metrics.get(name)
        if value is None:
            continue
        text = f"{name.replace('_fluc_rel', ' 相对波动').replace('_side_ratio', ' 杂模比')} {value:.4g}"
        limit = next((b for b in policy.limits if b.metric == name), None)
        if limit is not None and isfinite(limit.low) and isfinite(limit.high):
            text += f"（{'在带内' if limit.low <= value <= limit.high else '在带外'}，要求 {limit.low:g}–{limit.high:g}）"
        parts.append(text)
    params = "，".join(f"{k} {physical[k] / 1e3:.0f} kV" if k == policy.roles["voltage"] else f"{k} {physical[k]:.3g}"
                         for k in policy.names)
    return f"{'，'.join(parts)}；参数 {params}"


def baseline_context_text(policy, record):
    """同上，但实测取自本次运行的第 1 次仿真（基准点）。先验来源 = 无的试验用：不查归档，
    LLM 能看到的实测只有这一个点，而它本来就计在本臂的预算里。记录没有指标（仿真出错）时返回 None。"""
    if not record or not record.get("metrics"):
        return None
    return (f"基准点实测（本次优化的第 1 次仿真，各参数取基准值）："
            f"{_measured_point_text(policy, record['metrics'], policy.physical(record['x']))}。除这一个点外没有别的实测信息给你。")


def run_warm_start(policy, advisor, cfg, info=None):
    """开局建议入口：返回归一化坐标的点列表；LLM 不可用、回答无法解析或全部越界时返回空列表。

    默认值就是三根管的开局设计验证过的那一组（12-03 定稿）：思考开启、推理强度 high、预算 64k、等待 1500 s。
    三件套全给的提示词约 2.3 万字，high 档的推理常用到 4 万 token 以上，32k 会把输出预算烧空、回复为空（10 腔考题实测）；
    R2 那次 32k 能用是因为提示词短、没开 high。cfg 的 effort / maxTokens / timeout / thinking 可以覆盖。
    info 是 dict 时写入实际使用的模型、是否回退、提示词长度和 LLM 原始设计（含预期值和理由），供运行记录留痕。
    """
    if advisor is None:
        return []
    thinking = (cfg or {}).get("thinking", "enabled")
    prompt = warm_start_prompt(policy, cfg)
    result = advisor.ask(WARM_START_SYSTEM, prompt, thinking=thinking,
                         effort=(cfg or {}).get("effort", "high"),
                         max_tokens=int((cfg or {}).get("maxTokens", 65536)), timeout=int((cfg or {}).get("timeout", 1500)),
                         retries=1, tag="warm_start", want_json=True)
    if info is not None:
        meta = (result or {}).get("meta") or {}
        info.update({"model": meta.get("model"), "fell_back": bool(meta.get("fell_back")), "prompt_chars": len(prompt),
                     "designs": ((result or {}).get("json") or {}).get("designs"), "error": (result or {}).get("error")})
    if not result:
        return []
    return parse_warm_designs(policy, result["json"])


INRUN_SYSTEM = (
    "你是高功率微波器件（相对论磁控管）的PIC仿真优化顾问，正在配合一个贝叶斯优化器工作。"
    "优化已经开始，你会看到到目前为止全部的仿真结果。仿真很贵，你要给出下一步最值得仿真的几个完整设计。"
    "你的长处是判断哪些区域能起振、频率大概落在哪、下一个最值得试的地方；这些判断要用磁控管物理"
    "（谐振频率随腔体几何、阴极半径与电压对起振和功率的影响、Buneman-Hartree 条件、模式竞争）、给出的规律和已评估点。"
    "不确定时明确说不确定。深度思考务必从简收敛，优先保证在预算内输出完整 JSON。只输出 JSON。"
)


def _short_metric(name):
    return name.replace("_fluc_rel", "波动").replace("_side_ratio", "杂模比")


def _fmt_phys(policy, name, value):
    return f"{name} {value / 1e3:.0f} kV" if name == policy.roles["voltage"] else f"{name} {value:.3g}"


def working_ratio(policy, record, bh, records):
    """一个已评估点的工作比：电压 ÷ π 模 Buneman-Hartree 阈值，阈值按该点的实测频率和阴极半径算；死点按目标中心频率算
    （它的频率读数是噪声峰）。bh 的 n 是腔数 N，π 模的模式数是 N/2。电压、磁场、阴极半径、阳极内半径是优化变量时用该点自己的值，
    是固定参数时用配置里的固定值，否则用 bh 里的 b、r_c、r_a（管型描述读到的）。"""
    voltage, cathode = policy.named("voltage"), policy.named("cathode_radius")
    if not bh or voltage is None or not bh.get("n") or (cathode is None and not bh.get("r_c")):
        return None, False
    from .tube_describe import v_bh
    physical = policy.physical(record["x"])
    alive = policy.is_alive(record, records)
    freq = (record.get("metrics") or {}).get(policy.frequency) if alive else None
    if not freq:
        freq = policy.target_centers.get(policy.frequency)
    if not freq:
        return None, False
    r_a = physical.get(bh["r_a_var"]) if bh.get("r_a_var") and bh["r_a_var"] in physical else bh.get("r_a")
    b = physical.get(policy.roles["magnetic_field"], bh.get("b"))
    r_c = physical[cathode] if cathode else bh["r_c"]
    if not r_a or not b:
        return None, False
    return physical[voltage] / 1e3 / v_bh(freq, r_a, r_c, b, int(bh["n"]) // 2), alive


def inrun_prompt(policy, state, cfg):
    """三件套在优化过程中的提议提示词：完整的已评估表（带工作比列）+ 管型 + 规律库 + 方向表，
    要完整设计，并对每个设计报三层预期：能不能起振 / 满足约束的把握、预期频率、预期效率和功率。
    工作比列的 B-H 输入取自策略对象（管型描述读进来、经 set_tube_parameters 交给它的管子参数）。
    cfg: {count, tube, directions, laws, quota}。"""
    records = state["records"]
    count = int((cfg or {}).get("count", 3))
    quota = (cfg or {}).get("quota") or None
    lines = ["## 任务：贝叶斯优化进行中，为下一步仿真提出设计", "",
             f"主目标: {'最大化' if policy.sign > 0 else '最小化'} {policy.objective}", "约束:"]
    for b in policy.limits:
        low = None if b.low == float("-inf") else round(b.low, 4)
        high = None if b.high == float("inf") else round(b.high, 4)
        lines.append(f"  - {b.metric}: [{low}, {high}]")
    lines += ["优化变量（物理单位，数值必须落在上下限内）:", _bounds_table(policy), ""]
    coupling = _coupling_context(policy, laws=(cfg or {}).get("laws"))
    if coupling:
        lines += [coupling, ""]
    tube = (cfg or {}).get("tube")
    if tube:
        lines += ["## 管型", str(tube), ""]
    directions = (cfg or {}).get("directions")
    if directions:
        lines += [str(directions), ""]
    bh = policy.bh_inputs()
    lines.append("## 已评估的点（全部，按评估顺序；物理参数与结果）")
    for r in records:
        physical = policy.physical(r["x"])
        metrics = r.get("metrics") or {}
        values = "，".join(f"{_short_metric(k)} {v:.4g}" for k, v in metrics.items()
                       if v is not None and not k.endswith("_curve") and not k.endswith("_fluc_abs"))
        obj = None if r["objective"] is None else round(r["objective"], 4)
        ratio, alive = working_ratio(policy, r, bh, records)
        ratio_text = "" if ratio is None else f"，工作比 {ratio:.2f}{'' if alive else '（按目标频率算）'}"
        mark = proposal_mark(r)
        lines.append(f"  - #{r['index']} [{r['status']}] 主目标 {obj}；{values}{ratio_text}{mark}；"
                     + "，".join(_fmt_phys(policy, k, physical[k]) for k in policy.names))
    best = policy.best(records)
    if best:
        lines.append("\n当前最优可行点: " + f"#{best['index']} 主目标 {round(best['objective'], 4)}")
    else:
        lines.append("\n当前还没有满足全部约束的可行点。")
    transcript = quota_transcript_text(policy, state) if quota else ""
    if transcript:
        lines += ["", "## 你之前的提议：预期对实测（成绩单）", transcript]
    roles = ("改进（在当前最优可行点附近提高主目标，改动小）；"
             "修正（从最接近可行的点或最优可行点出发，针对它最主要的不满足或不稳定因素改）；"
             "探索（不同的腔 / 缝 / 挡板区域，但仍在规律和管型允许的范围内）。没有可行点时，三个都以找到可行点为目标、分布在不同区域。")
    lines += ["", "## 要求",
              f"1. 给出 {count} 个完整设计（全部变量的物理数值），角色分别是：{roles}",
              "2. 频率先用已评估点做局部差分估计（相邻点的频率差 ÷ 参数差），再用方向表核对；给出预期频率。"
              "已评估点里实测和预期有偏差时，以实测为准。",
              "3. 工作比按你自己的预期频率和阴极半径算，给出数值；窗口以管型节给的为准。管型给了阴-阳极直径比范围的，阴极不要出范围。",
              "4. 每个设计报：预期频率（GHz）、预期效率（%）、预期功率（GW）、会不会起振（yes / likely / unlikely）、"
              "满足全部约束的把握（yes / likely / no）、confidence（low / medium / high）和理由。把握要如实：离已评估点越远越低。",
              "5. 不要和已评估点重复；实测里没有的量不要默认等于基准值。"]
    if quota:
        # 名额制：三个候选只有一个会被直接仿真，告诉它执行的是哪个角色，最想验证的设计要放在这个角色里
        role = quota["role"]
        lines += [f"6. 这一次是你的名额（第 {quota['ordinal']} 个，共 {quota['count']} 个）：三个候选里只有一个会被直接仿真，不经过 GP 筛选。"
                  + ("现在还没有可行点，执行的是“修正”那个候选。" if role == "repair"
                     else f"执行的是“{ROLE_CN.get(role, role)}”那个候选。")
                  + "把你最愿意花一次仿真去验证的设计放在这个角色里，其余两个角色照常给出。",
                  "7. 名额点不经过工作比窗口的筛选，给出前自己核对：工作比在管型节给的窗口内。"]
    lines += ["", "输出 JSON: {\"diagnosis\": \"对当前状态的一句判断\", \"candidates\": [{\"role\": \"improve|repair|explore\", "
              "\"params\": {\"变量名\": 数值}, \"expected_freq\": 数值, \"expected_eff\": 数值, \"expected_power\": 数值, "
              "\"oscillate\": \"yes|likely|unlikely\", \"feasible\": \"yes|likely|no\", \"confidence\": \"low|medium|high\", "
              "\"working_ratio\": 数值, \"reason\": \"...\"}]}"]
    return "\n".join(lines)


def parse_inrun_candidates(policy, payload):
    """优化过程中的提议 → [(归一化坐标, LLM 的原始条目)]；落不了地的条目丢弃，重复的只留第一个。"""
    out, seen = [], set()
    for item in (payload or {}).get("candidates") or []:
        x = _landing(policy, (item or {}).get("params") if isinstance(item, dict) else None)
        if x is None:
            continue
        key = policy._point_key(x)
        if key in seen:
            continue
        seen.add(key)
        out.append((x, item))
    return out


ROLE_CN = {"improve": "改进", "repair": "修正", "explore": "探索"}
ROLE_ORDER = ("improve", "repair", "explore")


def proposal_mark(record):
    """已评估表里的标记：这个点是 LLM 自己的开局设计还是它的名额点（成绩单的入口）。"""
    quota = record.get("quota") or {}
    if quota.get("proposer") == "llm":
        return f"（你的名额·{ROLE_CN.get(quota.get('role'), quota.get('role'))}）"
    return "（你的开局设计）" if record.get("label") == "开局建议" else ""


def _efficiency_name(policy):
    return next((t["name"] for t in policy.targets.values() if "效率" in t["name"] or "eff" in t["name"].lower()), None)


def _power_name(policy):
    """主目标是功率时就是主目标；主目标是效率的配置里取名字带“功率”的输出，没有就不给功率的预期对实测。"""
    if "功率" in policy.objective or "power" in policy.objective.lower():
        return policy.objective
    return next((t["name"] for t in policy.targets.values() if "功率" in t["name"] or "power" in t["name"].lower()), None)


def quota_target_role(policy, state, step):
    """名额的取舍规则：还没有可行点时执行“修正”那个候选；之后奇数序号的名额执行“改进”、偶数序号执行“探索”。"""
    if policy.best(state["records"]) is None:
        return "repair"
    return "explore" if step % 2 == 0 else "improve"


def quota_transcript_text(policy, state):
    """成绩单：LLM 之前每个被采纳的提议（开局设计、名额点）的预期对实测，末尾一行偏差汇总（实测 − 预期）。
    没起振的点只记“没起振”：它的频率读数是噪声峰，不进偏差统计。
    汇总里的平均数只在样本不少于 3 个时给；频率偏差还要求方向一致（有高有低的平均值没有可修正的含义），否则只留逐点的差。
    没有可对的提议时返回空串。"""
    eff_name, power_name = _efficiency_name(policy), _power_name(policy)
    proposals = []
    for design in (state.get("warm_start") or {}).get("designs") or []:
        x = _landing(policy, design.get("params") if isinstance(design, dict) else None)
        key = policy._point_key(x) if x is not None else None
        record = next((r for r in state["records"] if key and policy._point_key(r["x"]) == key), None)
        if record is not None:
            proposals.append((record, design, "开局设计"))
    for record in state["records"]:
        quota = record.get("quota") or {}
        if quota.get("proposer") == "llm" and quota.get("item"):
            proposals.append((record, quota["item"], f"名额·{ROLE_CN.get(quota.get('role'), quota.get('role'))}"))
    if not proposals:
        return ""
    lines, gaps, eff_ratios, power_ratios = [], [], [], []
    for record, item, source in proposals:
        metrics = record.get("metrics") or {}
        eff = number(metrics.get(eff_name)) if eff_name else None
        alive = policy.is_alive(record, state["records"])
        expected = [number(item.get(k)) for k in ("expected_freq", "expected_eff", "expected_power")]
        measured = [number(metrics.get(policy.frequency)) if alive else None,
                    eff if alive else None,
                    number(metrics.get(power_name)) if alive and power_name and power_name in metrics else None]
        expect_text = " / ".join("—" if v is None else f"{v:.4g}" for v in expected)
        if alive:
            actual_text = " / ".join("—" if v is None else f"{v:.4g}" for v in measured)
            notes = []
            if measured[0] is not None and expected[0] is not None:
                gaps.append(measured[0] - expected[0])
                notes.append(f"频率差 {measured[0] - expected[0]:+.3f} GHz")
            if measured[1] is not None and expected[1]:
                eff_ratios.append(measured[1] / expected[1])
                notes.append(f"效率差 {measured[1] - expected[1]:+.1f} 点")
            if measured[2] is not None and expected[2]:
                power_ratios.append(measured[2] / expected[2])
            lines.append(f"  - #{record['index']} {source}：预期 {expect_text} → 实测 {actual_text}"
                         f"（{'可行' if record.get('feasible') else '不可行'}）{'，' + '，'.join(notes) if notes else ''}")
        else:
            lines.append(f"  - #{record['index']} {source}：预期 {expect_text} → 没起振")
    summary = []
    if len(gaps) >= 3 and (all(g > 0 for g in gaps) or all(g < 0 for g in gaps)):
        summary.append(f"频率偏差（实测 − 预期）：{len(gaps)} 个起振的点平均 {np.mean(gaps):+.3f} GHz"
                       f"（{min(gaps):+.3f} 到 {max(gaps):+.3f}）")
    if len(eff_ratios) >= 3:
        summary.append(f"效率：实测平均是预期的 {np.mean(eff_ratios):.2f} 倍")
    if len(power_ratios) >= 3:
        summary.append(f"功率：{np.mean(power_ratios):.2f} 倍")
    if summary:
        lines.append("  " + "；".join(summary) + "。给出新预期时先把这个偏差修正掉。")
    return "\n".join(lines)


def run_quota_proposal(policy, state, advisor, cfg, step, info=None):
    """名额制的 LLM 提议入口。返回 {"x", "label", "role", "item", "target_role"}；LLM 不可用、回答解析失败、
    候选全部落不了地或与已评估点重复时返回 None（这一步退回采集函数选点）。
    取舍：执行 quota_target_role 指定角色的候选；该角色缺失时按 改进 → 修正 → 探索 取第一个有的。
    info 是 dict 时写入模型、是否回退、提示词长度、LLM 的全部候选和诊断，供运行记录留痕。"""
    if advisor is None:
        return None
    cfg = dict(cfg or {})
    role = quota_target_role(policy, state, step)
    cfg["quota"] = {"ordinal": step, "count": (policy.quota or {}).get("count"), "role": role}
    prompt = inrun_prompt(policy, state, cfg)
    result = advisor.ask(INRUN_SYSTEM, prompt, thinking=cfg.get("thinking", "enabled"), effort=cfg.get("effort", "high"),
                         model=cfg.get("model"), max_tokens=int(cfg.get("maxTokens", 65536)), timeout=int(cfg.get("timeout", 900)),
                         retries=1, tag="quota", want_json=True)
    payload = (result or {}).get("json") or {}
    if info is not None:
        meta = (result or {}).get("meta") or {}
        info.update({"model": meta.get("model"), "fell_back": bool(meta.get("fell_back")), "prompt_chars": len(prompt),
                     "candidates": payload.get("candidates"), "diagnosis": payload.get("diagnosis"),
                     "error": (result or {}).get("error")})
    if not result:
        return None
    seen = {policy._point_key(r["x"]) for r in state["records"]}
    pairs = [(x, item) for x, item in parse_inrun_candidates(policy, payload) if policy._point_key(x) not in seen]
    if not pairs:
        if info is not None:
            info["fallback"] = "候选全部落不了地或与已评估点重复，这一步退回采集函数选点"
        return None
    order = [role] + [r for r in ROLE_ORDER if r != role]

    def rank(pair):
        r = str((pair[1] or {}).get("role"))
        return order.index(r) if r in order else len(order)

    x, item = min(pairs, key=rank)
    picked = str(item.get("role")) if item.get("role") in ROLE_CN else role
    return {"x": [float(v) for v in x], "label": f"名额·LLM·{ROLE_CN[picked]}", "role": picked, "item": item,
            "target_role": role}


def review_prompt(policy, state, kb_hits):
    """LLM-5：全流程复盘与物理机制报告（论文素材初稿）。"""
    records = state["records"]
    best = policy.best(records)
    baseline = records[0] if records else None
    lines = ["## 优化复盘请求", "",
             f"目标: {'最大化' if policy.sign > 0 else '最小化'} {policy.objective}；"
             f"共 {len(records)} 次真机PIC仿真"]
    if best and baseline:
        lines.append(f"基准点: 目标={baseline['objective']}，"
                     f"最优可行点 #{best['index']}: 目标={round(best['objective'], 4)}")
        delta_phys = {n: round(policy.physical(best["x"])[n] - policy.physical(baseline["x"])[n], 4)
                      for n in policy.names}
        lines.append(f"最优相对基准的参数变化: {delta_phys}")
    lines += ["", "灵敏度（归一化量程带符号梯度）:"]
    for target, grads in policy.sensitivity_report(records).items():
        if grads:
            lines.append(f"  - {target}: " + ", ".join(f"{k}={v:+.3g}" for k, v in grads.items()))
    if best and baseline:
        lines += ["", "两个点的约束值对比:",
                  f"  基准: { {k: (round(v,4) if v is not None else None) for k, v in baseline['constraints'].items()} }",
                  f"  最优: { {k: (round(v,4) if v is not None else None) for k, v in best['constraints'].items()} }"]
    if kb_hits:
        lines += ["", "## 磁控管设计手册检索片段（解释机制时必须锚定这些出处）"]
        for h in kb_hits:
            lines.append(f"  - [{h['source']} {h['chapter']}] {h['content'][:500]}")
    lines += ["", "## 报告要求",
              "1. 总结优化是否成功、成功在哪些参数方向上",
              "2. 从物理机制解释：为什么这些参数变化带来了指标提升（谐振/场分布/电子群聚/模式竞争角度）",
              "3. 指出本次优化的失败模式与下一轮建议",
              "4. 引用手册片段时注明出处；手册没有覆盖的推断要标注“推断”", "",
              "输出 JSON: {\"summary\": \"...\", \"mechanism\": \"...\", \"failure_modes\": [...],",
              " \"next_run_advice\": [...], \"citations\": [\"被引用的手册片段序号或出处\"]}"]
    return "\n".join(lines)


def run_review(policy, state, advisor):
    """LLM-5 入口：RAG 检索 + 深思考复盘。返回 dict 或 None（降级）。"""
    if advisor is None or policy.best(state["records"]) is None:
        return None
    from . import rag_local
    query = (f"磁控管 {', '.join(policy.names)} {policy.objective} "
             f"{'提升' if policy.sign > 0 else '降低'} 物理机制")
    kb_hits = rag_local.search(query, top_k=4)
    return advisor.ask(AUDIT_SYSTEM, review_prompt(policy, state, kb_hits),
                       thinking="enabled", tag="review", want_json=True)
