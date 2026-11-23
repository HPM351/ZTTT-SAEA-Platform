"""LLM 介入点的事前体检（LLM-0）与空间审计（LLM-1）。

两者都是纯报告产出：不改配置、不阻断启动、失败降级为 None。
输入全部来自 ColdBO 策略对象与实算 records，保证建议锚定真实数据。
"""
import logging

logger = logging.getLogger(__name__)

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


def _coupling_context(policy, records):
    """交互项 + 规律库规律的组合上下文。任何失败返回 None（prompt 不变）。

    返回 (文本, [在场的规律 id])。规律 id 用于写入 selection_audit，事后可对账。
    """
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
