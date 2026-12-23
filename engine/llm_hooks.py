"""LLM 在任务里的三个介入点：混合开局的启动编译（开局建议点）、搜索阶段的名额提议、收尾的复盘报告。
（开跑前的体检不在这里：它在建任务之前跑，见 engine/precheck.py。）

复盘是纯报告：不改配置、不阻断任务，失败降级为 None。开局建议点和名额点失败时降级为空（按铺开开局、退回采集函数）；
解析与校验在 parse_warm_designs / parse_inrun_candidates 里，越界或缺变量的建议直接丢弃。
输入全部来自 ColdBO 策略对象与实算 records，保证建议锚定真实数据。
"""
from math import isfinite

import numpy as np

from .bo_cold import number
from .tube_archive import metric_definition, ratio_conflict

AUDIT_SYSTEM = (
    "你是高功率微波器件（相对论磁控管）的PIC仿真优化顾问。"
    "你会看到一次贝叶斯优化的配置或敏感度分析结果。"
    "判断必须锚定给出的数据与磁控管物理（谐振频率与腔体几何、Buneman-Hartree 条件、模式竞争），"
    "不确定时明确说不确定。只输出 JSON。"
)


def _bounds_table(policy, *, propose=True):
    names = policy.names
    anchor = policy.physical(policy.anchor)
    lines = [
        f"  - {n}: [{policy.low[i]:.12g}, {policy.high[i]:.12g}]，基准 {anchor[n]:.12g}"
        for i, n in enumerate(names)]
    voltage = policy.variable("voltage")
    if voltage and propose and not policy.unit_conflict:
        lines.append(f"JSON 的 {voltage} 按 V 填写。记录中标 kV 的值需换算。")
    if propose:
        lines.append("预期量按 JSON 注明的单位填写，缺少依据或单位不明填 null。")
    lines.extend(reading_notes(policy))
    return "\n".join(lines)


def reading_notes(policy):
    """复盘工具与直接提示使用相同的单位、读数和适用条件。"""
    lines = ["本次评估记录来自仿真。约束和结果表采用应用倍率后的任务读数，勿重复缩放。"]
    for name, target in policy.targets.items():
        unit = target.get("outputUnit")
        if unit:
            lines.append(f"  - {name} 的任务读数单位为 {unit}。")
    for metric, unit in (("eff", "%"), ("pw", "GW")):
        name, scale = metric_definition(policy, metric)
        if name and scale:
            lines.append(f"{name} 的任务读数乘以 {scale:.12g} 后为 {unit}。")
    lines.append("相对波动与杂模比均为无量纲比值（0.1 表示 10%）。相对波动以时窗内最大绝对偏差除以均值绝对值。"
                 "杂模比为指定排除带外最大谱峰与主峰的幅度比，主峰在排除带外时可为 1，不能据此识别模式或判定模式竞争。")
    lines.append("本文工作比专指项目定义的电压比 |Va|/V_BH。区分固定参考频率下的名义值和按仿真谱峰回算的值，均与脉冲占空比无关。")
    if policy.frequency:
        lines.append(f"频率目标 {policy.frequency} 的任务读数乘以 {policy.frequency_to_ghz(1):.12g} 后为 GHz。")
    else:
        lines.append("本任务没有定频目标。")
    wr = policy.physics.get("workingRatio")
    if ratio_conflict(policy):
        lines.append("工程磁场、半径、正电压幅值或单位条件不满足。跳过工作线、磁场阈值和工作比的计算与推断。")
    elif wr and policy._tube_inputs_ready():
        lines.append(f"引擎的工作比参考窗口为 [{wr['low']:.12g}, {wr['high']:.12g}]，"
                     f"按 {wr['f0']:.12g} GHz 评估。它是选点偏好，不能用于判定仿真是否达标。")
    return lines


def prompt_metrics(policy, metrics):
    """频谱无峰值的标记不能写成测得的负频率，相关峰比也不可用。"""
    from .bo_cold import FREQUENCY_METHODS
    invalid = {name for name, target in policy.targets.items()
               if target.get("extractMethod") in FREQUENCY_METHODS and policy.metric(metrics, name) is None}
    return {name: value for name, value in metrics.items()
            if name not in invalid and name.removesuffix("_side_ratio") not in invalid}


def _coupling_context(policy, laws=None):
    """提示词里的“物理规律”一节。任何失败返回 None（提示词不带这一节）。

    laws 给定时是 [[规律 id, 陈述], ...]，作为自定义假设，不继承同名库条目的来源与审核状态。
    """
    if laws is not None:
        if not isinstance(laws, (list, tuple)):
            return None
        header = "## 自定义陈述（未经复核，仅作待验证假设，不能当作已核实的文献结论或排除设计的依据）"
        lines = [f"  - [{item[0]}] {item[1]}" for item in laws
                 if isinstance(item, (list, tuple)) and len(item) >= 2 and item[1]]
    else:
        header = ("## 物理规律库（来源可能是特定器件。请先核对物理量映射、结构、模式、工况与测量定义。"
                  "已复核仅指核对库中陈述及来源，任何条目都不能代替本任务仿真或作为硬约束。）")
        try:
            from . import lawlib
            loaded = lawlib.load_laws(policy.names, values=policy.physical(policy.anchor),
                                       scope=policy.config)
        except Exception:
            loaded = []
        lines = []
        for lw in loaded:
            source = lw.get("source_ref") or "来源未提供"
            checked = bool(lw.get("reviewed") and lw.get("source_ref"))
            if lw.get("status") != "active":
                status = "候选，待验证" + ("" if checked else "，未经复核")
            else:
                status = "仅在所述条件下参考" if checked else "未经复核，待验证"
            lines.append(f"  - [{lw['law_id']}｜{status}] {lw['statement']}（来源 {source}，"
                         f"指标 {lw['metric']}，参数对应 {lw['mapping']}）")
    return "\n".join([header, *lines]) if lines else None


WARM_START_SYSTEM = (
    "你是高功率微波器件（相对论磁控管）的PIC仿真优化顾问。"
    "一次贝叶斯优化即将开始，仿真很贵，你要在开始前给出几个你认为最可能同时满足全部约束的设计，"
    "作为开局的一部分。判断要用磁控管物理（谐振频率随腔体几何、阴极半径与电压对起振和功率的影响、"
    "Buneman-Hartree 条件、模式竞争）和给出的仿真信息，不确定时明确说不确定。"
    "深度思考务必从简收敛，优先保证在预算内输出完整 JSON。只输出 JSON。"
)


def warm_start_prompt(policy, cfg):
    """混合开局的启动编译：仿真开始前请 LLM 给出若干它认为能工作的设计（物理单位）。"""
    count = int((cfg or {}).get("count", 4))
    lines = ["## 任务：为一台相对论磁控管的 PIC 仿真优化给出开局设计", "",
             f"主目标: {'最大化' if policy.sign > 0 else '最小化'} {policy.objective}", "约束:"]
    for b in policy.limits:
        low = None if b.low == float("-inf") else f"{b.low:.12g}"
        high = None if b.high == float("inf") else f"{b.high:.12g}"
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
        title = (cfg or {}).get("contextTitle") or "补充参考材料（需核对来源、器件和仿真条件）"
        lines += [f"## {title}", str(context), ""]
    lines += ["## 要求",
              f"1. 给出 {count} 个互不相同的设计；每个设计给出全部优化变量的物理数值。",
              "2. 目标是满足上面列出的全部约束，并按指定方向改善主目标；没有列出的量不是约束。",
              "3. 用局部灵敏度提出可检验的假设。外推可能失效，几个设计要分散一些。",
              "4. 说明每个设计的物理依据和你的把握，区分仿真结果、参考资料和推断。",
              "5. 仅凭方向表和规律不能判定起振。若有已知能工作的点，至少给出一个小改动的设计"
              "（只动一两个变量，各改动不超过对应量程的 10%）作为保险。这个步长是搜索建议。",
              "6. 仿真信息里没有给出的量，不要默认它等于基准值；把这类假设写出来，并让至少一个设计对它不敏感。",
              ("7. 物理输入条件不满足，不做阈值推断。" if ratio_conflict(policy) else
               "7. 只有具备适用几何、模式数和该模式频率依据时，才估计设计电压与相应 Buneman-Hartree 参考电压的比值。"
               "采用设计自身的几何和磁场，说明频率假设。不可将 π 模频率直接当作相邻模式频率。缺少输入或超出适用范围时留空。"),
              ("8. 除保险设计外，其余设计要分布在至少两个明显不同的区域。" if count >= 3 else "8. 设计数量有限，优先寻找可行点。")
              + "优先考虑本任务实际可调的变量，历史规律和手册范围仅供参考。"
              "灵敏度方向在仿真采样范围内也可能改变，超出仿真采样范围属于外推，要在 reason 里写明。", "",
              "输出 JSON: {\"designs\": [{\"params\": {\"变量名\": 数值}, \"reason\": \"...\", \"confidence\": \"low|medium|high\", "
              "\"expected_freq\": 预期工作频率(GHz), \"expected_eff\": 预期效率(%)}], \"rationale\": \"...\"}"]
    if (cfg or {}).get("evaluated"):
        # 建议点排在铺开点和联合扰动点之后（12-09）：它已经看到了上面这些点的仿真读数
        at = next(i for i, line in enumerate(lines) if line.startswith("输出 JSON"))
        lines.insert(at - 1, "9. “开局已评估的点”是本次运行已经仿真的点：你的设计不要和它们重复。"
                             "活点是算法筛选标记，不证明起振。频率峰可能来自噪声或不同模式，需核对可比性。"
                             "能找到合适的点时，保险设计从其中离约束最近的点出发做最小改动。")
    return "\n".join(lines)


def _landing(policy, values):
    """一组物理数值 → 归一化坐标（clip 到框、网格量化）。仅电压角色允许兼容 kV 误填。
    缺变量、非数值、修正后仍越界返回 None。"""
    if not isinstance(values, dict) or any(name not in values for name in policy.names):
        return None
    parsed = [number(values[name]) for name in policy.names]
    if None in parsed:
        return None
    physical = np.array(parsed, dtype=float)
    tolerance = 1e-2 * policy.width
    low, high = policy.low - tolerance, policy.high + tolerance
    voltage = policy.variable("voltage")
    if voltage:
        i = policy.names.index(voltage)
        if physical[i] > 0 and physical[i] < low[i] and low[i] <= physical[i] * 1e3 <= high[i]:
            physical[i] *= 1e3
    if np.any(physical < low) or np.any(physical > high):
        return None
    physical = np.clip(physical, policy.low, policy.high)
    return np.clip(policy._snap((physical - policy.low) / policy.width), 0.0, 1.0)


def _items(payload, field):
    items = payload.get(field) if isinstance(payload, dict) else None
    return items if isinstance(items, list) else []


def parse_warm_designs(policy, payload):
    """把 LLM 的开局建议变成归一化坐标的点。缺变量、非数值、越界的建议丢弃，重复的只留一个。"""
    points, seen = [], set()
    for item in _items(payload, "designs"):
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
    designs = [d if isinstance(d, dict) else {} for d in _items(info, "designs")]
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
    return "，".join(_fmt_phys(policy, k, physical[k]) for k in policy.names)


def _measured_point_text(policy, metrics, physical):
    """一个仿真点的完整文本：主指标、波动、杂模比（带内外标注）和全部参数，不做任何挑选。"""
    parts = []
    metrics = prompt_metrics(policy, metrics)
    for name in [*policy.targets, *[k for k in metrics if k.endswith(("_fluc_rel", "_fluc_abs", "_side_ratio"))]]:
        value = number(metrics.get(name))
        if value is None:
            continue
        label = name.replace('_fluc_rel', ' 相对波动').replace('_fluc_abs', ' 绝对波动').replace('_side_ratio', ' 杂模比')
        text = f"{label} {value:.12g}"
        limit = next((b for b in policy.limits if b.metric == name), None)
        if limit is not None and isfinite(limit.low) and isfinite(limit.high):
            text += f"（{'在带内' if limit.low <= value <= limit.high else '在带外'}，要求 {limit.low:.12g}–{limit.high:.12g}）"
        parts.append(text)
    return f"{'，'.join(parts)}；参数 {_params_text(policy, physical)}"


def baseline_context_text(policy, record):
    """同上，但仿真读数取自本次运行的第 1 次仿真（基准点）。先验来源 = 无的试验用：不查归档，
    LLM 能看到的仿真读数只有这一个点，而它本来就计在本臂的预算里。记录没有指标（仿真出错）时返回 None。"""
    if not record or not record.get("metrics") or record.get("error") or record.get("status") == "solve_error":
        return None
    return (f"基准点仿真读数（本次优化的第 1 次仿真，各参数取基准值）："
            f"{_measured_point_text(policy, record['metrics'], policy.physical(record['x']))}。本轮目前只有这一条仿真记录。")


def opening_context_text(policy, records):
    """开局建议点排在铺开点和联合扰动点之后时（policy.warm_last）给 LLM 的仿真读数：本次运行到这时为止已评估的全部点，
    按评估顺序一点一行，基准点在最前。活点仅为算法筛选标记，不推断起振。
    先验来源 = 无的试验用：不查归档，这些点本来就计在本臂的预算里。没有点时返回 None。"""
    if not records:
        return None
    admitted_only = policy.sign < 0 or any((policy._value(r) or 0) < 0 for r in records)
    lines = []
    for r in records:
        head = f"#{r['index']} " + ("基准点" if r.get("label") == "基准" else str(r.get("label") or "点"))
        physical = policy.physical(r["x"])
        metrics = r.get("metrics") or {}
        if not metrics or r.get("error") or policy._value(r) is None:
            detail = "记录有错误" if r.get("error") else "缺少有效主目标读数"
            lines.append(f"{head}：{r.get('status') or '没有读数'}（{detail}）")
        elif policy.is_alive(r, records):
            lines.append(f"{head}：{_measured_point_text(policy, metrics, physical)}")
        else:
            reading = policy._value(r)
            noise = number(prompt_metrics(policy, metrics).get(policy.frequency))
            rule = "仅采用已准入且无错误的点" if admitted_only else f"需为正且不低于最大值的 {policy.ALIVE_SHARE:.0%}"
            lines.append(f"{head}：未通过活点判据（主目标读数 {reading:.12g}，{rule}）"
                         + (f"；频率读数 {noise:.12g} 可能是噪声峰，不能当作工作频率" if noise is not None else "")
                         + f"；参数 {_params_text(policy, physical)}")
    return "\n".join(lines) + "\n以上为本次运行截至当前的记录，计入本次仿真预算。"


def run_warm_start(policy, advisor, cfg, info=None, on_wait=None):
    """开局建议入口：返回归一化坐标的点列表；LLM 不可用、回答无法解析或全部越界时返回空列表。

    默认值就是三根管的开局设计验证过的那一组（12-03 定稿）：思考开启、推理强度 high、预算 64k、等待 1500 s。
    三件套全给的提示词约 2.3 万字，high 档的推理常用到 4 万 token 以上，32k 会把输出预算烧空、回复为空（10 腔考题调用记录）；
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
    payload = (result or {}).get("json")
    if not isinstance(payload, dict):
        payload = {}
    if info is not None:
        meta = (result or {}).get("meta") or {}
        info.update({"model": meta.get("model"), "fell_back": bool(meta.get("fell_back")), "prompt_chars": len(prompt),
                     "designs": payload.get("designs"), "rationale": payload.get("rationale"),
                     "error": (result or {}).get("error"), "call_id": meta.get("call_id"),
                     "latency_s": meta.get("latency_s")})
    if not result:
        return []
    return parse_warm_designs(policy, payload)


INRUN_SYSTEM = (
    "你是高功率微波器件（相对论磁控管）的PIC仿真优化顾问，正在配合一个贝叶斯优化器工作。"
    "优化已经开始，你会看到到目前为止全部的仿真结果。仿真很贵，你要给出下一步最值得仿真的几个完整设计。"
    "把起振与频率预期作为待仿真验证的假设，结合磁控管物理"
    "（谐振频率随腔体几何、阴极半径与电压对起振和功率的影响、Buneman-Hartree 条件、模式竞争）、给出的规律和已评估点。"
    "不确定时明确说不确定。深度思考务必从简收敛，优先保证在预算内输出完整 JSON。只输出 JSON。"
)


def _short_metric(name):
    return name.replace("_fluc_rel", "相对波动").replace("_fluc_abs", "绝对波动").replace("_side_ratio", "杂模比")


def _fmt_phys(policy, name, value):
    return f"{name} {value / 1e3:.12g} kV" if name == policy.roles["voltage"] else f"{name} {value:.12g}"


def working_ratio(policy, record, bh, records):
    """一个已评估点的工作比：活点有正频率时取其谱峰，否则取目标中心频率。第二个返回值标明是否采用谱峰。
    bh 的 n 是腔数 N，π 模的模式数是 N/2。电压、磁场、阴极半径、阳极内半径是优化变量时用该点自己的值，
    是固定参数时用配置里的固定值，否则用 bh 里的 b、r_c、r_a（管型描述读到的）。"""
    voltage, cathode = policy.named("voltage"), policy.named("cathode_radius")
    if (not bh or ratio_conflict(policy, bh) or voltage is None or not bh.get("n")
            or (cathode is None and not bh.get("r_c"))):
        return None, False
    from .tube_describe import valid_v_bh
    physical = policy.physical(record["x"])
    alive = policy.is_alive(record, records)
    reading = number((record.get("metrics") or {}).get(policy.frequency)) if alive and not record.get("error") else None
    measured = reading is not None and reading > 0
    freq = policy.frequency_to_ghz(reading if measured else policy.target_centers.get(policy.frequency))
    r_a = physical.get(bh["r_a_var"]) if bh.get("r_a_var") and bh["r_a_var"] in physical else bh.get("r_a")
    b = physical.get(policy.roles["magnetic_field"], bh.get("b"))
    r_c = physical[cathode] if cathode else bh["r_c"]
    if bh["n"] % 2 or physical[voltage] <= 0:
        return None, False
    threshold = valid_v_bh(freq, r_a, r_c, b, int(bh["n"]) // 2)
    return (physical[voltage] / 1e3 / threshold, measured) if threshold else (None, False)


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
        low = None if b.low == float("-inf") else f"{b.low:.12g}"
        high = None if b.high == float("inf") else f"{b.high:.12g}"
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
    if bh and bh.get("n") and not ratio_conflict(policy, bh):
        lines.append("本表工作比假设为 π 模。通过算法活点筛选且有正频率读数时使用该点谱峰，标明按目标频率算的使用目标中心。"
                     "两者不可混作同一口径的统计。活点和谱峰均不能单独确认起振或模式，核对引擎窗口须用其固定参考频率。")
    for r in records:
        physical = policy.physical(r["x"])
        metrics = {} if r.get("error") else prompt_metrics(policy, r.get("metrics") or {})
        values = "，".join(f"{_short_metric(k)} {number(v):.12g}" for k, v in metrics.items()
                       if number(v) is not None and not k.endswith("_curve")
                       and (not k.endswith("_fluc_abs") or any(b.metric == k for b in policy.limits)))
        obj = None if r["objective"] is None else f"{r['objective']:.12g}"
        ratio, measured = working_ratio(policy, r, bh, records)
        ratio_text = "" if ratio is None else f"，工作比 {ratio:.2f}{'' if measured else '（按目标频率算）'}"
        mark = proposal_mark(r)
        lines.append(f"  - #{r['index']} [{r['status']}] 主目标 {obj}；{values}{ratio_text}{mark}；"
                     + "，".join(_fmt_phys(policy, k, physical[k]) for k in policy.names))
    best = policy.best(records)
    if best:
        lines.append("\n当前最优可行点: " + f"#{best['index']} 主目标 {best['objective']:.12g}")
    else:
        lines.append("\n当前还没有满足全部约束的可行点。")
    transcript = quota_transcript_text(policy, state) if quota else ""
    if transcript:
        lines += ["", "## 你之前的提议：预期对仿真读数（成绩单）", transcript]
    roles = ("改进（在当前最优可行点附近按指定方向改善主目标，改动小）；"
             "修正（从最接近可行的点或最优可行点出发，针对它最主要的不满足或不稳定因素改）；"
             "探索（在可调参数范围内选不同区域）。没有可行点时，三个都以找到可行点为目标、分布在不同区域。")
    lines += ["", "## 要求",
              f"1. 给出 {count} 个完整设计（全部变量的物理数值），角色分别是：{roles}",
              "2. 只有其他条件一致、单变量变化且频谱与模式可比时才估算频率局部差分。"
              "多变量同时改变的频差不能归因于单个变量。已评估点以仿真结果为准。",
              ("3. 工作比填 null，不做阈值推断。" if ratio_conflict(policy, bh) else
               "3. 工作比按候选自身几何、磁场和引擎指定的固定参考频率算。未指定时用任务目标中心并注明，"
               "缺少模式、参考频率或必要参数时填 null。手册和历史统计仅供参考。"),
              "4. 每个设计报：预期频率（GHz）、预期效率（%）、预期功率（GW）、会不会起振（yes / likely / unlikely）、"
              "满足全部约束的把握（yes / likely / no）、confidence（low / medium / high）和理由。均为待验证的预期，证据不足填 null。",
              "5. 不要和已评估点重复；仿真读数里没有的量不要默认等于基准值。"]
    if quota:
        # 名额制：三个候选只有一个会被直接仿真，告诉它执行的是哪个角色，最想验证的设计要放在这个角色里
        role = quota["role"]
        head = (f"6. 这一次是你的名额（第 {quota['ordinal']} 个，共 {quota['count']} 个）：三个候选里只有一个会被直接仿真，不经过 GP 筛选。"
                if quota.get("ordinal") else
                "6. 这一次是你的名额：三个候选里只有一个会被直接仿真，不经过 GP 筛选。")
        if role == "jump":
            # 卡住后的换片区（12-10）：执行“探索”那个候选，要求它离开当前这片。离多远由引擎的 minJump 把关
            where = ("优化器已经连续 {stall} 步没能刷新最佳可行点，触发换片区策略。这一次执行“探索”那个候选，它要换一片区域："
                     "离开当前最优可行点所在的片区" if best else
                     "优化器还没有找到可行点，并且已经连续 {stall} 步没能更接近可行。这一次执行“探索”那个候选，它要换一片区域："
                     "离开离约束最近的那个点所在的片区")
            lines += [head + where.format(stall=quota.get("stall")) + f"（至少有一个变量要移出全量程的 {policy.challenger['minJump']:.0%}），"
                      "在可调参数范围内，选一片还没评估过、你认为最可能满足任务约束的区域，给出其中你预期最好的一个完整设计。"
                      "已评估点里主目标表现好、但未满足其他约束的那些，可以先想清楚它们各差在哪、再组合它们的长处；"
                      "表里标了“你的换片区落点”的片区不要再回去。把你最愿意花一次仿真去验证的设计放在这个角色里，其余两个角色照常给出。"]
        elif role == "settle":
            # 换片区成功之后的第一个名额（12-10 用户定）：不按改进 / 探索轮换。执行“改进”那个候选，出发点换成刚换到的点
            landing = last_landing(records)
            where = (f"上一次换片区的落点是第 {landing['index']} 个点（主目标 {landing['objective']:.12g}），符合算法继续探索的条件。"
                     if landing is not None and landing.get("objective") is not None else
                     "上一次换片区的落点符合算法继续探索的条件。")
            lines += [head + where + "这一次执行“改进”那个候选，但出发点是它，不是原来的最优可行点："
                      "在它所在的这片新区里，找一个满足任务约束、主目标又比它和当前最优可行点都更优的设计。"
                      "这既是在新片区里继续探索，也按指定方向改进：方向和步长参考落点和它附近那几个点的仿真读数（哪边涨、哪边掉），不要回到原来的片区。"
                      "把你最愿意花一次仿真去验证的设计放在这个角色里，其余两个角色照常给出。"]
        else:
            lines += [head + ("现在还没有可行点，执行的是“修正”那个候选。" if role == "repair"
                              else f"执行的是“{ROLE_CN.get(role, role)}”那个候选。")
                      + "把你最愿意花一次仿真去验证的设计放在这个角色里，其余两个角色照常给出。"]
        if not ratio_conflict(policy, bh) and policy._tube_inputs_ready():
            lines.append("7. 按引擎固定参考频率核对名额点的工作比，说明是否在窗口内。")
    lines += ["", "输出 JSON: {\"diagnosis\": \"对当前状态的一句判断\", \"candidates\": [{\"role\": \"improve|repair|explore\", "
              "\"params\": {\"变量名\": 数值}, \"expected_freq\": 数值, \"expected_eff\": 数值, \"expected_power\": 数值, "
              "\"oscillate\": \"yes|likely|unlikely\", \"feasible\": \"yes|likely|no\", \"confidence\": \"low|medium|high\", "
              "\"working_ratio\": 数值, \"reason\": \"...\"}]}"]
    return "\n".join(lines)


def parse_inrun_candidates(policy, payload):
    """优化过程中的提议 → [(归一化坐标, LLM 的原始条目)]；落不了地的条目丢弃，重复的只留第一个。"""
    out, seen = [], set()
    for item in _items(payload, "candidates"):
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


def _metric_reading(definition, metrics):
    """只有明确单位及唯一的目标才可与预期值比较。"""
    key, scale = definition
    value = number(metrics.get(key)) if key else None
    return number(value * scale) if value is not None and scale else None


def quota_target_role(policy, state, step):
    """周期名额问什么：还没有可行点时执行“修正”那个候选；之后“改进”“探索”轮换——上一次执行的是探索，这一次改进；
    上一次是改进，这一次探索（LLM 没给出点的名额不算）。一次都还没有执行过时按序号：奇数改进、偶数探索。
    例外（12-10 用户定）：上一次是换片区、落点起振并且在带内，这一个名额按“扎根”问——以刚换到的点为出发点，
    在那片里找主目标更优的设计，探索和改进两个意图合在一起；扎根算在改进那一侧，之后接着轮换。落点没站住的照常改进。"""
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
                "（以换片区的落点为出发点，在那片里找既起振带内、主目标又更优的设计）")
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
    """成绩单：LLM 之前每个被采纳的提议（开局设计、名额点）的预期对仿真读数，末尾一行偏差汇总（仿真读数 − 预期）。
    活点筛选未通过的点不进偏差统计，不能据此诊断起振。
    汇总里的平均数只在样本不少于 3 个时给；频率偏差还要求方向一致（有高有低的平均值没有可修正的含义），否则只留逐点的差。
    没有可对的提议时返回空串。"""
    efficiency, power = metric_definition(policy, "eff"), metric_definition(policy, "pw")
    proposals, seen = [], set()
    for design in _items(state.get("warm_start"), "designs"):
        x = _landing(policy, design.get("params") if isinstance(design, dict) else None)
        key = policy._point_key(x) if x is not None else None
        if key is None or key in seen:
            continue
        record = next((r for r in state["records"]
                       if r.get("label") == "开局建议" and policy._point_key(r["x"]) == key), None)
        if record is not None:
            seen.add(key)
            proposals.append((record, design, "开局设计"))
    for record in state["records"]:
        quota = record.get("quota") or {}
        if quota.get("proposer") == "llm" and isinstance(quota.get("item"), dict):
            proposals.append((record, quota["item"], f"名额·{ROLE_CN.get(quota.get('role'), quota.get('role'))}"))
    if not proposals:
        return ""
    lines, gaps, eff_ratios, power_ratios = [], [], [], []
    lines.append("  顺序为频率（GHz）/ 效率（%）/ 功率（GW），无法确认单位的仿真读数项留空。"
                 "偏差统计限于有成对读数且通过算法活点筛选的提议，不能代表全部提议的预测精度。")
    for record, item, source in proposals:
        metrics = record.get("metrics") or {}
        alive = policy.is_alive(record, state["records"])
        expected = [number(item.get(k)) for k in ("expected_freq", "expected_eff", "expected_power")]
        measured = [policy.frequency_to_ghz(policy.metric(metrics, policy.frequency) if policy.frequency else None),
                    _metric_reading(efficiency, metrics), _metric_reading(power, metrics)]
        expect_text = " / ".join("—" if v is None else f"{v:.4g}" for v in expected)
        if record.get("error") or not metrics or policy._value(record) is None:
            lines.append(f"  - #{record['index']} {source}：预期 {expect_text} → 缺少有效读数")
        elif alive:
            actual_text = " / ".join("—" if v is None else f"{v:.4g}" for v in measured)
            notes = []
            if (measured[0] or 0) > 0 and (expected[0] or 0) > 0:
                gaps.append(measured[0] - expected[0])
                notes.append(f"频率差 {measured[0] - expected[0]:+.3f} GHz")
            if measured[1] is not None and (expected[1] or 0) > 0:
                eff_ratios.append(measured[1] / expected[1])
                notes.append(f"效率差 {measured[1] - expected[1]:+.1f} 点")
            if measured[2] is not None and (expected[2] or 0) > 0:
                power_ratios.append(measured[2] / expected[2])
            lines.append(f"  - #{record['index']} {source}：预期 {expect_text} → 仿真读数 {actual_text}"
                         f"（{'可行' if record.get('feasible') else '不可行'}）{'，' + '，'.join(notes) if notes else ''}")
        else:
            lines.append(f"  - #{record['index']} {source}：预期 {expect_text} → 未通过活点判据")
    summary = []
    if len(gaps) >= 3 and (all(g > 0 for g in gaps) or all(g < 0 for g in gaps)):
        summary.append(f"频率偏差（仿真读数 − 预期）：{len(gaps)} 个有效点平均 {np.mean(gaps):+.3f} GHz"
                       f"（{min(gaps):+.3f} 到 {max(gaps):+.3f}）")
    if len(eff_ratios) >= 3:
        summary.append(f"效率：仿真读数平均是预期的 {np.mean(eff_ratios):.2f} 倍（{len(eff_ratios)} 个正预期点逐点比值的均值）")
    if len(power_ratios) >= 3:
        summary.append(f"功率：{np.mean(power_ratios):.2f} 倍（{len(power_ratios)} 个正预期点逐点比值的均值）")
    if summary:
        lines.append("  " + "；".join(summary) + "。偏差仅供参考，需核对新设计能否沿用。")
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
    payload = (result or {}).get("json")
    if not isinstance(payload, dict):
        payload = {}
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


def review_prompt(policy, state, kb_hits, query=""):
    """LLM-5：全流程复盘与物理机制报告（论文素材初稿）。"""
    records = state["records"]
    best = policy.best(records)
    baseline = records[0] if records else None
    lines = ["## 优化复盘请求", "",
             f"目标: {'最大化' if policy.sign > 0 else '最小化'} {policy.objective}；"
             f"共 {len(records)} 条仿真尝试记录，错误记录 {sum(bool(r.get('error')) for r in records)} 条",
             _bounds_table(policy, propose=False), "任务约束（±inf 端不设限）"]
    lines.extend(f"  - {b.metric}: [{b.low:.12g}, {b.high:.12g}]" for b in policy.limits)
    if best and baseline:
        lines.append(f"首点: 目标={baseline['objective']}，可行={baseline['feasible']}。"
                     f"复算前最优可行点 #{best['index']}: 目标={best['objective']:.12g}。仅比较本次已评估的可行点。")
        delta_phys = {n: float(policy.physical(best["x"])[n] - policy.physical(baseline["x"])[n])
                      for n in policy.names}
        lines.append(f"最优相对首点的参数变化: {delta_phys}")
        same = 0
        for r in records:
            if r.get("phase") != "confirmation":
                continue
            is_same = policy._point_key(r["x"]) == policy._point_key(best["x"])
            same += int(is_same)
            label = "最优点同参数复算" if is_same else "不同参数的确认阶段记录"
            lines.append(f"  - #{r['index']} {label}，可行={r['feasible']}，目标={r['objective']}，"
                         f"约束值={r['constraints']}，记录有错误={bool(r.get('error'))}")
        if not same:
            lines.append("未提供最优点同参数复算记录。")
    lines += ["", "灵敏度为两端可用读数的差分斜率乘以本任务量程，可能回退到归档轴向数据。"
                  "仅描述局部变化方向和尺度，不能视为全量程预测或本轮独立验证。"]
    lines.extend(policy.sensitivity_prompt_lines(records) or ["本次无可用差分数据，不得推测梯度。"])
    if best and baseline:
        lines += ["", "两个点的约束值对比:",
                  f"  首点: {baseline['constraints']}",
                  f"  最优: {best['constraints']}"]
    if kb_hits:
        from .rag_local import format_evidence
        evidence = format_evidence(kb_hits, query)
        if evidence:
            lines += ["", "## 可供核对的检索资料", evidence]
    lines += ["", "## 报告要求",
              "1. 先列出可核实的约束与仿真结果，区分复算前最优、同参数复算和其他参数记录。"
              "首点不可行或读数缺失时不得宣称可行性能提升。未复算或复算不一致要说明。",
              "2. 物理机制须标为推断并说明可检验条件。多变量同时变化不能归因于单个变量，"
              "缺少场、电子或模式诊断时不要宣称观察到相应机制。",
              "3. 仅列有证据的失败现象，区分仿真错误、未达约束和物理成因。信息不足时列明还需哪些验证。",
              "4. 只引用上面有出处、与具体论断相符且允许引用的资料，写明适用条件。无合适证据时 citations 为空数组。", "",
              "输出 JSON: {\"summary\": \"...\", \"mechanism\": \"...\", \"failure_modes\": [...],",
              " \"next_run_advice\": [...], \"citations\": [\"实际引用的资料出处\"]}"]
    return "\n".join(lines)


def run_review(policy, state, advisor):
    """LLM-5 入口：RAG 检索 + 深思考复盘。返回 dict 或 None（降级）。"""
    if advisor is None or policy.best(state["records"]) is None:
        return None
    from . import rag_local
    query = (f"磁控管 {', '.join(policy.names)} {policy.objective} "
             f"{'提升' if policy.sign > 0 else '降低'} 物理机制")
    kb_hits = rag_local.search(query, top_k=4)
    return advisor.ask(AUDIT_SYSTEM, review_prompt(policy, state, kb_hits, query),
                       thinking="enabled", tag="review", want_json=True)
