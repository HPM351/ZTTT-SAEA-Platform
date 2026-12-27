"""Exercise the real desktop routes, background worker and session boundary without contacting WeChat."""
from copy import deepcopy
import os
from pathlib import Path
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

import database
from engine import api_settings, api_wechat
from engine.wechat_bot import COMMANDS, HELP, WechatBot, answer, incoming, parse
from engine.wechat_ilink import Account, Cancelled, Expired, Problem, Transient
from engine.wechat_session import SessionStore, legacy_path, session_path


def owner():
    return Account("test-owner", "test-bot", "test-token")


def message(text="进度", **updates):
    return dict({"from_user_id": "test-owner", "to_user_id": "test-bot", "message_type": 1,
                 "context_token": "test-context", "message_id": 412,
                 "create_time_ms": int(time.time() * 1000),
                 "item_list": [{"type": 1, "text_item": {"text": text}}]}, **updates)


class MemoryStore:
    available = True

    def __init__(self):
        self.record = None

    def exists(self):
        return self.record is not None

    def save(self, account, auto_start):
        self.record = deepcopy((account, auto_start))

    def load(self):
        return deepcopy(self.record)

    def forget(self):
        self.record = None


class Wire:
    """Script input and collect replies inside the process. No network or logged credentials."""

    def __init__(self):
        self.scan = threading.Event()
        self.events = queue.Queue()
        self.replies = []
        self.closed = threading.Event()

    def login(self, stop, emit, read_pin):
        emit("qr", "test-only")
        while not self.scan.wait(0.02):
            if stop.is_set():
                raise Cancelled
        emit("scanned", "已扫码")
        if read_pin() != "0123":
            raise Problem("验证码无效")
        return owner()

    def updates(self, account, timeout):
        event = self.events.get(timeout=8)
        if isinstance(event, Exception):
            raise event
        return event

    def reply(self, account, context, text):
        self.replies.append((context, text))

    def close(self):
        self.closed.set()
        self.events.put(Cancelled())


class BotTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore()
        self.wire = Wire()
        self.bot = WechatBot(store=self.store, client=lambda: self.wire)
        self.addCleanup(self.bot.shutdown)

    def wait_for(self, **expected):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            state = self.bot.status()
            if all(state[key] == value for key, value in expected.items()):
                return state
            time.sleep(0.01)
        self.fail(f"waiting for {expected}, got {self.bot.state}")

    def test_command_catalog_and_safe_fallback(self):
        self.assertEqual(len(COMMANDS), 9)
        for cmd in COMMANDS:
            for label in ("label", "example", "id"):
                self.assertEqual(parse(cmd[label]), (cmd["id"], 0))
        self.assertEqual(parse("帮我查一下停机状态"), ("help", 0))
        self.assertEqual(parse("请问系统密码"), ("help", 0))
        self.assertEqual(parse("帮我看看最优结果 ２！"), ("best", 2))
        self.assertEqual(parse("算到哪了？"), ("progress", 0))
        self.assertEqual(parse("请问，还要多久？"), ("time", 0))
        self.assertEqual(parse("趋势#4"), ("trend", 4))
        for text in ("停止", "运行时间 6", "电脑状态 2", "进度 0", "进度;关机", "a"*101):
            self.assertEqual(parse(text), ("help", 0))
        with patch("engine.wechat_reports.render", side_effect=ValueError("raw path")):
            self.assertNotIn("raw path", answer("progress"))

    def test_only_fresh_direct_text_for_bound_pair(self):
        account = owner()
        base = message()
        now = base["create_time_ms"]
        tag, context, query = incoming(account, base, now)
        self.assertEqual((context, query), ("test-context", ("progress", 0)))
        for change in (dict(group_id="group"), dict(from_user_id="stranger"), dict(to_user_id="other"),
                       dict(message_type=2), dict(message_state=1), dict(delete_time_ms=now),
                       dict(create_time_ms=now-120001), dict(create_time_ms=now+30001),
                       dict(context_token=""), dict(item_list=base["item_list"] * 2),
                       dict(item_list=[{"type": 2}]), dict(item_list=[])):
            self.assertIsNone(incoming(account, {**base, **change}, now))
        account.seen.append(tag)
        self.assertIsNone(incoming(account, base, now))

    def test_explicit_opt_in_and_cancel_during_qr(self):
        self.bot.startup()
        self.assertIsNone(self.bot.connection)
        with self.assertRaises(Problem):
            self.bot.pair(False, True)
        self.bot.pair(False, False)
        self.wait_for(state="qr")
        with self.assertRaises(Problem):
            self.bot.pair(False, False)
        self.assertIsNone(self.bot.stop()["qr"])
        self.wire.scan.set()
        self.assertTrue(self.wire.closed.is_set())
        self.assertFalse(self.store.exists())
        self.assertFalse(self.bot.status()["bound"])

    def test_persist_dedup_cursor_reconnect_and_expiry(self):
        self.store.save(owner(), True)
        self.bot.startup()
        self.wait_for(state="online")
        self.wire.events.put(Transient("暂不可用"))
        self.wait_for(state="retry")
        msg = message("停止")
        self.wire.events.put({"msgs": [message(from_user_id="other"), msg, msg], "get_updates_buf": "next"})
        self.wait_for(state="online", reply_count=1)
        self.assertEqual(self.wire.replies, [("test-context", HELP)])
        self.bot.shutdown()
        account, auto = self.store.load()
        self.assertTrue(auto)
        self.assertEqual(account.cursor, "next")
        self.assertEqual(len(account.seen), 1)
        self.wire = Wire()
        self.bot.startup()
        self.wait_for(state="online")
        self.wire.events.put({"msgs": [message("帮助")]})
        self.wire.events.put(Expired("微信会话失效"))
        self.wait_for(state="error", auto_start=True, bound=True)
        self.assertTrue(self.store.load()[1])
        self.assertEqual(self.wire.replies, [])

    def test_server_cooling_period_keeps_owner_and_resumes_without_pairing(self):
        self.store.save(owner(), True)
        self.bot.startup()
        self.wait_for(state="online")
        self.wire.events.put(Expired("暂时不可用", retry_after=1))
        self.wait_for(state="retry", bound=True, auto_start=True)
        self.wire.events.put({"msgs": [message("帮助")]})
        self.wait_for(state="online", reply_count=1)
        self.assertEqual(self.wire.replies, [("test-context", HELP)])
        self.assertTrue(self.store.load()[1])

    def test_restart_observes_server_pause_and_stop_interrupts_wait(self):
        self.store.save(owner(), True)
        self.bot.startup()
        self.wait_for(state="online")
        self.wire.events.put(Expired("请暂停", retry_after=3600))
        self.wait_for(state="retry")
        deadline = self.store.load()[0].resume_at
        self.assertGreater(deadline, time.time() + 3500)
        self.bot.shutdown()
        self.wire = Wire()
        self.wire.updates = Mock(side_effect=AssertionError("poll before pause elapsed"))
        self.bot.startup()
        self.wait_for(state="retry", auto_start=True)
        self.wire.updates.assert_not_called()
        self.assertTrue(self.bot.stop()["bound"])
        self.assertEqual(self.store.load()[0].resume_at, deadline)
        self.assertFalse(self.store.load()[1])

    def test_switch_workspace_discards_old_delivery_but_keeps_owner_and_preferences(self):
        self.store.save(owner(), True)
        started, resume = threading.Event(), threading.Event()
        self.bot.respond = lambda *_: (started.set(), resume.wait(3), "旧回复")[-1]
        self.bot.startup()
        self.wait_for(state="online")
        self.wire.events.put({"msgs": [message(message_id=1, create_time_ms=self.bot.connection.started_ms - 10),
                                       message(message_id=2)]})
        self.assertTrue(started.wait(2))
        old = self.wire
        self.wire = Wire()
        with patch.object(api_wechat, "assistant", self.bot), \
                patch.dict(os.environ, HPM_DESKTOP_MODE="1"):
            with api_settings._switch_wechat_workspace():
                self.assertIsNone(self.bot.connection)
                self.assertTrue(old.closed.is_set())
        resume.set()
        self.wait_for(state="online", saved=True, auto_start=True, reply_count=0)
        self.assertIs(self.bot.store, self.store)
        self.assertTrue(self.store.load()[1])
        self.bot.respond = lambda *_: "新回复"
        self.wire.events.put({"msgs": [message(message_id=3)]})
        self.wait_for(reply_count=1)
        self.assertEqual(self.wire.replies, [("test-context", "新回复")])
        self.assertEqual(old.replies, [])
        self.bot.stop()
        with self.bot.changing_workspace():
            pass
        self.wait_for(state="idle", bound=True, auto_start=False)

    def test_stop_while_reading_blocks_delivery(self):
        self.store.save(owner(), True)
        started, resume = threading.Event(), threading.Event()
        self.bot.respond = lambda *_: (started.set(), resume.wait(3), "旧回复")[-1]
        self.bot.startup()
        self.wait_for(state="online")
        self.wire.events.put({"msgs": [message()]})
        self.assertTrue(started.wait(2))
        self.bot.stop()
        resume.set()
        self.wait_for(state="idle", saved=True, auto_start=False, reply_count=0)
        self.assertFalse(self.store.load()[1])
        self.assertEqual(self.wire.replies, [])

    def test_send_failure_is_not_automatically_replayed(self):
        self.store.save(owner(), True)
        self.wire.reply = Mock(side_effect=Transient("超时"))
        self.bot.startup()
        self.wait_for(state="online")
        self.wire.events.put({"msgs": [message(), message()]})
        self.wire.events.put(Problem("结束"))
        self.wait_for(state="error", reply_count=0)
        self.wire.reply.assert_called_once()
        self.assertEqual(len(self.store.load()[0].seen), 1)

    def test_unreadable_local_session_can_be_forgotten(self):
        self.store.save(owner(), True)
        self.store.load = Mock(side_effect=Problem("无法读取"))
        self.bot.startup()
        self.wait_for(state="error", saved=True, bound=False)
        with self.assertRaises(Problem):
            self.bot.pair(True, False)
        self.assertFalse(self.bot.forget()["saved"])
        self.assertFalse(self.store.exists())

    def test_session_storage_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LOCALAPPDATA=tmp):
            with patch.object(database, "DB_PATH", str(Path(tmp) / "a.db")):
                path = session_path()
            if os.name != "nt":
                self.assertIsNone(path)
                with self.assertRaises(Problem):
                    SessionStore(None).save(owner(), True)
                return
            with patch.object(database, "DB_PATH", str(Path(tmp) / "b.db")):
                self.assertEqual(path, session_path())
            self.assertTrue(path.is_relative_to(Path(tmp)))
            store = SessionStore(path)
            store.save(owner(), True)
            self.assertNotIn(b"test-token", path.read_bytes())
            self.assertEqual(store.load(), (owner(), True))
            store.save(owner(), False)
            self.assertFalse(store.load()[1])
            path.write_bytes(b"bad")
            with self.assertRaises(Problem):
                store.load()
            store.forget()
            self.assertEqual([p.name for p in path.parent.iterdir()], ["binding-v2.disabled"])

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_upgrade_only_adopts_previous_matching_db_and_forget_cannot_resurrect_other_db(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LOCALAPPDATA=tmp):
            path = session_path()
            store = SessionStore(path)
            with patch.object(database, "DB_PATH", str(Path(tmp) / "old.db")):
                old = SessionStore(legacy_path(path.parent))
                old.save(owner(), True)
                payload = old.path.read_bytes()
            with patch.object(database, "DB_PATH", str(Path(tmp) / "other.db")):
                store.adopt_previous()
                self.assertFalse(store.exists())
                other = SessionStore(legacy_path(path.parent))
                other.save(Account("other", "other-bot", "other-token"), False)
            with patch.object(database, "DB_PATH", str(Path(tmp) / "old.db")):
                self.bot.store = store
                self.bot.startup()
                self.wait_for(state="online", saved=True, auto_start=True)
                self.assertTrue(self.bot.status()["bound"])
                self.assertFalse(old.exists())
                self.assertEqual(path.read_bytes(), payload)
                self.bot.shutdown()
            with patch.object(database, "DB_PATH", str(Path(tmp) / "other.db")):
                store.adopt_previous()
                self.assertEqual(store.load(), (owner(), True))
                store.forget()
                store.adopt_previous()
                self.assertFalse(store.exists())
                self.assertTrue(other.exists())


class DesktopApiTests(unittest.TestCase):
    def setUp(self):
        import main
        self.wire = Wire()
        self.bot = WechatBot(store=MemoryStore(), client=lambda: self.wire)
        self.addCleanup(self.bot.shutdown)
        for protection in (patch.object(api_wechat, "assistant", self.bot),
                           patch.dict(os.environ, HPM_DESKTOP_MODE="1", HPM_EFFECTIVE_HOST="127.0.0.1")):
            protection.start()
            self.addCleanup(protection.stop)
        self.client = TestClient(main.app, client=("127.0.0.1", 34010))
        self.addCleanup(self.client.close)
        self.headers = {"X-HPM-Token": api_settings.get_session_token(), "Origin": "http://tauri.localhost"}

    def get(self, path):
        return self.client.get("/api/wechat/" + path, headers=self.headers)

    def post(self, path, data=None, status=200):
        resp = self.client.post("/api/wechat/" + path, headers=self.headers, json=data)
        self.assertEqual(resp.status_code, status, resp.text)
        return resp

    def wait_for(self, phase):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            state = self.get("status").json()
            if state["state"] == phase:
                return state
            time.sleep(0.02)
        self.fail("expected " + phase)

    def test_reject_non_desktop_non_local_untrusted_and_missing_credentials(self):
        path = "/api/wechat/status"
        self.assertEqual(self.client.get(path).status_code, 403)
        for override in ({"Host": "example.org"}, {"Origin": "https://example.org"},
                         {"Referer": "https://example.org/"}, {"X-HPM-Token": "bad"}):
            self.assertEqual(self.client.get(path, headers={**self.headers, **override}).status_code, 403)
        with patch.dict(os.environ, HPM_EFFECTIVE_HOST="0.0.0.0"):
            self.assertEqual(self.get("status").status_code, 403)
        with patch.dict(os.environ, HPM_DESKTOP_MODE="0"):
            self.post("pair", {}, 403)
            self.post("ask", {}, 403)
        remote = TestClient(self.client.app, client=("192.0.2.5", 4321))
        self.addCleanup(remote.close)
        self.assertEqual(remote.get(path, headers=self.headers).status_code, 403)
        self.assertIsNone(self.bot.connection)

    def test_local_conversation_never_sends_a_message_or_echoes_invalid_payload(self):
        data = {"text": "帮助", "conversation": "trial-local-0001"}
        result = self.post("ask", data)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json(), {"text": HELP})
        self.assertEqual(self.wire.replies, [])
        self.assertIsNone(self.bot.connection)
        for invalid in [dict(data, extra="private-question"), dict(data, text="private-question" * 1201),
                        dict(data, conversation="private-question/"), "private-question", {}, None]:
            self.assertNotIn("private-question", self.post("ask", invalid, 400).text)

    def test_preview_and_complete_lifecycle(self):
        status = self.get("status")
        self.assertEqual(status.headers["cache-control"], "no-store")
        self.assertEqual(self.get("preview?query=help").json(), {"text": HELP})
        self.assertEqual(self.get("preview?query=recent&index=2").status_code, 400)
        self.assertEqual(self.get("preview?query=delete").status_code, 400)
        self.assertEqual(self.get("preview?query=progress&index=6").status_code, 422)
        self.post("start", status=409)
        self.post("pair", {})
        self.assertEqual(self.wait_for("qr")["qr"], "test-only")
        self.wire.scan.set()
        self.wait_for("pin")
        self.assertNotIn("0123", self.post("pin", {"pin": ["0123"]}, 400).text)
        self.assertNotIn("0123", self.post("pin", {"pin": "0123_"}, 409).text)
        self.post("pin", {"pin": "0123"})
        self.assertTrue(self.wait_for("online")["auto_start"])
        for secret in ("test-context", "test-owner", "test-token", "test-bot", "test-only", "0123"):
            self.assertNotIn(secret, self.get("status").text)
        self.assertTrue(self.post("preferences", {"auto_start": True}).json()["auto_start"])
        self.assertFalse(self.post("stop").json()["auto_start"])
        self.wire = Wire()
        self.post("start")
        self.wait_for("online")
        self.assertFalse(self.post("forget").json()["bound"])
        self.assertTrue(self.wire.closed.is_set())
