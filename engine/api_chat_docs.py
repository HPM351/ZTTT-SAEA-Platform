"""AI 助手文档模式的接口（12-12）。

路径放在 /api/desktop/chat_docs/ 下：前端的请求拦截器只给这个前缀下的写请求带会话令牌，后端也只认带令牌的
（和设置、浏览文件夹那些接口一样）——存文档会往用户选的文件夹里写文件。列清单是只读的，不要令牌。"""
from __future__ import annotations

import asyncio
import re
from typing import List

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

import database
from . import chat_docs
from .api_settings import require_settings_auth

chat_docs_router = APIRouter(prefix="/api", tags=["AI Assistant Documents"])
_KEY = re.compile(r"[A-Za-z0-9_]{1,64}")


def _conversation(key: str) -> str:
    key = str(key or "")
    if not _KEY.fullmatch(key):
        raise HTTPException(status_code=400, detail="对话编号不合法")
    return key


@chat_docs_router.get("/llm/docs/{conversation}")
def list_documents(conversation: str):
    """这个对话现在有哪些文档、支持哪些格式。存到哪里由设置页决定（settings 接口里给），不在这里给。"""
    try:
        return {
            "status": "success",
            "docs": chat_docs.list_documents(_conversation(conversation)),
            "supported": chat_docs.SUPPORTED,
            "formats": [{"value": value, "label": chat_docs.FORMAT_LABELS[value]} for value in chat_docs.FORMATS],
            "limits": {"docs": chat_docs.MAX_DOCS, "chars": chat_docs.MAX_CHARS, "total_chars": chat_docs.MAX_TOTAL_CHARS},
        }
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "message": str(exc), "docs": []}


@chat_docs_router.post("/desktop/chat_docs/upload", dependencies=[Depends(require_settings_auth)])
async def upload_documents(conversation: str = Form(...), files: List[UploadFile] = File(...)):
    """多出上限一个字节，用来认出超大的文件；读文件不占事件循环。"""
    workspace = database.engine
    payload = []
    for upload in files:
        data = await upload.read(chat_docs.MAX_UPLOAD_BYTES + 1)
        payload.append((upload.filename or "document", data))
    try:
        docs = await asyncio.to_thread(chat_docs.add_documents, _conversation(conversation), payload,
                                       workspace=workspace)
    except chat_docs.WorkspaceChanged as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "success", **docs}


class _RemoveRequest(BaseModel):
    conversation: str
    doc_id: str


@chat_docs_router.post("/desktop/chat_docs/remove", dependencies=[Depends(require_settings_auth)])
def remove_document(req: _RemoveRequest):
    conversation = _conversation(req.conversation)
    return {"status": "success", "removed": chat_docs.remove_document(conversation, str(req.doc_id or "")),
            "docs": chat_docs.list_documents(conversation)}


class _SaveRequest(BaseModel):
    content: str
    filename: str = ""
    format: str = "md"


# 存到哪里不收请求里的参数：只认设置页里定的那个（assistant_docs_dir），免得别的页面借这个接口往任意文件夹写文件
@chat_docs_router.post("/desktop/chat_docs/save", dependencies=[Depends(require_settings_auth)])
def save_document(req: _SaveRequest):
    try:
        return {"status": "success",
                **chat_docs.save_document(req.content, req.filename, req.format)}
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
