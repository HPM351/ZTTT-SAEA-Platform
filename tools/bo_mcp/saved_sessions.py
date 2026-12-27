"""Restore decisions, never capabilities, previously read results, or an export approval."""

import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import uuid

from mcp.types import ToolAnnotations
from pydantic import ValidationError

import draft_store
import guidance
from draft import reference as read_reference


def _history_stamp(scope):
    """Advisory change indicator only. A matching stamp never authorizes reusing a point."""
    path = scope.history_db or scope.db
    if not path:
        return None
    signature = [bool(scope.history_db), str(path)]
    try:
        for suffix in ("", "-wal", "-journal"):
            try:
                entry = Path(str(path) + suffix).stat()
            except FileNotFoundError:
                if not suffix:
                    return "unavailable"
                continue
            signature.append((suffix, entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns))
    except OSError:
        return "unavailable"
    return sha256(json.dumps(signature).encode()).hexdigest()


def _failure(reason, step="get_draft"):
    return {"status": "blocked", "errors": [reason], "next": step}


def _restore_parts(record, steps, data):
    saved = record["parts"]
    if list(saved) != list(steps)[:len(saved)]:
        raise ValueError("草稿步骤不连续，请另选草稿。")
    try:
        parts = {k: steps[k].model_validate(v) for k, v in saved.items()}
    except ValidationError:
        raise ValueError("旧草稿字段不符合当前接口，原草稿保留。请按当前规则重新填写。") from None
    if "variables" in parts:
        for item in parts["variables"].variables:
            base = data["parameters"].get(item.name)
            if base is None or not item.low <= base <= item.high:
                raise ValueError("变量已变更或基准超出草稿范围，请重新核对。")
    return parts


def register(server, scope, facts, draft, lock, progress, steps, worker, read_hints):
    directory = scope.export_dir
    write_hints = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)

    def current(key):
        return bool(facts and "parts" in draft and draft["key"] == key)

    def record(label):
        return dict(project=facts["cstPath"], revision=facts["projectRevision"],
                    evidence=facts["projectEvidenceStamp"], label=label,
                    parts={k: obj.model_dump(exclude_unset=True) for k, obj in draft["parts"].items()},
                    versions=guidance.version_info(), history_stamp=_history_stamp(scope),
                    reference=facts.get("reference", {}))

    def get(saved_id):
        item = draft_store.load(directory, saved_id)
        if os.path.normcase(item["project"]) != os.path.normcase(facts["cstPath"]):
            raise ValueError("该草稿不属于当前路径的工程。")
        return item

    @server.tool(annotations=write_hints)
    async def save_draft(draft_id: str, label: str = "") -> dict[str, object]:
        """按用户要求在新文件保存已提交的步骤。label 仅用于区分版本，返回 saved_id。"""
        async with lock:
            if not current(draft_id):
                return _failure("请先核对当前草稿。")
            if scope.reference:
                try:
                    if read_reference(scope.reference, facts) != facts.get("reference"):
                        raise ValueError("参考配置已变化")
                except (ValueError, OSError, UnicodeError, RecursionError):
                    return _failure("参考配置已变化或无法读取，请重新检查工程。", "inspect_project")
            checked = await asyncio.to_thread(worker, scope, "draft-check")
            if checked.get("status") != "ok" or checked.get("projectRevision") != facts["projectRevision"]:
                return _failure("工程已变化或无法核对，未保存。请重新检查工程。", "inspect_project")
            try:
                data = record(label.strip() or getattr(draft["parts"].get("objective"), "task_name", "未命名草稿"))
                saved_id = await asyncio.to_thread(draft_store.save, directory, data)
            except (OSError, ValueError, RuntimeError) as exc:
                return _failure(str(exc) if isinstance(exc, ValueError) else "未能保存草稿，请检查接入目录。")
            return {**progress(), "status": "saved", "saved_id": saved_id, "label": data["label"],
                    "notice": "已保存决策。新会话先读取同一工程，再用 saved_id 恢复。"}

    @server.tool(annotations=read_hints)
    async def list_saved_drafts() -> dict[str, object]:
        """列出当前工程路径下最近 20 份草稿摘要。版本或建模证据变化时只能比较。"""
        async with lock:
            if not facts:
                return _failure("请先读取工程。", "inspect_project")
            try:
                rows = await asyncio.to_thread(draft_store.list_records, directory, facts["cstPath"])
            except (ValueError, OSError, RuntimeError):
                return _failure("无法读取草稿列表，请检查接入目录。", "list_saved_drafts")
            for row in rows:
                row["same_revision"] = row["revision"] == facts["projectRevision"]
                row.pop("project", None)
            return dict(status="ok", drafts=rows, notice="仅列本接入目录的草稿。恢复还需核对建模信息和参考配置。")

    @server.tool(annotations=read_hints)
    async def compare_drafts(draft_id: str, saved_id: str, other_saved_id: str | None = None) -> dict[str, object]:
        """对比已保存草稿和当前草稿。传 other_saved_id 则比较两份存档，均不修改。"""
        async with lock:
            if not current(draft_id):
                return _failure("请先核对当前草稿。")
            try:
                left = get(saved_id)
                right = get(other_saved_id) if other_saved_id is not None else record("")
                result = draft_store.compare(left, right)
            except (ValueError, RuntimeError, OSError) as exc:
                return _failure(str(exc) if isinstance(exc, ValueError) else "无法比较草稿。", "list_saved_drafts")
            return {**result, "status": "ok", "draft_id": draft_id, "before_id": saved_id,
                    "after_id": other_saved_id or draft_id, "same_evidence": left["evidence"] == right["evidence"],
                    "same_reference": left["reference"] == right["reference"],
                    "notice": "比较的是用户提交的决策，预算和自动调整以各自重新核验的结果为准。"}

    @server.tool(annotations=read_hints)
    async def restore_draft(draft_id: str, saved_id: str) -> dict[str, object]:
        """用同工程草稿替换本会话决策。重要进度请先保存。须用新的 draft_id 继续，旧核验与入库确认失效。"""
        async with lock:
            if not current(draft_id):
                return _failure("请先核对当前草稿。")
            try:
                saved = get(saved_id)
                if (saved["revision"] != facts["projectRevision"]
                        or saved["evidence"] != facts["projectEvidenceStamp"]):
                    return _failure("工程内容、参数或建模历史已变化。可比较差异，不能直接恢复。", "compare_drafts")
                data = await asyncio.to_thread(worker, scope, "inspect")
                if (data.get("status") != "success" or data.get("cstPath") != facts["cstPath"]
                        or data.get("projectRevision") != saved["revision"]
                        or data.get("projectEvidenceStamp") != saved["evidence"]):
                    return _failure("工程已变化或无法重新读取，未恢复草稿。", "inspect_project")
                if scope.reference:
                    data["reference"] = read_reference(scope.reference, data)
                if saved["reference"] != data.get("reference", {}):
                    return _failure("参考配置不一致，请使用与保存时相同的参考配置重新读取工程。", "inspect_project")
                parts = _restore_parts(saved, steps, data)
                versions = guidance.version_info()
            except (ValueError, OSError, RuntimeError) as exc:
                return _failure(str(exc) if isinstance(exc, ValueError) else "无法读取草稿或参考配置。", "list_saved_drafts")
            notes = ["仅恢复决策。请重新分析读数，完成五步后重新核验。"]
            if versions != saved["versions"]:
                notes.append("软件或指南版本有变化，请按当前指南复核策略与默认值。")
            history = {"status": "not_configured"}
            if scope.history_db or scope.db:
                result = await asyncio.to_thread(worker, scope, "history")
                if result.get("status") == "ok":
                    if result.get("projectRevision") != saved["revision"]:
                        return _failure("查询历史时工程已变化，请重新读取。", "inspect_project")
                    history = {k: result[k] for k in ("status", "revision_counts", "revision_points", "notice")}
                    data["historicalRanges"] = result.get("historicalRanges", {})
                else:
                    history = {"status": "unavailable"}
                    notes.append("历史库读取失败，可用数量未知。请检查连接。")
            elif getattr(parts.get("strategy"), "history", False):
                notes.append("当前连接未启用查库。需要复用时请重新接入，否则经确认后修改策略及预算。")
            stamp = _history_stamp(scope)
            changed = stamp != saved["history_stamp"] or stamp == "unavailable"
            if changed:
                notes.append("历史库、连接范围或数据可能已变动，可复用点数和预算须重新核验。")
            # Replace state only after every identity check. Tickets and approvals never survive.
            facts.clear()
            facts.update(data)
            draft.clear()
            draft.update(parts=parts, key=uuid.uuid4().hex)
            return {**progress(), "restored_from": saved_id, "label": saved["label"], "history": history,
                    "history_may_have_changed": changed, "warnings": notes, "requires_validation": True}
