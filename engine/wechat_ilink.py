"""Personal text-only WeChat transport, using Tencent/openclaw-weixin docs/protocol_zh_CN.md."""
import base64
import http.client
import json
import re
import secrets
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

BASE = "https://ilinkai.weixin.qq.com"
APP = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(3 << 16)}
INFO = {"channel_version": "3.0.0/hpm-0.1.0", "bot_agent": "HPM-OPT-Lab/0.1.0"}
MAX_BODY = 2 * 1024 * 1024


class Problem(Exception):
    """Safe for UI. Do not display raw URLs, tokens, messages or server text."""


class Transient(Problem):
    pass


class Expired(Problem):
    def __init__(self, message, *, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


class Cancelled(Exception):
    pass


def clean_base(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"https://(?:ilinkai\.weixin\.qq\.com|ilinkai\.wechat\.com|idc-[0-9]+\.weixin\.qq\.com)/?", value):
        raise Problem("微信返回的服务地址未通过校验，已停止。")
    return value.rstrip("/")


def required(data, key, limit=8192):
    value = data.get(key)
    if not isinstance(value, str) or not 0 < len(value) <= limit or not value.strip() or any(
            ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise Problem("微信返回的必要字段缺失或格式异常。")
    return value


@dataclass(repr=False)
class Account:
    user: str
    bot: str
    token: str
    base: str = BASE
    cursor: str = ""
    seen: list = field(default_factory=list)
    resume_at: float = 0.0

    def __post_init__(self):
        self.base = clean_base(self.base)
        for key in ("user", "bot", "token"):
            required(vars(self), key)
        if not self.token.isascii():
            raise Problem("微信凭据格式异常。")
        if type(self.resume_at) not in (int, float) or not 0 <= self.resume_at < 10**11:
            raise Problem("微信会话暂停时间异常。")


def check(data, *, polling=False):
    if not isinstance(data, dict):
        raise Problem("微信接口返回格式异常。")
    if any(data.get(key) in (-14, "-14") for key in ("ret", "errcode")):
        raise Expired("微信暂停了会话，请检查是否有其他客户端同时连接。", retry_after=3600)
    for field_name in ("ret", "errcode"):
        code = data.get(field_name, 0)
        if code in (0, "0"):
            continue
        if str(code) in ("-1", "429", "500", "502", "503", "504") or (
                polling and re.fullmatch(r"-?\d{1,9}", str(code))):
            raise Transient("微信服务暂时繁忙。")
        label = str(code) if re.fullmatch(r"-?\d{1,9}", str(code)) else "未知"
        raise Problem(f"微信未接受请求，错误码 {label}。")
    return data


class ILink:
    def __init__(self):
        self.context = ssl.create_default_context()
        self._closed = threading.Event()
        self._connection = None

    def close(self):
        """Interrupt an outstanding long poll without waiting for its network timeout."""
        self._closed.set()
        sock = getattr(self._connection, "sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def request(self, base, name, body=None, *, params=None, token=None, timeout=15):
        # Each request has its own validated TLS connection. Never follow redirects.
        host = urlsplit(clean_base(base)).hostname
        path = "/ilink/bot/" + name + (("?" + urlencode(params)) if params else "")
        headers = dict(APP)
        payload = None
        if body is not None:
            uin = str(secrets.randbits(32)).encode("ascii")
            headers.update({"Content-Type": "application/json", "AuthorizationType": "ilink_bot_token",
                            "X-WECHAT-UIN": base64.b64encode(uin).decode("ascii")})
            if token:
                headers["Authorization"] = "Bearer " + token
                body = {**body, "base_info": INFO}
            payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        conn = http.client.HTTPSConnection(host, timeout=timeout, context=self.context)
        self._connection = conn
        try:
            if self._closed.is_set():
                raise Cancelled
            conn.request("POST" if payload is not None else "GET", path, body=payload, headers=headers)
            response = conn.getresponse()
            if response.status in (401, 403):
                raise Expired(f"微信拒绝访问（HTTP {response.status}），请检查绑定。")
            if response.status == 429 or response.status >= 500:
                raise Transient(f"微信暂不可用（HTTP {response.status}）。")
            if response.status != 200:
                raise Problem(f"微信请求失败（HTTP {response.status}）。")
            raw = response.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise Problem("收到了超出大小限制的响应。")
            if not raw.strip() and name == "sendmessage":
                return {}
            return check(json.loads(raw), polling=name == "getupdates")
        except ssl.SSLCertVerificationError:
            raise Problem("微信连接证书校验失败，已停止。") from None
        except (socket.timeout, TimeoutError):
            raise Transient("微信连接超时。") from None
        except (OSError, http.client.HTTPException):
            raise Transient("暂时无法连接微信。") from None
        except (ValueError, RecursionError):
            raise Problem("微信响应无法解析。") from None
        finally:
            self._connection = None
            conn.close()

    def _qr(self, emit):
        data = self.request(BASE, "get_bot_qrcode", {"local_token_list": []}, params={"bot_type": 3})
        qr, content = required(data, "qrcode"), required(data, "qrcode_img_content", 1800)
        emit("qr", content)
        return qr

    def login(self, stop, emit, get_pin):
        qr = self._qr(emit)
        issued = 1
        base, pin = BASE, None
        deadline = time.monotonic() + 240
        while not stop.is_set() and time.monotonic() < deadline:
            params = {"qrcode": qr}
            if pin is not None:
                params["verify_code"] = pin
            try:
                result = self.request(base, "get_qrcode_status", params=params, timeout=40)
            except Transient:
                if stop.wait(2):
                    raise Cancelled
                continue
            if stop.is_set():
                raise Cancelled
            status = required(result, "status", 100)
            if status == "confirmed":
                return Account(required(result, "ilink_user_id"), required(result, "ilink_bot_id"),
                               required(result, "bot_token"), result.get("baseurl") or base)
            if "need_verifycode" in status:
                pin = get_pin()
                if not isinstance(pin, str) or not re.fullmatch("[0-9]{1,12}", pin):
                    raise Cancelled
            elif status == "scaned_but_redirect":
                base = clean_base("https://" + required(result, "redirect_host", 200))
            elif status == "scaned":
                pin = None
                emit("scanned", "已扫码，请在手机上确认绑定。")
            elif status == "binded_redirect":
                raise Problem("微信提示已绑定，请使用原连接或在微信端管理绑定。")
            elif status in ("expired", "verify_code_blocked") and issued < 3:
                issued += 1
                base, pin = BASE, None
                qr = self._qr(emit)
            elif status in ("expired", "verify_code_blocked"):
                raise Problem("二维码过期或验证码受限，请稍后重新获取绑定码。")
            elif status != "wait":
                raise Problem("微信暂未完成授权，请在手机上查看提示。")
            stop.wait(0.7)
        if stop.is_set():
            raise Cancelled
        raise Problem("等待扫码超时，请重新获取绑定码。")

    def updates(self, account, timeout=42):
        return self.request(account.base, "getupdates", {"get_updates_buf": account.cursor},
                            token=account.token, timeout=timeout)

    def reply(self, account, context, text):
        msg = {"from_user_id": "", "to_user_id": account.user, "client_id": secrets.token_hex(16),
               "message_type": 2, "message_state": 2, "context_token": context,
               "item_list": [{"type": 1, "text_item": {"text": text}}]}
        self.request(account.base, "sendmessage", {"msg": msg}, token=account.token)
