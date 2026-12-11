"""Read-only web conversations about the selected task's saved progress (sync + SSE streaming).

对话记录从 12-10 起入库（表 task_chat_messages）：每问完一轮就写库；后端重启后内存里没有了，先从库里读回来再接着问。
读库、写库任何失败都只记日志，对话照常进行（这时退回成只在内存里）。"""
from __future__ import annotations

import json
import logging
import time
from threading import Lock
from typing import Any, Dict, Generator, Iterable, List, Optional, Tuple

from database import SessionLocal, Task, TaskChatMessage
from project_config import normalize_thinking_effort, resolve_chat_llm_config

from .optimization_agent import _get_llm

logger = logging.getLogger(__name__)
_DEFAULT_GET_LLM = _get_llm
_chat_llm_cache: Dict[Tuple[str, str, str, str], Any] = {}
_chat_llm_cache_lock = Lock()

_EFFORT_LABELS = {
    "auto": "默认",
    "off": "关闭",
    "low": "低",
    "high": "高",
    "max": "极高",
}


def _build_chat_openai(base_url: str, api_key: str, model: str, effort: str) -> Any:
    cache_key = (base_url, api_key, model, effort)
    with _chat_llm_cache_lock:
        cached = _chat_llm_cache.get(cache_key)
        if cached is not None:
            return cached
    from langchain_openai import ChatOpenAI

    kwargs: Dict[str, Any] = {
        "model": model,
        "api_key": api_key,
        "base_url": base_url,
        "temperature": 0,
        "max_retries": 2,
    }
    if effort == "off":
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    elif effort in {"low", "high", "max"}:
        kwargs["extra_body"] = {"thinking": {"type": "enabled"}, "reasoning_effort": effort}

    inst = ChatOpenAI(**kwargs)
    with _chat_llm_cache_lock:
        if len(_chat_llm_cache) > 32:
            _chat_llm_cache.clear()
        _chat_llm_cache[cache_key] = inst
    return inst


def _resolve_chat_client(
    provider_id: Optional[str] = None,
    model: Optional[str] = None,
    thinking_effort: Optional[str] = None,
) -> Tuple[Any, Dict[str, Any]]:
    """Resolve LangChain chat client and metadata {model, thinking_effort, provider_id, fallback_models}."""
    if _get_llm is not _DEFAULT_GET_LLM:
        eff = normalize_thinking_effort(thinking_effort, default="auto")
        return _get_llm(), {"model": str(model or ""), "thinking_effort": eff, "provider_id": str(provider_id or "")}

    cfg = resolve_chat_llm_config(provider_id=provider_id, model=model)
    if cfg is None:
        return None, {}
    base_url = str(cfg.get("base_url") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    resolved_model = str(cfg.get("model") or "glm-5.3-flash").strip()
    eff = normalize_thinking_effort(
        thinking_effort if (thinking_effort is not None and str(thinking_effort).strip()) else cfg.get("thinking_effort"),
        default="auto",
    )
    client = _build_chat_openai(base_url, api_key, resolved_model, eff)
    return client, {
        "base_url": base_url,
        "api_key": api_key,
        "model": resolved_model,
        "thinking_effort": eff,
        "provider_id": str(cfg.get("provider_id") or ""),
        "fallback_models": [str(m).strip() for m in (cfg.get("fallback_models") or []) if str(m).strip()],
    }


def _chat_retry_plan(meta: Dict[str, Any], exc: BaseException) -> List[Tuple[str, str]]:
    """主模型请求失败后按序重试的 (模型名, 思考强度)：
    1. 参数不被接受（400 + thinking / reasoning_effort 字样）：先同一个模型关思考重试；
    2. 再按设置页配的备用模型链换模型，全部用默认思考强度。
    客户端由调用方要用时才建（不预建：同模型重试成了就不该构建备用）。不适用（没配备用、走的是
    agent 的现成客户端）返回空。"""
    plan: List[Tuple[str, str]] = []
    if not str(meta.get("base_url") or "") or not str(meta.get("api_key") or ""):
        return plan
    if meta.get("thinking_effort") not in (None, "", "auto") and _looks_like_thinking_param_error(exc):
        plan.append((str(meta.get("model") or ""), "auto"))
    for fb in meta.get("fallback_models") or []:
        model = str(fb or "").strip()
        if not model or model == meta.get("model"):
            continue
        plan.append((model, "auto"))
    return plan


def _use_retry(meta: Dict[str, Any], model: str, effort: str, facts: List[str]) -> None:
    """将模型和上下文标注切换到本次重试所用的模型。"""
    meta["model"], meta["thinking_effort"] = model or meta.get("model"), effort
    label = f"对话模型：{meta['model']}（思考强度：{_EFFORT_LABELS.get(meta['thinking_effort'], '默认')}）"
    for i, fact in enumerate(facts):
        if str(fact).startswith("对话模型："):
            facts[i] = label
            break


def _looks_like_thinking_param_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return ("400" in msg or "invalid" in msg or "unrecognized" in msg or "unknown" in msg or "unsupported" in msg) and (
        "thinking" in msg or "reasoning_effort" in msg or "reasoning" in msg
    )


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


def _load_messages(task_id: str, *, allow_empty_on_error: bool = False) -> List[Dict[str, Any]]:
    """An explicit history fetch reports storage errors; a new conversation may work in memory."""
    try:
        with SessionLocal() as db:
            if db.get(Task, task_id) is None:
                return []
            rows = db.query(TaskChatMessage).filter(TaskChatMessage.task_id == task_id).order_by(TaskChatMessage.id).all()
            return [_row_message(row) for row in rows]
    except Exception as exc:  # noqa: BLE001 红线：库读不了不影响对话
        if not allow_empty_on_error:
            raise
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
    """提交后才报告清空结果；失败由历史接口反馈给用户。"""
    with SessionLocal.begin() as db:
        return bool(db.query(TaskChatMessage).filter(TaskChatMessage.task_id == task_id)
                    .delete(synchronize_session=False))


def _get_or_create_session(task_id: str) -> TaskConversation:
    with _sessions_lock:
        session = _sessions.get(task_id)
        if session is None:
            session = TaskConversation()
            session.messages = _load_messages(task_id, allow_empty_on_error=True)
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
        if session is None:
            # A first question must not load the old rows while the delete is committing.
            return _delete_messages(task_id)
    with session.lock:
        removed = _delete_messages(task_id) or bool(session.messages)
        session.messages = []
        return removed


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


def discuss(
    task_id: str,
    snapshot: Dict[str, Any],
    question: str,
    *,
    provider_id: Optional[str] = None,
    model: Optional[str] = None,
    thinking_effort: Optional[str] = None,
) -> Dict[str, Any]:
    """Synchronous turn used by POST /api/llm/discuss (backwards-compatible)."""
    client, meta = _resolve_chat_client(provider_id=provider_id, model=model, thinking_effort=thinking_effort)
    if client is None:
        return {"reply": "AI 助手尚未配置，请先在「设置 → 大模型」填写 API Key 与模型。", "error": True}
    session = _get_or_create_session(task_id)
    facts = _summarize_snapshot_facts(snapshot)
    if meta.get("model"):
        eff_label = _EFFORT_LABELS.get(meta.get("thinking_effort", "auto"), "默认")
        facts.append(f"对话模型：{meta['model']}（思考强度：{eff_label}）")
    with session.lock:
        messages = session.messages
        prompt = _build_prompt(snapshot, messages, question)
        try:
            response = client.invoke(prompt)
        except Exception as exc:  # noqa: BLE001
            response = None
            for retry_model, retry_effort in _chat_retry_plan(meta, exc):
                retry_client = _build_chat_openai(meta["base_url"], meta["api_key"], retry_model, retry_effort)
                try:
                    response = retry_client.invoke(prompt)
                except Exception:  # noqa: BLE001 备用也不行：接着试下一个，全不行抛原始错误
                    continue
                _use_retry(meta, retry_model, retry_effort, facts)
                break
            if response is None:
                raise
        reply, reasoning = _extract_chunk_parts(response)
        ai_entry: Dict[str, Any] = {
            "role": "ai",
            "content": reply,
            "contextFacts": facts,
        }
        if reasoning:
            ai_entry["reasoning"] = reasoning
        turn = [{"role": "user", "content": question}, ai_entry]
        _append_messages(task_id, turn)
        session.messages = [*messages, *turn]
        count = len(session.messages)
    return {
        "reply": reply,
        "history_count": count,
        "actions": [{"tool": f} for f in facts],
    }


def discuss_stream(
    task_id: str,
    snapshot: Dict[str, Any],
    question: str,
    *,
    provider_id: Optional[str] = None,
    model: Optional[str] = None,
    thinking_effort: Optional[str] = None,
) -> Generator[Dict[str, Any], None, None]:
    """Stream a read-only conversation turn as structured events for SSE."""
    client, meta = _resolve_chat_client(provider_id=provider_id, model=model, thinking_effort=thinking_effort)
    if client is None:
        yield {
            "event": "error",
            "data": {"message": "AI 助手尚未配置，请先在「设置 → 大模型」填写 API Key 与模型。"},
        }
        return

    session = _get_or_create_session(task_id)
    facts = _summarize_snapshot_facts(snapshot)
    used_model = meta.get("model") or ""
    used_effort = meta.get("thinking_effort") or "auto"
    if used_model:
        facts.append(f"对话模型：{used_model}（思考强度：{_EFFORT_LABELS.get(used_effort, '默认')}）")
    yield {
        "event": "status",
        "data": {
            "stage": "context",
            "label": f"已查阅任务快照（{len(facts)} 项上下文）",
            "facts": facts.copy(),
            "model": used_model,
            "thinking_effort": used_effort,
        },
    }

    with session.lock:
        messages = session.messages
        prompt = _build_prompt(snapshot, messages, question)
        reply_parts: List[str] = []
        reasoning_parts: List[str] = []

        def _run_client(active_client: Any) -> Generator[Dict[str, Any], None, None]:
            stream_fn = getattr(active_client, "stream", None)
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
                response = active_client.invoke(prompt)
                c_delta, r_delta = _extract_chunk_parts(response)
                if r_delta:
                    reasoning_parts.append(r_delta)
                    yield {"event": "reasoning", "data": {"delta": r_delta}}
                if c_delta:
                    reply_parts.append(c_delta)
                    yield {"event": "token", "data": {"delta": c_delta}}

        try:
            yield from _run_client(client)
        except Exception as exc:
            # 一个字都没发出去才重试，已经发出一半的照原样留住。顺序：参数不被接受先同模型关思考，
            # 再按设置页配的备用模型链换模型（12-12 接线：chat_llm.fallback_models 之前只存不用）
            if not reply_parts and not reasoning_parts:
                for retry_model, retry_effort in _chat_retry_plan(meta, exc):
                    label = ("对话模型不接受思考参数，自动关思考重试" if retry_model and retry_model == meta.get("model")
                             else f"对话模型请求失败，自动改用备用模型（{retry_model or '备用'}）")
                    _use_retry(meta, retry_model, retry_effort, facts)
                    used_model, used_effort = meta["model"], retry_effort
                    try:
                        yield {"event": "status", "data": {"stage": "fallback", "label": label,
                                                           "model": used_model, "facts": facts.copy(),
                                                           "thinking_effort": used_effort}}
                        retry_client = _build_chat_openai(meta["base_url"], meta["api_key"], retry_model, retry_effort)
                        yield from _run_client(retry_client)
                    except Exception as exc2:  # noqa: BLE001
                        exc = exc2
                        if reply_parts or reasoning_parts:
                            break
                        continue
                    exc = None
                    break

            if exc is not None:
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
        _append_messages(task_id, turn)
        session.messages = [*messages, *turn]
        count = len(session.messages)
    yield {
        "event": "done",
        "data": {
            "reply": reply_text,
            "reasoning": reasoning_text,
            "context_facts": facts,
            "history_count": count,
            "model": used_model,
            "thinking_effort": used_effort,
        },
    }
