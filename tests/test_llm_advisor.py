import json
import time
import unittest
import urllib.error
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engine import llm_garble as garble
from engine.llm_advisor import LLMAdvisor, extract_json


def fake_response(payload):
    class Resp:
        def __init__(self, body):
            self._body = json.dumps(body).encode()
        def read(self):
            return self._body
        def __iter__(self):
            return iter([])
    return Resp(payload)


def ok_payload(text, usage=None):
    return {"choices": [{"message": {"content": text}}], "usage": usage or {"total_tokens": 1}}


def limited():
    """urllib 对 4xx/5xx 抛的就是这个异常，带 code 属性。"""
    return urllib.error.HTTPError("http://x/v4/chat/completions", 429, "Too Many Requests", {}, None)


class ExtractJsonTests(unittest.TestCase):
    def test_plain_and_fenced_json(self):
        self.assertEqual(extract_json('{"a": 1}'), {"a": 1})
        self.assertEqual(extract_json('说明文字\n```json\n{"a": [1, 2]}\n```'), {"a": [1, 2]})
        self.assertEqual(extract_json('前缀 {"a": {"b": 2}} 后缀'), {"a": {"b": 2}})

    def test_broken_json_raises(self):
        with self.assertRaises(ValueError):
            extract_json("完全没有大括号")


class AdvisorTests(unittest.TestCase):
    def make_advisor(self, folder):
        cfg = folder / "llm.json"
        cfg.write_text(json.dumps({"base_url": "http://x/v4", "api_key": "k", "model": "m"}), encoding="utf-8")
        return LLMAdvisor(task_id="sim_t", run_root=folder / "runs", config_path=cfg)

    def test_missing_config_degrades_to_none(self):
        with TemporaryDirectory() as folder:
            advisor = LLMAdvisor(task_id="t", run_root=Path(folder), config_path=Path(folder, "missing.json"))
            self.assertFalse(advisor.available)
            self.assertIsNone(advisor.ask("s", "u"))

    def test_ask_parses_json_and_logs(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            advisor = self.make_advisor(folder)
            with patch.object(advisor, "_post", return_value=fake_response(ok_payload('{"diagnosis": "好"}'))):
                result = advisor.ask("s", "u", tag="space_audit")
            self.assertEqual(result["json"], {"diagnosis": "好"})
            log = (folder / "runs" / "sim_t" / "llm" / "llm_log.jsonl").read_text(encoding="utf-8")
            entry = json.loads(log.strip().splitlines()[-1])
            self.assertEqual(entry["tag"], "space_audit")
            self.assertIn("prompt", entry)

    def test_bad_json_returns_none_but_logs_for_review(self):
        with TemporaryDirectory() as folder:
            advisor = self.make_advisor(Path(folder))
            with patch.object(advisor, "_post", return_value=fake_response(ok_payload("不是JSON"))):
                self.assertIsNone(advisor.ask("s", "u"))

    def test_transport_failure_after_retries_returns_none(self):
        with TemporaryDirectory() as folder:
            advisor = self.make_advisor(Path(folder))
            advisor_sleep = patch("engine.llm_advisor.time.sleep")
            with advisor_sleep, patch.object(advisor, "_post", side_effect=OSError("断连")):
                self.assertIsNone(advisor.ask("s", "u"))
            log = (Path(folder) / "runs" / "sim_t" / "llm" / "llm_log.jsonl").read_text(encoding="utf-8")
            self.assertIn("OSError", log)

    def test_retry_then_success(self):
        with TemporaryDirectory() as folder:
            advisor = self.make_advisor(Path(folder))
            effects = [OSError("first fails"), fake_response(ok_payload('{"ok": 1}'))]
            with patch("engine.llm_advisor.time.sleep"), \
                 patch.object(advisor, "_post", side_effect=effects):
                result = advisor.ask("s", "u")
            self.assertEqual(result["json"], {"ok": 1})


class RateLimitFallbackTests(unittest.TestCase):
    """主模型被 429 限流：换备用模型，而不是降级返回 None（实验一后半程就是这样掉成纯 BO 的）。"""

    PRIMARY, BACKUP = "glm-5.4", "glm-5.3-flash"

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.log_path = self.folder / "runs" / "sim_t" / "llm" / "llm_log.jsonl"

    def make_advisor(self, **cfg):
        path = self.folder / "llm.json"
        path.write_text(json.dumps(
            {"base_url": "http://x/v4", "api_key": "k", "model": self.PRIMARY, **cfg}), encoding="utf-8")
        return LLMAdvisor(task_id="sim_t", run_root=self.folder / "runs", config_path=path)

    def install(self, advisor, behaviour):
        """behaviour(model) -> 返回响应体 或 抛异常；同时记下每个模型被请求的顺序。"""
        seen = []

        def fake_post(payload, timeout):
            seen.append(payload["model"])
            outcome = behaviour(payload["model"])
            if isinstance(outcome, Exception):
                raise outcome
            return fake_response(ok_payload(outcome))
        patcher = patch.object(advisor, "_post", side_effect=fake_post)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("engine.llm_advisor.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen

    def test_429_switches_to_backup_without_retrying_primary(self):
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: limited() if m == self.PRIMARY else '{"ok": 1}')
        result = advisor.ask("s", "u", tag="candidates")
        self.assertEqual(result["json"], {"ok": 1})
        self.assertEqual(seen, [self.PRIMARY, self.BACKUP])
        self.assertEqual(result["meta"]["model"], self.BACKUP)
        self.assertTrue(result["meta"]["fell_back"])
        log = self.log_path.read_text(encoding="utf-8")
        self.assertIn("HTTP 429: glm-5.4 被限流", log)
        self.assertIn('"fell_back": true', log)

    def test_during_cooldown_primary_is_skipped_then_tried_first_again(self):
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: limited() if m == self.PRIMARY else '{"ok": 1}')
        advisor.ask("s", "u")
        seen.clear()
        result = advisor.ask("s", "u")                 # 冷却期内：不再去撞主模型
        self.assertEqual(seen, [self.BACKUP])
        self.assertTrue(result["meta"]["fell_back"])
        seen.clear()
        advisor._rate_limited_until[self.PRIMARY] = time.time() - 1     # 冷却期过
        advisor.ask("s", "u")
        self.assertEqual(seen[0], self.PRIMARY)        # 主模型重新排到最前

    def test_no_fallback_model_means_none(self):
        """主模型本身就是内置的备用模型时，没有下一级可降，才允许返回 None。"""
        advisor = self.make_advisor(model=self.BACKUP)
        seen = self.install(advisor, lambda m: limited())
        self.assertIsNone(advisor.ask("s", "u"))
        self.assertEqual(seen, [self.BACKUP])
        self.assertIn("无可用备用模型", self.log_path.read_text(encoding="utf-8"))

    def test_all_cooling_down_tries_the_one_expiring_soonest(self):
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: '{"ok": 1}')
        now = time.time()
        advisor._rate_limited_until = {self.PRIMARY: now + 100, self.BACKUP: now + 50}
        self.assertEqual(advisor.ask("s", "u")["meta"]["model"], self.BACKUP)
        self.assertEqual(seen, [self.BACKUP])

    def test_configured_fallback_models_are_used_in_order(self):
        advisor = self.make_advisor(fallback_models=["b-model"])
        seen = self.install(advisor, lambda m: '{"ok": 1}' if m == "b-model" else limited())
        self.assertEqual(advisor.ask("s", "u")["meta"]["model"], "b-model")
        self.assertEqual(seen, [self.PRIMARY, "b-model"])

    def test_transport_failure_still_reaches_backup(self):
        """非 429 失败（超时/断连）：主模型重试用完 retries 后，备用模型仍至少试一次。"""
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: OSError("超时") if m == self.PRIMARY else '{"ok": 1}')
        result = advisor.ask("s", "u", retries=1)
        self.assertEqual(result["json"], {"ok": 1})
        self.assertEqual(seen, [self.PRIMARY, self.PRIMARY, self.BACKUP])

    def test_total_attempts_do_not_grow_with_the_backup(self):
        """全部断连：总请求数 = 主模型 retries+1 次 + 备用 1 次，不随模型数翻倍（不拉长阻塞）。"""
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: OSError("断连"))
        self.assertIsNone(advisor.ask("s", "u", retries=1))
        self.assertEqual(seen, [self.PRIMARY, self.PRIMARY, self.BACKUP])
        self.assertIn("OSError", self.log_path.read_text(encoding="utf-8"))

    def test_backup_limited_too_returns_none(self):
        advisor = self.make_advisor()
        seen = self.install(advisor, lambda m: limited())
        self.assertIsNone(advisor.ask("s", "u"))
        self.assertEqual(seen, [self.PRIMARY, self.BACKUP])
        self.assertIn("无可用备用模型", self.log_path.read_text(encoding="utf-8"))


# 12-11 glm-5.4 回乱码：两条乱码回复的开头（前 420 字，原文照抄）和一条正常推理的开头
GARBLED_A = ('56.\nNeg these2 input. Six:\n：\n               Outside and high4 but(s11/y2 Gu/6 on, no. The4\n\n'
             '⚠ Summary的理论 long horizontal .6 "2, give2 to .7 设计小4 批 - moderate6 in Range！\n'
             'Candidate：62 matched8 Previouslyxx an/group primary该 - Doc5 —22 Reason8. Demon:\n'
             '-9 = feasible. 探 according.\n2 remains       $("# intended03987 all2/c None given +0 point1, '
             'Numbers.8/b5 similar9 = buy "issues[seed6 taken are Statement0/9 be指定.\n\n       ')
GARBLED_B = ('{\n  Meta":9": “高性能优化", "text": "判断：绕\'}}>\nExpected4.\n}}>21”， than |\n\n'
             'study": “改进"};\n9": and …\n\n9 ",\n预计": "\n\n learning02>",\n 未，\ntitle",\n'
             'current it.", (#2 boundaries.\n\n: |\n}\n\n{\nProbe" exclude duplicate8”：",\nNext1".\n'
             '1716:\',\nPS": 总结\n\n{\n overhaul3 |\n ],\n\nPhysics-in",\n Gy:m1; achieve10 Hof9 shown”， '
             'explore a …\n\n深处":4",\nProbe”: without7.": "\n\nExperiment"},\n Rosen",\n\n7":7": {\n'
             ' retrieve: another. "在某求解”,(.\n\nDiagnostic indicato')
GOOD_A = ('Let me analyze the situation carefully.\n\nCurrent best feasible point: #26, efficiency 52.27%, Va 241 kV, '
          'cathode_r 5.46, anode_out_r 30.6, anode_in_r 16.7. Freq 2.86, power 216.7.\n\n'
          'Many recent points are in the region: Va ~235-250, cathode_r ~5.3-6.5, anode_out_r ~30.5-30.7, '
          'anode_in_r ~16.7-17.3. Efficiencies 50-52%, mostly feasible or nearly.\n\nKey observations:\n'
          '- Efficiency increases as cathode_r decreases (σ decreases): from #12 (7.99, 37%) → #21 (6.76, 44%) → '
          '#23 (6.39, 48.7) → #24 (5.86, 50.2) → #26 (5.46, 52.3). But too small cathode_r → unstable/fluctuations: '
          '#25 (5.34, eff_fluc 0.80), #22 (6.24, eff_fluc 0.094, power_fluc 0.16 — infeasible due to power fluc), '
          '#31 (5.59, fluc 0.127/0.')
GOOD_SHORTHAND = ('From (30,17.3)=2.92 to (30,16.7)=2.842: in -0.6 → -0.078 → ∂f/∂in ≈ +0.13 GHz/mm at out=30.\n\n'
                  '#31 (out31, in17.2, Va203, cat7.91): 2.804, eff 40.17, power 182.5. #16 (out31.2, in17.3, Va195, '
                  'cat8.93): 2.768. #12 (out31, in16.9, Va208, cat7.99): 2.764. Versus #43 (out31.1, in17.5, Va247, '
                  'cat6.52): 2.880; #44 (out31, in17.6, Va248, cat6.87): 2.900.\n\n')


class GarbleRuleTests(unittest.TestCase):
    """乱码判据（engine/llm_garble.py）：正常回复里的东西一分都不该多给，当天那种词元乱序要早看出来。"""

    def test_real_garbled_openings_score_as_garbage_right_away(self):
        for text in (GARBLED_A, GARBLED_B):
            with self.subTest(head=text[:12]):
                self.assertGreaterEqual(garble.points(text), garble.GARBLED_AT)

    def test_ordinary_replies_stay_below_the_line(self):
        chinese = '{"diagnosis": "所有点频率(~5.30GHz)远低于带下沿5.72且side_ratio恒为1.0，抬频必须动主控项slot_z2(梯度-0.938)"}'
        for text in (GOOD_A, GOOD_SHORTHAND, chinese, '```json\n{"designs": [{"params": {"anode_cavity_r": 28.3, '
                     '"endface1": 30.5, "cold_channel1": 30.5}}]}\n```', "收到"):
            with self.subTest(head=text[:16]):
                self.assertLess(garble.points(text), garble.GARBLED_AT)

    def test_prepositions_are_not_function_words_here(self):
        # 模型会把 anode_out_r 31 缩写成 out31、anode_in_r 17 写成 in17：in、out 这些介词不能算“虚词后面粘数字”
        self.assertEqual(garble.points("use out31 and in17, on5 at3 by2 to4 per5 via6 over7 under8"), 0)
        self.assertGreaterEqual(garble.points("The4 these2 all2 each5"), garble.GARBLED_AT)       # 冠词、代词、量词才算

    def test_whitespace_alone_never_counts(self):
        # 制表符、行内空格串、三连空行只作旁证：对齐的表格里会有
        table = "Va   cr    eff\n250  6.75  51.5\n248  6.52  50.9\n247  6.87  51.0\n\n\nnext\n\t\t\tx\n"
        self.assertEqual(garble.points(table), 0)

    def test_watch_cuts_a_garbled_stream_early_and_never_cuts_a_normal_one(self):
        watch, cut_at = garble.Watch(), None
        text = "".join(GARBLED_A[i % len(GARBLED_A):i % len(GARBLED_A) + 3] for i in range(0, 9000, 3))
        try:
            for i in range(0, len(text), 3):
                watch.feed(text[i:i + 3])
        except garble.Garbled:
            cut_at = i + 3
        self.assertIsNotNone(cut_at)
        self.assertLessEqual(cut_at, 1200)                  # 乱码的速度约每秒 120 字：十秒之内断开

        watch = garble.Watch()
        normal = (GOOD_A + GOOD_SHORTHAND) * 25             # 两万六千字的正常推理：之后每 5000 字还要查一遍
        for i in range(0, len(normal), 3):
            watch.feed(normal[i:i + 3])
        self.assertGreater(len(normal), 20000)

    def test_check_looks_at_both_ends_of_a_finished_reply(self):
        garble.check(GOOD_A)                                # 正常：不抛
        with self.assertRaises(garble.Garbled):
            garble.check(GOOD_A * 60 + GARBLED_B)           # 结尾才乱
        with self.assertRaises(garble.Garbled):
            garble.check(GARBLED_A)                         # 开头就乱


class FakeStream:
    """一段流式回复：先按每帧 3 个字给出推理（reasoning），再给正文（content），最后 [DONE]。
    endless 时读完还继续出推理（模拟停不下来的流）；close() 之后再读会报错——真实连接也是这样。
    read_count 记已经读出的帧数。"""

    def __init__(self, reasoning="", content="", endless=False, delay=0.0):
        def frame(delta):
            return b"data: " + json.dumps({"choices": [{"delta": delta}]}).encode() + b"\n\n"

        self.frames = ([frame({"reasoning_content": piece}) for piece in chunks(reasoning)]
                       + [frame({"content": piece}) for piece in chunks(content)])
        if not endless:
            self.frames.append(b"data: [DONE]\n\n")
        self.endless, self.delay = endless, delay
        self.read_count, self.closed = 0, False

    def __iter__(self):
        return self

    def __next__(self):
        if self.closed:
            raise OSError("connection closed")
        time.sleep(self.delay)
        if self.frames:
            self.read_count += 1
            return self.frames.pop(0)
        if self.endless:
            return b"data: " + json.dumps({"choices": [{"delta": {"reasoning_content": " still thinking"}}]}).encode() + b"\n\n"
        raise StopIteration

    def read(self):
        raise AssertionError("流式回复不该整体读")

    def close(self):
        self.closed = True


def chunks(text, size=3):
    return [text[i:i + size] for i in range(0, len(text), size)]


class StreamGuardTests(unittest.TestCase):
    """流式读取时的三道保险（12-11）：乱码早停并换备用模型、总时长上限、等待进度回调。"""

    PRIMARY, BACKUP = "glm-5.4", "glm-5.3-flash"

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.log_path = self.folder / "runs" / "sim_t" / "llm" / "llm_log.jsonl"

    def make_advisor(self, **cfg):
        path = self.folder / "llm.json"
        path.write_text(json.dumps({"base_url": "http://x/v4", "api_key": "k", "model": self.PRIMARY, **cfg}),
                        encoding="utf-8")
        return LLMAdvisor(task_id="sim_t", run_root=self.folder / "runs", config_path=path)

    def install(self, advisor, streams):
        """streams: {模型: 响应对象}；同一模型可以给一个列表，按次序每次用一个。"""
        seen = []

        def fake_post(payload, timeout):
            seen.append(payload["model"])
            outcome = streams[payload["model"]]
            return outcome.pop(0) if isinstance(outcome, list) else outcome
        patcher = patch.object(advisor, "_post", side_effect=fake_post)
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen

    def ask_thinking(self, advisor, **kwargs):
        return advisor.ask("s", "u", thinking="enabled", effort="high", retries=1, tag="quota", **kwargs)

    def test_garbled_stream_is_cut_and_the_backup_model_answers(self):
        advisor = self.make_advisor()
        bad = FakeStream(reasoning="".join(GARBLED_A[i % len(GARBLED_A):i % len(GARBLED_A) + 3] for i in range(0, 30000, 3)),
                         content='{"ok": 1}')
        good = FakeStream(reasoning="Let me analyze the data carefully.", content='{"ok": 1}')
        seen = self.install(advisor, {self.PRIMARY: bad, self.BACKUP: good})
        result = self.ask_thinking(advisor)
        self.assertEqual(result["json"], {"ok": 1})
        self.assertEqual((result["meta"]["model"], result["meta"]["fell_back"]), (self.BACKUP, True))
        self.assertEqual(seen, [self.PRIMARY, self.BACKUP])   # 乱码不重试主模型，直接换
        self.assertLess(bad.read_count, 500)                 # 一万帧只读了几百帧就断了
        self.assertTrue(bad.closed)
        log = self.log_path.read_text(encoding="utf-8")
        self.assertIn("回复是乱码，已断开", log)
        self.assertIn("切换备用模型", log)
        self.assertEqual(log.count("回复是乱码"), 1)           # 不重复记一行总的失败
        self.assertIn("these2", log)                         # 原文开头留在日志里

    def test_garbled_reply_without_a_backup_model_gives_up(self):
        advisor = self.make_advisor(model=self.BACKUP)       # 主模型就是内置的备用模型：没有下一级
        bad = FakeStream(reasoning=GARBLED_B * 40, content='{"ok": 1}')
        seen = self.install(advisor, {self.BACKUP: bad})
        self.assertIsNone(self.ask_thinking(advisor))
        self.assertEqual(seen, [self.BACKUP])
        self.assertLess(bad.read_count, 500)
        log = self.log_path.read_text(encoding="utf-8")
        self.assertIn("无可用备用模型", log)
        self.assertEqual(log.count("回复是乱码"), 1)

    def test_a_normal_long_stream_is_read_to_the_end_by_the_primary(self):
        advisor = self.make_advisor()
        stream = FakeStream(reasoning=(GOOD_A + GOOD_SHORTHAND) * 25, content='{"ok": 1}')
        seen = self.install(advisor, {self.PRIMARY: stream, self.BACKUP: FakeStream(content='{"wrong": 1}')})
        result = self.ask_thinking(advisor)
        self.assertEqual(result["json"], {"ok": 1})
        self.assertEqual((seen, result["meta"]["fell_back"]), ([self.PRIMARY], False))
        self.assertIn(GOOD_A[:80], result["reasoning"])

    def test_a_garbled_non_stream_reply_switches_models_too(self):
        advisor = self.make_advisor()
        seen = self.install(advisor, {self.PRIMARY: fake_response(ok_payload(GARBLED_A)),
                                      self.BACKUP: fake_response(ok_payload('{"ok": 1}'))})
        result = advisor.ask("s", "u", tag="precheck")
        self.assertEqual((result["json"], seen), ({"ok": 1}, [self.PRIMARY, self.BACKUP]))

    def test_a_stream_that_never_stops_is_given_up_at_the_time_limit(self):
        advisor = self.make_advisor()
        endless = FakeStream(endless=True, delay=0.02)
        self.install(advisor, {self.PRIMARY: endless})
        started = time.monotonic()
        self.assertIsNone(self.ask_thinking(advisor, max_seconds=2))
        self.assertLess(time.monotonic() - started, 6)       # 以前要等满 65,536 个词元，30 分钟
        for _ in range(200):                                  # 掐连接在单独的线程里做：稍等它一下
            if endless.closed:
                break
            time.sleep(0.01)
        self.assertTrue(endless.closed)
        self.assertIn("总时长已到上限（2 秒）", self.log_path.read_text(encoding="utf-8"))

    def test_time_limit_can_be_set_in_the_config(self):
        self.assertEqual(self.make_advisor().max_seconds, 720)
        self.assertEqual(self.make_advisor(maxSeconds=180).max_seconds, 180)
        self.assertEqual(self.make_advisor(maxSeconds="soon").max_seconds, 720)

    def test_waiting_is_reported_while_the_model_thinks(self):
        advisor = self.make_advisor()
        endless = FakeStream(endless=True, delay=0.02)
        self.install(advisor, {self.PRIMARY: endless})
        reports = []
        with patch("engine.llm_advisor.WAIT_REPORT_EVERY", 0.3), patch("engine.llm_advisor.SUPERVISE_TICK", 0.1):
            self.assertIsNone(self.ask_thinking(advisor, max_seconds=2, on_wait=reports.append))
        self.assertGreaterEqual(len(reports), 3)
        self.assertEqual(reports, sorted(reports))           # 报的是已经等了的秒数，只增不减
        self.assertGreaterEqual(min(b - a for a, b in zip(reports, reports[1:])), 0.25)   # 间隔不短于设定值


if __name__ == "__main__":
    unittest.main()
