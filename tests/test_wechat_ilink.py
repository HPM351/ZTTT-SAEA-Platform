"""Offline iLink wire tests. Only synthetic IDs and payloads reach a fake TLS transport."""
import base64
import http.client
import json
import ssl
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from engine import wechat_ilink as ilink


QR = {"qrcode": "poll+/token=?&", "qrcode_img_content": "mock-display-string"}
BOUND = {
    "status": "confirmed", "ilink_user_id": "test-owner", "ilink_bot_id": "test-bot",
    "bot_token": "fake-token", "baseurl": "https://ilinkai.wechat.com/",
}


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.queue = []
        self.calls = []
        self.connections = []
        transport = patch.object(ilink.http.client, "HTTPSConnection", side_effect=self.fake_connect)
        self.connection = transport.start()
        self.addCleanup(transport.stop)
        self.api = ilink.ILink()
        self.account = ilink.Account("test-owner", "test-bot", "fake-token")
        self.emit, self.pin, self.stop = Mock(), Mock(), Mock()
        self.stop.is_set.return_value = self.stop.wait.return_value = False

    def fake_connect(self, host, *, timeout, context):
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertGreater(timeout, 0)
        self.assertTrue(self.queue, "unexpected outgoing request")
        result = self.queue.pop(0)
        conn = Mock()
        self.connections.append(conn)

        def record(method, target, *, body, headers):
            self.calls.append((host, method, target, headers, body))

        conn.request.side_effect = record
        if isinstance(result, Exception):
            conn.getresponse.side_effect = result
        else:
            response = conn.getresponse.return_value
            response.status = result if isinstance(result, int) else 200
            payload = result if isinstance(result, bytes) else json.dumps(result).encode()
            response.read.side_effect = lambda limit: payload[:limit]
        return conn

    def tearDown(self):
        for connection in self.connections:
            connection.close.assert_called_once_with()

    def login(self, *events):
        self.queue.extend([QR, *events])
        return self.api.login(self.stop, self.emit, self.pin)

    def assert_post(self, index, endpoint, authenticated=True):
        host, method, path, headers, payload = self.calls[index]
        self.assertEqual((host, method, path), ("ilinkai.weixin.qq.com", "POST", "/ilink/bot/" + endpoint))
        self.assertEqual(headers["iLink-App-Id"], "bot")
        self.assertEqual(headers["iLink-App-ClientVersion"], "196608")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["AuthorizationType"], "ilink_bot_token")
        uin = base64.b64decode(headers["X-WECHAT-UIN"], validate=True)
        self.assertTrue(uin.isdigit())
        self.assertLess(int(uin), 2**32)
        body = json.loads(payload.decode("utf-8"))
        if authenticated:
            self.assertEqual(headers["Authorization"], "Bearer fake-token")
            info = body.pop("base_info")
            self.assertRegex(info["channel_version"], r"^3\.0\.0")
            self.assertIn("HPM", info["bot_agent"])
        else:
            self.assertNotIn("Authorization", headers)
        return body

    def test_self_qr_and_confirmed_owner(self):
        account = self.login({"status": "wait"}, BOUND)
        self.assertEqual(self.assert_post(0, "get_bot_qrcode?bot_type=3", False), {"local_token_list": []})
        self.emit.assert_called_once_with("qr", QR["qrcode_img_content"])
        self.pin.assert_not_called()
        self.assertEqual((account.user, account.bot, account.token), ("test-owner", "test-bot", "fake-token"))
        self.assertEqual(account.base, "https://ilinkai.wechat.com")
        self.assertNotIn(account.token, repr(account))
        for host, method, target, headers, payload in self.calls[1:]:
            self.assertEqual((host, method, payload), ("ilinkai.weixin.qq.com", "GET", None))
            self.assertEqual(urlsplit(target).path, "/ilink/bot/get_qrcode_status")
            self.assertEqual(parse_qs(urlsplit(target).query), {"qrcode": [QR["qrcode"]]})
            self.assertEqual(headers, {"iLink-App-Id": "bot", "iLink-App-ClientVersion": "196608"})

    def test_regional_redirect_pin_retry_then_clear(self):
        self.pin.side_effect = ["0023", "0014"]
        account = self.login(
            {"status": "scaned_but_redirect", "redirect_host": "idc-35.weixin.qq.com"},
            {"status": "confirmed_but_need_verifycode"}, {"status": "need_verifycode"},
            {"status": "scaned"}, dict(BOUND, baseurl=""),
        )
        self.assertEqual(account.base, "https://idc-35.weixin.qq.com")
        self.assertEqual(len(self.calls), 6)
        for entry, expected in zip(self.calls[2:], [None, ["0023"], ["0014"], None]):
            self.assertEqual(entry[0], "idc-35.weixin.qq.com")
            self.assertEqual(parse_qs(urlsplit(entry[2]).query).get("verify_code"), expected)
        self.assertEqual(self.emit.call_args.args[0], "scanned")

    def test_missing_or_bad_pin_stops_before_next_poll(self):
        for pin in (None, "", "abc", "123\n", "5" * 13):
            with self.subTest(pin=pin), self.assertRaises(ilink.Cancelled):
                self.pin.return_value = pin
                self.login({"status": "need_verifycode"})

    def test_cancel_during_poll_discards_confirmation(self):
        self.stop.is_set.side_effect = [False, True]
        with self.assertRaises(ilink.Cancelled):
            self.login(BOUND)

    def test_timeout_can_resume_status_poll(self):
        self.assertEqual(self.login(TimeoutError(), BOUND).user, "test-owner")
        self.assertEqual(self.calls[1], self.calls[2])

    def test_expired_qr_is_replaced_with_a_limit_and_resets_pin(self):
        expired = {"status": "expired"}
        new = dict(QR, qrcode="fresh-code")
        self.pin.return_value = "0123"
        self.assertEqual(self.login({"status": "need_verifycode"}, expired, new, BOUND).user, "test-owner")
        last = parse_qs(urlsplit(self.calls[-1][2]).query)
        self.assertNotIn("verify_code", last)
        self.assertEqual(last["qrcode"], ["fresh-code"])
        blocked = {"status": "verify_code_blocked"}
        self.assertEqual(self.login(blocked, new, BOUND).user, "test-owner")
        with self.assertRaises(ilink.Problem):
            self.login(expired, new, blocked, new, expired)
        self.assertFalse(self.queue)

    def test_service_busy_is_retryable_and_minus_14_uses_one_hour(self):
        for code in (-1, "-1", 429, 503):
            with self.assertRaises(ilink.Transient):
                ilink.check({"ret": code})
        with self.assertRaises(ilink.Expired) as error:
            ilink.check({"ret": -1, "errcode": -14})
        self.assertEqual(error.exception.retry_after, 3600)

    def test_incomplete_login_never_creates_credentials(self):
        for event in ({"status": "binded_redirect"}, {"status": "unknown"}, {},
                      dict(BOUND, ilink_user_id=""), dict(BOUND, ilink_bot_id=None),
                      dict(BOUND, bot_token="invalid\r\nheader"), dict(BOUND, bot_token="无效")):
            with self.subTest(event=event), self.assertRaises(ilink.Problem):
                self.login(event)

    def test_host_validation_before_redirect_or_bearer_request(self):
        for bad in ("ilinkai.weixin.qq.com.example.org", "evil.qq.com", "idc-z.weixin.qq.com",
                    "ilinkai.wechat.com:8443", "foo@ilinkai.wechat.com", "127.0.0.1",
                    "ilinkai.weixin.qq.com/somepath", "ilinkai.weixin.qq.com?test=1"):
            with self.subTest(host=bad), self.assertRaises(ilink.Problem):
                self.login({"status": "scaned_but_redirect", "redirect_host": bad})
        for url in ("http://ilinkai.weixin.qq.com", "https://example.org", "//example.org"):
            with self.subTest(url=url), self.assertRaises(ilink.Problem):
                self.login(dict(BOUND, baseurl=url))
        self.account.base = "https://example.org"
        with self.assertRaises(ilink.Problem):
            self.api.updates(self.account)

    def test_updates_cursor_and_large_message_identity(self):
        response = {"ret": 0, "get_updates_buf": "new+/=", "msgs": [{"message_id": 2**64-1}]}
        self.queue.extend([response, {"msgs": []}])
        self.assertEqual(self.api.updates(self.account), response)
        self.assertEqual(self.assert_post(0, "getupdates"), {"get_updates_buf": ""})
        self.account.cursor = response["get_updates_buf"]
        self.api.updates(self.account)
        self.assertEqual(self.assert_post(1, "getupdates"), {"get_updates_buf": "new+/="})

    def test_text_reply_keeps_current_context_and_changes_client_id(self):
        self.queue.extend([{"ret": 0}, b""])
        ids = set()
        for i, context in enumerate(("first", "second")):
            self.api.reply(self.account, context, "进度 8/20\n正在运行")
            msg = self.assert_post(i, "sendmessage")["msg"]
            ids.add(msg.pop("client_id"))
            self.assertEqual(msg, {"from_user_id": "", "to_user_id": "test-owner",
                                   "message_type": 2, "message_state": 2, "context_token": context,
                                   "item_list": [{"type": 1, "text_item": {"text": "进度 8/20\n正在运行"}}]})
        self.assertEqual(len(ids), 2)

    def test_http_and_application_failures_are_sanitized(self):
        cases = (
            (302, ilink.Problem), (401, ilink.Expired), (403, ilink.Expired),
            (429, ilink.Transient), (503, ilink.Transient),
            ({"ret": -123}, ilink.Transient),
            (ssl.SSLCertVerificationError("fake-token"), ilink.Problem),
            (http.client.RemoteDisconnected("fake-token"), ilink.Transient),
            (TimeoutError("fake-token"), ilink.Transient), (b"", ilink.Problem),
            (b"bad fake-token", ilink.Problem), ([], ilink.Problem),
            (b" " * (ilink.MAX_BODY + 1), ilink.Problem),
            ({"ret": -14}, ilink.Expired), ({"ret": -1, "errcode": -14}, ilink.Expired),
            ({"errcode": "-14"}, ilink.Expired),
            ({"ret": "fake-token", "errmsg": "fake-token"}, ilink.Problem),
        )
        for result, expected in cases:
            with self.subTest(case=type(result).__name__, expected=expected):
                self.queue.append(result)
                with self.assertRaises(expected) as raised:
                    self.api.updates(self.account)
                self.assertIs(type(raised.exception), expected)
                self.assertNotIn("fake-token", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
