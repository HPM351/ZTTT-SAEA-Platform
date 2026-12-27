"""Read-only web conversations about the selected task's saved progress (sync + SSE streaming).

对话记录从 12-10 起入库（表 task_chat_messages）：每问完一轮就写库；后端重启后内存里没有了，先从库里读回来再接着问。
读库、写库任何失败都只记日志，对话照常进行（这时退回成只在内存里）。"""
from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from threading import Lock
from typing import Any, Dict, Generator, Iterable, List, Optional, Tuple

import database
from database import SessionLocal, Task, TaskChatMessage
from project_config import normalize_thinking_effort, resolve_chat_llm_config

from .home_summary import _split_unit
from .optimization_agent import _get_llm

logger = logging.getLogger(__name__)
_DEFAULT_GET_LLM = _get_llm
_chat_llm_cache: Dict[Tuple[str, str, str, str, bool], Any] = {}
_chat_llm_cache_lock = Lock()

_EFFORT_LABELS = {
    "auto": "默认",
    "off": "关闭",
    "low": "低",
    "high": "高",
    "max": "极高",
}


def _build_chat_openai(base_url: str, api_key: str, model: str, effort: str, *, short_turn=False) -> Any:
    cache_key = (base_url, api_key, model, effort, short_turn)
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
    if short_turn:
        # The phone agent handles its own fallback chain and never overrides model reasoning.
        kwargs.update(timeout=12, max_retries=0)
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

# 不属于任何一个任务的对话（12-12）：文档模式有一条固定的对话，历史用这个键记
DOCS_CONVERSATION = "__docs__"
RESERVED_CONVERSATIONS = frozenset({DOCS_CONVERSATION})
CHAT_MODES = ("task", "docs")
MULTI_PREFIX = "multi."     # 只读快照对着几个任务时，对话键的前缀；后面是排好序的任务号，用“.”隔开


def conversation_key(task_ids) -> str:
    """一条对话记在哪个键下。只读快照对着一个任务时就是它的任务号（这个任务自己的对话历史，在别的页面打开它也看得到）；
    对着几个任务时按任务组合记一条：任务号去重、排序后用“.”连起来，前面加 multi.，所以选的次序不影响记在哪。
    前端用同一条规则拼读历史用的键（ai-panel-modes 测试核对两边写的是同一个前缀和分隔符）。"""
    ids = sorted({str(task_id).strip() for task_id in task_ids if str(task_id or "").strip()})
    if not ids:
        return ""
    return ids[0] if len(ids) == 1 else MULTI_PREFIX + ".".join(ids)


def key_task_ids(key: str) -> List[str]:
    """组合键里合在一起的是哪几个任务；不是组合键就是空列表。"""
    return str(key)[len(MULTI_PREFIX):].split(".") if str(key).startswith(MULTI_PREFIX) else []


def _conversation_exists(db, key: str) -> bool:
    """这个键下的对话能不能读、记：文档模式那条固定的，或者任务都在库里（组合键要每个任务都在）。"""
    if key in RESERVED_CONVERSATIONS:
        return True
    members = key_task_ids(key)
    if members:
        return all(db.get(Task, task_id) is not None for task_id in members)
    return db.get(Task, key) is not None


def _row_message(row: TaskChatMessage) -> Dict[str, Any]:
    """库里的一行还原成面板收到的消息（键同内存里的：role、content，答带 contextFacts，思考模式带 reasoning）。"""
    message: Dict[str, Any] = {"role": row.role, "content": row.content or ""}
    facts = row.facts_json
    if isinstance(facts, dict) and facts.get("status") in {"interrupted", "empty"}:
        message.update(status=facts["status"], error=True)
        facts = facts.get("facts")
    if facts:
        message["contextFacts"] = facts
    if row.role == "ai" and not message["content"].strip():
        message.setdefault("status", "empty")
        message["error"] = True
    if row.reasoning:
        message["reasoning"] = row.reasoning
    return message


def _load_messages(task_id: str, *, allow_empty_on_error: bool = False) -> List[Dict[str, Any]]:
    """An explicit history fetch reports storage errors; a new conversation may work in memory."""
    try:
        with SessionLocal() as db:
            if not _conversation_exists(db, task_id):
                return []
            rows = db.query(TaskChatMessage).filter(TaskChatMessage.task_id == task_id).order_by(TaskChatMessage.id).all()
            return [_row_message(row) for row in rows]
    except Exception as exc:  # noqa: BLE001 红线：库读不了不影响对话
        if not allow_empty_on_error:
            raise
        logger.warning("读 AI 对话记录失败，这次从空对话开始：%s", exc)
        return []


def _append_messages(task_id: str, messages: List[Dict[str, Any]]) -> Optional[bool]:
    """一轮问答落库。只给任务库里真实存在的任务记（测试里的假任务号不进库，同 llm_store.record）；
    文档模式那条固定对话也记；几个任务合在一起的对话要每个任务都在。"""
    try:
        with SessionLocal.begin() as db:
            if not _conversation_exists(db, task_id):
                return False
            now = time.time()
            for message in messages:
                facts = message.get("contextFacts")
                if message.get("status") in {"interrupted", "empty"}:
                    facts = {"status": message["status"], "facts": facts}
                db.add(TaskChatMessage(task_id=task_id, role=message.get("role"), content=str(message.get("content") or ""),
                                       reasoning=message.get("reasoning") or None, facts_json=facts, ts=now))
        return True
    except Exception:  # noqa: BLE001 红线：写库失败不阻塞对话
        logger.exception("AI 对话记录写库失败，对话照常进行")


def _delete_messages(task_id: str) -> bool:
    """提交后才报告清空结果；失败由历史接口反馈给用户。"""
    with SessionLocal.begin() as db:
        return bool(db.query(TaskChatMessage).filter(TaskChatMessage.task_id == task_id)
                    .delete(synchronize_session=False))


def _get_or_create_session(task_id: str, workspace=None) -> TaskConversation:
    with _sessions_lock:
        if workspace is not None and workspace is not database.engine:
            raise RuntimeError("工作区已切换，请重新发起提问。")
        session = _sessions.get(task_id)
        if session is None:
            session = TaskConversation()
            session.messages = _load_messages(task_id, allow_empty_on_error=True)
            _sessions[task_id] = session
        return session


@contextmanager
def switching_workspace():
    """Exclude history writes between snapshotting the previous DB and rebinding."""
    with _sessions_lock:
        yield
        _sessions.clear()


def _publish_turn(task_id, session, turn):
    with _sessions_lock:
        # A late answer after switching workspaces or deleting a task belongs to the old session.
        if _sessions.get(task_id) is not session:
            return
        for entry in turn:
            if entry["role"] == "ai" and not str(entry.get("content") or "").strip():
                entry.setdefault("status", "empty")
                entry["error"] = True
        if _append_messages(task_id, turn) is False and key_task_ids(task_id):
            _sessions.pop(task_id, None)
            return
        session.messages = [*session.messages, *turn]


def history(task_id: str) -> List[Dict[str, Any]]:
    with _sessions_lock:
        session = _sessions.get(task_id)
        # A completed turn is published as one list; readers need not wait for the model.
        return list(session.messages) if session else _load_messages(task_id)


def clear_history(task_id: str) -> bool:
    with _sessions_lock:
        session = _sessions.get(task_id)
        if session is None:
            # A first question must not load the old rows while the delete is committing.
            return _delete_messages(task_id)
    with session.lock, _sessions_lock:
        if _sessions.get(task_id) is not session:
            return False
        removed = _delete_messages(task_id) or bool(session.messages)
        session.messages = []
        return removed


def composite_keys(db, task_id: str) -> List[str]:
    """库里记着的、把这个任务和别的任务合在一起的对话键（删任务时这些对话也跟着走）。"""
    stored = [str(key) for (key,) in db.query(TaskChatMessage.task_id)
              .filter(TaskChatMessage.task_id.like(f"{MULTI_PREFIX}%")).distinct() if key]
    return [key for key in stored if task_id in key_task_ids(key)]


def forget(task_id: str, also=()) -> None:
    """任务从库里删掉了：内存里它的会话也丢掉，不然后端重启之前面板还读得到已删任务的对话。
    also 是和它合在一起记的那几条对话（调用方删任务时一并把库里的行删了），内存里的也要丢。"""
    with _sessions_lock:
        in_flight = [key for key in _sessions if task_id in key_task_ids(key)]
        for key in dict.fromkeys([task_id, *also, *in_flight]):
            _sessions.pop(key, None)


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


def _detail_facts(detail: Any) -> List[str]:
    """一份详细快照说了它带了什么（单任务对话原来的那几条依据）。"""
    if not isinstance(detail, dict):
        return []
    facts: List[str] = []
    name = detail.get("名称") or detail.get("任务 ID")
    status = detail.get("状态")
    if name:
        facts.append(f"任务：{name}" + (f"（{status}）" if status else ""))
    samples = detail.get("已保存的样本数")
    valid = detail.get("有效样本数")
    batches = detail.get("已保存的批次数")
    if samples is not None:
        if valid is not None:
            facts.append(f"样本记录：共 {samples} 个（有效 {valid} 个）")
        else:
            facts.append(f"样本记录：{samples} 个")
    if batches is not None:
        facts.append(f"迭代批次：{batches} 轮")
    algo = (detail.get("算法与配置摘要") or {}).get("算法") if isinstance(detail.get("算法与配置摘要"), dict) else None
    if algo:
        facts.append(f"优化算法：{algo}")
    top_n = len(detail.get("最优样本 Top 5") or [])
    if top_n > 0:
        facts.append(f"已载入 Top {top_n} 最优样本参数与指标")
    recent_n = len(detail.get("最近 5 条评估记录") or [])
    if recent_n > 0:
        facts.append(f"已载入最近 {recent_n} 步评估轨迹")
    return facts


def _summary_line(row: Any) -> str:
    """一段任务概览写成一句：几个点、几个可行、最佳点是多少、在第几个点上。"""
    if not isinstance(row, dict):
        return "没有可用的点"
    parts: List[str] = []
    if row.get("点数") is not None:
        parts.append(f"{row['点数']} 个点")
    if row.get("可行点") is not None:
        parts.append(f"可行 {row['可行点']} 个")
    best = row.get("最佳点") or {}
    if isinstance(best, dict) and best:
        units = row.get("指标单位") or {}
        if best.get("值") is not None:
            unit = units.get("主目标", "")
            name = best.get("主目标") or ""
            label, suffix = _split_unit(name)
            if unit and suffix == unit:
                name = label
            what = f"最佳{name} {best['值']}"
        elif best.get("效率") is not None:
            unit = units.get("效率", "")
            what = f"最优点效率 {best['效率']}"
        elif best.get("得分") is not None:
            what, unit = f"最优得分 {best['得分']}", ""
        else:
            what = ""
        if what:
            if unit:
                what += {"1": "（比值）", "%": "%", "％": "%"}.get(unit, f" {unit}")
            if best.get("代号") is not None:
                what += f"（第 {best['代号']} 代，个体 {best.get('个体号')}）"
            elif best.get("第几组") is not None:
                what += f"（第 {best['第几组']} 组）"
            elif best.get("第几个点") is not None:
                what += f"（第 {best['第几个点']} 个点）"
            parts.append(what)
    return "，".join(parts) if parts else "没有可用的点"


def _summarize_snapshot_facts(snapshot: Dict[str, Any]) -> List[str]:
    """Build concise, human-readable inspection chips describing what task facts were provided."""
    facts: List[str] = []
    documents = snapshot.get("用户上传的文档")
    if documents is not None:
        # 文档模式：先报文档，后面照常报选中的任务（选了的话）
        facts.append("已读入文档：" + "、".join(
            f"{item.get('文件名')}（{item.get('字数')} 字）" for item in documents) if documents else "还没有上传文档")
        if snapshot.get("没附上的文档"):
            facts.append(str(snapshot["没附上的文档"]))
    summaries = snapshot.get("任务概览")
    if isinstance(summaries, list) and summaries:
        # 选中的一个或几个任务：先点名，再每个任务一句概览。只选了一个时接着报它的详细快照带了什么
        names = [str(item.get("名称") or item.get("任务")) for item in summaries]
        if len(summaries) == 1:
            details = snapshot.get("任务详细快照")
            detail_facts = _detail_facts(details[0]) if isinstance(details, list) and details else []
            facts.extend(detail_facts[:1] or [f"任务：{names[0]}"])
            facts.append(f"要点：{_summary_line(summaries[0])}")
            facts.extend(detail_facts[1:])
        else:
            facts.append(f"选了 {len(names)} 个任务：" + "、".join(names))
            facts.extend(f"{name}：{_summary_line(row)}" for name, row in zip(names, summaries))
        return facts
    facts.extend(_detail_facts(snapshot))
    return facts or ["已读取当前任务快照"]


# 两种工作模式各有一段开场白（12-12 把全局分析并进了只读快照：选一个或几个任务都走这一段）
_MODE_PROMPTS = {
    "task": (
        "你是 HPM-OPT Lab 高功率微波仿真与优化工作台的只读任务分析助手。\n"
        "请严格依据下方提供的任务快照数据，用简洁、专业的中文回答用户问题：\n"
        "1. 优先使用清晰的 Markdown 结构（小标题、要点列表、参数/指标对比表格、行内代码包裹参数名）方便阅读；\n"
        "2. 涉及数值、参数与最优解对比时直接引用快照中的真实数字，不要编造快照里不存在的数据；\n"
        "3. 快照缺失的信息请坦诚说明「当前快照中未记录」；\n"
        "4. 你处于只读模式，不直接改动实验配置，但可以给出具体的参数范围、约束或策略调整建议；\n"
        "5. 快照里有几个任务时，每句话要说清是哪个任务的数字；比较之前先核对口径（管子、频率目标、优化变量、算法），"
        "口径不同的不能直接比高低，要说明原因；用户问到别的任务时，说明这次只带了选中的任务。\n"
    ),
    "docs": (
        "你是 HPM-OPT Lab 高功率微波仿真与优化工作台的文档助手。\n"
        "下方是用户上传的文档内容（每份都标了文件名和字数，较长的只读了前面一部分），可能还有用户选中的一个或几个任务"
        "（每个任务一段概览加一份详细快照）。请用简洁、专业的中文回答用户问题：\n"
        "1. 以文档和快照为依据，引用时说明出自哪份文档或哪个任务；两边都没有的内容不要编造，"
        "要基于通用知识回答时明确写出这是通用知识；\n"
        "2. 用户让你写文档（报告、总结、对比、方案、论文段落）时，直接给出完整的文档正文：用 Markdown，"
        "带标题层级和表格，不写客套话和“以下是我为您整理的”之类的开场，用户会把这条回复存成 Word 或 Markdown；\n"
        "3. 你不直接读写用户电脑上的文件：文档由用户上传，写出的内容由用户点一下才保存。\n"
    ),
}
_CONTEXT_LABELS = {"task": "任务快照：", "docs": "资料："}
_STATUS_LABELS = {"task": "已查阅任务快照", "docs": "已查阅资料"}


def _mode_key(mode: str) -> str:
    return mode if mode in _MODE_PROMPTS else "task"


def _build_prompt(
    snapshot: Dict[str, Any], messages: List[Dict[str, Any]], question: str, mode: str = "task",
) -> List[Tuple[str, str]]:
    key = _mode_key(mode)
    context = json.dumps(snapshot, ensure_ascii=False)
    system_prompt = _MODE_PROMPTS[key] + _CONTEXT_LABELS[key] + context
    prompt: List[Tuple[str, str]] = [("system", system_prompt)]
    for m in messages[-24:]:
        role = m.get("role", "user")
        content = str(m.get("content") or "")
        if m.get("error") or m.get("status") in {"interrupted", "empty"} or (role == "ai" and not content.strip()):
            if len(prompt) > 1 and prompt[-1][0] == "user":
                prompt.pop()
            continue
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
    mode: str = "task",
    workspace=None,
) -> Dict[str, Any]:
    """Synchronous turn used by POST /api/llm/discuss (backwards-compatible)."""
    client, meta = _resolve_chat_client(provider_id=provider_id, model=model, thinking_effort=thinking_effort)
    if client is None:
        return {"reply": "AI 助手尚未配置，请先在「设置 → 大模型」填写 API Key 与模型。", "error": True}
    session = _get_or_create_session(task_id, workspace)
    facts = _summarize_snapshot_facts(snapshot)
    if meta.get("model"):
        eff_label = _EFFORT_LABELS.get(meta.get("thinking_effort", "auto"), "默认")
        facts.append(f"对话模型：{meta['model']}（思考强度：{eff_label}）")
    with session.lock:
        messages = session.messages
        prompt = _build_prompt(snapshot, messages, question, mode)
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
        _publish_turn(task_id, session, turn)
        count = len(session.messages)
    return {
        "reply": reply,
        **({"error": True, "status": "empty", "message": "模型未返回正文，请重试。"} if not reply.strip() else {}),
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
    mode: str = "task",
    workspace=None,
) -> Generator[Dict[str, Any], None, None]:
    """Stream a read-only conversation turn as structured events for SSE."""
    client, meta = _resolve_chat_client(provider_id=provider_id, model=model, thinking_effort=thinking_effort)
    if client is None:
        yield {
            "event": "error",
            "data": {"message": "AI 助手尚未配置，请先在「设置 → 大模型」填写 API Key 与模型。"},
        }
        return

    session = _get_or_create_session(task_id, workspace)
    facts = _summarize_snapshot_facts(snapshot)
    used_model = meta.get("model") or ""
    used_effort = meta.get("thinking_effort") or "auto"
    if used_model:
        facts.append(f"对话模型：{used_model}（思考强度：{_EFFORT_LABELS.get(used_effort, '默认')}）")
    yield {
        "event": "status",
        "data": {
            "stage": "context",
            "label": f"{_STATUS_LABELS[_mode_key(mode)]}（{len(facts)} 项上下文）",
            "facts": facts.copy(),
            "model": used_model,
            "thinking_effort": used_effort,
        },
    }

    with session.lock:
        messages = session.messages
        prompt = _build_prompt(snapshot, messages, question, mode)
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
        except GeneratorExit:
            if reply_parts or reasoning_parts:
                _publish_turn(task_id, session, [{"role": "user", "content": question},
                    {"role": "ai", "content": "".join(reply_parts), "reasoning": "".join(reasoning_parts),
                     "status": "interrupted", "error": True, "contextFacts": facts}])
            raise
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
                if partial or reasoning_parts:
                    ai_entry: Dict[str, Any] = {
                        "role": "ai",
                        "content": partial, "status": "interrupted", "error": True,
                        "contextFacts": facts,
                    }
                    if reasoning_parts:
                        ai_entry["reasoning"] = "".join(reasoning_parts)
                    turn = [{"role": "user", "content": question}, ai_entry]
                    _publish_turn(task_id, session, turn)  # 已经收到一半的回答也给用户留住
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
        _publish_turn(task_id, session, turn)
        count = len(session.messages)
    if not reply_text.strip():
        yield {"event": "error", "data": {"message": "模型未返回正文，请重试。"}}
        return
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
