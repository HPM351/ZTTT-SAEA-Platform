"""LLM 介入点的事前体检（LLM-0）、空间审计（LLM-1）与混合开局的启动编译（开局建议点）。

前两者都是纯报告产出：不改配置、不阻断启动、失败降级为 None。开局建议点在仿真开始前一次性取得，
失败降级为空列表（按纯铺开开局）；解析与校验在 parse_warm_designs 里，越界或缺变量的建议直接丢弃。
输入全部来自 ColdBO 策略对象与实算 records，保证建议锚定真实数据。
"""
import json
import logging
from math import isfinite
from pathlib import Path

import numpy as np

from .bo_cold import number

logger = logging.getLogger(__name__)

# 建模历史里与管型和仿真设置有关的条目；参数改值、视图、拾取、监视器、网格切换这些不带
HISTORY_KEEP = ("new component", "define cylinder", "define rotate", "define brick", "define sphere", "define cone",
                "define torus", "define extrude", "define sweep", "transform:", "boolean ", "blend ", "delete ",
                "define material", "change material", "change problem type", "define boundaries",
                "define discrete port", "define port", "define frequency range", "define particle source",
                "define active particle sources", "predefined analytic field settings", "define excitation signal",
                "define pic solver", "define special pic solver")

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


def _coupling_context(policy, records, laws=None):
    """交互项 + 规律库规律的组合上下文。任何失败返回 None（prompt 不变）。

    laws 给定时是 [[规律 id, 陈述], ...]，直接渲染这几条、不读规律库（先验来源 = 无的试验：只给手册陈述，
    本管归档里总结出来的规律一条都不进提示词）。返回 (文本, [在场的规律 id])。
    """
    if laws is not None:
        lines = ["## 物理规律（本次只给这几条陈述，不含任何实测数据）"]
        ids = []
        for item in laws:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1]:
                ids.append(str(item[0]))
                lines.append(f"  - [{item[0]}] {item[1]}")
        return ("\n".join(lines) if ids else None), ids
    lines = []
    try:
        inter = policy.interaction_report(records)
    except AttributeError:
        inter = {}
    if inter:
        lines.append("## 联合扰动交互分析（实测，交互项=联合变化-两主效应之和；ratio>=0.3 为显著）")
        for metric, pairs in inter.items():
            for (a, b, s), v in pairs.items():
                d = "++" if s > 0 else "--"
                lines.append(f"  - {metric}: {a} ⊗ {b} [{d}] 主效应 {v['main_a']:+.3g}/{v['main_b']:+.3g}，"
                             f"联合 {v['joint']:+.3g}，交互项 {v['interaction']:+.3g} (ratio {v['ratio']:.0%})")
    law_ids = []
    try:
        from . import lawlib
        laws = lawlib.load_laws(policy.names, values=policy.physical(policy.anchor))
    except Exception:
        laws = []
    if laws:
        lines.append("## 已验证物理规律库（可信度为使用记录的 Beta 后验；candidate 表示待更多证据）")
        for lw in laws:
            law_ids.append(lw["law_id"])
            tag = f"{lw['cred']:.0%}" + ("|候选" if lw["status"] == "candidate" else "")
            lines.append(f"  - [{lw['law_id']} {tag}] {lw['statement']}")
    return ("\n".join(lines) if lines else None), law_ids


def precheck_prompt(policy):
    """LLM-0：启动前对配置本身的物理合理性做快速审查。"""
    lines = ["## 待审查的优化配置", "",
             f"主目标: {'最大化' if policy.sign > 0 else '最小化'} {policy.objective}",
             "约束:"]
    for b in policy.limits:
        low = None if b.low == float("-inf") else round(b.low, 4)
        high = None if b.high == float("inf") else round(b.high, 4)
        lines.append(f"  - {b.metric}: [{low}, {high}]")
    lines += ["优化变量（物理单位）:", _bounds_table(policy), "",
              "## 审查要点",
              "1. 变量范围是否能覆盖目标约束的可行域（如目标频率带是否在几何调谐能力内）",
              "2. 基准值离上下限是否有足够扰动空间",
              "3. 约束之间是否物理上互相矛盾",
              "4. 量纲/数量级是否有明显错误", "",
              "输出 JSON: {\"risk_level\": \"low|medium|high\", \"findings\": "
              "[{\"issue\": \"...\", \"severity\": \"info|warn|block\", \"advice\": \"...\"}]}"]
    return "\n".join(lines)


def _hit_stats(policy, records):
    """约束命中统计：每个约束的达标/超差/缺失计数与当前最好水平。"""
    lines = []
    for b in policy.limits:
        values = [r["constraints"].get(b.metric) for r in records]
        known = [v for v in values if v is not None]
        hits = sum(1 for v in known if b.violation(v) == 0)
        span = f"观测范围 [{min(known):.4g}, {max(known):.4g}]" if known else "无观测"
        low = "-∞" if b.low == float("-inf") else f"{b.low:.6g}"
        high = "+∞" if b.high == float("inf") else f"{b.high:.6g}"
        lines.append(f"  - {b.metric} 目标[{low}, {high}]: "
                     f"{hits}/{len(known)} 达标，{span}，缺失 {len(values) - len(known)}")
    return "\n".join(lines)


def space_audit_prompt(policy, records):
    """LLM-1：敏感度阶段结束后判断可行域是否被参数框住。"""
    lines = ["## 敏感度阶段结果（全部为真机PIC仿真）", "",
             f"主目标: {'最大化' if policy.sign > 0 else '最小化'} {policy.objective}",
             f"可行点数量: {sum(1 for r in records if r['feasible'])}/{len(records)}", "",
             "约束命中统计:", _hit_stats(policy, records), "",
             "灵敏度（带符号梯度，按归一化量程）:"]
    for target, grads in policy.sensitivity_report(records).items():
        if grads:
            lines.append(f"  - {target}: " + ", ".join(f"{k}={v:+.3g}" for k, v in grads.items()))
    lines += ["", "优化变量（物理单位）:", _bounds_table(policy), ""]
    coupling, _ = _coupling_context(policy, records)
    if coupling:
        lines += [coupling, ""]
    lines += ["逐点记录:"]
    for r in records:
        obj = None if r["objective"] is None else round(r["objective"], 4)
        cons = {k: round(v, 4) for k, v in r["constraints"].items() if v is not None}
        phys = {k: round(v, 3) for k, v in policy.physical(r["x"]).items() if k in policy.names}
        lines.append(f"  - #{r['index']} [{r['status']}] 目标={obj} 约束={cons} 参数={phys}")
    lines += ["", "## 审计问题",
              "1. 可行域是否落在当前参数范围内？（若全部不可行，是空间框错了还是约束太紧？）",
              "2. 若空间框错了：哪个变量、往哪个方向、改到多少，物理依据是什么？",
              "3. 约束是否互相矛盾或与物理常识冲突？", "",
              "输出 JSON: {\"verdict\": \"in_bounds|out_of_bounds|contradictory|insufficient_data\",",
              " \"proposals\": [{\"variable\": \"...\", \"new_bound\": [下限, 上限], \"reason\": \"...\"}],",
              " \"rationale\": \"...\", \"confidence\": \"low|medium|high\"}"]
    return "\n".join(lines)


def run_precheck(policy, advisor):
    """LLM-0 入口。返回报告 dict 或 None（降级）。报告纯展示，不阻断任务。"""
    if advisor is None:
        return None
    return advisor.ask(AUDIT_SYSTEM, precheck_prompt(policy), thinking="disabled",
                       tag="precheck", want_json=True)


def model_history_text(project_path, policy=None):
    """把 CST 工程的建模历史树整理成给 LLM 看的管型描述：参数表（名称、当前值、说明、是否优化变量）加工几何与
    仿真设置的历史原文。只读工程目录里的 Model/Parameters.json 和 Model/3D/ModelHistory.json，缺文件或格式
    不对时返回空串。参数改值、视图、拾取、监视器、网格切换这类条目不带；文字完全相同的重复条目只留一条。"""
    folder = Path(project_path)
    if not (folder / "Model").is_dir():
        folder = folder.with_suffix("")     # cstPath 指向 .cst 文件时，工程数据在同名的无后缀目录里
    try:
        parameters = json.loads((folder / "Model" / "Parameters.json").read_text(encoding="utf-8"))["parameters"]
        history = json.loads((folder / "Model" / "3D" / "ModelHistory.json").read_text(encoding="utf-8"))["history"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    lines = ["参数（名称 = 值 说明；优化变量给的是本次任务的基准值）:"]
    anchor = policy.physical(policy.anchor) if policy is not None else {}
    for p in parameters if isinstance(parameters, list) else []:
        name = str(p.get("name", ""))
        try:
            value = f"{float(p.get('value')):.6g}"
        except (TypeError, ValueError):
            value = str(p.get("value"))
        if policy is not None and name in policy.names:
            index = policy.names.index(name)
            value = f"{anchor[name]:.6g}"
            role = f"[优化变量 {policy.low[index]:g}–{policy.high[index]:g}]"
        elif policy is not None:
            value = f"{policy.fixed[name]:.6g}" if name in policy.fixed else value   # 任务没列的参数按工程里的值
            role = "[固定]"
        else:
            role = ""
        lines.append(f"  {name} = {value} {p.get('descr') or ''} {role}".rstrip())
    lines.append("建模与仿真设置历史（VBA 原文；已省略参数改值、视图、拾取、监视器和网格切换条目）:")
    seen = set()
    for item in history if isinstance(history, list) else []:
        caption = str(item.get("caption") or "")
        code = item.get("code")
        if not caption.startswith(HISTORY_KEEP) or not isinstance(code, list):
            continue
        body = "\n".join(str(line).rstrip() for line in code if str(line).strip())
        if not body or (caption, body) in seen:
            continue
        seen.add((caption, body))
        lines += [caption, body]
    return "\n".join(lines)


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
        pull = (getattr(policy, "target_pulls", None) or {}).get(b.metric)
        note = f"（带内越接近 {pull[0]:g} 越好）" if pull else ""
        lines.append(f"  - {b.metric}: [{low}, {high}]{note}")
    lines += ["优化变量（物理单位，数值必须落在上下限内）:", _bounds_table(policy), ""]
    coupling, _ = _coupling_context(policy, [], laws=(cfg or {}).get("laws"))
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
    params = "，".join(f"{k} {physical[k] / 1e3:.0f} kV" if k == "Va" else f"{k} {physical[k]:.3g}" for k in policy.names)
    return f"{'，'.join(parts)}；参数 {params}"


def anchor_context_text(policy, found):
    """开局提示词里“已知能工作的点”：基准点（各参数取基准值）的完整实测，来自同一根管子先前的任务。
    只给这一个点、给全（主指标、波动、杂模比、全部参数），不做任何挑选。found 来自 archived_slopes.find_anchor_record。"""
    return (f"基准点实测（本管，来自先前的任务 {found['task']}，各参数取基准值）："
            f"{_measured_point_text(policy, found['metrics'], found['physical'])}。本管没有别的实测信息给你。")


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


def _fmt_phys(name, value):
    return f"{name} {value / 1e3:.0f} kV" if name == "Va" else f"{name} {value:.3g}"


def working_ratio(policy, record, bh):
    """一个已评估点的工作比：Va ÷ π 模 Buneman-Hartree 阈值，阈值按该点的实测频率和阴极半径算；没起振的按目标中心频率算。
    bh 的 n 是腔数 N，π 模的模式数是 N/2。Bz 是优化变量时用该点自己的 Bz（否则用 bh 的 b）；bh 给了 r_a_var（阳极内半径
    对应的变量名，如 anode_in_r）时 r_a 也取该点自己的值。"""
    if not bh or "Va" not in policy.names or not bh.get("n"):
        return None, False
    from .tube_describe import v_bh
    physical = policy.physical(record["x"])
    eff = ((record.get("metrics") or {}).get(bh["eff"]) if bh.get("eff") else None) or 0
    alive = eff >= 2
    freq = (record.get("metrics") or {}).get(policy.frequency) if alive else None
    if not freq:
        freq = policy.target_centers.get(policy.frequency)
    if not freq:
        return None, False
    r_a = physical.get(bh["r_a_var"]) if bh.get("r_a_var") and bh["r_a_var"] in physical else bh.get("r_a")
    b = physical.get("Bz", bh.get("b"))
    r_c = physical.get("cathode_r", bh.get("r_c"))
    if not r_a or not b or not r_c:
        return None, False
    return physical["Va"] / 1e3 / v_bh(freq, r_a, r_c, b, int(bh["n"]) // 2), alive


def inrun_prompt(policy, state, cfg):
    """三件套在优化过程中的提议提示词：完整的已评估表（带工作比列）+ 管型 + 规律库 + 方向表，
    要完整设计，并对每个设计报三层预期：能不能起振 / 满足约束的把握、预期频率、预期效率和功率。
    cfg: {count, tube, directions, bh: {r_a, n, b, eff}}。"""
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
    coupling, _ = _coupling_context(policy, records, laws=(cfg or {}).get("laws"))
    if coupling:
        lines += [coupling, ""]
    tube = (cfg or {}).get("tube")
    if tube:
        lines += ["## 管型", str(tube), ""]
    directions = (cfg or {}).get("directions")
    if directions:
        lines += [str(directions), ""]
    bh = (cfg or {}).get("bh") or {}
    lines.append("## 已评估的点（全部，按评估顺序；物理参数与结果）")
    for r in records:
        physical = policy.physical(r["x"])
        metrics = r.get("metrics") or {}
        values = "，".join(f"{_short_metric(k)} {v:.4g}" for k, v in metrics.items()
                       if v is not None and not k.endswith("_curve") and not k.endswith("_fluc_abs"))
        obj = None if r["objective"] is None else round(r["objective"], 4)
        ratio, alive = working_ratio(policy, r, bh)
        ratio_text = "" if ratio is None else f"，工作比 {ratio:.2f}{'' if alive else '（按目标频率算）'}"
        mark = proposal_mark(r)
        lines.append(f"  - #{r['index']} [{r['status']}] 主目标 {obj}；{values}{ratio_text}{mark}；"
                     + "，".join(_fmt_phys(k, physical[k]) for k in policy.names))
    best = policy.best(records)
    if best:
        lines.append("\n当前最优可行点: " + f"#{best['index']} 主目标 {round(best['objective'], 4)}")
    else:
        lines.append("\n当前还没有满足全部约束的可行点。")
    transcript = quota_transcript_text(policy, state) if quota else ""
    if transcript:
        lines += ["", "## 你之前的提议：预期对实测（成绩单）", transcript]
    unblock = bool(quota) and quota.get("role") == "unblock"
    if unblock:
        # 拉进带：引擎记下的“被挡住的高功率点”（功率比当前最佳可行点高、差一点才可行），这是跳出当前局部最优最直接的入口
        lines += ["", "## 被挡住的高功率点（主目标比当前最佳可行点高，但差一点才可行；按主目标从高到低）",
                  inband_spectrum_note(policy, records), blocked_points_text(policy, records) or "（没有）"]
    roles = ("改进（在当前最优可行点附近提高主目标，改动小）；"
             "拉进带（从功率最高的被挡点出发，按上面算好的频率位移把它挪进带，目标是进带的同时保住它的功率；"
             "改哪几个变量、怎么保住功率由你判断）；"
             "探索（不同的腔 / 缝 / 挡板区域，但仍在规律和管型允许的范围内）" if unblock else
            "改进（在当前最优可行点附近提高主目标，改动小）；"
            "修正（从最接近可行的点或最优可行点出发，针对它最主要的不满足或不稳定因素改）；"
            "探索（不同的腔 / 缝 / 挡板区域，但仍在规律和管型允许的范围内）。没有可行点时，三个都以找到可行点为目标、分布在不同区域。")
    lines += ["", "## 要求",
              f"1. 给出 {count} 个完整设计（全部变量的物理数值），角色分别是：{roles}",
              ("2. 拉进带的候选不用自己做差分：改哪个变量、改多少，用“频率怎么动”里算好的位移；改进和探索的候选照旧，"
               "频率先用已评估点做局部差分估计（相邻点的频率差 ÷ 参数差），再用方向表核对。给出预期频率。"
               if unblock else
               "2. 频率先用已评估点做局部差分估计（相邻点的频率差 ÷ 参数差），再用方向表核对；给出预期频率。")
              + "已评估点里实测和预期有偏差时，以实测为准。",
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
                  "7. 名额点不经过工作比窗口和阴极下限的过滤，给出前自己核对：工作比在管型节的窗口内、阴极不低于管型节的下限。"]
    if unblock:
        lines += ["8. 进带优先：被挡点先解决频率，进带之后再看杂模比。方向用上面给的稳定度，位移只是量级参考（器件的耦合不是线性的）："
                  "按它估一个量级，目标放在带的中部，不要只贴着带边；要改几个变量不限。"
                  "功率靠什么保住（阴极、电压这类）由你判断：对频率没有可辨影响的变量，动它不改频率。"]
    lines += ["", "输出 JSON: {\"diagnosis\": \"对当前状态的一句判断\", \"candidates\": [{\"role\": \"improve|unblock|repair|explore\", "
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


def run_inrun_proposals(policy, state, advisor, cfg, info=None):
    """优化过程中三件套提议的入口：返回 [(x, LLM 原始条目)]；LLM 不可用或解析失败返回 []。
    info 是 dict 时写入模型、是否回退、提示词长度。不改动优化状态，选不选由调用方决定。"""
    if advisor is None:
        return []
    prompt = inrun_prompt(policy, state, cfg)
    result = advisor.ask(INRUN_SYSTEM, prompt, thinking=(cfg or {}).get("thinking", "enabled"),
                         effort=(cfg or {}).get("effort"), max_tokens=int((cfg or {}).get("maxTokens", 32768)),
                         timeout=int((cfg or {}).get("timeout", 300)), retries=1, tag="inrun", want_json=True)
    if info is not None:
        meta = (result or {}).get("meta") or {}
        info.update({"model": meta.get("model"), "fell_back": bool(meta.get("fell_back")), "prompt_chars": len(prompt),
                     "payload": (result or {}).get("json"), "reasoning": (result or {}).get("reasoning") or ""})
    if not result:
        return []
    return parse_inrun_candidates(policy, result["json"])


ROLE_CN = {"improve": "改进", "unblock": "拉进带", "repair": "修正", "explore": "探索"}
ROLE_ORDER = ("improve", "unblock", "repair", "explore")


def _limit_text(bound):
    if isfinite(bound.low) and isfinite(bound.high):
        return f"要求 {bound.low:g}–{bound.high:g}"
    return f"要求 ≤ {bound.high:g}" if isfinite(bound.high) else f"要求 ≥ {bound.low:g}"


def _unit(name):
    return "kV" if name == "Va" else ("°" if "angle" in name else "mm")


def _fmt_move(name, value):
    return f"{value / 1e3:.0f}" if name == "Va" else f"{value:.3g}"


def frequency_moves_text(policy, records, record):
    """一个被挡点的“频率怎么动”：ColdBO.frequency_moves 算好的数——各变量在该点的局部斜率（物理单位）和方向稳定度、
    单独动某个方向稳定的变量按 GP 要改到哪里频率到带边 / 带中心、哪些变量对频率没有可辨的影响。算不了时说明原因。"""
    info = (policy.frequency_moves(records, record["x"], at=(record.get("constraints") or {}).get(policy.frequency))
             if hasattr(policy, "frequency_moves") else None)
    if info is None:
        return ["     频率怎么动：有频率读数的已评估点不足 6 个，算不了"]
    order = sorted(policy.names, key=lambda n: -info["effect"][n])
    clear = [n for n in order if info["effect"][n] >= policy.DISCERNIBLE]
    faint = [n for n in order if info["effect"][n] < policy.DISCERNIBLE]
    lines = [f"     频率怎么动（引擎的频率 GP，用本次运行 {info['points']} 个有频率读数的点拟合，对已评估点重采样 {policy.BOOTSTRAP} 次取中位数；"
             "稳定度是斜率方向在重采样里不变的比例；位移只是量级参考，器件的耦合不是线性的；不用自己再做差分）："]
    now = policy.physical(record["x"])
    for n in clear:
        line = f"       {n} 现在 {_fmt_move(n, now[n])} {_unit(n)}，局部斜率 {info['slopes'][n]:+.3g} GHz/{_unit(n)}"
        same = round(info["stability"].get(n, 1.0) * policy.BOOTSTRAP)
        move = info["moves"].get(n)
        if move:
            verb = "升到" if move["up"] else "降到"
            line += (f"，方向稳定（{policy.BOOTSTRAP} 次里 {same} 次同号）；单独改它："
                     + ("，".join(f"{verb} {_fmt_move(n, v)} 频率到 {level:g}" for v, level in move["reach"])
                        if move["reach"] else f"在参数范围内到不了带（{verb} {_fmt_move(n, move['edge'][0])} 时预测 {move['edge'][1]:.2f}）"))
        elif info["moves"]:
            line += f"，方向不稳（{policy.BOOTSTRAP} 次里 {same} 次同号），没有算位移"
        lines.append(line)
    if faint:
        lines.append("       " + "、".join(faint) + f"：对频率没有可辨的影响（整个参数范围内变化不到 {policy.DISCERNIBLE:g} GHz）")
    return lines


def inband_spectrum_note(policy, records):
    """本次运行里带内的已评估点有几个、其中杂模比达标的有几个——给“进带优先”一个数据依据，而不是一条断言。"""
    band = next((b for b in policy.limits if b.metric == policy.frequency), None) if policy.frequency else None
    side = next((b for b in policy.limits if b.metric == f"{policy.frequency}_side_ratio"), None)
    if band is None or side is None:
        return ""
    inband = [r for r in records if (v := (r.get("constraints") or {}).get(policy.frequency)) is not None and band.violation(v) == 0]
    if not inband:
        return "本次运行还没有带内的已评估点。"
    clean = sum(1 for r in inband if (s := (r.get("constraints") or {}).get(side.metric)) is not None and side.violation(s) == 0)
    return f"本次运行带内的已评估点 {len(inband)} 个，其中杂模比达标的 {clean} 个。"


def blocked_points_text(policy, records):
    """提示词里的“被挡住的高功率点”，和引擎的挑战者用同一条规则（ColdBO.blocked_high_value）：每个点给出全部参数、
    主目标读数、卡在哪几条约束、各差多少，以及这个点“频率怎么动”（本地算好的数，不让 LLM 自己做差分）。"""
    lines = []
    for r, blocked in policy.blocked_high_value(records):
        physical, c = policy.physical(r["x"]), r.get("constraints") or {}
        why = "；".join(f"{_short_metric(b.metric)} {c[b.metric]:.4g}（{_limit_text(b)}，差 {b.violation(c[b.metric]):.3g}）"
                       for b in blocked if c.get(b.metric) is not None)
        lines.append(f"  - #{r['index']} 主目标读数 {policy._value(r):.4g}；"
                     + "，".join(_fmt_phys(k, physical[k]) for k in policy.names) + f"；卡在：{why}")
        lines += frequency_moves_text(policy, records, r)
    return "\n".join(lines)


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
    """名额的取舍规则：还没有可行点时执行“修正”那个候选；trust.llmUnblock 开着、信赖域已缩到停滞、又有被挡住的高功率点时
    执行“拉进带”（默认关：真机上 LLM 拉进带 0/5）；其余时候偶数序号的名额执行“探索”、奇数序号执行“改进”。"""
    if policy.best(state["records"]) is None:
        return "repair"
    if policy.trust.get("llmUnblock") and state["radius"] <= policy.CHALLENGER["stallRadius"] \
            and policy.blocked_high_value(state["records"]):
        return "unblock"
    return "explore" if step % 2 == 0 else "improve"


def quota_transcript_text(policy, state):
    """成绩单：LLM 之前每个被采纳的提议（开局设计、名额点）的预期对实测，末尾一行偏差汇总（实测 − 预期）。
    没起振的点只记“没起振”：它的频率读数是噪声峰，不进偏差统计。没有可对的提议时返回空串。"""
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
        alive = (eff is not None and eff >= 2) if eff_name else record["objective"] is not None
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
    if gaps:
        summary.append(f"频率偏差（实测 − 预期）：{len(gaps)} 个起振的点平均 {np.mean(gaps):+.3f} GHz"
                       f"（{min(gaps):+.3f} 到 {max(gaps):+.3f}）")
    if eff_ratios:
        summary.append(f"效率：实测平均是预期的 {np.mean(eff_ratios):.2f} 倍")
    if power_ratios:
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
                         max_tokens=int(cfg.get("maxTokens", 65536)), timeout=int(cfg.get("timeout", 900)),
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


def run_space_audit(policy, state, advisor):
    """LLM-1 入口，挂在敏感度断点。返回报告 dict 或 None（降级）。

    报告同时写入 state["space_audit"]，随 checkpoint 持久化，恢复/前端可查。
    """
    if advisor is None:
        return None
    result = advisor.ask(AUDIT_SYSTEM, space_audit_prompt(policy, state["records"]),
                         thinking="disabled", tag="space_audit", want_json=True)
    if result is not None:
        state["space_audit"] = result["json"]
    return result


def policy_advice_prompt(policy, state):
    """LLM-3：元策略建议（扩/缩信赖域、重启、换方向），只建议不执行。"""
    records = state["records"]
    searches = [r for r in records if r["phase"] == "search"]
    lines = ["## 优化进程现状", "",
             f"搜索点数: {len(searches)}，信赖域半径: {state['radius']:.3f}",
             f"连续成功: {state['successes']}，连续失败: {state['failures']}",
             f"当前策略: {'全域重启覆盖' if state['restart'] else '信赖域搜索'}", "",
             "最近 6 个搜索点（radius=该点提案时信赖域半径）:"]
    for r in searches[-6:]:
        obj = None if r["objective"] is None else round(r["objective"], 4)
        lines.append(f"  - #{r['index']} [{r['status']}] 目标={obj} 半径={r.get('radius'):.3f} "
                     f"来源={r.get('label')}")
    best = policy.best(records)
    if best:
        lines.append(f"当前最优可行: #{best['index']} 目标={round(best['objective'], 4)}")
    lines += ["", "输出 JSON: {\"suggestion\": \"expand|shrink|restart|stay|shift_direction\",",
              " \"magnitude\": 0.1-3.0 的调整倍数建议, \"reason\": \"一句话物理/数值依据\"}"]
    return "\n".join(lines)


def run_policy_advice(policy, state, advisor):
    """LLM-3 入口。纯建议：结果只推送与落日志，不改任何 state。"""
    if advisor is None:
        return None
    return advisor.ask(AUDIT_SYSTEM, policy_advice_prompt(policy, state),
                       thinking="disabled", tag="policy_advice", want_json=True)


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


CANDIDATE_SYSTEM = (
    "你是高功率微波器件（相对论磁控管）的PIC仿真调优专家，正在为贝叶斯优化的下一步仿真选点提建议。"
    "你会拿到历史评估记录、灵敏度分析和约束定义。"
    "请基于磁控管物理（腔体谐振频率与几何尺寸的关系、Buneman-Hartree 条件、模式竞争、阴极-阳极动力学）"
    "给出候选搜索方向。深度思考务必从简收敛，优先保证在预算内输出完整 JSON。只输出 JSON。"
)


def _status_brief(policy, records):
    """把系统已经算出的优化状态写进提示词，并附上判断依据（最近几个点的实测值）。

    没有这一段时，LLM 要自己从几十行数据里看出"最新一点已经过冲"。窄框 #20 冲到 6.017 后，
    它仍按前 19 个点的趋势判成"频率系统性偏低、需抬入带内"，给出的候选方向全是反的。
    系统自己知道的事（kb_query.diagnose 的结论）应该直接告诉它。任何失败返回 None。
    """
    try:
        from . import kb_query
        diag = kb_query.diagnose(policy, records)
    except Exception:  # noqa: BLE001 红线：状态说明失败不影响候选
        return None
    state = diag["state"]
    if state not in ("no_feasible_band_below", "no_feasible_band_above"):
        return None                      # 其余状态没有"该往哪边走"的明确结论，不写
    lines = ["", "## 当前状态（系统判定，以此为准，不要按历史点的整体趋势推断）"]
    lines.append(f"{diag['why']}。")
    for metric, center in (getattr(policy, "target_centers", {}) or {}).items():
        limit = next((b for b in policy.limits if b.metric == metric), None)
        recent = [r.get("constraints", {}).get(metric) for r in records[-4:]]
        recent = [round(v, 4) for v in recent if v is not None]
        if limit is not None and recent:
            if state == "no_feasible_band_above":
                lines.append(f"- {metric} 最近几个点的实测值: {recent}，目标带 [{limit.low:g}, {limit.high:g}]，"
                             f"已高于上沿，需要降低")
            else:
                lines.append(f"- {metric} 最近几个点的实测值: {recent}，目标带 [{limit.low:g}, {limit.high:g}]，"
                             f"仍低于下沿，需要升高")
    return "\n".join(lines)


def candidate_prompt(policy, records, radius, restart, kb_context=None):
    """重放实验验证过的选点 prompt（P1 思考组：中位排名 3/544、38% 时刻第一名）。

    kb_context: 可选的知识库检索结果文本（useKb=True 时由调用方注入）。
    要求 LLM 在 JSON 里报告用了哪些规律、引用了哪些手册片段——这是"可观测"的依据，
    事后与实际在场的规律、实际检索到的片段比对。
    """
    import numpy as np

    names = policy.names
    lines = ["## 优化问题"]
    lines.append(f"主目标: 最大化 {policy.objective}" if policy.sign > 0 else f"主目标: 最小化 {policy.objective}")
    lines.append("约束:")
    for b in policy.limits:
        low = None if b.low == float("-inf") else round(b.low, 4)
        high = None if b.high == float("inf") else round(b.high, 4)
        lines.append(f"  - {b.metric}: [{low}, {high}]")
    lines.append("\n## 优化变量（物理单位，归一化坐标 0=下限 1=上限）")
    anchor_phys = policy.physical(policy.anchor)
    for i, name in enumerate(names):
        lines.append(f"  - {name}: 范围 [{round(policy.low[i], 4)}, {round(policy.high[i], 4)}]，"
                     f"基准值 {round(anchor_phys[name], 4)}")
    lines.append("\n## 灵敏度分析（每指标对各变量的带符号梯度，按归一化量程）")
    for target, grads in policy.sensitivity_report(records).items():
        if grads:
            lines.append(f"  - {target}: " + ", ".join(f"{k}={v:+.3g}" for k, v in grads.items()))
    coupling, law_ids = _coupling_context(policy, records)
    if coupling:
        lines.append(coupling)
    lines.append("\n## 已评估的点（物理参数与结果）")
    for r in records:
        phys = {k: round(v, 3) for k, v in policy.physical(r["x"]).items() if k in policy.names}
        obj = None if r["objective"] is None else round(r["objective"], 4)
        cons = {k: (None if v is None else round(v, 4))
                for k, v in r["constraints"].items() if v is not None}
        lines.append(f"  - #{r['index']} [{r['status']}] 目标={obj} 约束={cons} 参数={phys}")
    best = policy.best(records)
    if best:
        phys = {k: round(v, 3) for k, v in policy.physical(best["x"]).items() if k in policy.names}
        lines.append(f"\n当前最优可行点: #{best['index']} 目标={round(best['objective'], 4)} 参数={phys}")
    else:
        lines.append("\n当前还没有满足全部约束的可行点。")
    lines.append(f"\n信赖域: 半径 {radius:.3f}（归一化）{'，已重启全域搜索' if restart else ''}")
    status = _status_brief(policy, records)
    if status:
        lines.append(status)
    if kb_context:
        lines.append("\n## 磁控管设计手册与论文知识（供物理推理参考，非直接答案）")
        lines.append(kb_context)
    lines.append("\n## 你的任务\n从当前信赖域中心出发，提出 5 个下一步最值得真机仿真验证的搜索方向。\n\n"
                 "输出严格 JSON（不要多余文字）:\n"
                 '{\n  "diagnosis": "对当前优化状态的一句物理判断",\n'
                 '  "candidates": [\n    {"directions": {"变量名": -1到1之间的相对位移分量, ...}, '
                 '"magnitude": 0到1, "reason": "物理理由(一句话)"}\n  ],\n'
                 '  "used_laws": ["你的候选方向遵循或参考了的规律编号，如 L001；没有则空数组"],\n'
                 f'  "used_kb": ["你参考了的手册片段序号；没有则空数组"]\n}}\n'
                 "要求:\n"
                 "- directions 各分量在 [-1, 1] 内，表示各变量的相对移动方向和比例（会归一化后乘 magnitude*信赖域半径）\n"
                 "- magnitude 在 (0, 1] 内，1 表示移动到信赖域边界\n"
                 "- 至少一个候选偏保守(magnitude<0.4)，至少一个偏激进(magnitude>0.7)\n"
                 "- 结合灵敏度梯度和磁控管物理推理，避免与已评估点重复\n"
                 "- used_laws 只能填上面规律库里出现过的编号；used_kb 只能填手册片段的序号，"
                 "没参考就不要编造")
    return "\n".join(lines)


def land_candidates(policy, state, payload, center):
    """LLM 方向+幅度建议 -> 归一化坐标（clip -> 网格量化），与重放实验同一落点机制。"""
    import numpy as np

    landed = []
    for c in payload.get("candidates", []):
        d = np.array([float(c.get("directions", {}).get(name, 0.0)) for name in policy.names])
        m = float(np.clip(float(c.get("magnitude", 0.5)), 0.01, 1.0))
        if np.max(np.abs(d)) <= 0:
            continue
        d = d / np.max(np.abs(d))
        x = np.clip(center + m * state["radius"] * d, 0.0, 1.0)
        landed.append(policy._snap(x))
    return landed


def should_inject(policy, state, llm_cfg):
    """LLM-2 扳机：搜索阶段 且（在线网络未接管 或 正在找带内点）。"""
    if not llm_cfg.get("candidates") or state is None:
        return False
    records = state["records"]
    if len(records) < len(policy.initial):
        return False
    if len(records) >= len(policy.initial) + policy.search_calls:
        return False
    network = state.get("network") or {}
    return bool(not network.get("accepted")) or policy.seeking_band(records)


def _kb_lookup(policy, records):
    """按当前优化状态检索知识库。返回 (片段文本, 记录 dict)；任何失败返回 (None, 记录 dict)。

    每个片段带序号 [K1] [K2] [K3]，LLM 在 used_kb 里报告用了哪个，事后可核对。
    """
    record = {"enabled": True}
    try:
        from . import kb_query, rag_local
        query, diag = kb_query.build_query(policy, records)
        record.update(state=diag["state"], why=diag["why"], query=query)
        hits = rag_local.search(query, top_k=3)
        record["hits"] = [{"id": f"K{i + 1}", "source": h["source"][:40], "chapter": h["chapter"][:24],
                           "page": h["page"], "score": h["score"]} for i, h in enumerate(hits)]
        if not hits:
            record["note"] = "无命中"
            return None, record
        text = "\n---\n".join(f"[K{i + 1} {h['source'][:30]}|{h['chapter'][:12]}] {h['content'][:400]}"
                            for i, h in enumerate(hits))
        return text, record
    except Exception:  # noqa: BLE001 红线：知识库不可用则不带手册上下文，绝不阻塞候选
        logger.warning("知识库检索失败，本次候选不含手册上下文", exc_info=True)
        record["error"] = "检索失败"
        return None, record


def _reconcile(record, payload):
    """把 LLM 自报的引用与实际在场的做比对。自报了但不在场里的 = 编造；在场但没报 = 没用上。"""
    claimed_laws = [str(x).strip() for x in (payload.get("used_laws") or [])]
    present = set(record.get("laws") or [])
    record["llm_claimed_laws"] = claimed_laws
    record["laws_followed"] = sorted(set(claimed_laws) & present)
    record["laws_hallucinated"] = sorted(set(claimed_laws) - present)
    record["laws_unused"] = sorted(present - set(claimed_laws))
    if record.get("enabled"):
        claimed_kb = [str(x).strip() for x in (payload.get("used_kb") or [])]
        present_kb = {h["id"] for h in record.get("hits") or []}
        record["llm_claimed_kb"] = claimed_kb
        record["kb_used"] = sorted(set(claimed_kb) & present_kb)
        record["kb_hallucinated"] = sorted(set(claimed_kb) - present_kb)
        record["kb_unused"] = sorted(present_kb - set(claimed_kb))


def run_candidates(policy, state, advisor, use_kb=False):
    """LLM-2 入口。返回 (落点列表, 诊断文本, 知识块)；失败降级为 ([], None, 知识块)，绝不阻塞选点。

    use_kb: True 时按当前状态检索知识库并注入 prompt。

    知识块记录"这次 LLM 看到了什么、说自己用了什么"，写进 selection_audit，事后可对账：
      laws           本次提示词里在场的规律 id（不管开不开知识库都记——规律库始终在场）
      enabled/state/query/hits   知识库检索的状态、检索词、命中片段
      laws_followed / laws_hallucinated / laws_unused   规律卡的使用情况
      kb_used / kb_hallucinated / kb_unused             手册片段的使用情况（仅开知识库时）
    """
    knowledge = {"laws": [], "enabled": bool(use_kb)}
    if advisor is None:
        knowledge["note"] = "LLM 通道不可用"
        return [], None, knowledge
    try:
        _, law_ids = _coupling_context(policy, state["records"])
        knowledge["laws"] = law_ids
    except Exception:  # noqa: BLE001
        logger.warning("规律卡读取失败，本次候选不带规律卡", exc_info=True)
        knowledge["laws_error"] = "读取失败"
    # 优化状态始终判定并记录：知识库检索词靠它，规律对账判断"该往哪边走"也靠它
    diag_state = None
    try:
        from . import kb_query
        _, diag = kb_query.build_query(policy, state["records"])
        diag_state = diag["state"]
        knowledge["state"] = diag_state
        knowledge["why"] = diag["why"]
    except Exception:  # noqa: BLE001
        logger.warning("优化状态判定失败", exc_info=True)
    kb_context = None
    if use_kb:
        kb_context, kb_record = _kb_lookup(policy, state["records"])
        knowledge.update(kb_record)
    result = advisor.ask(CANDIDATE_SYSTEM, candidate_prompt(
        policy, state["records"], state["radius"], state["restart"], kb_context=kb_context),
        thinking="enabled", max_tokens=32768, timeout=240, retries=1,
        tag="candidates_kb" if use_kb else "candidates", want_json=True)
    if result is None:
        knowledge["note"] = "LLM 调用失败，已降级"
        return [], None, knowledge
    meta = result.get("meta") or {}
    knowledge["model"] = meta.get("model")          # 实际使用的模型：主模型被限流时是备用模型
    if meta.get("fell_back"):
        knowledge["fell_back"] = True
    payload = result["json"]
    _reconcile(knowledge, payload)
    # 规律对账：LLM 自报用了的规律，它的候选方向是否真的与之相符（验证"多报"）
    try:
        from . import law_audit, lawlib
        knowledge["law_audit"] = law_audit.check_candidates(
            payload.get("candidates") or [], knowledge.get("llm_claimed_laws") or [],
            diag_state, lawlib.DB_PATH)
    except Exception:  # noqa: BLE001 红线：对账失败不影响候选
        logger.warning("规律对账失败", exc_info=True)
        knowledge["law_audit"] = {"error": "对账失败"}
    center = policy._center(state["records"])
    landed = land_candidates(policy, state, payload, center)
    return landed, payload.get("diagnosis"), knowledge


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
