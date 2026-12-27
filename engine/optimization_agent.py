"""基于 LangGraph 的优化过程 AI Agent。

设计原则:
- 每次复盘使用独立 thread_id，同任务追加不会混入上轮消息
- 四个工具: 读任务状态/读灵敏度/调信赖域/查知识库
- 权限注入: 通过 deps_ctx 传入权限级别，工具内部检查
- 降级: LangChain 不可用时 task_bo 回退到 llm_advisor 纯 API 路径
- 只在收尾复盘里用（任务终态之后）：工具读的是这次运行的最终状态，所以调用时要把策略对象和状态绑进去
"""
import logging
from uuid import uuid4
from contextvars import ContextVar
from threading import Lock
from typing import Optional
from project_config import read_llm_config

logger = logging.getLogger(__name__)

# 全局 agent 实例（懒加载）
_agent_instance = None
_agent_lock = Lock()
_agent_client = None
_latest_threads = {}
_llm_instance = None
_llm_config_key = None
_checkpointer = None

# 权限级别
PERMISSION_LEVELS = {"report_only": 0, "confirm_each": 1, "auto_adjust": 2}

# 图的步数上限用完、模型还要调工具时，执行器不报错，只回这一句占位话（langgraph chat_agent_executor.py 里写死的）。
# 它不是报告：run_agent 认出来按失败处理，调用方改走不带工具的复盘
OUT_OF_STEPS = "Sorry, need more steps to process this request."
RECURSION_LIMIT = 16      # 每一轮“模型 + 工具”占 2 步：够 7 轮工具再收尾；原来的 10 只够 4 轮，12-09 那次复盘到上限时还没开始写。
                          # 不取库的默认 25：模型停不下来时（每轮都要调工具）25 步要白调 13 次模型才认输


def _value_text(policy, name, value):
    """一个参数值，电压写成 kV。"""
    if name == policy.roles.get("voltage"):
        return f"{name} {float(value) / 1e3:.12g} kV"
    return f"{name} {float(value):.12g}"


def _change_text(policy, name, delta):
    """一个参数相对基准的变化，带正负号。"""
    return f"{name} {float(delta) / 1e3:+.12g} kV" if name == policy.roles.get("voltage") else f"{name} {float(delta):+.12g}"


def _reading(value, digits):
    """保留原有简短显示，舍入会改变数值时用有效数字。"""
    fixed = f"{value:.{digits}f}"
    return fixed if float(fixed) == value else f"{value:.12g}"


def _short_metric(key):
    return (key.replace("_fluc_rel", "相对波动").replace("_fluc_abs", "绝对波动").replace("_side_ratio", "杂模比"))


def _metrics_text(record, policy=None):
    """仿真结果保留有效数字，排除错误记录与谱峰缺失标记。"""
    from .bo_cold import number
    from .llm_hooks import prompt_metrics
    from .signal_diagnosis import SIGNAL_SUFFIX
    if record.get("error") or record.get("status") == "solve_error":
        return "记录有错误，不作数值比较"
    metrics = record.get("metrics") or {}
    if policy is not None:
        metrics = prompt_metrics(policy, metrics)
    return "，".join(f"{_short_metric(k)} {'无读数' if number(v) is None else format(float(v), '.12g')}"
                     for k, v in metrics.items()
                     if not k.startswith("_") and not k.endswith(("_curve", SIGNAL_SUFFIX))) or "无"


def _limit_text(bound):
    low = "−∞" if bound.low == float("-inf") else format(bound.low, ".12g")
    high = "+∞" if bound.high == float("inf") else format(bound.high, ".12g")
    return f"{_short_metric(bound.metric)} ∈ [{low}, {high}]"


def _get_llm():
    global _llm_instance, _llm_config_key
    cfg = read_llm_config()
    if cfg is None:
        _llm_instance = None
        _llm_config_key = None
        return None
    key = (
        str(cfg.get("base_url") or "").strip(),
        str(cfg.get("api_key") or "").strip(),
        str(cfg.get("model") or "glm-5.3-flash").strip(),
    )
    if _llm_instance is None or _llm_config_key != key:
        from langchain_openai import ChatOpenAI
        _llm_instance = ChatOpenAI(
            model=key[2],
            api_key=key[1],
            base_url=key[0],
            temperature=0,
            max_retries=2,
        )
        _llm_config_key = key
    return _llm_instance


def _get_tools():
    """定义 agent 的四个工具。每个工具操作当前任务的实时状态。"""

    from langchain_core.tools import tool

    context = ContextVar("task_tool_context", default={
        "policy": None, "state": None, "task_id": None, "permission": 0, "progress": None,
    })

    def set_context(policy, state, task_id, permission="report_only", *, progress=None):
        token = context.set({"policy": policy, "state": state, "task_id": task_id,
                             "permission": PERMISSION_LEVELS.get(permission, 0), "progress": progress})
        return lambda: context.reset(token)

    @tool
    def get_task_state(query: str) -> str:
        """获取当前优化任务的状态（一次调用就返回下面这些全部内容，query 只是用来说明你想查什么）。
        包括：主目标和约束范围、已完成点数、当前最优可行点的编号 / 目标值 / 参数 / 各项指标、
        最优相对基准点改了哪些参数、信赖域半径、可行点数、最近 5 个点（收尾的复算点会标明不是搜索点）。"""
        _ctx = context.get()
        state = _ctx["state"]
        policy = _ctx["policy"]
        if state is None or policy is None:
            if _ctx["progress"] is not None:      # 没有策略对象和状态，只能报个点数
                return f"任务 {_ctx['task_id']}，已记录 {_ctx['progress']} 个样本。"
            return "错误：没有活跃的优化任务"
        records = state["records"]
        best = policy.best(records)
        from .llm_hooks import reading_notes
        lines = [
            f"任务 {_ctx['task_id']} 状态:",
            f"  主目标: {'最大化' if policy.sign > 0 else '最小化'} {policy.objective}",
            "  约束: " + "；".join(_limit_text(b) for b in policy.limits),
            *reading_notes(policy),
            f"  已完成: {len(records)} 点",
            f"  信赖域半径: {state['radius']:.3f}",
            f"  搜索策略: {'全域重启' if state['restart'] else '信赖域搜索'}",
        ]
        if best:
            # 复盘要讲“在哪些参数方向上成功”：最优点的参数、各项指标、相对基准改了什么，都得给它
            physical = policy.physical(best["x"])
            lines.append(f"  当前最优: #{best['index']} 目标={_reading(best['objective'], 4)}（已搜索可行点，需另核复算）")
            lines.append("  最优点的参数: " + "，".join(_value_text(policy, name, physical[name]) for name in policy.names))
            lines.append("  最优点的各项指标: " + _metrics_text(best, policy))
            baseline = next((r for r in records if r.get("label") == "基准"), None)
            if baseline is not None:
                base = policy.physical(baseline["x"])
                changed = [_change_text(policy, name, physical[name] - base[name]) for name in policy.names
                           if physical[name] != base[name]]
                lines.append("  最优相对基准的参数变化: " + ("，".join(changed) or "无"))
                lines.append("  基准点的各项指标: " + _metrics_text(baseline, policy))
                lines.append(f"  基准点可行={baseline['feasible']}，记录有错误={bool(baseline.get('error'))}")
        confirmation = [r for r in records if r.get("phase") == "confirmation"]
        searched = [r for r in records if r.get("phase") != "confirmation"]
        lines.append(f"  可行点: {sum(1 for r in searched if r['feasible'])} 个（开局和搜索共 {len(searched)} 点里）")
        if confirmation:
            # 收尾的复算是把已有的设计重新仿真一遍，不是搜出来的点。不写明，模型会把它们读成“搜失败的点”和“已经收敛”
            lines.append("  收尾复算（已有设计重新仿真，不是搜索点）: " + "；".join(
                f"#{r['index']} {r.get('label', '')}" + (f"，对应第 {r['candidate_index']} 个点" if r.get("candidate_index") else "")
                + f"，{'可行' if r['feasible'] else '不可行'}" for r in confirmation))
            for r in confirmation:
                matched = bool(best and policy._point_key(r["x"]) == policy._point_key(best["x"]))
                lines.append(f"  #{r['index']} 与当前最优参数相同={matched}，记录有错误={bool(r.get('error'))}，"
                             + _metrics_text(r, policy))
        # 最近 5 个点的摘要
        lines.append("  最近点:")
        for r in records[-5:]:
            obj = None if r["objective"] is None else f"{r['objective']:.12g}"
            freq = r["constraints"].get(policy.frequency) if policy.frequency else None
            freq_s = f" 频率={_reading(freq, 3)}" if freq is not None else ""
            again = "（收尾复算，不是搜索点）" if r.get("phase") == "confirmation" else ""
            lines.append(f"    #{r['index']} [{r['status']}] 目标={obj}{freq_s}{again}")
        return "\n".join(lines)

    @tool
    def get_sensitivity_report(query: str) -> str:
        """获取灵敏度分析报告，列出局部差分估计。
        可以查询某个变量的灵敏度，或全量报告。"""
        _ctx = context.get()
        policy, state = _ctx["policy"], _ctx["state"]
        if policy is None or state is None:
            return "错误：没有活跃任务"
        lines = ["灵敏度报告（局部差分斜率乘以本任务量程，不能外推全程或证明因果）"]
        lines.extend(policy.sensitivity_prompt_lines(state["records"]))
        if len(lines) == 1:
            lines.append("  (灵敏度数据不足)")
            # 说清缺的原因：纯铺开开局、不带归档敏感度的运行本来就算不出梯度，模型别把它当成这一轮的毛病、建议下一轮重跑
            missing = [text for present, text in (
                (any(r.get("axis") is not None for r in state["records"]), "轴向扰动点"),
                (bool(getattr(policy, "archived_slopes", None)), "归档的敏感度")) if not present]
            if missing:
                lines.append("  （原因：这次运行没有" + "、也没有".join(missing)
                             + "，所以算不出梯度——这是开局的配置决定的（纯铺开、不带先验的运行本来就没有），不是灵敏度模块出了故障；"
                               "若提出机制假设，请注明出处与验证条件，不得据此补写梯度）")
        return "\n".join(lines)

    @tool
    def adjust_trust_region(radius: float) -> str:
        """调整信赖域半径。radius 为新的半径值(0.05~0.85)。
        需要至少 confirm_each 权限；auto_adjust 权限下自动生效，
        否则返回建议文本等待人工确认。"""
        _ctx = context.get()
        if _ctx["permission"] < PERMISSION_LEVELS["confirm_each"]:
            return "权限不足: 当前为仅报告模式，无法调整信赖域"
        if not 0.05 <= radius <= 0.85:
            return f"无效半径 {radius}: 须在 [0.05, 0.85] 范围内"
        state = _ctx["state"]
        if state is None:
            return "错误：没有活跃任务"
        old = state["radius"]
        if _ctx["permission"] >= PERMISSION_LEVELS["auto_adjust"]:
            state["radius"] = radius
            return f"信赖域半径已从 {old:.3f} 调整至 {radius:.3f}"
        return (f"[建议] 将信赖域半径从 {old:.3f} 调整至 {radius:.3f}。"
                f"当前权限为逐条确认，需人工批准后生效。")

    @tool
    def query_knowledge_base(query: str) -> str:
        """检索手册、教材和论文的适用范围与经核对的物理说明。"""
        try:
            from engine.rag_local import format_evidence, search
            return format_evidence(search(query, top_k=3), query) or "没有可核对的资料，请勿补造出处。"
        except Exception as e:
            return f"知识库查询失败: {e}"

    return [get_task_state, get_sensitivity_report, adjust_trust_region,
            query_knowledge_base], set_context


def get_agent():
    """获取或创建 LangGraph agent 实例。不可用时返回 None。"""
    with _agent_lock:
        return _get_or_create_agent()


def _get_or_create_agent():
    global _agent_instance, _agent_client, _checkpointer
    llm = _get_llm()
    if _agent_instance is not None and llm is not None and _agent_client is llm:
        return _agent_instance
    _agent_instance = _agent_client = _checkpointer = None
    _latest_threads.clear()
    if llm is None:
        return None, None

    try:
        from langgraph.prebuilt import create_react_agent
        from langgraph.checkpoint.memory import MemorySaver

        tools, set_context = _get_tools()

        SYSTEM_PROMPT = (
            "你是高功率微波器件(相对论磁控管)的PIC仿真优化助手，"
            "嵌入在贝叶斯优化管线中。你可以通过工具查看当前任务状态和灵敏度数据，"
            "检索手册、教材和论文，以及在权限允许时调整优化参数。\n"
            "行为准则:\n"
            "1. 回答基于工具返回的实际数据，不编造数值\n"
            "2. 分开写本次仿真、历史差分、外部资料与推断。只按资料注明的范围和出处引用，"
            "不推测缺失公式、页码或参数方向。多参数同时变化不能归因于单一变量。\n"
            "3. 不确定时明确说'数据不足，建议先跑X'\n"
            "4. 调整信赖域前先查看当前状态(用get_task_state)\n"
            "5. 回复用中文，简洁专业"
        )

        _checkpointer = MemorySaver()
        agent = create_react_agent(
            llm, tools=tools, checkpointer=_checkpointer,
            prompt=SYSTEM_PROMPT,
        )
        _agent_client = llm
        set_context.model_name = getattr(llm, "model_name", None)
        set_context.checkpointer = _checkpointer
        _agent_instance = (agent, set_context)
        return _agent_instance
    except Exception as exc:
        logger.warning("LangGraph agent 初始化失败，将使用降级路径: %s", exc)
        return None, None


def run_agent(task_id: str, policy, state, message: str,
              permission: str = "report_only",
              timeout: int = 240, recursion_limit: int = RECURSION_LIMIT, bound_agent=None) -> Optional[dict]:
    """在优化过程的关键时刻调用 agent（现在只有收尾复盘：任务终态之后，state 是这次运行的最终状态）。

    返回 {"reply": str, "actions": [...]} 或 None(降级)。
    没写出回复时带 "error": True——图到步数上限时模型还在调工具，执行器只回一句占位话；回复是空的也一样。
    追加任务的每一轮复盘都从新会话开始。
    工具读的是传进来的策略对象和状态（12-10 修：之前这里绑的是空的，模型查状态只得到一句点数、查灵敏度得到
    “没有活跃任务”，反复重试到步数上限，复盘就没写出来）。"""
    agent, set_context = bound_agent or get_agent()
    if agent is None:
        return None

    # 工具的上下文按这次调用绑定，调用结束复位；ContextVar 各线程各一份，同时跑的两个复盘互不串
    progress = len(state.get("records", [])) if state is not None else None
    reset_context = set_context(policy, state, task_id, permission, progress=progress)

    thread_id = f"{task_id}:{uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id},
              "recursion_limit": recursion_limit,
              "timeout": timeout}
    try:
        result = agent.invoke({"messages": [("user", message)]}, config=config)
        reply = result["messages"][-1].content if result["messages"] else ""
        if isinstance(reply, list):        # 分块内容的回复：只取文字块（思考块不是给用户看的）
            reply = "".join(part.get("text", "") for part in reply
                            if isinstance(part, dict) and part.get("type", "text") == "text")
        reply = str(reply)
        # 提取工具调用记录（审计用）
        actions = []
        for msg in result["messages"]:
            if hasattr(msg, "tool_calls") and msg.tool_calls:
                for tc in msg.tool_calls:
                    actions.append({"tool": tc["name"], "args": tc["args"]})
        if not reply.strip() or reply.strip().startswith(OUT_OF_STEPS):
            logger.warning("[%s] Agent 没写出回复（已调用工具 %s，步数上限 %d）", task_id,
                           sorted({a["tool"] for a in actions}), recursion_limit)
            return {"reply": reply, "actions": actions, "messages": result["messages"], "error": True}
        # messages：这一次 invoke 的逐条消息（发给它的、它调的工具和工具的返回、最终回复），任务库里记调用记录时用
        with _agent_lock:
            if getattr(set_context, "checkpointer", None) is _checkpointer:
                _latest_threads[task_id] = thread_id
        return {"reply": reply, "actions": actions, "messages": result["messages"],
                "model": getattr(set_context, "model_name", None), "review_id": thread_id}
    except Exception as exc:
        logger.exception("[%s] Agent invocation failed", task_id)
        return {"reply": f"Agent 调用失败: {exc}", "actions": [], "error": True}
    finally:
        reset_context()


def get_conversation_history(task_id: str) -> list:
    """获取某个任务的完整对话历史（供前端侧栏展示）。"""
    if _checkpointer is None:
        return []
    try:
        config = {"configurable": {"thread_id": _latest_threads.get(task_id, task_id)}}
        state = _checkpointer.get(config)
        if state is None:
            return []
        messages = state.get("channel_values", {}).get("messages", [])
        return [{"role": "human" if m.type == "human" else "ai",
                 "content": m.content} for m in messages]
    except Exception:
        return []
