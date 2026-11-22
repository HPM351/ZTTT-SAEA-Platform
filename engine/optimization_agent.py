"""基于 LangGraph 的优化过程 AI Agent。

设计原则:
- 一个任务一个上下文(thread_id=task_id)，LangGraph MemorySaver 自动管理对话历史
- 四个工具: 读任务状态/读灵敏度/调信赖域/查知识库
- 权限注入: 通过 deps_ctx 传入权限级别，工具内部检查
- 降级: LangChain 不可用时 task_bo 回退到 llm_advisor 纯 API 路径
"""
import logging
from contextvars import ContextVar
from threading import Lock
from typing import Optional
from project_config import read_llm_config

logger = logging.getLogger(__name__)

# 全局 agent 实例（懒加载）
_agent_instance = None
_agent_lock = Lock()
_llm_instance = None
_checkpointer = None

# 权限级别
PERMISSION_LEVELS = {"report_only": 0, "confirm_each": 1, "auto_adjust": 2}


def _get_llm():
    global _llm_instance
    if _llm_instance is None:
        cfg = read_llm_config()
        if cfg is None:
            return None
        from langchain_openai import ChatOpenAI
        _llm_instance = ChatOpenAI(
            model=cfg.get("model", "glm-5.3-flash"),
            api_key=cfg["api_key"],
            base_url=cfg["base_url"],
            temperature=0,
            max_retries=2,
        )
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
        """获取当前优化任务的实时状态。可以查询：已完成点数、当前最优值、
        信赖域半径、约束满足情况、最近的选点记录、GP模型状态等。"""
        _ctx = context.get()
        if _ctx["progress"] is not None:
            return f"任务 {_ctx['task_id']}，已记录 {_ctx['progress']} 个样本。"
        state = _ctx["state"]
        if state is None:
            return "错误：没有活跃的优化任务"
        records = state["records"]
        policy = _ctx["policy"]
        best = policy.best(records)
        lines = [
            f"任务 {_ctx['task_id']} 状态:",
            f"  已完成: {len(records)} 点",
            f"  信赖域半径: {state['radius']:.3f}",
            f"  搜索策略: {'全域重启' if state['restart'] else '信赖域搜索'}",
            f"  在线网络: {'已准入' if (state.get('network') or {}).get('accepted') else '未准入'}",
        ]
        if best:
            lines.append(f"  当前最优: #{best['index']} 目标={best['objective']:.4f}")
        feasible = sum(1 for r in records if r["feasible"])
        lines.append(f"  可行点: {feasible}/{len(records)}")
        # 最近 5 个点的摘要
        lines.append("  最近点:")
        for r in records[-5:]:
            obj = None if r["objective"] is None else round(r["objective"], 4)
            freq = r["constraints"].get("频率 (GHz)")
            freq_s = f" 频率={freq:.3f}" if freq is not None else ""
            lines.append(f"    #{r['index']} [{r['status']}] 目标={obj}{freq_s}")
        # 权重信息
        errors = state.get("predictor_errors") or []
        if errors:
            import numpy as np
            gp_e = float(np.mean([e["gp"] for e in errors]))
            hy_e = float(np.mean([e["hybrid"] for e in errors]))
            lines.append(f"  近{len(errors)}点预测误差: GP={gp_e:.4f} 混合={hy_e:.4f}")
        return "\n".join(lines)

    @tool
    def get_sensitivity_report(query: str) -> str:
        """获取灵敏度分析报告：各优化变量对各输出指标的带符号梯度。
        可以查询某个变量的灵敏度，或全量报告。"""
        _ctx = context.get()
        policy, state = _ctx["policy"], _ctx["state"]
        if policy is None or state is None:
            return "错误：没有活跃任务"
        report = policy.sensitivity_report(state["records"])
        lines = ["灵敏度报告(带符号梯度,按归一化量程):"]
        for target, grads in report.items():
            if grads:
                g = ", ".join(f"{k}={v:+.3g}" for k, v in grads.items())
                lines.append(f"  {target}: {g}")
        if len(lines) == 1:
            lines.append("  (灵敏度数据不足)")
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
        """检索磁控管设计手册和相对论磁控管论文知识库。
        可以查询设计公式、物理机制、结构参数选取方法等。"""
        try:
            from engine.rag_local import search
            results = search(query, top_k=3)
            if not results:
                return "知识库中未找到相关内容"
            lines = []
            for r in results:
                src = r["source"][:30]
                lines.append(f"[{src}] {r['content'][:300]}")
            return "\n---\n".join(lines)
        except Exception as e:
            return f"知识库查询失败: {e}"

    return [get_task_state, get_sensitivity_report, adjust_trust_region,
            query_knowledge_base], set_context


def get_agent():
    """获取或创建 LangGraph agent 实例。不可用时返回 None。"""
    with _agent_lock:
        return _get_or_create_agent()


def _get_or_create_agent():
    global _agent_instance, _checkpointer
    if _agent_instance is not None:
        return _agent_instance

    llm = _get_llm()
    if llm is None:
        return None, None

    try:
        from langgraph.prebuilt import create_react_agent
        from langgraph.checkpoint.memory import MemorySaver

        tools, set_context = _get_tools()

        SYSTEM_PROMPT = (
            "你是高功率微波器件(相对论磁控管)的PIC仿真优化助手，"
            "嵌入在贝叶斯优化管线中。你可以通过工具查看当前任务状态和灵敏度数据，"
            "检索磁控管设计手册知识库，以及在权限允许时调整优化参数。\n"
            "行为准则:\n"
            "1. 回答基于工具返回的实际数据，不编造数值\n"
            "2. 建议参数调整时给出物理依据(引用灵敏度梯度或手册条目)\n"
            "3. 不确定时明确说'数据不足，建议先跑X'\n"
            "4. 调整信赖域前先查看当前状态(用get_task_state)\n"
            "5. 回复用中文，简洁专业"
        )

        _checkpointer = MemorySaver()
        agent = create_react_agent(
            llm, tools=tools, checkpointer=_checkpointer,
            prompt=SYSTEM_PROMPT,
        )
        _agent_instance = (agent, set_context)
        return _agent_instance
    except Exception as exc:
        logger.warning("LangGraph agent 初始化失败，将使用降级路径: %s", exc)
        return None, None


def run_agent(task_id: str, policy, state, message: str,
              permission: str = "report_only",
              timeout: int = 240) -> Optional[dict]:
    """在优化过程的关键时刻调用 agent。

    返回 {"reply": str, "actions": [...]} 或 None(降级)。
    对话历史通过 thread_id=task_id 自动持久化。
    """
    agent, set_context = get_agent()
    if agent is None:
        return None

    # Background reports share a graph. Bind a read-only progress snapshot for this invocation.
    progress = len(state.get("records", [])) if state is not None else None
    reset_context = set_context(None, None, task_id, progress=progress)

    config = {"configurable": {"thread_id": task_id},
              "recursion_limit": 10,
              "timeout": timeout}
    try:
        result = agent.invoke({"messages": [("user", message)]}, config=config)
        reply = result["messages"][-1].content if result["messages"] else ""
        # 提取工具调用记录（审计用）
        actions = []
        for msg in result["messages"]:
            if hasattr(msg, "tool_calls") and msg.tool_calls:
                for tc in msg.tool_calls:
                    actions.append({"tool": tc["name"], "args": tc["args"]})
        return {"reply": reply, "actions": actions}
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
        config = {"configurable": {"thread_id": task_id}}
        state = _checkpointer.get(config)
        if state is None:
            return []
        messages = state.get("channel_values", {}).get("messages", [])
        return [{"role": "human" if m.type == "human" else "ai",
                 "content": m.content} for m in messages]
    except Exception:
        return []
