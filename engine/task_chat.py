"""Read-only web conversations about the selected task's saved progress (sync + SSE streaming).

对话记录从 12-10 起入库（表 task_chat_messages）：每问完一轮就写库；后端重启后内存里没有了，先从库里读回来再接着问。
读库、写库任何失败都只记日志，对话照常进行（这时退回成只在内存里）。"""
from __future__ import annotations

import json
import logging
import time
from threading import Lock
from typing import Any, Dict, Generator, Iterable, List, Tuple

from database import SessionLocal, Task, TaskChatMessage

from .optimization_agent import _get_llm

logger = logging.getLogger(__name__)


class TaskConversation:
    def __init__(self):
        self.lock = Lock()
        self.messages: List[Dict[str, Any]] = []


_sessions: Dict[str, TaskConversation] = {}
_sessions_lock = Lock()


def _row_message(row: TaskChatMessage) -> Dict[str, Any]:
    """库里的一行还原成面板收到的消息（键同内存里的：role、content，答带 contextFacts，思考模式带 reasoning）。"""
    message: Dict[str, Any] = {"role": row.role, "content": row.content or ""}
    if row.facts_json:
        message["contextFacts"] = row.facts_json
    if row.reasoning:
        message["reasoning"] = row.reasoning
    return message


def _load_messages(task_id: str) -> List[Dict[str, Any]]:
    """库里这个任务以前的对话。只认任务库里有的任务；读不了就当没有，对话从空的开始。"""
    try:
        with SessionLocal() as db:
            if db.get(Task, task_id) is None:
                return []
            rows = db.query(TaskChatMessage).filter(TaskChatMessage.task_id == task_id).order_by(TaskChatMessage.id).all()
            return [_row_message(row) for row in rows]
    except Exception as exc:  # noqa: BLE001 红线：库读不了不影响对话
        logger.warning("读 AI 对话记录失败，这次从空对话开始：%s", exc)
        return []


def _append_messages(task_id: str, messages: List[Dict[str, Any]]) -> None:
    """一轮问答落库。只给任务库里真实存在的任务记（测试里的假任务号不进库，同 llm_store.record）。"""
    try:
        with SessionLocal.begin() as db:
            if db.get(Task, task_id) is None:
                return
            now = time.time()
            for message in messages:
                db.add(TaskChatMessage(task_id=task_id, role=message.get("role"), content=str(message.get("content") or ""),
                                       reasoning=message.get("reasoning") or None, facts_json=message.get("contextFacts"), ts=now))
    except Exception:  # noqa: BLE001 红线：写库失败不阻塞对话
        logger.exception("AI 对话记录写库失败，对话照常进行")


def _delete_messages(task_id: str) -> bool:
    """删掉库里这个任务的对话，返回有没有删到。失败只记日志（内存里的照清）。"""
    try:
        with SessionLocal.begin() as db:
            return bool(db.query(TaskChatMessage).filter(TaskChatMessage.task_id == task_id)
                        .delete(synchronize_session=False))
    except Exception:  # noqa: BLE001
        logger.exception("清空 AI 对话记录失败")
        return False


def _get_or_create_session(task_id: str) -> TaskConversation:
    with _sessions_lock:
        session = _sessions.get(task_id)
        if session is None:
            session = TaskConversation()
            session.messages = _load_messages(task_id)        # 后端重启过：先把库里以前的对话读回来，这一问才接得上
            _sessions[task_id] = session
        return session


def history(task_id: str) -> List[Dict[str, Any]]:
    with _sessions_lock:
        session = _sessions.get(task_id)
    # A completed turn is published as one list; readers need not wait for the model.
    # 内存里没有（后端刚重启、还没人提问）：直接读库，不为看一眼历史建会话
    return list(session.messages) if session else _load_messages(task_id)


def clear_history(task_id: str) -> bool:
    with _sessions_lock:
        session = _sessions.get(task_id)
    if session is not None:
        with session.lock:
            session.messages = []
    return _delete_messages(task_id) or session is not None


def forget(task_id: str) -> None:
    """任务从库里删掉了：内存里它的会话也丢掉，不然后端重启之前面板还读得到已删任务的对话。"""
    with _sessions_lock:
        _sessions.pop(task_id, None)


def _extract_chunk_parts(chunk: Any) -> Tuple[str, str]:
    """Extract (content_delta, reasoning_delta) from a LangChain AIMessage / AIMessageChunk."""
    content_delta = ""
    reasoning_delta = ""

    raw_content = getattr(chunk, "content", None)
    if isinstance(raw_content, str):
        content_delta = raw_content
    elif isinstance(raw_content, list):
        text_parts: List[str] = []
        think_parts: List[str] = []
        for block in raw_content:
            if isinstance(block, str):
                text_parts.append(block)
            elif isinstance(block, dict):
                btype = str(block.get("type") or "").lower()
                if btype in {"thinking", "reasoning"}:
                    think_parts.append(str(block.get("thinking") or block.get("reasoning") or block.get("text") or ""))
                elif "text" in block:
                    text_parts.append(str(block.get("text") or ""))
        content_delta = "".join(text_parts)
        reasoning_delta = "".join(think_parts)

    extra = getattr(chunk, "additional_kwargs", None)
    if isinstance(extra, dict):
        rc = extra.get("reasoning_content") or extra.get("reasoning")
        if isinstance(rc, str) and rc:
            reasoning_delta += rc

    return content_delta, reasoning_delta


def _summarize_snapshot_facts(snapshot: Dict[str, Any]) -> List[str]:
    """Build concise, human-readable inspection chips describing what task facts were provided."""
    facts: List[str] = []
    name = snapshot.get("名称") or snapshot.get("任务 ID")
    status = snapshot.get("状态")
    if name:
        facts.append(f"任务：{name}" + (f"（{status}）" if status else ""))
    samples = snapshot.get("已保存的样本数")
    valid = snapshot.get("有效样本数")
    batches = snapshot.get("已保存的批次数")
    if samples is not None:
        if valid is not None:
            facts.append(f"样本记录：共 {samples} 个（有效 {valid} 个）")
        else:
            facts.append(f"样本记录：{samples} 个")
    if batches is not None:
        facts.append(f"迭代批次：{batches} 轮")
    algo = (snapshot.get("算法与配置摘要") or {}).get("算法") if isinstance(snapshot.get("算法与配置摘要"), dict) else None
    if algo:
        facts.append(f"优化算法：{algo}")
    top_n = len(snapshot.get("最优样本 Top 5") or [])
    if top_n > 0:
        facts.append(f"已载入 Top {top_n} 最优样本参数与指标")
    recent_n = len(snapshot.get("最近 5 条评估记录") or [])
    if recent_n > 0:
        facts.append(f"已载入最近 {recent_n} 步评估轨迹")
    return facts or ["已读取当前任务快照"]


def _build_prompt(snapshot: Dict[str, Any], messages: List[Dict[str, Any]], question: str) -> List[Tuple[str, str]]:
    context = json.dumps(snapshot, ensure_ascii=False)
    system_prompt = (
        "你是 HPM-OPT Lab 高功率微波仿真与优化工作台的只读任务分析助手。\n"
        "请严格依据下方提供的任务快照数据，用简洁、专业的中文回答用户问题：\n"
        "1. 优先使用清晰的 Markdown 结构（小标题、要点列表、参数/指标对比表格、行内代码包裹参数名）方便阅读；\n"
        "2. 涉及数值、参数与最优解对比时直接引用快照中的真实数字，不要编造快照里不存在的数据；\n"
        "3. 快照缺失的信息请坦诚说明「当前快照中未记录」；\n"
        "4. 你处于只读模式，不直接改动实验配置，但可以给出具体的参数范围、约束或策略调整建议。\n"
        "当前任务快照：" + context
    )
    prompt: List[Tuple[str, str]] = [("system", system_prompt)]
    for m in messages[-24:]:
        role = m.get("role", "user")
        content = str(m.get("content") or "")
        if content:
            prompt.append((role, content))
    prompt.append(("user", question))
    return prompt


def discuss(task_id: str, snapshot: Dict[str, Any], question: str) -> Dict[str, Any]:
    """Synchronous turn used by POST /api/llm/discuss (backwards-compatible)."""
    model = _get_llm()
    if model is None:
        return {"reply": "AI 助手尚未配置，请先在「设置 → 大模型」填写 API Key 与模型。", "error": True}
    session = _get_or_create_session(task_id)
    facts = _summarize_snapshot_facts(snapshot)
    with session.lock:
        messages = session.messages
        prompt = _build_prompt(snapshot, messages, question)
        response = model.invoke(prompt)
        reply, reasoning = _extract_chunk_parts(response)
        ai_entry: Dict[str, Any] = {
            "role": "ai",
            "content": reply,
            "contextFacts": facts,
        }
        if reasoning:
            ai_entry["reasoning"] = reasoning
        turn = [{"role": "user", "content": question}, ai_entry]
        session.messages = [*messages, *turn]
    _append_messages(task_id, turn)
    return {
        "reply": reply,
        "history_count": len(session.messages),
        "actions": [{"tool": f} for f in facts],
    }


def discuss_stream(
    task_id: str,
    snapshot: Dict[str, Any],
    question: str,
) -> Generator[Dict[str, Any], None, None]:
    """Stream a read-only conversation turn as structured events for SSE."""
    model = _get_llm()
    if model is None:
        yield {
            "event": "error",
            "data": {"message": "AI 助手尚未配置，请先在「设置 → 大模型」填写 API Key 与模型。"},
        }
        return

    session = _get_or_create_session(task_id)
    facts = _summarize_snapshot_facts(snapshot)
    yield {
        "event": "status",
        "data": {
            "stage": "context",
            "label": f"已查阅任务快照（{len(facts)} 项上下文）",
            "facts": facts,
        },
    }

    with session.lock:
        messages = session.messages
        prompt = _build_prompt(snapshot, messages, question)
        reply_parts: List[str] = []
        reasoning_parts: List[str] = []

        try:
            stream_fn = getattr(model, "stream", None)
            if callable(stream_fn):
                chunks: Iterable[Any] = stream_fn(prompt)
                for chunk in chunks:
                    c_delta, r_delta = _extract_chunk_parts(chunk)
                    if r_delta:
                        reasoning_parts.append(r_delta)
                        yield {"event": "reasoning", "data": {"delta": r_delta}}
                    if c_delta:
                        reply_parts.append(c_delta)
                        yield {"event": "token", "data": {"delta": c_delta}}
            else:
                response = model.invoke(prompt)
                c_delta, r_delta = _extract_chunk_parts(response)
                if r_delta:
                    reasoning_parts.append(r_delta)
                    yield {"event": "reasoning", "data": {"delta": r_delta}}
                if c_delta:
                    reply_parts.append(c_delta)
                    yield {"event": "token", "data": {"delta": c_delta}}
        except Exception as exc:
            # If the user already received partial tokens before disconnect/error, keep them intact
            partial = "".join(reply_parts).strip()
            if partial:
                ai_entry: Dict[str, Any] = {
                    "role": "ai",
                    "content": partial,
                    "contextFacts": facts,
                }
                if reasoning_parts:
                    ai_entry["reasoning"] = "".join(reasoning_parts)
                turn = [{"role": "user", "content": question}, ai_entry]
                session.messages = [*messages, *turn]
                _append_messages(task_id, turn)          # 已经收到一半的回答也给用户留住
            yield {"event": "error", "data": {"message": f"模型响应中断：{exc}"}}
            return

        reply_text = "".join(reply_parts)
        reasoning_text = "".join(reasoning_parts)
        ai_entry = {
            "role": "ai",
            "content": reply_text,
            "contextFacts": facts,
        }
        if reasoning_text:
            ai_entry["reasoning"] = reasoning_text

        turn = [{"role": "user", "content": question}, ai_entry]
        session.messages = [*messages, *turn]
    _append_messages(task_id, turn)                      # 出了锁再写库：库慢也不占着这个任务的会话
    yield {
        "event": "done",
        "data": {
            "reply": reply_text,
            "reasoning": reasoning_text,
            "context_facts": facts,
            "history_count": len(session.messages),
        },
    }
