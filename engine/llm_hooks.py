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
    if (cfg or {}).get("evaluated"):
        # 建议点排在铺开点和联合扰动点之后（12-09）：它已经看到了上面这些点的实测
        at = next(i for i, line in enumerate(lines) if line.startswith("输出 JSON"))
        lines.insert(at - 1, "9. “开局已评估的点”是本次运行已经仿真的点：你的设计不要和它们重复；从它们推断频率随参数怎么变时只用起振了的点"
                             "（没起振的点的频率读数是噪声峰，没有意义），保险设计从其中起振了、离约束最近的点出发做最小改动。")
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


def warm_start_explanation(policy, info, initial):
    """开局设计这次调用的结果怎么被采用，给任务库留痕：(一段可读的说明, 第一个排进开局的点号或 None, 结构化的细节)。
    逐个设计对回开局点表（或点记录）：排进了第几个点；没排进去的是缺变量 / 越界被丢弃，还是和已评估的点重复、槽位换回了铺开点。
    模型没给出设计时说明里写清原因。"""
    info = info or {}
    designs = [d if isinstance(d, dict) else {} for d in info.get("designs") or []]
    items, seen = [], set()
    for n, design in enumerate(designs, 1):
        item = {"n": n, "params": design.get("params"), "expected_freq": design.get("expected_freq"),
                "expected_eff": design.get("expected_eff"), "confidence": design.get("confidence"), "reason": design.get("reason")}
        x = _landing(policy, design.get("params"))
        key = policy._point_key(x) if x is not None else None
        if x is None:
            item.update(used="dropped", why="缺变量、非数值或越界，丢弃")
        elif key == policy._point_key(policy.anchor) or key in seen:
            item.update(used="dropped", why="和基准点或前面的设计重复，丢弃")
        else:
            seen.add(key)
            # 留下来的设计按顺序占建议点槽位；槽位上的点就是它，说明排进去了，槽位上换成了别的点就是和已评估的点重复
            point = next((k + 1 for k, p in enumerate(initial)
                          if p.get("label") == "开局建议" and policy._point_key(p["x"]) == key), None)
            if point is None:
                item.update(used="replaced", why="和已评估的点重复，这个槽位换回了铺开点")
            else:
                item.update(used="adopted", point_index=point)
        items.append(item)
    adopted = [it["point_index"] for it in items if it.get("point_index")]
    if not designs:
        head = "开局设计：模型没有给出能用的设计，开局按纯铺开" + (f"（{info.get('error')}）" if info.get("error") else "") + "。"
    else:
        head = (f"开局设计：模型给了 {len(designs)} 个设计，{len(adopted)} 个排进开局"
                + (f"，是第 {'、'.join(map(str, adopted))} 个点" if adopted else "") + "。")
    lines = [head]
    for it in items:
        where = f"排进开局，是第 {it['point_index']} 个点" if it.get("point_index") else it["why"]
        expect = "、".join(f"{label} {it[k]:.4g}" for label, k in (("预期频率", "expected_freq"), ("预期效率", "expected_eff"))
                        if isinstance(it[k], (int, float)))
        lines.append(f"  设计 {it['n']}：{where}" + (f"；{expect}" if expect else "")
                     + (f"；把握 {it['confidence']}" if it.get("confidence") else "")
                     + (f"；理由：{it['reason']}" if it.get("reason") else ""))
    if info.get("rationale"):
        lines.append(f"  总体思路：{info['rationale']}")
    return "\n".join(lines), (adopted[0] if adopted else None), {"designs": items, "rationale": info.get("rationale")}


def _params_text(policy, physical):
    return "，".join(f"{k} {physical[k] / 1e3:.0f} kV" if k == policy.roles["voltage"] else f"{k} {physical[k]:.3g}"
                     for k in policy.names)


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
    return f"{'，'.join(parts)}；参数 {_params_text(policy, physical)}"


def baseline_context_text(policy, record):
    """同上，但实测取自本次运行的第 1 次仿真（基准点）。先验来源 = 无的试验用：不查归档，
    LLM 能看到的实测只有这一个点，而它本来就计在本臂的预算里。记录没有指标（仿真出错）时返回 None。"""
    if not record or not record.get("metrics"):
        return None
    return (f"基准点实测（本次优化的第 1 次仿真，各参数取基准值）："
            f"{_measured_point_text(policy, record['metrics'], policy.physical(record['x']))}。除这一个点外没有别的实测信息给你。")


def opening_context_text(policy, records):
    """开局建议点排在铺开点和联合扰动点之后时（policy.warm_last）给 LLM 的实测：本次运行到这时为止已评估的全部点，
    按评估顺序一点一行，基准点在最前。活点的写法同基准点实测；没起振的点写明没起振，它的频率读数标明是噪声峰。
    先验来源 = 无的试验用：不查归档，这些点本来就计在本臂的预算里。没有点时返回 None。"""
    if not records:
        return None
    lines = []
    for r in records:
        head = f"#{r['index']} " + ("基准点" if r.get("label") == "基准" else str(r.get("label") or "点"))
        physical = policy.physical(r["x"])
        metrics = r.get("metrics") or {}
        if not metrics:
            lines.append(f"{head}：{r.get('status') or '没有读数'}（仿真出错，没有实测）")
        elif policy.is_alive(r, records):
            lines.append(f"{head}：{_measured_point_text(policy, metrics, physical)}")
        else:
            reading = policy._value(r)
            noise = metrics.get(policy.frequency)
            lines.append((f"{head}：没起振（主目标读数 {reading:.4g}，不到本次最大值的 5%）" if reading is not None
                          else f"{head}：没起振")
                         + (f"；频率读数 {noise:.3g} 是噪声峰，不能当作工作频率" if noise is not None else "")
                         + f"；参数 {_params_text(policy, physical)}")
    return "\n".join(lines) + "\n以上都是本次运行已经仿真的点，计在本臂的预算里；此外没有别的实测信息给你。"


def run_warm_start(policy, advisor, cfg, info=None, on_wait=None):
    """开局建议入口：返回归一化坐标的点列表；LLM 不可用、回答无法解析或全部越界时返回空列表。

    默认值就是三根管的开局设计验证过的那一组（12-03 定稿）：思考开启、推理强度 high、预算 64k、等待 1500 s。
    三件套全给的提示词约 2.3 万字，high 档的推理常用到 4 万 token 以上，32k 会把输出预算烧空、回复为空（10 腔考题实测）；
    R2 那次 32k 能用是因为提示词短、没开 high。cfg 的 effort / maxTokens / timeout / thinking 可以覆盖。
    info 是 dict 时写入实际使用的模型、是否回退、提示词长度、LLM 原始设计（含预期值和理由）和这次调用的用时，供运行记录留痕。
    on_wait：等的过程中每 30 秒被调一次（参数是已经等了的秒数），给页面报进度。
    """
    if advisor is None:
        return []
    thinking = (cfg or {}).get("thinking", "enabled")
    prompt = warm_start_prompt(policy, cfg)
    result = advisor.ask(WARM_START_SYSTEM, prompt, thinking=thinking,
                         effort=(cfg or {}).get("effort", "high"),
                         max_tokens=int((cfg or {}).get("maxTokens", 65536)), timeout=int((cfg or {}).get("timeout", 1500)),
                         retries=1, tag="warm_start", want_json=True, on_wait=on_wait)
    if info is not None:
        meta = (result or {}).get("meta") or {}
        payload = (result or {}).get("json") or {}
        info.update({"model": meta.get("model"), "fell_back": bool(meta.get("fell_back")), "prompt_chars": len(prompt),
                     "designs": payload.get("designs"), "rationale": payload.get("rationale"),
                     "error": (result or {}).get("error"), "call_id": meta.get("call_id"),
                     "latency_s": meta.get("latency_s")})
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
        head = (f"6. 这一次是你的名额（第 {quota['ordinal']} 个，共 {quota['count']} 个）：三个候选里只有一个会被直接仿真，不经过 GP 筛选。"
                if quota.get("ordinal") else
                "6. 这一次是你的名额：三个候选里只有一个会被直接仿真，不经过 GP 筛选。")
        if role == "jump":
            # 卡住后的换片区（12-10）：执行“探索”那个候选，要求它离开当前这片。离多远由引擎的 minJump 把关
            where = ("优化器已经连续 {stall} 步没能刷新最佳可行点，判断为停在当前这片局部最优。这一次执行“探索”那个候选，它要换一片区域："
                     "离开当前最优可行点所在的片区" if best else
                     "优化器还没有找到可行点，并且已经连续 {stall} 步没能更接近可行。这一次执行“探索”那个候选，它要换一片区域："
                     "离开离约束最近的那个点所在的片区")
            lines += [head + where.format(stall=quota.get("stall")) + f"（至少有一个变量要移出全量程的 {policy.challenger['minJump']:.0%}），"
                      "在规律和管型允许的范围内，选一片还没评估过、你认为最可能起振并且带内可行的区域，给出其中你预期最好的一个完整设计。"
                      "已评估点里主目标读数高、只是因为频率不对或工作比不够而没可行的那些，可以先想清楚它们各差在哪、再组合它们的长处；"
                      "表里标了“你的换片区落点”的片区不要再回去。把你最愿意花一次仿真去验证的设计放在这个角色里，其余两个角色照常给出。",
                      "7. 名额点不经过工作比窗口的筛选，给出前自己核对：工作比在管型节给的窗口内。"]
        elif role == "settle":
            # 换片区成功之后的第一个名额（12-10 用户定）：不按改进 / 探索轮换。执行“改进”那个候选，出发点换成刚换到的点
            landing = last_landing(records)
            where = (f"上一次换片区的落点是第 {landing['index']} 个点（主目标 {round(landing['objective'], 4):g}），它起振并且在带内。"
                     if landing is not None and landing.get("objective") is not None else
                     "上一次换片区已经换到新的片区，落点起振并且在带内。")
            lines += [head + where + "这一次执行“改进”那个候选，但出发点是它，不是原来的最优可行点："
                      "在它所在的这片新区里，找一个既起振、在目标带内、主目标又比它和当前最优可行点都更高的设计。"
                      "这既是在新片区里继续探索，也是在往上改进：方向和步长参考落点和它附近那几个点的实测（哪边涨、哪边掉），不要回到原来的片区。"
                      "把你最愿意花一次仿真去验证的设计放在这个角色里，其余两个角色照常给出。",
                      "7. 名额点不经过工作比窗口的筛选，给出前自己核对：工作比在管型节给的窗口内。"]
        else:
            lines += [head + ("现在还没有可行点，执行的是“修正”那个候选。" if role == "repair"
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


ROLE_CN = {"improve": "改进", "repair": "修正", "explore": "探索", "jump": "换片区", "settle": "扎根"}
ROLE_ORDER = ("improve", "repair", "explore")


def last_landing(records):
    """最近一次换片区的落点（记录里带 quota.role == jump 的最后一个），没有就 None。"""
    return next((r for r in reversed(records) if (r.get("quota") or {}).get("role") == "jump"), None)


def proposal_mark(record):
    """已评估表里的标记：这个点是 LLM 自己的开局设计、它的名额点（成绩单的入口），还是卡住后换片区的落点。"""
    quota = record.get("quota") or {}
    if quota.get("proposer") == "llm":
        if quota.get("role") == "jump":
            return "（你的换片区落点）"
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
    """周期名额问什么：还没有可行点时执行“修正”那个候选；之后“改进”“探索”轮换——上一次执行的是探索，这一次改进；
    上一次是改进，这一次探索（LLM 没给出点的名额不算）。一次都还没有执行过时按序号：奇数改进、偶数探索。
    例外（12-10 用户定）：上一次是换片区、落点起振并且在带内，这一个名额按“扎根”问——以刚换到的点为出发点，
    在那片里找主目标更高的设计，探索和改进两个意图合在一起；扎根算在改进那一侧，之后接着轮换。落点没站住的照常改进。"""
    if policy.best(state["records"]) is None:
        return "repair"
    done = [r.get("quota") or {} for r in state["records"]
            if r.get("phase") == "search" and (r.get("quota") or {}).get("proposer") == "llm"]
    if done:
        last = done[-1].get("role")
        if last == "jump":
            landing = last_landing(state["records"])
            return "settle" if landing is not None and policy.landing_ok(landing, state["records"]) else "improve"
        if last == "explore":
            return "improve"
        if last in ("improve", "settle"):
            return "explore"
    return "explore" if step % 2 == 0 else "improve"


def quota_explanation(policy, entry, pick, step):
    """名额建议这次调用的结果怎么被采用，给任务库留痕：(一段可读的说明, 落到的点号或 None, 结构化的细节)。
    取舍规则同 quota_target_role：还没有可行点时执行“修正”，之后改进、探索轮换；该角色缺失时按 改进 → 修正 → 探索 取第一个有的。
    卡住后的换片区（target_role 是 jump）：执行“探索”候选里离当前中心和之前的落点都够远的那一个。
    换片区成功之后的第一个名额（target_role 是 settle）：扎根，出发点换成落点。
    pick 为空就是这次没有采纳（原因在 entry['fallback']）。"""
    entry, pick = entry or {}, pick or {}
    role = entry.get("target_role") or pick.get("target_role")
    if role == "jump":
        rule = (f"连续 {entry.get('stuck') or policy.challenger['stall']} 步没刷新最佳，卡住后第 {entry.get('attempt')} 次换片区"
                + ("（同时是这一步的周期名额）" if entry.get("ordinal") else ""))
    elif role == "settle":
        rule = (f"第 {entry.get('ordinal', step)} 个名额，换片区成功之后的第一个：按“{ROLE_CN['settle']}”执行"
                "（以换片区的落点为出发点，在那片里找既起振带内、主目标又更高的设计）")
    else:
        rule = ("还没有可行点，执行“修正”那个候选" if role == "repair" else
                f"第 {entry.get('ordinal', step)} 个名额，执行“{ROLE_CN.get(role, role)}”那个候选" if role else
                f"第 {entry.get('ordinal', step)} 个名额")
    meta = {"ordinal": entry.get("ordinal", step), "target_role": role, "candidates": entry.get("candidates"),
            "diagnosis": entry.get("diagnosis"), "fallback": entry.get("fallback"),
            **{k: entry.get(k) for k in ("trigger", "stuck", "attempt", "jump_fallback") if entry.get(k) is not None}}
    if not pick:
        # fallback 是运行器写的原因（里面已经说了“这一步退回采集函数选点”）
        return (f"名额建议：{rule}。没有采纳：{entry.get('fallback') or '模型没有给出可用的候选，这一步退回采集函数选点'}。",
                None, meta)
    item = pick.get("item") or {}
    expect = "、".join(f"{label} {number(item.get(k)):.4g}" for label, k in (
        ("预期频率", "expected_freq"), ("预期效率", "expected_eff"), ("预期功率", "expected_power")) if number(item.get(k)) is not None)
    judged = "、".join(f"{label} {item.get(k)}" for label, k in (("起振把握", "oscillate"), ("可行把握", "feasible"),
                                                                  ("confidence", "confidence")) if item.get(k))
    text = (f"名额建议：{rule}。采纳了模型的“{ROLE_CN.get(pick.get('role'), pick.get('role'))}”候选"
            + (f"，是第 {entry['index']} 个点" if entry.get("index") else "")
            + (f"；{expect}" if expect else "") + (f"；{judged}" if judged else "")
            + (f"；理由：{item.get('reason')}" if item.get("reason") else "")
            + (f"。它对当前状态的判断：{entry.get('diagnosis')}" if entry.get("diagnosis") else "") + "。")
    meta.update(picked_role=pick.get("role"), item=item)
    return text, entry.get("index"), meta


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


def run_quota_proposal(policy, state, advisor, cfg, step, info=None, role=None, fallback=None, on_wait=None):
    """名额制的 LLM 提议入口。返回 {"x", "label", "role", "item", "target_role"}；LLM 不可用、回答解析失败、
    候选全部落不了地或与已评估点重复时返回 None（这一步退回采集函数选点）。
    取舍：执行 role 指定角色的候选（不给就是 quota_target_role 的规则）；该角色缺失时按 改进 → 修正 → 探索 取第一个有的。
    role 是 "jump"（卡住后的换片区）：只看“探索”候选，取第一个离当前中心和之前的落点都够远的（policy.jump_far）；
    一个都不够远时，fallback 给了（这一步本来轮到周期名额）就按 fallback 的角色取，没给就返回 None。
    role 是 "settle"（换片区成功之后的第一个名额）：提示词里要求把“改进”候选的出发点换成落点，取的就是“改进”候选，记的角色是扎根。
    info 是 dict 时写入模型、是否回退、提示词长度、LLM 的全部候选和诊断、这次调用的用时，供运行记录留痕。
    on_wait：等的过程中每 30 秒被调一次（参数是已经等了的秒数），给页面报进度。"""
    if advisor is None:
        return None
    cfg = dict(cfg or {})
    role = role or quota_target_role(policy, state, step)
    cfg["quota"] = {"ordinal": step, "count": (policy.quota or {}).get("count"), "role": role}
    if role == "jump":
        cfg["quota"]["stall"] = policy.challenger["stall"]
    prompt = inrun_prompt(policy, state, cfg)
    result = advisor.ask(INRUN_SYSTEM, prompt, thinking=cfg.get("thinking", "enabled"), effort=cfg.get("effort", "high"),
                         model=cfg.get("model"), max_tokens=int(cfg.get("maxTokens", 65536)), timeout=int(cfg.get("timeout", 900)),
                         retries=1, tag="quota", want_json=True, on_wait=on_wait)
    payload = (result or {}).get("json") or {}
    if info is not None:
        meta = (result or {}).get("meta") or {}
        info.update({"model": meta.get("model"), "fell_back": bool(meta.get("fell_back")), "prompt_chars": len(prompt),
                     "candidates": payload.get("candidates"), "diagnosis": payload.get("diagnosis"),
                     "error": (result or {}).get("error"), "call_id": meta.get("call_id"),
                     "latency_s": meta.get("latency_s")})
    if not result:
        return None
    seen = {policy._point_key(r["x"]) for r in state["records"]}
    pairs = [(x, item) for x, item in parse_inrun_candidates(policy, payload) if policy._point_key(x) not in seen]
    if not pairs:
        if info is not None:
            info["fallback"] = "候选全部落不了地或与已评估点重复，这一步退回采集函数选点"
        return None
    if role == "jump":
        far = [pair for pair in pairs if str((pair[1] or {}).get("role")) == "explore" and policy.jump_far(state, pair[0])]
        if far:
            x, item = far[0]
            return {"x": [float(v) for v in x], "label": "换片区·LLM", "role": "jump", "item": item, "target_role": "jump"}
        if fallback is None:
            if info is not None:
                info["fallback"] = (f"没有离当前最佳和之前的落点都不少于 {policy.challenger['minJump']:g} 的“探索”候选，"
                                    "这一步退回采集函数选点")
            return None
        if info is not None:
            info["jump_fallback"] = "没有够远的“探索”候选，按这一步原本的名额角色取"
        # 这一步是按换片区问的，模型没看到“扎根”的说明：退回时按普通的改进取
        role = "improve" if fallback == "settle" else fallback
    # 扎根执行的是“改进”那个候选（提示词里已经把出发点换成落点），记的角色仍是扎根
    wanted = "improve" if role == "settle" else role
    order = [wanted] + [r for r in ROLE_ORDER if r != wanted]

    def rank(pair):
        r = str((pair[1] or {}).get("role"))
        return order.index(r) if r in order else len(order)

    x, item = min(pairs, key=rank)
    if role == "settle":
        return {"x": [float(v) for v in x], "label": f"名额·LLM·{ROLE_CN['settle']}", "role": "settle", "item": item,
                "target_role": "settle"}
    picked = str(item.get("role")) if item.get("role") in ROLE_ORDER else role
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
