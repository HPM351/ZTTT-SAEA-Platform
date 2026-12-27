"""大模型调用入库（12-09）。每次调用给了它什么（系统提示词、用户提示词）、它怎么想（推理过程）、回了什么、结果怎么被采用，
写进任务库的 llm_calls 表，和这个任务的点记录放在一处，事后按任务回溯每一步的原因。

任务归档目录里的 llm_log.jsonl 照旧写，页面上的“任务记录”读的是它；这里多一份是为了能按任务、按点查。
写库任何失败都只记日志，绝不阻塞任务（和 LLM 环节别的失败一样）。
"""
import json
import logging
import time
from collections import Counter
from pathlib import Path

from database import LlmCall, SessionLocal, Task

logger = logging.getLogger(__name__)

STAGING_PREFIX = "_precheck"     # 体检那一次调用发生时任务还没建，advisor 的编号是暂存目录的名字


def _json(value):
    """能进 JSON 列的副本：numpy 的数、不是 JSON 类型的值都先转成字符串。"""
    return None if value is None else json.loads(json.dumps(value, ensure_ascii=False, default=str))


def record(task_id, entry, point_index=None, explanation=None, meta=None, *, factory=None):
    """一条调用记录入库，返回行号；失败返回 None。entry 的键同 llm_log.jsonl 的一行。
    只给任务库里真实存在的任务记（体检那一次除外）：测试里的假任务号不会混进真库。"""
    try:
        with (factory or SessionLocal).begin() as db:
            if not str(task_id or "").startswith(STAGING_PREFIX) and db.get(Task, task_id) is None:
                return None
            row = LlmCall(
                task_id=task_id, ts=entry.get("ts"), tag=entry.get("tag"), model=entry.get("model"),
                latency_s=entry.get("latency_s"), fell_back=entry.get("fell_back"), error=entry.get("error"),
                system=entry.get("system"), prompt=entry.get("prompt"), reasoning=entry.get("reasoning"),
                response=entry.get("response") or entry.get("text"), usage=_json(entry.get("usage")),
                point_index=point_index, explanation=explanation, meta=_json(meta))
            db.add(row)
            db.flush()
            return row.id
    except Exception:  # noqa: BLE001 红线：写库失败不阻塞任务
        logger.exception("大模型调用记录写库失败，任务照常运行")
        return None


def explain(call_id, point_index, explanation, meta=None, *, task_id=None):
    """把“结果怎么被采用”补到这条调用上：落到了第几个点、一段可读的说明、结构化的细节（设计清单、候选、取舍规则）。"""
    if call_id is None:
        return
    try:
        with SessionLocal.begin() as db:
            row = db.get(LlmCall, int(call_id))
            if row is not None and (task_id is None or row.task_id == task_id):
                row.point_index, row.explanation = point_index, explanation
                if meta:
                    row.meta = {**(row.meta or {}), **_json(meta)}
    except Exception:  # noqa: BLE001
        logger.exception("大模型调用的采用说明写库失败，任务照常运行")


def finish_point(task_id, call_id, index, status):
    """仅在对应点已落库后记录提议的最终结果。"""
    try:
        with SessionLocal.begin() as db:
            row = db.get(LlmCall, int(call_id))
            if row is not None and row.task_id == task_id and row.point_index == index:
                row.meta = {**(row.meta or {}), "adoption": "completed", "result": status}
    except Exception:
        logger.exception("大模型选点结果写入失败")


def record_agent_turn(task_id, messages, actions, extra=None):
    """收尾复盘走的是带工具的 agent（engine/optimization_agent.py），一次 invoke 里模型被调用好几次。
    整次 invoke 记成一行：prompt 是我们发给它的那条消息，reasoning 是各次模型调用的推理过程，response 是最终回复，
    逐条消息（它调了什么工具、工具返回了什么）放在 meta.messages 里。extra 是这一行另外的结构化细节
    （对照事实清单的核对结论等）。返回行号。"""
    turns, reasoning, reply, question = [], [], "", ""
    model = (extra or {}).get("model")
    for message in messages or []:
        kind = getattr(message, "type", "")
        content = getattr(message, "content", "")
        content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
        attributes = getattr(message, "additional_kwargs", None) or {}
        thought = attributes.get("reasoning_content") if isinstance(attributes, dict) else None
        turns.append({"type": kind, "content": content,
                      "tool_calls": _json(getattr(message, "tool_calls", None)),
                      "usage": _json((getattr(message, "response_metadata", None) or {}).get("token_usage"))})
        if thought:
            reasoning.append(str(thought))
        if kind == "human" and not question:
            question = content
        if kind == "ai":
            model = (getattr(message, "response_metadata", None) or {}).get("model_name") or model
            reply = content
    used = sorted({a.get("tool") for a in actions or [] if a.get("tool")})
    explanation = "收尾复盘（带工具的 agent，任务结束后运行，只出报告、不改配置）：" + (
        f"共 {sum(1 for t in turns if t['type'] == 'ai')} 次模型调用，" if turns else "") + (
        f"用了工具 {'、'.join(used)}。" if used else "没有调用工具。") + " 逐条消息和工具返回见 meta.messages。"
    return record(task_id, {"ts": time.time(), "tag": "review_agent", "model": model, "prompt": question or None,
                            "reasoning": "\n\n".join(reasoning), "response": reply or None},
                  explanation=explanation, meta={"messages": turns, "actions": actions, **(extra or {})})


def _brief(row):
    usage = row.usage or {}
    return {"id": row.id, "task_id": row.task_id, "ts": row.ts, "tag": row.tag, "model": row.model,
            "latency_s": row.latency_s, "fell_back": row.fell_back, "error": row.error,
            "tokens": usage.get("total_tokens"), "point_index": row.point_index, "explanation": row.explanation,
            "imported": bool((row.meta or {}).get("imported")),
            "has_system": bool(row.system), "has_prompt": bool(row.prompt),
            "has_reasoning": bool(row.reasoning), "has_response": bool(row.response)}


def calls(task_id):
    """一个任务的调用目录（不带提示词、推理、回复的正文），新的在前。"""
    try:
        with SessionLocal() as db:
            rows = db.query(LlmCall).filter(LlmCall.task_id == task_id).order_by(LlmCall.id.desc()).all()
            return [_brief(row) for row in rows]
    except Exception:  # noqa: BLE001
        logger.exception("读大模型调用目录失败")
        raise


def call(call_id):
    """一条调用的全文：系统提示词、用户提示词、推理过程、回复、用量、怎么被采用。"""
    try:
        with SessionLocal() as db:
            row = db.get(LlmCall, int(call_id))
            if row is None:
                return None
            return {**_brief(row), "system": row.system, "prompt": row.prompt, "reasoning": row.reasoning,
                    "response": row.response, "usage": row.usage, "meta": row.meta}
    except Exception:  # noqa: BLE001
        logger.exception("读大模型调用记录失败")
        raise


def import_archives(run_root, task_ids=None, *, factory=None):
    """把任务归档目录里已有的 llm_log.jsonl 导进库（12-09 之前的调用只落在文件里）。
    每条调用按已有的份数去重，允许同一任务部分入库。返回 {任务号: 导入的条数}。"""
    from . import llm_hooks

    sessions = factory or SessionLocal
    root = Path(run_root)
    imported = {}
    try:
        with sessions() as db:
            known = {t for (t,) in db.query(Task.id) if t}       # 只导任务库里还在的任务（删掉的任务归档目录可能还在）
    except Exception:  # noqa: BLE001
        logger.exception("读已有的调用记录失败，没有导入")
        return imported
    for folder in sorted(root.iterdir()) if root.is_dir() else []:
        log = folder / "llm" / "llm_log.jsonl"
        if folder.name.startswith("_") or folder.name not in known or not log.is_file():
            continue
        if task_ids is not None and folder.name not in task_ids:
            continue
        # Match the fields shared by the JSON log and the live database record.
        fields = ("ts", "tag", "model", "prompt", "response", "error")
        with sessions() as db:
            existing = Counter(tuple(row) for row in db.query(
                *(getattr(LlmCall, name) for name in fields)
            ).filter(LlmCall.task_id == folder.name))
        entries = []
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue          # 任务还在跑时最后一行可能没写完
            if not isinstance(entry, dict):
                continue
            if "response" not in entry and isinstance(entry.get("text"), str):
                entry["response"] = entry["text"]
            key = tuple(entry.get(name) for name in fields)
            if any(isinstance(value, (list, dict)) for value in key):
                continue
            if existing[key]:
                existing[key] -= 1
                continue
            entries.append(entry)
        if not entries:
            continue
        policy, records = _archive_context(folder, factory=factory)
        count = 0
        for entry in entries:
            try:
                explanation, point, meta = _imported_note(llm_hooks, policy, records, entry)
            except (ValueError, TypeError, KeyError, AttributeError):
                # Older summaries can lack the fields needed to reconstruct an explanation.
                explanation, point, meta = None, None, None
            count += record(folder.name, entry, point, explanation, {**(meta or {}), "imported": True}, factory=factory) is not None
        imported[folder.name] = count
    return imported


def _archive_context(folder, *, factory=None):
    """导入时要对回点记录：这个任务的策略对象（认设计落在哪）和它的点记录。拿不到策略对象时只导原文，不逐个对点。"""
    from .bo_cold import ColdBO

    try:
        records = json.loads((folder / "summary.json").read_text(encoding="utf-8"))["records"]
    except (OSError, ValueError, KeyError):
        records = []
    try:
        with (factory or SessionLocal)() as db:
            row = db.get(Task, folder.name)
            config = row.config_json if row is not None else None
        return ColdBO(config), records
    except Exception:  # noqa: BLE001  旧格式的配置建不了策略对象
        return None, records


def _same_params(given, proposed):
    return isinstance(given, dict) and isinstance(proposed, dict) and all(k in proposed for k in given) and all(
        abs(float(proposed[k]) - float(v)) < 1e-9 for k, v in given.items())


def _imported_note(llm_hooks, policy, records, entry):
    """导入的一条记录怎么被采用：照点记录对回去。对不上的只说“没找到它落到的点”，不编。"""
    tag = entry.get("tag")
    try:
        payload = json.loads(str(entry.get("response") or ""))
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return None, None, None
    if tag == "warm_start":
        if policy is not None:
            return llm_hooks.warm_start_explanation(policy, {"designs": payload.get("designs"),
                                                             "rationale": payload.get("rationale")}, records)
        points = [r["index"] for r in records if r.get("label") == "开局建议"]
        return (f"开局设计（导入的旧记录）：模型给了 {len(payload.get('designs') or [])} 个设计；这次运行里标着“开局设计”的是第 "
                + ("、".join(map(str, points)) or "无") + " 个点。逐个的对应关系没有还原。"), None, {"point_indices": points}
    if tag == "quota":
        proposed = [(c or {}).get("params") for c in payload.get("candidates") or [] if isinstance(c, dict)]
        hit = next((r for r in records if (r.get("quota") or {}).get("proposer") == "llm" and any(
            _same_params(((r["quota"].get("item") or {}).get("params")), p) for p in proposed)), None)
        quota = (hit or {}).get("quota") or {}
        text, point, meta = llm_hooks.quota_explanation(
            policy, {"target_role": quota.get("target_role"), "candidates": payload.get("candidates"),
                     "diagnosis": payload.get("diagnosis"), "index": (hit or {}).get("index")},
            {"role": quota.get("role"), "item": quota.get("item")} if hit else None, quota.get("ordinal"))
        if not hit:
            text = "名额建议（导入的旧记录）：在点记录里没有找到采用这次候选的点。" + text
        return text, point, meta
    if tag == "review":
        return "收尾复盘报告（任务结束后生成，只出报告、不改配置）。", None, {"summary": payload.get("summary")}
    if tag == "precheck":
        return "开跑前体检的报告（认出的角色、发现、用户的选择），正文见 response。", None, None
    return None, None, None
