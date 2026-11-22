"""Read-only web conversations about the selected task's saved progress."""
import json
from threading import Lock

from .optimization_agent import _get_llm


class TaskConversation:
    def __init__(self):
        self.lock = Lock()
        self.messages = []


_sessions = {}
_sessions_lock = Lock()


def history(task_id):
    with _sessions_lock:
        session = _sessions.get(task_id)
    # A completed turn is published as one list; readers need not wait for the model.
    return list(session.messages) if session else []


def discuss(task_id, snapshot, question):
    model = _get_llm()
    if model is None:
        return {"reply": "AI 助手尚未配置。", "error": True}
    with _sessions_lock:
        if task_id not in _sessions:
            _sessions[task_id] = TaskConversation()
        session = _sessions[task_id]
    with session.lock:
        messages = session.messages
        context = json.dumps(snapshot, ensure_ascii=False)
        prompt = [("system", "你是实验工作台的只读任务助手。根据本次查询的任务快照，"
                   "用中文解释状态、进度和记录数量。缺失的信息请说明未知。"
                   "只讨论记录与软件操作。\n当前任务快照：" + context)]
        prompt.extend((m["role"], m["content"]) for m in messages[-24:])
        reply = model.invoke([*prompt, ("user", question)]).content
        if isinstance(reply, list):
            reply = "".join(block if isinstance(block, str) else block.get("text", "")
                            for block in reply if isinstance(block, (str, dict)))
        session.messages = [*messages, {"role": "user", "content": question},
                            {"role": "ai", "content": reply}]
        return {"reply": reply, "history_count": len(session.messages)}
