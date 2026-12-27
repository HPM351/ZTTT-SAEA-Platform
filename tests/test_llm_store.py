"""12-09 加的两样：开局建议点排在铺开点和联合扰动点之后的开关（默认关 = 老顺序），大模型每次调用入库。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from database import Base, Task
from engine import llm_hooks, llm_store, task_bo
from engine.bo_cold import ColdBO
from engine.llm_advisor import LLMAdvisor

JOINT = ["联合扰动 anode_cavity_r / slot_angle"] * 2 + ["联合扰动 cathode_r / Va"] * 2
DESIGN = {"anode_cavity_r": 27.0, "slot_angle": 9.0, "cathode_r": 11.5, "Va": 470000}


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(search=2, **switches):
    """四个变量正好凑出两对联合扰动（腔半径配缝角、阴极配电压），铺开 6 个点。"""
    return {
        "cstPath": "dummy.cst", "taskName": "Cold BO", "env": {"stableTime": 20},
        "paramsList": [params("anode_cavity_r", 25.5, 29.3, 32.5), params("slot_angle", 6, 8.5, 14),
                       params("cathode_r", 8, 11, 14), params("Va", 390000, 450000, 610000)],
        "targetsList": [
            {"name": "Eff", "path": "eff", "mode": "maximize"},
            {"name": "Freq", "path": "sig", "mode": "target", "extractMethod": "time_fft",
             "target_val": 5.8, "tolerance": 0.1},
        ],
        "algo": {"type": "BO-COLD", "nPop": 1, "nGen": search,
                 "bo": {"confirmationCount": 3, "band": {"enabled": False}, "lock": {"enabled": False},
                        "trust": {"challengers": False}, "hybridRandom": 6, **switches}},
    }


def late_policy(**switches):
    """任务运行器在第一次读开局点表之前把这两个属性设上（warmStart.afterSpread 开着时）。"""
    policy = ColdBO(config(**switches))
    policy.warm_last, policy.warm_reserve = True, 2
    return policy


def memory_db(test_case):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    test_case.addCleanup(engine.dispose)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


class OpeningOrderTests(unittest.TestCase):
    def test_default_order_is_unchanged(self):
        policy = ColdBO(config())
        policy.warm_points = [[0.2, 0.3, 0.4, 0.5], [0.6, 0.7, 0.8, 0.9]]
        self.assertEqual([p["label"] for p in policy.initial],
                         ["基准", "开局建议", "开局建议"] + ["铺开"] * 4 + JOINT)
        self.assertNotIn("warm_slot", policy.initial[1])
        self.assertEqual([policy.warm_pending(n) for n in range(0, 3)], [False, True, True])   # 基准点落地之后就问（老行为）

    def test_late_order_holds_the_last_spread_slots_until_the_llm_answers(self):
        policy = late_policy()
        labels = [p["label"] for p in policy.initial]
        self.assertEqual(labels, ["基准"] + ["铺开"] * 4 + JOINT + ["铺开"] * 2)          # 建议点到手之前，最后两个槽位放铺开点占位
        self.assertEqual(len(policy.initial), 11)                                           # 点数和默认顺序一样
        self.assertEqual([bool(p.get("warm_slot")) for p in policy.initial], [False] * 9 + [True, True])
        self.assertEqual([policy.warm_pending(n) for n in range(0, 12)], [False] * 9 + [True, True] + [False])
        before = [p["x"] for p in policy.initial]
        policy.warm_points = [[0.2, 0.3, 0.4, 0.5], [0.6, 0.7, 0.8, 0.9]]
        policy.rebuild_initial()
        self.assertEqual([p["label"] for p in policy.initial], ["基准"] + ["铺开"] * 4 + JOINT + ["开局建议"] * 2)
        self.assertEqual([p["x"] for p in policy.initial[:9]], before[:9])                 # 已经评估过的 9 个点原地不动
        self.assertEqual(len(policy.initial), 11)

    def test_late_designs_that_repeat_an_evaluated_point_give_the_slot_back_to_spread(self):
        policy = late_policy()
        placeholders = [list(p["x"]) for p in policy.initial[-2:]]
        policy.warm_points = [list(policy.initial[5]["x"]), list(policy.initial[1]["x"])]   # 一个和联合扰动点重复、一个和铺开点重复
        policy.rebuild_initial()
        tail = policy.initial[-2:]
        self.assertEqual([p["label"] for p in tail], ["铺开", "铺开"])
        self.assertEqual([p["x"] for p in tail], placeholders)                              # 换回这个槽位原来的铺开点
        self.assertTrue(all(p.get("warm_slot") for p in tail))

    def test_task_asks_the_llm_once_the_spread_and_joint_points_are_evaluated(self):
        session = memory_db(self)
        with session.begin() as db:
            db.add(Task(id="t", name="Cold BO", cst_path="dummy.cst", config_json="{}", status="running"))
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        policy = late_policy()
        state = policy.new_state()
        seen = []

        def deferred():
            seen.append([r["label"] for r in state["records"]])
            task_bo.apply_warm_points(policy, state, [[0.2, 0.3, 0.4, 0.5], [0.6, 0.7, 0.8, 0.9]])
        with patch.object(task_bo, "SessionLocal", session), patch.object(task_bo, "ARCHIVE_ROOT", Path(temp.name)):
            status = task_bo.execute_cold_bo("t", policy, state, lambda physical: {"Eff": 10.0, "Freq": 5.0},
                                             lambda payload: None, lambda: False, deferred_warm=deferred)
        self.assertEqual(status, "completed")
        self.assertEqual(seen, [["基准"] + ["铺开"] * 4 + JOINT])                           # 只问一次，问的时候已经评估了 9 个点
        self.assertEqual([r["label"] for r in state["records"][:11]],
                         ["基准"] + ["铺开"] * 4 + JOINT + ["开局建议"] * 2)
        self.assertEqual(len(state["records"]), len(policy.initial) + policy.search_calls)  # 没有可行点，没有复核点

    def test_late_warm_start_shows_every_evaluated_point_and_flags_dead_frequencies(self):
        policy = late_policy()
        state = policy.new_state()
        template = policy.initial[0]

        def record(index, x, **metrics):
            return {**template, "x": list(x), "index": index, "label": "铺开", "status": "infeasible",
                    "objective": metrics.get("Eff"), "constraints": {"Freq": metrics.get("Freq")},
                    "metrics": metrics, "feasible": False}
        state["records"] = [
            {**record(1, policy.anchor, Eff=40.0, Freq=5.3, Eff_fluc_rel=0.01), "label": "基准"},
            record(2, [0.2, 0.3, 0.4, 0.5], Eff=20.0, Freq=5.9),
            record(3, [0.6, 0.7, 0.8, 0.9], Eff=0.1, Freq=2.2),
            {**template, "x": [0.1, 0.1, 0.1, 0.1], "index": 4, "label": "铺开", "status": "solve_error", "objective": None,
             "constraints": {"Freq": None}, "metrics": {}, "feasible": False, "error": "solver died"},
        ]
        seen = {}

        def ask(system, prompt, **kwargs):
            seen["prompt"] = prompt
            return {"text": "{}", "json": {"designs": [{"params": DESIGN}]}}
        with patch.object(task_bo, "_persist_proposal", lambda *a, **k: None):
            task_bo.run_deferred_warm_start(policy, state, SimpleNamespace(ask=ask), {"count": 1}, "t", lambda payload: None)
        prompt = seen["prompt"]
        self.assertIn("开局已评估的点（本次优化的第 1–4 次仿真，计在本臂预算里）", prompt)
        self.assertIn("#1 基准点：", prompt)
        self.assertIn("#2 铺开：", prompt)
        self.assertIn("#3 铺开：未通过活点判据（主目标读数 0.1，需为正且不低于最大值的 5%）；频率读数 2.2 可能是噪声峰，不能当作工作频率", prompt)
        self.assertIn("#4 铺开：solve_error（记录有错误）", prompt)
        self.assertIn("\n9. ", prompt)                                    # 要求里多了“不要和已评估的点重复”
        self.assertNotIn("本轮目前只有这一条仿真记录", prompt)
        self.assertEqual(len(state["warm_points"]), 1)

    def test_excess_warm_proposals_cannot_move_executed_points(self):
        policy = late_policy()
        state = policy.new_state()
        prefix = list(policy.initial[:-2])
        state["records"] = list(prefix)
        task_bo.apply_warm_points(policy, state, [[a]*4 for a in (.11,.21,.31,.41,.51)])
        self.assertEqual(policy.initial[:-2], prefix)
        self.assertEqual(len(state["warm_points"]), 2)
        self.assertEqual([row["label"] for row in policy.initial[-2:]], ["开局建议", "开局建议"])

    def test_default_prompt_has_no_rule_nine(self):
        prompt = llm_hooks.warm_start_prompt(ColdBO(config()), {"count": 4})
        self.assertNotIn("\n9. ", prompt)
        self.assertIn("8. 除保险设计外", prompt)


class LlmCallStoreTests(unittest.TestCase):
    def setUp(self):
        self.session = memory_db(self)
        with self.session.begin() as db:
            db.add(Task(id="sim_x", name="x", cst_path="a.cst", config_json="{}", status="running"))
        patcher = patch.object(llm_store, "SessionLocal", self.session)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_record_and_explain(self):
        call_id = llm_store.record("sim_x", {"ts": 1.0, "tag": "quota", "model": "m", "latency_s": 2.5, "fell_back": False,
                                             "prompt": "p", "reasoning": "r", "response": "{}", "usage": {"total_tokens": 9}})
        llm_store.explain(call_id, 17, "采纳了改进候选", {"role": "improve"})
        row = llm_store.call(call_id)
        self.assertEqual((row["task_id"], row["prompt"], row["reasoning"], row["response"]), ("sim_x", "p", "r", "{}"))
        self.assertEqual((row["point_index"], row["explanation"], row["meta"]), (17, "采纳了改进候选", {"role": "improve"}))
        listing = llm_store.calls("sim_x")
        self.assertEqual([c["id"] for c in listing], [call_id])
        self.assertNotIn("prompt", listing[0])
        self.assertEqual((listing[0]["tokens"], listing[0]["has_prompt"], listing[0]["has_reasoning"]), (9, True, True))

    def test_only_real_tasks_are_recorded(self):
        self.assertIsNone(llm_store.record("sim_nope", {"tag": "quota"}))          # 测试里的假任务号不进库
        self.assertIsNotNone(llm_store.record("_precheck_abc", {"tag": "precheck"}))  # 体检那一次调用时任务还没建

    def test_advisor_logs_to_the_database_and_returns_the_row_id(self):
        class Resp:
            def read(self):
                return json.dumps({"choices": [{"message": {"content": '{"designs": []}'}}],
                                       "usage": {"total_tokens": 1}}).encode()
        with TemporaryDirectory() as folder:
            cfg = Path(folder) / "llm.json"
            cfg.write_text(json.dumps({"base_url": "http://x/v4", "api_key": "k", "model": "m"}), encoding="utf-8")
            advisor = LLMAdvisor(task_id="sim_x", run_root=Path(folder) / "runs", config_path=cfg)
            with patch.object(advisor, "_post", return_value=Resp()):
                result = advisor.ask("system text", "user text", tag="warm_start")
            with patch.object(advisor, "_post", side_effect=OSError("down")):
                self.assertIsNone(advisor.ask("system text", "user text", tag="quota", retries=0))
            lines = [json.loads(line) for line in (Path(folder) / "runs" / "sim_x" / "llm" / "llm_log.jsonl").read_text(
                encoding="utf-8").splitlines()]
        row = llm_store.call(result["meta"]["call_id"])
        self.assertEqual((row["tag"], row["system"], row["prompt"], row["response"]),
                         ("warm_start", "system text", "user text", '{"designs": []}'))
        calls = llm_store.calls("sim_x")
        self.assertEqual([c["tag"] for c in calls], ["quota", "warm_start"])      # 失败的那一次也记一行
        self.assertIn("down", calls[0]["error"])
        self.assertEqual([entry["tag"] for entry in lines], ["warm_start", "quota"])   # 任务归档里的那一份照旧
        self.assertEqual(lines[0]["system"], "system text")

    def test_agent_turn_is_one_row_with_every_message(self):
        messages = [
            SimpleNamespace(type="human", content="请复盘"),
            SimpleNamespace(type="ai", content="", tool_calls=[{"name": "get_task_state", "args": {"query": "状态"}}],
                            additional_kwargs={"reasoning_content": "先看状态"},
                            response_metadata={"token_usage": {"total_tokens": 50}}),
            SimpleNamespace(type="tool", content="状态：……", tool_calls=[], additional_kwargs={}, response_metadata={}),
            SimpleNamespace(type="ai", content="报告正文", tool_calls=[], additional_kwargs={}, response_metadata={}),
        ]
        row = llm_store.call(llm_store.record_agent_turn("sim_x", messages, [{"tool": "get_task_state", "args": {}}]))
        self.assertEqual((row["tag"], row["prompt"], row["reasoning"], row["response"]),
                         ("review_agent", "请复盘", "先看状态", "报告正文"))
        self.assertEqual([m["type"] for m in row["meta"]["messages"]], ["human", "ai", "tool", "ai"])
        self.assertIn("共 2 次模型调用，用了工具 get_task_state", row["explanation"])

    def test_warm_start_explanation_maps_each_design_to_its_point(self):
        good = {"params": DESIGN, "expected_freq": 5.75, "expected_eff": 30, "confidence": "medium", "reason": "腔缩小"}
        designs = [good, {**good, "params": {**DESIGN, "anode_cavity_r": 99.0}, "reason": "越界"}, good]
        policy = ColdBO(config())
        policy.warm_points = llm_hooks.parse_warm_designs(policy, {"designs": designs})
        text, point, meta = llm_hooks.warm_start_explanation(policy, {"designs": designs, "rationale": "先保险"}, policy.initial)
        self.assertEqual((point, [it["used"] for it in meta["designs"]]), (2, ["adopted", "dropped", "dropped"]))
        self.assertIn("模型给了 3 个设计，1 个排进开局，是第 2 个点", text)
        self.assertIn("设计 1：排进开局，是第 2 个点；预期频率 5.75、预期效率 30；把握 medium；理由：腔缩小", text)
        self.assertIn("设计 2：缺变量、非数值或越界，丢弃", text)
        self.assertIn("设计 3：和基准点或前面的设计重复，丢弃", text)
        self.assertIn("总体思路：先保险", text)
        # 排在最后时和已评估的点重复的设计：槽位换回铺开点
        late = late_policy()
        late.warm_points = [list(late.initial[1]["x"])]
        late.rebuild_initial()
        text, point, meta = llm_hooks.warm_start_explanation(late, {"designs": [{"params": dict(zip(late.names, [
            v for k, v in late.physical(late.initial[1]["x"]).items() if k in late.names]))}]}, late.initial)
        self.assertEqual((point, meta["designs"][0]["used"]), (None, "replaced"))
        self.assertIn("和已评估的点重复，这个槽位换回了铺开点", text)
        text, point, meta = llm_hooks.warm_start_explanation(late, {"designs": [], "error": "timeout"}, late.initial)
        self.assertIn("模型没有给出能用的设计，开局按纯铺开（timeout）", text)

    def test_quota_explanation(self):
        pick = {"role": "improve", "item": {"expected_freq": 5.79, "expected_eff": 41.0, "expected_power": 2.1,
                                            "confidence": "high", "reason": "靠近最优点"}}
        text, point, meta = llm_hooks.quota_explanation(
            None, {"ordinal": 3, "target_role": "improve", "diagnosis": "带内稳定", "index": 21}, pick, 3)
        self.assertEqual(point, 21)
        self.assertIn("第 3 个名额，执行“改进”那个候选。采纳了模型的“改进”候选，是第 21 个点；"
                      "预期频率 5.79、预期效率 41、预期功率 2.1；confidence high；理由：靠近最优点。它对当前状态的判断：带内稳定。", text)
        text, point, meta = llm_hooks.quota_explanation(
            None, {"target_role": "repair", "fallback": "候选全部落不了地或与已评估点重复，这一步退回采集函数选点"}, None, 1)
        self.assertIsNone(point)
        self.assertIn("还没有可行点，执行“修正”那个候选。没有采纳：候选全部落不了地或与已评估点重复，这一步退回采集函数选点。", text)
        self.assertNotIn("这一步退回采集函数选点，这一步", text)
        text, point, meta = llm_hooks.quota_explanation(None, {}, None, 2)      # 取舍规则也不知道：不编
        self.assertIn("第 2 个名额。没有采纳：模型没有给出可用的候选，这一步退回采集函数选点。", text)

    def test_warm_start_step_explains_itself_in_the_database(self):
        policy = ColdBO(config())
        state = policy.new_state()
        state["records"].append({**policy.initial[0], "index": 1, "objective": 40.0, "constraints": {"Freq": 5.3},
                                 "metrics": {"Eff": 40.0, "Freq": 5.3}, "feasible": False})
        call_id = llm_store.record("sim_x", {"ts": 1.0, "tag": "warm_start", "model": "m"})

        def ask(system, prompt, **kwargs):
            return {"text": "{}", "json": {"designs": [{"params": DESIGN, "reason": "缩小腔"}], "rationale": "保险"},
                    "meta": {"call_id": call_id, "model": "m"}}
        with patch.object(task_bo, "_persist_proposal", lambda *a, **k: None):
            task_bo.run_deferred_warm_start(policy, state, SimpleNamespace(ask=ask), {"count": 1}, "sim_x", lambda payload: None)
        row = llm_store.call(call_id)
        self.assertEqual(row["point_index"], 2)
        self.assertIn("模型给了 1 个设计，1 个排进开局，是第 2 个点", row["explanation"])
        self.assertEqual(row["meta"]["designs"][0]["reason"], "缩小腔")
        self.assertEqual(state["warm_start"]["designs"][0]["params"], DESIGN)      # 汇总文件里的格式不变

    def test_quota_step_explains_itself_in_the_database(self):
        policy = ColdBO(config(search=5, physics={"quota": {"count": 1, "every": 1}}))
        state = policy.new_state()
        while len(state["records"]) < len(policy.initial):                        # 开局的点都评估完，下一步是第 1 个搜索步
            policy.observe(state, policy.propose(state), {"Eff": 10.0, "Freq": 5.0}, 1)
        call_id = llm_store.record("sim_x", {"ts": 1.0, "tag": "quota", "model": "m"})

        def ask(system, prompt, **kwargs):
            return {"json": {"candidates": [{"role": "repair", "params": DESIGN, "expected_freq": 5.8, "reason": "修频率"}]},
                    "meta": {"call_id": call_id, "model": "m"}}
        forced, entry = task_bo.quota_proposal(policy, state, SimpleNamespace(available=True, ask=ask), {"count": 3})
        self.assertIsNotNone(forced)
        self.assertNotIn("call_id", entry)                                         # 任务记录（quota_log）的格式不变
        self.assertIsNone(llm_store.call(call_id)["point_index"])
        expected = len(state["records"]) + 1
        with patch.object(task_bo, "SessionLocal", self.session):
            task_bo.execute_cold_bo("sim_x", policy, state, lambda params: {"Eff":10., "Freq":5.},
                                     lambda payload: None, lambda: len(state["records"]) >= expected,
                                     advisor=SimpleNamespace(available=True, ask=ask), inrun_cfg={"count":3})
        row = llm_store.call(call_id)
        self.assertEqual(row["point_index"], expected)
        self.assertEqual(row["meta"]["adoption"], "completed")
        self.assertIn("采纳了模型的“修正”候选", row["explanation"])
        self.assertEqual(row["meta"]["picked_role"], "repair")

    def test_stop_while_waiting_for_quota_does_not_bind_a_point(self):
        policy = ColdBO(config(search=5, physics={"quota": {"count": 1, "every": 1}}))
        state = policy.new_state()
        while len(state["records"]) < len(policy.initial):
            policy.observe(state, policy.propose(state), {"Eff": 10.0, "Freq": 5.0}, 1)
        call_id = llm_store.record("sim_x", {"ts": 1.0, "tag": "quota"})
        stopped = []
        def ask(*args, **kwargs):
            stopped.append(True)
            return {"json":{"candidates":[{"role":"repair", "params":DESIGN}]}, "meta":{"call_id":call_id}}
        result = task_bo.execute_cold_bo("sim_x", policy, state, lambda p:self.fail("不应求解"),
                    lambda p:None, lambda:bool(stopped), advisor=SimpleNamespace(available=True,ask=ask), inrun_cfg={})
        self.assertEqual(result, "stopped")
        row = llm_store.call(call_id)
        self.assertIsNone(row["point_index"])
        self.assertEqual(row["meta"]["adoption"], "not_submitted")
        self.assertFalse(state.get("quota_log"))

    def test_quota_fallback_is_explained_too(self):
        policy = ColdBO(config(search=5, physics={"quota": {"count": 1, "every": 1}}))
        state = policy.new_state()
        while len(state["records"]) < len(policy.initial):
            policy.observe(state, policy.propose(state), {"Eff": 10.0, "Freq": 5.0}, 1)
        call_id = llm_store.record("sim_x", {"ts": 1.0, "tag": "quota"})
        advisor = SimpleNamespace(available=True, ask=lambda system, prompt, **kw: {"json": {"candidates": []},
                                                                                    "meta": {"call_id": call_id}})
        forced, entry = task_bo.quota_proposal(policy, state, advisor, {"count": 3})
        self.assertIsNone(forced)
        self.assertNotIn("call_id", entry)
        with patch.object(policy, "propose", return_value=None):
            task_bo.execute_cold_bo("sim_x", policy, state, None, lambda payload:None, lambda:False,
                                     advisor=advisor, inrun_cfg={"count":3})
        row = llm_store.call(call_id)
        self.assertIsNone(row["point_index"])
        self.assertIn("还没有可行点，执行“修正”那个候选。没有采纳：候选全部落不了地或与已评估点重复，这一步退回采集函数选点。",
                      row["explanation"])

    def test_import_archives_reads_old_logs_once(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / "runs"
        log = root / "sim_x" / "llm"
        log.mkdir(parents=True)
        (log / "llm_log.jsonl").write_text("\n".join([
            json.dumps({"ts": 1, "tag": "warm_start", "model": "m", "prompt": "p",
                        "response": json.dumps({"designs": [{"params": DESIGN, "reason": "r"}], "rationale": "a"})}),
            "{not finished yet"]), encoding="utf-8")                             # 任务的最后一行可能没写完
        (root / "sim_x" / "summary.json").write_text(json.dumps({"records": []}), encoding="utf-8")
        (root / "_precheck_abc" / "llm").mkdir(parents=True)                     # 体检的暂存目录不导
        (root / "_precheck_abc" / "llm" / "llm_log.jsonl").write_text("{}", encoding="utf-8")
        self.assertEqual(llm_store.import_archives(root), {"sim_x": 1})
        self.assertEqual(llm_store.import_archives(root), {})                    # 导过就不再导
        row = llm_store.calls("sim_x")[0]
        self.assertTrue(row["imported"])
        self.assertIn("开局设计（导入的旧记录）：模型给了 1 个设计", row["explanation"])
        self.assertEqual(llm_store.call(row["id"])["prompt"], "p")

    def test_llm_call_endpoints(self):
        client = TestClient(main.app)
        self.addCleanup(client.close)
        call_id = llm_store.record("sim_x", {"ts": 1.0, "tag": "warm_start", "model": "m", "prompt": "p" * 10, "response": "{}"})
        listing = client.get("/api/llm_calls/sim_x").json()
        self.assertEqual([c["id"] for c in listing["calls"]], [call_id])
        self.assertNotIn("prompt", listing["calls"][0])
        self.assertTrue(listing["calls"][0]["has_prompt"])
        self.assertEqual(client.get(f"/api/llm_calls/sim_x/{call_id}").json()["prompt"], "p" * 10)
        self.assertEqual(client.get(f"/api/llm_calls/sim_other/{call_id}").status_code, 404)   # 不能拿别的任务的编号取
        self.assertEqual(client.get("/api/llm_calls/bad%20id").status_code, 404)
        self.assertEqual(client.get("/api/llm_calls/no_such_task").json()["calls"], [])


if __name__ == "__main__":
    unittest.main()
