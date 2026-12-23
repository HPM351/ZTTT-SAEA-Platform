"""Desktop-only, authenticated ClawBot settings. No bot credentials leave the backend."""
from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, SecretStr, StrictBool

from engine.api_settings import require_settings_auth
from engine.wechat_bot import COMMANDS, INDEXED, WechatBot, answer
from engine.wechat_ilink import Problem
from project_config import is_desktop_mode


def enabled():
    host = os.getenv("HPM_EFFECTIVE_HOST") or os.getenv("HPM_HOST") or "127.0.0.1"
    return is_desktop_mode() and host.lower().strip() in ("127.0.0.1", "::1", "localhost")


def _guard(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not enabled() or not request.client or request.client.host not in ("::1", "127.0.0.1"):
        raise HTTPException(403, "微信助手仅可在本机桌面版使用。")
    require_settings_auth(request)


router = APIRouter(prefix="/api/wechat", tags=["WeChat"], dependencies=[Depends(_guard)])
assistant = WechatBot()


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto_start: StrictBool = False


class Pair(Preferences):
    remember: StrictBool = False


def _invoke(action, *args):
    try:
        return action(*args)
    except Problem as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/status")
def status():
    return assistant.status()


@router.get("/preview")
def preview(query: str = "progress", index: int = Query(0, ge=0, le=5)):
    if query not in {cmd["id"] for cmd in COMMANDS} or (index and query not in INDEXED):
        raise HTTPException(400, "请选择可用的查询和任务编号。")
    return {"text": answer(query, index)}


@router.post("/pair")
def pair(request: Pair):
    return _invoke(assistant.pair, request.remember, request.auto_start)


@router.post("/pin")
async def pin(request: Request):
    # Avoid validation errors containing a copy of the PIN or an unexpected field.
    try:
        data = await request.json()
        if not isinstance(data, dict) or set(data) != {"pin"} or not isinstance(data["pin"], str):
            raise ValueError()
        value = SecretStr(data["pin"])
    except (ValueError, RecursionError):
        raise HTTPException(400, "请输入手机微信显示的数字验证码。") from None
    return _invoke(assistant.pin, value.get_secret_value())


@router.post("/start")
def start():
    return _invoke(assistant.start)


@router.post("/preferences")
def preferences(request: Preferences):
    return _invoke(assistant.preferences, request.auto_start)


@router.post("/stop")
def stop():
    return _invoke(assistant.stop)


@router.post("/forget")
def forget():
    return _invoke(assistant.forget)
