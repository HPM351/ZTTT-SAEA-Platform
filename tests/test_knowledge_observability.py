"""两个知识库的可观测性测试：分工、状态判定、LLM 自报与在场的比对。

分工（2026-11-24 定稿）：
- 规律库始终在场：不管开不开知识库，每次候选提示词都带规律卡，并记下带了哪几条
- 知识库按需检索：检索词由当前优化状态生成，用纯物理语言；记录检索词、命中、LLM 引用
测试全部用 mock，不依赖真实的知识库服务或 LLM。
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import kb_query, llm_hooks  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(kind="BO-COLD", search=4, confirmations=0):
    """两变量：a 升则功率升、定值指标也升；b 对两者影响小。"""
    return {
        "cstPath": "dummy.cst", "taskName": "kb test", "env": {"stableTime": 20},
        "paramsList": [params("a", 0, 5, 10), params("b", 0, 5, 10)],
        "targetsList": [
            {"name": "功率", "path": "p", "mode": "maximize"},
            {"name": "某指标", "path": "t", "mode": "target", "target_val": 10.0, "tolerance": 1.0,
             "extractMethod": "time_mean"},
        ],
        "algo": {"type": kind, "nPop": 1, "nGen": search, "bo": {"confirmationCount": confirmations}},
    }


TARGET = "某指标"          # 定值指标名；改名的用例通过 target 参数传入


def rec(x, power, value, feasible=False, phase="sensitivity", target=TARGET):
    return {"x": list(x), "phase": phase, "label": phase, "status": "ok",
            "metrics": {"功率": power, target: value}, "objective": power if feasible else None,
            "feasible": feasible, "constraints": {target: value, "功率": power}, "axis": None}


def search_state(policy, values, feasibles=None, target=TARGET):
    """构造停在搜索阶段的 state：初始点全不可行，再追加 values 指定的搜索点（定值指标的实测值）。

    记录字段与运行时 task_bo._record_attempt 写入的一致（含 index），定值指标的键名用 target。
    """
    state = policy.new_state()
    for p in policy.initial:
        policy.observe(state, p, {"功率": 1.0, target: 5.0}, 1)
    feasibles = feasibles or [False] * len(values)
    n = len(state["records"])
    for i, (v, f) in enumerate(zip(values, feasibles)):
        x = np.array(policy.anchor); x[1] = 0.5 + 0.05 * (i + 1)
        r = rec(x, 1.0, v, feasible=f, phase="search", target=target)
        r["index"] = n + i + 1
        state["records"].append(r)
    return state


class FakeAdvisor:
    def __init__(self, payload):
        self.payload, self.prompts = payload, []

    def ask(self, system, user, **kwargs):
        self.prompts.append(user)
        return {"text": "json", "json": self.payload, "meta": {}}


HITS = [{"source": "磁控管设计手册", "chapter": "第四章 谐振系统的设计计算", "page": 94,
         "content": "谐振腔的数目、形状及尺寸决定了磁控管的波长", "score": 0.64},
        {"source": "磁控管设计手册", "chapter": "第二章 基本工作原理", "page": 50,
         "content": "同步层与轮辐", "score": 0.57}]


class DiagnoseTests(unittest.TestCase):
    """状态判定：只认 mode 与实测值，用最新的点，过冲后立刻识别。"""

    def _diag(self, values, feasibles=None):
        p = ColdBO(config())
        return kb_query.diagnose(p, search_state(p, values, feasibles)["records"])

    def test_below_target(self):
        d = self._diag([5.0, 5.5, 6.0])
        self.assertEqual(d["state"], "no_feasible_band_below")

    def test_overshoot_recognized_immediately(self):
        """前两点偏低、最新一点过冲 → 必须判成偏高，不能被旧点稀释。"""
        d = self._diag([5.0, 5.5, 14.0])
        self.assertEqual(d["state"], "no_feasible_band_above")
        self.assertIn("过冲", d["why"])

    def test_in_band_but_no_feasible(self):
        d = self._diag([10.0, 10.2, 9.8])
        self.assertEqual(d["state"], "no_feasible_other")

    def test_feasible_improving(self):
        d = self._diag([10.0, 10.1], feasibles=[True, True])
        self.assertEqual(d["state"], "feasible_improving")

    def test_query_has_no_variable_names_or_optimization_terms(self):
        """检索词只用物理语言：含变量名或"可行点"这类术语会把语义检索带偏。"""
        p = ColdBO(config())
        q, _ = kb_query.build_query(p, search_state(p, [5.0])["records"])
        self.assertNotIn("a ", q)
        self.assertNotIn("可行", q)
        self.assertTrue(q.startswith("磁控管"))

    def test_not_hardcoded_to_frequency(self):
        """指标不叫频率、提取方法也不是频谱，只要是 mode=target 就同样判定方向。"""
        cfg = config()
        cfg["targetsList"][1] = {"name": "任意量", "path": "t", "mode": "target",
                                 "target_val": 100.0, "tolerance": 5.0, "extractMethod": "custom"}
        p = ColdBO(cfg)
        st = search_state(p, [80.0, 82.0, 84.0], target="任意量")
        d = kb_query.diagnose(p, st["records"])
        self.assertEqual(d["state"], "no_feasible_band_below")
        self.assertIn("任意量", d["why"])
        st = search_state(p, [115.0, 114.0, 113.0], target="任意量")
        self.assertEqual(kb_query.diagnose(p, st["records"])["state"], "no_feasible_band_above")


class ReconcileTests(unittest.TestCase):
    """LLM 自报的引用 vs 实际在场的，三种结果要分得清。"""

    def test_followed_hallucinated_unused(self):
        knowledge = {"laws": ["L001", "L003"], "enabled": False}
        llm_hooks._reconcile(knowledge, {"used_laws": ["L001", "L999"]})
        self.assertEqual(knowledge["laws_followed"], ["L001"])       # 在场且自报
        self.assertEqual(knowledge["laws_hallucinated"], ["L999"])   # 自报了但根本不在场
        self.assertEqual(knowledge["laws_unused"], ["L003"])         # 在场但没报

    def test_kb_reconcile_only_when_enabled(self):
        knowledge = {"laws": [], "enabled": True,
                     "hits": [{"id": "K1"}, {"id": "K2"}, {"id": "K3"}]}
        llm_hooks._reconcile(knowledge, {"used_laws": [], "used_kb": ["K2", "K7"]})
        self.assertEqual(knowledge["kb_used"], ["K2"])
        self.assertEqual(knowledge["kb_hallucinated"], ["K7"])
        self.assertEqual(knowledge["kb_unused"], ["K1", "K3"])

    def test_no_kb_fields_when_disabled(self):
        knowledge = {"laws": [], "enabled": False}
        llm_hooks._reconcile(knowledge, {"used_laws": [], "used_kb": ["K1"]})
        self.assertNotIn("kb_used", knowledge)

    def test_llm_omitting_fields_does_not_crash(self):
        knowledge = {"laws": ["L001"], "enabled": False}
        llm_hooks._reconcile(knowledge, {"candidates": []})
        self.assertEqual(knowledge["laws_unused"], ["L001"])


class RunCandidatesKnowledgeTests(unittest.TestCase):
    def _policy_state(self):
        p = ColdBO(config())
        return p, search_state(p, [5.0, 5.5])

    def test_laws_recorded_even_when_kb_disabled(self):
        """规律库始终在场：知识库关着时，知识块里也要有在场规律（本机库对不上这些变量，故为空列表），
        但字段必须存在、且不能有检索记录。"""
        p, state = self._policy_state()
        advisor = FakeAdvisor({"diagnosis": "d", "candidates": [{"directions": {"a": 0.5}, "magnitude": 0.4}]})
        with patch.object(llm_hooks, "_coupling_context", return_value=("ctx", ["L003", "L004"])):
            _, _, knowledge = llm_hooks.run_candidates(p, state, advisor, use_kb=False)
        self.assertEqual(knowledge["laws"], ["L003", "L004"])
        self.assertFalse(knowledge["enabled"])
        self.assertNotIn("query", knowledge)
        self.assertNotIn("hits", knowledge)
        self.assertNotIn("## 磁控管设计手册与论文知识", advisor.prompts[0])

    def test_kb_lookup_recorded_and_numbered(self):
        """知识库开着：检索词随状态、片段带编号进提示词、命中与引用都记进知识块。"""
        p, state = self._policy_state()
        advisor = FakeAdvisor({"diagnosis": "d", "candidates": [{"directions": {"a": 0.5}, "magnitude": 0.4}],
                               "used_laws": [], "used_kb": ["K1", "K9"]})
        with patch("engine.rag_local.search", return_value=HITS), \
             patch.object(llm_hooks, "_coupling_context", return_value=(None, [])):
            _, _, knowledge = llm_hooks.run_candidates(p, state, advisor, use_kb=True)
        self.assertTrue(knowledge["enabled"])
        self.assertEqual(knowledge["state"], "no_feasible_band_below")
        self.assertIn("query", knowledge)
        self.assertEqual([h["id"] for h in knowledge["hits"]], ["K1", "K2"])
        self.assertIn("[K1 磁控管设计手册|第四章 谐振系统", advisor.prompts[0])
        self.assertIn("## 磁控管设计手册与论文知识", advisor.prompts[0])
        self.assertEqual(knowledge["kb_used"], ["K1"])
        self.assertEqual(knowledge["kb_hallucinated"], ["K9"])

    def test_kb_failure_does_not_block_candidates(self):
        """知识库检索抛异常：候选照常生成，知识块记下检索失败。"""
        p, state = self._policy_state()
        advisor = FakeAdvisor({"diagnosis": "d", "candidates": [{"directions": {"a": 0.5}, "magnitude": 0.4}]})
        with patch("engine.rag_local.search", side_effect=RuntimeError("kb down")), \
             patch.object(llm_hooks, "_coupling_context", return_value=(None, [])):
            landed, diagnosis, knowledge = llm_hooks.run_candidates(p, state, advisor, use_kb=True)
        self.assertEqual(len(landed), 1)
        self.assertEqual(knowledge["error"], "检索失败")
        self.assertNotIn("## 磁控管设计手册与论文知识", advisor.prompts[0])

    def test_empty_hits_recorded(self):
        p, state = self._policy_state()
        advisor = FakeAdvisor({"diagnosis": "d", "candidates": []})
        with patch("engine.rag_local.search", return_value=[]), \
             patch.object(llm_hooks, "_coupling_context", return_value=(None, [])):
            _, _, knowledge = llm_hooks.run_candidates(p, state, advisor, use_kb=True)
        self.assertEqual(knowledge["hits"], [])
        self.assertEqual(knowledge["note"], "无命中")

    def test_prompt_asks_llm_to_report_usage(self):
        p, state = self._policy_state()
        advisor = FakeAdvisor({"diagnosis": "d", "candidates": []})
        with patch.object(llm_hooks, "_coupling_context", return_value=(None, [])):
            llm_hooks.run_candidates(p, state, advisor, use_kb=False)
        self.assertIn("used_laws", advisor.prompts[0])
        self.assertIn("used_kb", advisor.prompts[0])


class KnowledgeReachesRecordTest(unittest.TestCase):
    """知识块要能一路落到 summary.json 的 record 里（经 proposal -> observe）。"""

    def test_knowledge_field_survives_observe(self):
        p = ColdBO(config())
        state = search_state(p, [5.0])
        proposal = p.propose(state)
        proposal["knowledge"] = {"laws": ["L003"], "enabled": False, "state": "x"}
        p.observe(state, proposal, {"功率": 1.0, "某指标": 5.0}, 1)
        self.assertEqual(state["records"][-1]["knowledge"], {"laws": ["L003"], "enabled": False, "state": "x"})
        # 必须可 JSON 序列化（checkpoint 会整体存库）
        import json
        json.dumps(state["records"][-1]["knowledge"], ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()


class StatusBriefTests(unittest.TestCase):
    """提示词里的"当前状态"说明：系统已算出的结论要直接告诉 LLM，并附上判断依据。"""

    def _policy_state(self, values, target=TARGET):
        p = ColdBO(config())
        return p, search_state(p, values, target=target)["records"]

    def test_below_target_says_raise(self):
        p, recs = self._policy_state([5.0, 5.5, 6.0])
        brief = llm_hooks._status_brief(p, recs)
        self.assertIn("低于目标带", brief)
        self.assertIn("需要升高", brief)
        # 附上依据：最近 4 个点的实测值（含最后一个敏感度点 5.0），能看到趋势
        self.assertIn("最近几个点的实测值: [5.0, 5.0, 5.5, 6.0]", brief)
        self.assertIn("[9, 11]", brief)                   # 和目标带

    def test_overshoot_says_lower(self):
        """过冲后必须明说"已高于上沿，需要降低"——这是窄框失败时 LLM 缺的那条信息。"""
        p, recs = self._policy_state([5.0, 5.5, 14.0])
        brief = llm_hooks._status_brief(p, recs)
        self.assertIn("已过冲", brief)
        self.assertIn("需要降低", brief)
        self.assertIn("14.0", brief)

    def test_no_brief_when_already_feasible(self):
        """已可行时没有"该往哪边走"的明确结论，不写状态说明。"""
        p, recs = self._policy_state([10.0, 10.1])
        for r in recs:
            if r.get("phase") == "search":
                r["feasible"] = True
        self.assertIsNone(llm_hooks._status_brief(p, recs))

    def test_brief_reaches_the_prompt(self):
        p, recs = self._policy_state([5.0, 5.5, 14.0])
        prompt = llm_hooks.candidate_prompt(p, recs, 0.35, False)
        self.assertIn("## 当前状态", prompt)
        self.assertIn("需要降低", prompt)

    def test_diagnose_failure_does_not_break_the_prompt(self):
        from unittest.mock import patch
        p, recs = self._policy_state([5.0, 5.5, 14.0])
        with patch("engine.kb_query.diagnose", side_effect=RuntimeError("boom")):
            self.assertIsNone(llm_hooks._status_brief(p, recs))
            prompt = llm_hooks.candidate_prompt(p, recs, 0.35, False)   # 提示词照常生成
        self.assertNotIn("## 当前状态", prompt)

    def test_not_hardcoded_to_frequency(self):
        cfg = config()
        cfg["targetsList"][1] = {"name": "任意量", "path": "t", "mode": "target",
                                 "target_val": 100.0, "tolerance": 5.0, "extractMethod": "custom"}
        p = ColdBO(cfg)
        recs = search_state(p, [115.0, 114.0, 113.0], target="任意量")["records"]
        brief = llm_hooks._status_brief(p, recs)
        self.assertIn("任意量", brief)
        self.assertIn("需要降低", brief)
