"""收尾复盘报告（12-10 修）：带工具的 agent 在复盘时读得到这次运行的状态；它没写出回复时走不带工具的复盘。

12-09 那次复盘的教训：run_agent 把策略对象和状态绑成了空的，模型查状态只得到一句点数、查灵敏度得到“没有活跃任务”，
反复重试到步数上限，执行器回了一句占位话，被当成正常回复写进了 review.json。
"""
import json
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import llm_hooks, optimization_agent, task_bo  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402


def params(name, low, base, high):
    return {"name": name, "min": low, "val": base, "max": high, "opt": True}


def config():
    return {
        "cstPath": "dummy.cst", "taskName": "Review Test", "env": {"stableTime": 20},
        "paramsList": [params("cathode_r", 8, 11, 14), params("Va", 390000, 450000, 610000)],
        "targetsList": [
            {"name": "功率 (GW)", "path": "power", "mode": "maximize",
             "constraints": {"enable": True, "min": 0.2}},
            {"name": "频率 (GHz)", "path": "sig", "mode": "target", "extractMethod": "time_fft",
             "target_val": 5.9, "tolerance": 0.08},
        ],
        "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 3,
                 "bo": {"confirmationCount": 0, "hybridRandom": 4, "jointPerturbation": False}},
    }


def finished_run(power=0.6):
    """跑完的一条假轨迹：开局 5 个点都没达标，搜索 3 步全部可行且一样好。"""
    policy = ColdBO(config())
    state = policy.new_state()
    for point in policy.initial:
        policy.observe(state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
    for _ in range(policy.search_calls):
        policy.observe(state, policy.propose(state), {"功率 (GW)": power, "频率 (GHz)": 5.9}, 1.0)
    return policy, state


def state_tools_graph(policy_text):
    """假的图：不调模型，直接把工具的返回当成回复。tools 留在 Graph.tools 上，调用结束后可以再问一次。"""
    tools, bind = optimization_agent._get_tools()

    class Graph:
        def invoke(self, messages, config):
            self.config = config
            return {"messages": [SimpleNamespace(content=policy_text(tools))]}

    Graph.tools = tools
    return Graph(), bind


PLAIN_REVIEW = (llm_hooks, "run_review")      # 不带工具的复盘；测试里替换它用 patch.object(*PLAIN_REVIEW, ...)


class ReviewAgentTests(unittest.TestCase):
    def test_review_tools_read_the_finished_task(self):
        policy, state = finished_run()
        graph, bind = state_tools_graph(lambda tools: tools[0].invoke({"query": "状态"}) + "\n" + tools[1].invoke({"query": "灵敏度"}))
        with patch.object(optimization_agent, "get_agent", return_value=(graph, bind)):
            result = optimization_agent.run_agent("sim_review_test", policy, state, "写复盘")
        best = policy.best(state["records"])
        reply = result["reply"]
        self.assertFalse(result.get("error"))
        self.assertIn(f"当前最优: #{best['index']} 目标={best['objective']:.4f}", reply)
        self.assertIn("最优点的参数: cathode_r", reply)          # 复盘要讲“在哪些参数方向上成功”，最优点和相对基准的变化都得有
        self.assertIn("最优相对基准的参数变化: ", reply)
        self.assertIn("基准点的各项指标: 功率 (GW) 0.1，频率 (GHz) 5.3", reply)
        self.assertIn("频率 (GHz) ∈ [5.82, 5.98]", reply)
        self.assertIn("灵敏度报告", reply)
        self.assertNotIn("没有活跃", reply)
        self.assertGreaterEqual(graph.config["recursion_limit"], 16)    # 原来的 10 只够 4 轮，12-09 那次复盘就是到上限时还没开始写
        self.assertIn("没有活跃", graph.tools[0].invoke({"query": "状态"}))   # 调用结束后上下文清掉，不留给下一次

    def test_state_tool_separates_the_closing_recomputation(self):
        """收尾的复算点不是搜索点：12-10 真模型那一遍把三个复算点读成了“搜失败的点”和“已经收敛”。"""
        cfg = config()
        cfg["algo"]["bo"]["confirmationCount"] = 1
        policy = ColdBO(cfg)
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        for _ in range(policy.search_calls):
            policy.observe(state, policy.propose(state), {"功率 (GW)": 0.6, "频率 (GHz)": 5.9}, 1.0)
        best = policy.best(state["records"])
        tools, bind = optimization_agent._get_tools()
        reset = bind(policy, state, "sim_review_test")
        self.addCleanup(reset)
        before = tools[0].invoke({"query": "状态"})
        self.assertIn("可行点: 3 个（开局和搜索共 8 点里）", before)
        self.assertNotIn("收尾复算", before)
        again = policy.propose(state)
        self.assertEqual((again["phase"], again["candidate_index"]), ("confirmation", best["index"]))
        policy.observe(state, again, {"功率 (GW)": 0.59, "频率 (GHz)": 5.9}, 1.0)
        after = tools[0].invoke({"query": "状态"})
        self.assertIn(f"可行点: 3 个（开局和搜索共 8 点里）", after)                # 复算点不计进可行点数
        self.assertIn(f"收尾复算（已有设计重新仿真，不是搜索点）: #9 最佳候选复算，对应第 {best['index']} 个点，可行", after)
        self.assertTrue(after.endswith("#9 [feasible] 目标=0.59 频率=5.900（收尾复算，不是搜索点）"), after)

    def test_sensitivity_tool_says_why_it_is_empty(self):
        """纯铺开、不带归档敏感度的运行算不出梯度是配置决定的；真模型那一遍把它写成了“这一轮最大的数据缺口”。"""
        policy, state = finished_run()
        tools, bind = optimization_agent._get_tools()
        reset = bind(policy, state, "sim_review_test")
        self.addCleanup(reset)
        text = tools[1].invoke({"query": "灵敏度"})
        self.assertIn("(灵敏度数据不足)", text)
        self.assertIn("原因：这次运行没有轴向扰动点、也没有归档的敏感度", text)
        self.assertIn("不是灵敏度模块出了故障", text)
        policy.archived_slopes = {"功率 (GW)": {"cathode_r": 0.3}}
        text = tools[1].invoke({"query": "灵敏度"})
        self.assertIn("功率 (GW): cathode_r=", text)
        self.assertNotIn("原因", text)

    def test_metrics_text_lists_what_is_not_a_constraint(self):
        """效率的绝对值不是约束，以前没列给模型，真模型那一遍写成“没有绝对效率值、不能断言”。"""
        record = {"metrics": {"效率 (%)": 46.7479, "效率 (%)_fluc_rel": 0.005083, "功率 (GW)": 2.2218,
                              "功率 (GW)_fluc_rel": 0.005318, "功率 (GW)_fluc_abs": 0.011816}}
        self.assertEqual(optimization_agent._metrics_text(record),
                         "效率 (%) 46.7479，效率 (%)相对波动 0.005083，功率 (GW) 2.2218，"
                         "功率 (GW)相对波动 0.005318，功率 (GW)绝对波动 0.011816")
        self.assertEqual(optimization_agent._metrics_text({"metrics": {}}), "无")

    def test_out_of_steps_reply_counts_as_failure(self):
        policy, state = finished_run()
        for content in (optimization_agent.OUT_OF_STEPS, "  ", "", [{"type": "text", "text": ""}]):
            graph, bind = state_tools_graph(lambda tools, content=content: content)
            with patch.object(optimization_agent, "get_agent", return_value=(graph, bind)):
                result = optimization_agent.run_agent("sim_review_test", policy, state, "写复盘")
            self.assertTrue(result["error"], content)

    def test_block_content_keeps_the_text_parts(self):
        policy, state = finished_run()
        graph, bind = state_tools_graph(lambda tools: [{"type": "thinking", "text": "…"}, {"type": "text", "text": "复盘正文"}])
        with patch.object(optimization_agent, "get_agent", return_value=(graph, bind)):
            result = optimization_agent.run_agent("sim_review_test", policy, state, "写复盘")
        self.assertEqual((result["reply"], result.get("error")), ("复盘正文", None))

    def test_concurrent_reviews_keep_their_own_task(self):
        policy_a, state_a = finished_run(power=0.6)
        policy_b, state_b = finished_run(power=1.4)
        tools, bind = optimization_agent._get_tools()
        ready = threading.Barrier(2)

        class Graph:
            def invoke(self, messages, config):
                ready.wait(timeout=5)                 # 两个复盘同时在进行，各自的工具必须读到各自的任务
                return {"messages": [SimpleNamespace(content=tools[0].invoke({"query": "状态"}))]}

        with patch.object(optimization_agent, "get_agent", return_value=(Graph(), bind)):
            with ThreadPoolExecutor(2) as pool:
                first = pool.submit(optimization_agent.run_agent, "case-A", policy_a, state_a, "写复盘")
                second = pool.submit(optimization_agent.run_agent, "case-B", policy_b, state_b, "写复盘")
                self.assertIn("目标=0.6000", first.result()["reply"])
                self.assertIn("目标=1.4000", second.result()["reply"])


class ClosingReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.policy, self.state = finished_run()
        self.advisor = SimpleNamespace(available=True)
        self.sent = []

    def review(self, llm_cfg=None):
        task_bo.closing_review("sim_review_test", self.policy, self.state, self.advisor, llm_cfg or {"report": True},
                               self.folder, self.sent.append)

    def written(self):
        path = self.folder / "llm" / "review.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def test_agent_report_comes_from_the_tools_and_is_written(self):
        graph, bind = state_tools_graph(lambda tools: "复盘报告：" + tools[0].invoke({"query": "状态"}))
        with patch.object(optimization_agent, "get_agent", return_value=(graph, bind)), \
                patch.object(task_bo, "get_agent", return_value=(graph, bind)), \
                patch.object(task_bo.llm_store, "record_agent_turn") as record, \
                patch.object(*PLAIN_REVIEW, side_effect=AssertionError("agent 写出了报告就不该走兜底")):
            self.review()
        text = self.written()["agent_reply"]
        self.assertIn("当前最优: #6 目标=0.6000", text)
        record.assert_called_once()
        self.assertIn("AI 复盘报告已生成", self.sent[-1]["message"])

    def test_facts_reach_the_model_and_the_reply_is_checked_against_them(self):
        """发给模型的带着这次运行的事实清单（12-23）：回来的报告对着同一份事实核，对不上的写进 review.json。"""
        captured = {}

        class Graph:
            def invoke(self, messages, config):
                captured["prompt"] = str(messages["messages"][0][1])
                return {"messages": [SimpleNamespace(content="第 6 点的功率 (GW) 是 0.9 GW，它是最佳可行点。")]}

        graph, bind = Graph(), optimization_agent._get_tools()[1]
        with patch.object(optimization_agent, "get_agent", return_value=(graph, bind)), \
                patch.object(task_bo, "get_agent", return_value=(graph, bind)), \
                patch.object(task_bo.llm_store, "record_agent_turn") as record:
            self.review()
        prompt = captured["prompt"]
        self.assertIn("## 事实清单", prompt)
        self.assertIn("### 物理角色与参数", prompt)      # 角色和来源写在每一项后面，不靠参数名猜
        self.assertIn("来源 默认名（仅兼容旧配置）", prompt)
        self.assertIn("### 逐点实测判定", prompt)
        self.assertIn("### 单位口径", prompt)
        written = self.written()
        self.assertEqual([note["kind"] for note in written["facts_check"]], ["number"])
        self.assertIn("0.9", written["facts_check"][0]["text"])
        self.assertIn("对照事实清单核出 1 处", self.sent[-1]["message"])
        self.assertTrue(record.call_args.kwargs["extra"]["facts_check"])

    def test_unavailable_facts_keep_original_reply_on_both_paths(self):
        from engine import rag_local
        for agent in (True, False):
            reply = "原回复 #6 实测功率 0.6 GW" + str(agent)
            self.advisor.ask = lambda *args, **kwargs: {"json": {"summary": reply}}
            with self.subTest(agent=agent), \
                    patch.object(task_bo.review_facts, "bundle", side_effect=ValueError("清单失败")), \
                    patch.object(llm_hooks, "fact_bundle", side_effect=AssertionError("不能重复构造清单")), \
                    patch.object(task_bo.precheck, "staged_report", return_value=None), \
                    patch.object(task_bo, "get_agent", return_value=(object() if agent else None, None)), \
                    patch.object(task_bo, "run_agent", return_value={"reply": reply}), \
                    patch.object(rag_local, "search", return_value=[]), \
                    patch.object(task_bo.llm_store, "explain"), patch.object(task_bo.llm_store, "record_agent_turn"), \
                    patch.object(task_bo.logger, "exception"):
                self.review()
                written = self.written()
                self.assertIsNotNone(written)
                self.assertEqual(written["agent_reply" if agent else "summary"], reply)
                self.assertEqual(written["facts_check_status"], "unavailable")
                self.assertEqual(written["facts_check"][0]["kind"], "unavailable")
                self.assertIn("未核对", written["facts_check"][0]["text"])
                self.assertIn("未核对", self.sent[-1]["message"])

    def test_out_of_steps_falls_back_to_the_plain_review(self):
        reply = {"reply": optimization_agent.OUT_OF_STEPS, "actions": [], "messages": [], "error": True}
        plain = {"json": {"summary": "兜底报告"}, "meta": {}}
        with patch.object(task_bo, "get_agent", return_value=(object(), None)), \
                patch.object(task_bo, "run_agent", return_value=reply), \
                patch.object(*PLAIN_REVIEW, return_value=plain), \
                patch.object(task_bo.llm_store, "record_agent_turn") as record:
            self.review()
        self.assertEqual(self.written()["summary"], "兜底报告")
        self.assertIn("最佳可行点 #6（本次运行）", self.written()["facts_summary"])
        record.assert_not_called()
        self.assertIn("兜底报告", self.sent[-1]["message"])

    def test_agent_unavailable_uses_the_plain_review(self):
        plain = {"json": {"summary": "没装 LangGraph 时的报告"}, "meta": {}}
        with patch.object(task_bo, "get_agent", return_value=(None, None)), \
                patch.object(task_bo, "run_agent", side_effect=AssertionError("agent 不可用就不该调它")), \
                patch.object(*PLAIN_REVIEW, return_value=plain):
            self.review()
        self.assertEqual(self.written()["summary"], "没装 LangGraph 时的报告")
        self.assertIn("本次 8 条记录", self.written()["facts_summary"])

    def test_both_paths_failing_writes_nothing(self):
        with patch.object(task_bo, "get_agent", return_value=(object(), None)), \
                patch.object(task_bo, "run_agent", side_effect=RuntimeError("模型接口不通")), \
                patch.object(*PLAIN_REVIEW, side_effect=RuntimeError("也不通")):
            self.review()                              # 不抛出去：复盘失败不影响任务收尾
        self.assertIsNone(self.written())
        self.assertEqual(self.sent, [])

    def test_skipped_without_a_feasible_point_or_with_report_off(self):
        policy = ColdBO(config())
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"功率 (GW)": 0.0, "频率 (GHz)": 5.0}, 1.0)
        with patch.object(task_bo, "get_agent", side_effect=AssertionError("没有达标点就不该复盘")):
            task_bo.closing_review("sim_review_test", policy, state, self.advisor, {"report": True}, self.folder, self.sent.append)
            task_bo.closing_review("sim_review_test", self.policy, self.state, self.advisor, {"report": False}, self.folder, self.sent.append)
            task_bo.closing_review("sim_review_test", self.policy, self.state, SimpleNamespace(available=False),
                                   {"report": True}, self.folder, self.sent.append)
        self.assertIsNone(self.written())


if __name__ == "__main__":
    unittest.main()
