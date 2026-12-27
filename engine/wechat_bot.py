"""Single-owner, read-only WeChat assistant. Runs only inside an opted-in desktop backend."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import math
import queue
import re
import threading
import time
import unicodedata

from engine.wechat_ilink import Cancelled, Expired, ILink, Problem, Transient
from engine.wechat_session import SessionStore, session_path


# Offline shortcuts also populate the preview. Natural questions use a separate read-only agent.
_QUERIES = (
    ("progress", "进度", "算到哪了", "当前任务、已完成量和运行阶段",
     "任务进度 目前进度 运行进度 当前进度 查询进度 查看进度 进度如何 进度怎么样 进度怎么样了 现在进度怎么样了 现在进度怎么样 现在进度 现在算到哪了 算到哪里了 算完了吗 跑完了吗 跑到哪了 当前任务 运行状态 状态 报告进度 /hpm"),
    ("best", "最优结果", "当前最优", "可用的最佳记录、评价依据和指标",
     "最优 最好结果 最优值 最佳结果 目前最优 当前最优结果 最优解 看看最优结果 最优指标 当前最优值 结果"),
    ("params", "最优参数", "参数", "最佳记录的变量取值，单位同任务设置",
     "最佳参数 最优参数组合 最优点参数 当前最优参数"),
    ("trend", "收敛趋势", "趋势", "按已有记录查看结果变化",
     "收敛 收敛曲线 最近趋势 收敛情况 优化趋势 变化趋势"),
    ("time", "运行时间", "还要多久", "已记录用时，条件满足时估算混合 BO 剩余耗时",
     "耗时 运行多久了 已运行多久 运行时长 算了多久 跑了多久 跑了多久了 用时 已用时间 时间 时长 "
     "还要多久才能算完 还需要多久 还剩多久 还要多长时间 剩余时间 什么时候算完 什么时候结束"),
    ("recent", "最近任务", "最近", "最近五项任务，按创建时间排序",
     "最近的任务 最近记录 历史任务 任务列表 历史记录"),
    ("last", "上次任务", "上一条", "最近创建且已经结束的任务",
     "上一个任务 上次结果 最近完成 上一项 上次运行 上次"),
    ("system", "电脑状态", "系统状态", "CPU、内存等本机资源使用情况",
     "硬件状态 机器状态 电脑怎么样 资源占用 cpu 内存"),
    ("help", "帮助", "菜单", "可用问法和编号查询示例", "你好 测试 怎么用 指令 指令列表 /help"),
)
COMMANDS = [dict(id=key, label=name, example=example, description=desc)
            for key, name, example, desc, _ in _QUERIES]
_ALIASES = {word: key for key, name, example, _, extras in _QUERIES
            for word in (key, name, example, *extras.split())}
INDEXED = frozenset({"progress", "best", "params", "trend", "time"})
HELP = ("HPM-OPT Lab · 只读助手\n可以直接提问，例如「这轮和基准相比提升多少？」「它的 MAGIC 复核怎么样？」\n\n快捷查询\n" +
        "\n".join(f"{label} · {desc}" for key, label, _, desc, _ in _QUERIES if key != "help") +
        "\n\n发「最近任务」后，可按编号查进度、最优结果、最优参数、收敛趋势或运行时间。"
        "\n例如发「最优结果 2」，再问「它的参数呢」。发「当前任务」可切回正在运行的任务。\n不会执行暂停、停止或其他操作。")


def parse(text):
    if not isinstance(text, str) or len(text) > 100:
        return "help", 0
    line = unicodedata.normalize("NFKC", text).strip().lower().rstrip("。?!~ ")
    line = re.sub(r"^(?:请帮我|帮我|请问|请|查一下|看看)[,，\s]*", "", line)
    numbered = re.fullmatch(r"(.+?)\s*#?([1-5])", line)
    if numbered:
        key = _ALIASES.get(numbered[1].strip())
        return (key, int(numbered[2])) if key in INDEXED else ("help", 0)
    return _ALIASES.get(line, "help"), 0


def answer(query, index=0):
    if query == "help":
        return HELP
    try:
        from engine.wechat_reports import render
        text = render(query, index)
        if isinstance(text, str) and text.strip():
            return text[:850]
    except Exception:
        # No database paths, user-controlled strings or tracebacks in replies.
        pass
    return "HPM-OPT Lab · 目前无法读取这项数据，请稍后重试。"


def incoming(account, msg, now_ms):
    if not isinstance(msg, dict) or msg.get("message_type") != 1 or msg.get("group_id"):
        return None
    if not account.user or msg.get("from_user_id") != account.user:
        return None
    if msg.get("to_user_id") and msg["to_user_id"] != account.bot:
        return None
    if msg.get("delete_time_ms") or msg.get("message_state") == 1:
        return None
    stamp, context = msg.get("create_time_ms"), msg.get("context_token")
    if not isinstance(stamp, int) or not -30000 <= now_ms - stamp <= 120000:
        return None
    if not isinstance(context, str) or not (1 <= len(context.strip()) <= 8192):
        return None
    items = msg.get("item_list")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        return None
    item = items[0]
    if item.get("type") != 1 or not isinstance(item.get("text_item"), dict):
        return None
    text = item["text_item"].get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    identifier = msg.get("message_id") or msg.get("client_id") or f"{stamp}/{context}/{text}"
    tag = hashlib.sha256(str(identifier).encode()).hexdigest()
    if tag in account.seen:
        return None
    return tag, context, parse(text)


class _Connection:
    def __init__(self):
        self.stop = threading.Event()
        self.started_ms = int(time.time() * 1000)
        self.pins = queue.Queue(maxsize=1)
        self.api = None
        self.dialogue = None

    def check(self):
        if self.stop.is_set():
            raise Cancelled

    def cancel(self):
        self.stop.set()
        if self.api:
            self.api.close()


class WechatBot:
    """Keep one poller per desktop process. Network and SQL never run under the UI lock."""

    def __init__(self, store=None, client=ILink, respond=None):
        self.lock = threading.RLock()
        self.store = store
        self.client, self.respond = client, respond
        self.connection = self.account = None
        self.state, self.message, self.qr = "idle", "尚未连接微信。", None
        self.saved = self.auto_start = False
        self.reply_count, self.last_reply_at = 0, None
        self.preview = None

    def _state(self, state, message, qr=None):
        self.state, self.message, self.qr = state, message, qr

    def _store(self):
        if self.store is None:
            self.store = SessionStore(session_path())
        return self.store

    def status(self):
        with self.lock:
            return dict(state=self.state, message=self.message, qr=self.qr,
                        saved=self.saved, bound=self.account is not None,
                        auto_start=self.auto_start, can_save=self._store().available,
                        reply_count=self.reply_count, last_reply_at=self.last_reply_at,
                        commands=COMMANDS)

    def startup(self, *, allow_auto=True):
        with self.lock:
            if self.connection or self.account:
                return
            try:
                store = self._store()
                if isinstance(store, SessionStore):
                    store.adopt_previous()
                self.saved = store.exists()
                if self.saved:
                    self.account, self.auto_start = self.store.load()
                    self._state("idle", "已有本地会话，可以恢复连接。")
                    if self.auto_start and allow_auto:
                        self.start()

            except Problem as exc:
                self._state("error", str(exc))
            except Exception:
                self._state("error", "无法读取本地会话，微信助手未启动。")

    def ask_on_desktop(self, text, conversation):
        """A local trial never sends a message to WeChat or shares its conversation."""
        from .wechat_agent import Dialogue
        with self.lock:
            if not self.preview or self.preview[0] != conversation:
                self.preview = (conversation, Dialogue())
            preview = self.preview
        def check():
            if self.preview is not preview:
                raise Cancelled
        try:
            answer = preview[1].ask(text, check=check)
            check()
            return answer
        except Cancelled:
            raise Problem("数据源或会话已切换，请重新提问。") from None

    @contextmanager
    def changing_workspace(self):
        """Retain the owner, but invalidate pending replies and all old task references."""
        with self.lock:
            listening = bool(self.connection and self.account)
            self._cancel()
            self.preview = None
            try:
                yield
            finally:
                if listening:
                    self.start()
                elif self.account:
                    self._state("idle", "工作区已切换，绑定已保留。可按需恢复接收。")
                else:
                    self._state("idle", "尚未连接微信。")

    def _launch(self, remember, auto_start):
        if self.connection:
            raise Problem("正在连接或接收消息，请先停止。")
        conn = self.connection = _Connection()
        self._state("connecting", "正在连接微信…")
        threading.Thread(target=self._worker, args=(conn, self.account, remember, auto_start),
                         name="hpm-wechat", daemon=True).start()
        return self.status()

    def pair(self, remember, auto_start):
        with self.lock:
            if self.account or self.saved:
                raise Problem("绑定新账号前请先清除本地会话。")
            if remember and not self._store().available:
                raise Problem("此环境不能加密保存会话。")
            if auto_start and not remember:
                raise Problem("自动连接需要先保存会话。")
            return self._launch(remember, auto_start)

    def pin(self, pin):
        with self.lock:
            if not self.connection or self.state != "pin":
                raise Problem("当前没有等待验证的绑定。")
            if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{1,12}", pin):
                raise Problem("请输入手机微信显示的数字验证码。")
            self.connection.pins.put_nowait(pin)
            self._state("connecting", "正在验证…")
            return self.status()

    def start(self):
        with self.lock:
            if not self.account:
                raise Problem("尚未绑定，请先扫码。")
            return self._launch(self.saved, self.auto_start)

    def preferences(self, auto_start):
        with self.lock:
            if not self.account or not self._store().available:
                raise Problem("需要已绑定的账号和本机加密存储。")
            self.store.save(self.account, auto_start)
            self.saved = True
            self.auto_start = auto_start
            return self.status()

    def _cancel(self):
        if self.connection:
            self.connection.cancel()
            self.connection = None
        self._state("idle", "已停止接收，当前不会回复微信消息。")

    def shutdown(self):
        with self.lock:
            self._cancel()
            self.preview = None
            self.account = None
            self.auto_start = self.saved = False
            self.reply_count, self.last_reply_at = 0, None

    def stop(self):
        with self.lock:
            self._cancel()
            if self.auto_start:
                self.preferences(False)
            return self.status()

    def forget(self):
        with self.lock:
            self._cancel()
            self.preview = None
            self._store().forget()
            self.account = None
            self.saved = self.auto_start = False
            self.reply_count, self.last_reply_at = 0, None
            self._state("idle", "已清除本地会话。如需撤销微信授权，请在手机端管理绑定。")
            return self.status()

    def _pair(self, conn):
        def emit(event, value):
            with self.lock:
                conn.check()
                if event == "qr":
                    self._state("qr", "请用本人手机微信扫码并确认。", value)
                elif event == "scanned":
                    self._state("scanned", value)

        def read_pin():
            with self.lock:
                conn.check()
                self._state("pin", "请在本机输入微信显示的数字验证码。")
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                conn.check()
                try:
                    return conn.pins.get(timeout=0.25)
                except queue.Empty:
                    continue
            raise Problem("等待输入超时，请重新扫码。")

        return conn.api.login(conn.stop, emit, read_pin)

    def _worker(self, conn, account, remember, auto_start):
        try:
            conn.api = self.client()
            conn.check()
            if account is None:
                account = self._pair(conn)
                with self.lock:
                    conn.check()
                    self.account = account
                    if remember:
                        self.store.save(account, auto_start)
                        self.saved, self.auto_start = True, auto_start
            with self.lock:
                conn.check()
                self._state("online", "已连接，在微信中发送「进度」试试。")
            self._receive(conn, account)
            return
        except Cancelled:
            return
        except Expired as exc:
            error = str(exc)
            if account:
                error += " 已保留绑定，可先恢复接收。若微信已撤销授权，请清除本机会话后重新绑定。"
        except Problem as exc:
            error = str(exc)
        except Exception:
            error = "微信助手连接异常，请稍后重试。"
        with self.lock:
            if self.connection is conn:
                self.connection = None
                self._state("error", error)

    def _receive(self, conn, account):
        delay, timeout = 2, 42
        while not conn.stop.is_set():
            wait = min(3600, account.resume_at - time.time())
            if wait > 0:
                until = datetime.fromtimestamp(time.time() + wait).strftime("%H:%M:%S")
                with self.lock:
                    conn.check()
                    self._state("retry", f"微信要求暂停连接，绑定已保留。将在 {until} 自动重试，请勿同时开启其他客户端。")
                if conn.stop.wait(wait):
                    return
            with self.lock:
                conn.check()
                account.resume_at = 0.0
            start = time.monotonic()
            try:
                data = conn.api.updates(account, timeout)
                delay = 2
                with self.lock:
                    conn.check()
                    if self.state == "retry":
                        self._state("online", "微信已重新连接。")
                duration = data.get("longpolling_timeout_ms")
                if isinstance(duration, int) and 0 < duration < 120000:
                    timeout = max(15, 7 + math.ceil(duration / 1000))
                self._batch(conn, account, data)
            except Expired as exc:
                if not exc.retry_after:
                    raise
                # Keep iLink's -14 pause across shutdown or an in-place upgrade.
                with self.lock:
                    conn.check()
                    account.resume_at = time.time() + exc.retry_after
                    if self.saved:
                        self.store.save(account, self.auto_start)
                continue
            except Transient as exc:
                with self.lock:
                    conn.check()
                    self._state("retry", f"{exc} {delay} 秒后重试。")
                conn.stop.wait(delay)
                delay = min(60, delay * 2)
                continue
            conn.stop.wait(max(0, 0.8 - (time.monotonic() - start)))

    def _reply(self, conn, text, parsed):
        if self.respond is not None:
            return self.respond(*parsed)
        try:
            from .wechat_agent import Dialogue
            if conn.dialogue is None:
                conn.dialogue = Dialogue()
            return conn.dialogue.ask(text, check=conn.check)
        except Cancelled:
            raise
        except Exception:
            return "这次未能读取项目，请稍后再问。"

    def _batch(self, conn, account, data):
        messages = data.get("msgs") or []
        if not isinstance(messages, list):
            raise Problem("微信消息格式异常，请重新连接。")
        for msg in messages:
            conn.check()
            decoded = incoming(account, msg, round(time.time() * 1000))
            # Ignore queued questions sent while stopped, including before a workspace switch.
            if not decoded or msg["create_time_ms"] < conn.started_ms:
                continue
            tag, context, (query, index) = decoded
            reply = self._reply(conn, msg["item_list"][0]["text_item"]["text"], (query, index))
            with self.lock:
                conn.check()
                # Advance deduplication before delivery. Never replay a timed-out reply.
                account.seen = (account.seen + [tag])[-128:]
                if self.saved:
                    self.store.save(account, self.auto_start)
            conn.check()
            try:
                conn.api.reply(account, context, reply)
            except Expired:
                raise
            except Problem as exc:
                with self.lock:
                    conn.check()
                    self._state("online", f"{exc} 发送未确认，请在微信里重新提问。")
            else:
                with self.lock:
                    conn.check()
                    self.reply_count += 1
                    self.last_reply_at = datetime.now().isoformat(timespec="seconds")
                    self._state("online", "已提交回复，请以手机收到的消息为准。")
        cursor = data.get("get_updates_buf")
        with self.lock:
            conn.check()
            if isinstance(cursor, str) and 0 < len(cursor) <= 256_000 and cursor != account.cursor:
                account.cursor = cursor
                if self.saved:
                    self.store.save(account, self.auto_start)
