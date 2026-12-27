"""收尾复盘的事实输入与复核（12-23）。

复盘只出报告：提示词里的数值和事后核对用的是同一份事实，全部来自确定性评价与逐点记录。
每一项带出处（本次仿真 / 历史复验 / 历史重判 / 选点时的预测 / 手动指定 / 管型描述 / 配置），
读不出来的写“没读到”，不补零、不按名字猜。离线替身：假模型回复、非标准参数名、上下限与单位、
同值边界、无可行、求解失败、复验点、缺读数和调用失败都在这里造。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine import review_facts  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402


def params(name, low, base, high, opt=True):
    return {"name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(*, roles=None, cavities=10, custom=None, search=2, confirmations=0, spread=3):
    return {
        "cstPath": "dummy.cst", "taskName": "Facts Test", "env": {"stableTime": 20},
        "paramsList": [params("cathode_r", 8, 11, 14), params("Va", 390000, 450000, 610000),
                       params("Bz", 0.3, 0.42, 0.55, opt=False)],
        "targetsList": [
            {"name": "功率 (GW)", "path": "power", "mode": "maximize", "outputUnit": "GW",
             "constraints": {"enable": True, "min": 0.2}},
            {"name": "频率 (GHz)", "path": "sig", "mode": "target", "extractMethod": "time_fft",
             "target_val": 5.9, "tolerance": 0.08, "outputUnit": "GHz"},
        ],
        "algo": {"type": "BO-COLD", "nGen": search, "nPop": 1,
                 "bo": {"confirmationCount": confirmations, "hybridRandom": spread, "jointPerturbation": False,
                        **({"roles": roles} if roles is not None else {}),
                        **({"cavities": cavities} if cavities is not None else {}),
                        **({"customRoles": custom} if custom is not None else {})}},
    }


MANUAL_ROLES = {"voltage": "Va", "cathode_radius": "cathode_r", "magnetic_field": "Bz"}
PRECHECK = {"roles": [{"role": "voltage", "label": "电压", "name": "Va", "source": "手动指定"},
                      {"role": "cathode_radius", "label": "阴极半径", "name": "cathode_r", "source": "管型描述"},
                      {"role": "magnetic_field", "label": "轴向磁场", "name": "Bz", "source": "手动指定"}]}


def run(policy, reads):
    """按给定的读数逐点跑完：reads 是 [(x 索引, 原始读数)]，顺序就是评估顺序。"""
    state = policy.new_state()
    for x, raw in reads:
        policy.observe(state, policy._point(x, "search", "测试点"), raw, 1.0)
    return state


class RoleAndParameterFactsTests(unittest.TestCase):
    """参数角色、来源和单位：手册与工程里怎么说的就怎么写，没认出来的不猜。"""

    def test_roles_carry_their_parameter_and_where_the_binding_came_from(self):
        policy = ColdBO(config(roles=MANUAL_ROLES))
        bundle = review_facts.bundle(policy, policy.new_state(), precheck=PRECHECK)
        rows = {row["role"]: row for row in bundle["roles"]}
        self.assertEqual((rows["voltage"]["name"], rows["voltage"]["source"]), ("Va", "手动指定"))
        self.assertEqual((rows["cathode_radius"]["name"], rows["cathode_radius"]["source"]), ("cathode_r", "管型描述"))
        self.assertEqual(rows["voltage"]["kind"], "优化变量")
        self.assertEqual(rows["magnetic_field"]["kind"], "固定参数")
        # 本工程没有这个参数：写明没对应上，不拿旧模板的名字顶替
        self.assertIsNone(rows["anode_inner_radius"]["name"])
        self.assertTrue(rows["anode_inner_radius"]["reason"])
        text = review_facts.facts_text(bundle)
        self.assertIn("电压 → Va（优化变量 390000–610000 V，基准 450000；来源 手动指定）", text)
        self.assertIn("轴向磁场 → Bz（固定参数 0.42 T；来源 手动指定）", text)
        self.assertIn("阳极内半径：没有对应到本工程的参数", text)

    def test_source_is_said_to_be_unrecorded_when_no_precheck_ran(self):
        policy = ColdBO(config(roles=MANUAL_ROLES))
        bundle = review_facts.bundle(policy, policy.new_state())
        rows = {row["role"]: row for row in bundle["roles"]}
        self.assertEqual(rows["voltage"]["name"], "Va")
        self.assertIn("未留档", rows["voltage"]["source"])
        self.assertIn("角色的来源没有留档", "\n".join(bundle["gaps"]))
        # 腔数是用户手填的，来源写在策略对象上
        self.assertEqual(bundle["cavities"], {"value": 10, "source": "手填"})
        text = review_facts.facts_text(bundle)
        self.assertIn("腔数 N = 10（手填）", text)

    def test_user_supplied_roles_and_unit_conflicts_are_passed_on(self):
        policy = ColdBO(config(roles=MANUAL_ROLES, custom=[
            {"name": "阴极发射面", "param": "cathode_r", "note": "用户说的：这就是发射面半径"},
            {"name": "别的水管参数", "param": "missing", "note": "参数表里没有，不收"}]))
        policy.unit_conflict = "工程单位与物理角色冲突：geometry 为 cm，公式要求 mm"
        bundle = review_facts.bundle(policy, policy.new_state(), precheck=PRECHECK)
        self.assertEqual(bundle["custom_roles"], [["阴极发射面", "cathode_r", "用户说的：这就是发射面半径"]])
        self.assertEqual(bundle["custom_roles_dropped"], ["别的水管参数（missing）"])
        self.assertIn(bundle["unit_conflict"], "\n".join(bundle["unit_notes"]))
        self.assertEqual(bundle["units"]["required"], {"阴极半径": "mm", "电压": "V", "轴向磁场": "T"})
        text = review_facts.facts_text(bundle)
        self.assertIn("用户补充的角色", text)
        self.assertIn("不在参数表里，没有收", text)
        self.assertIn("工程单位与物理角色冲突", text)
        self.assertIn("阴极半径 mm、电压 V、轴向磁场 T", text)

    def test_units_of_every_reading_are_named_so_numbers_are_not_guessed(self):
        policy = ColdBO(config(roles=MANUAL_ROLES))
        bundle = review_facts.bundle(policy, policy.new_state(), precheck=PRECHECK)
        self.assertEqual(bundle["objective"], {"metric": "功率 (GW)", "direction": "最大化", "unit": "GW"})
        self.assertEqual([c["metric"] for c in bundle["constraints"]], ["功率 (GW)", "频率 (GHz)"])
        self.assertEqual(bundle["constraints"][1]["low"], 5.82)
        self.assertEqual(bundle["constraints"][1]["high"], 5.98)
        self.assertEqual(bundle["constraints"][0]["low"], 0.2)
        self.assertIsNone(bundle["constraints"][0]["high"])
        text = review_facts.facts_text(bundle)
        self.assertIn("主目标：最大化 功率 (GW)，任务读数单位 GW", text)
        self.assertIn("频率 (GHz) ∈ [5.82, 5.98]（任务读数单位 GHz）", text)


class PointFactsTests(unittest.TestCase):
    """逐点实测判定、异常、出处与预测：一条一条对着引擎的判定写，缺的写缺。"""

    def setUp(self):
        self.policy = ColdBO(config(roles=MANUAL_ROLES, spread=2, search=2))

    def test_each_reading_is_judged_against_its_own_constraint(self):
        state = self.policy.new_state()
        self.policy.observe(state, self.policy.initial[0], {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        point = review_facts.bundle(self.policy, state)["points"][0]
        self.assertEqual((point["phase_label"], point["label"], point["status_label"]), ("基准", "基准", "未达标"))
        self.assertFalse(point["feasible"])
        by_metric = {v["metric"]: v for v in point["verdicts"]}
        self.assertEqual((by_metric["功率 (GW)"]["value"], by_metric["功率 (GW)"]["verdict"]), (0.1, "超限"))
        self.assertEqual(by_metric["功率 (GW)"]["reason"], "越过下限 0.1")
        self.assertEqual(by_metric["频率 (GHz)"]["reason"], "越过下限 0.52")

    def test_a_reading_on_the_boundary_counts_as_meeting_it(self):
        state = self.policy.new_state()
        self.policy.observe(state, self.policy.initial[0], {"功率 (GW)": 0.2, "频率 (GHz)": 5.9}, 1.0)
        point = review_facts.bundle(self.policy, state)["points"][0]
        by_metric = {v["metric"]: v for v in point["verdicts"]}
        self.assertEqual(by_metric["功率 (GW)"]["verdict"], "达标")
        self.assertIn("正好在边界上", by_metric["功率 (GW)"]["reason"])

    def test_a_missing_reading_is_not_reported_as_a_violation(self):
        state = self.policy.new_state()
        self.policy.observe(state, self.policy.initial[0], {"功率 (GW)": 0.5}, 1.0)
        point = review_facts.bundle(self.policy, state)["points"][0]
        by_metric = {v["metric"]: v for v in point["verdicts"]}
        self.assertEqual((point["status"], point["status_label"], point["feasible"]), ("unavailable", "指标缺失", False))
        self.assertEqual(by_metric["功率 (GW)"]["verdict"], "达标")            # 这一项确实达标
        self.assertEqual(by_metric["频率 (GHz)"]["verdict"], "缺读数")          # 缺的是频率，不是不达标
        self.assertIn("频率 (GHz) — 缺读数", review_facts.facts_text(review_facts.bundle(self.policy, state)))

    def test_a_failed_solve_is_reported_as_an_anomaly(self):
        state = self.policy.new_state()
        self.policy.observe(state, self.policy.initial[0], {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        self.policy.observe(state, {"x": self.policy.initial[1]["x"], "phase": "sensitivity", "label": "铺开"},
                            {"error": "PIC 求解未完成"}, 1.0)
        bundle = review_facts.bundle(self.policy, state)
        self.assertEqual(bundle["counts"]["errors"], 1)
        point = bundle["points"][1]
        self.assertEqual((point["status_label"], point["feasible"], point["error"]), ("求解失败", False, "PIC 求解未完成"))
        self.assertIn("求解异常：PIC 求解未完成", review_facts.facts_text(bundle))

    def test_predictions_are_kept_apart_from_the_observations(self):
        state = self.policy.new_state()
        for point in self.policy.initial:
            self.policy.observe(state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        proposal = self.policy.propose(state)
        self.policy.observe(state, proposal, {"功率 (GW)": 0.6, "频率 (GHz)": 5.9}, 1.0)
        bundle = review_facts.bundle(self.policy, state)
        searched = [p for p in bundle["points"] if p["phase"] == "search"][0]
        self.assertEqual(searched["objective"], 0.6)                       # 观测
        self.assertIsNotNone(searched["prediction"]["objective"])           # 选点时的预测
        self.assertTrue(searched["prediction"]["models"])
        text = review_facts.facts_text(bundle)
        self.assertIn("选点时的预测（不是观测）", text)

    def test_replayed_history_points_are_labelled_and_do_not_count_as_this_run(self):
        seen = {tuple(point["x"]) for point in self.policy.initial}
        far = next(v for v in ([0.25, 0.75], [0.75, 0.25], [0.1, 0.9], [0.9, 0.1]) if tuple(v) not in seen)
        self.policy.adopt_reuse({
            "enabled": True, "reason": None, "tasks": [{"task": "sim_old", "points": 3, "reused": True}],
            "candidates": [{"x": far, "source": "sim_old", "source_index": 2,
                            "metrics": {}, "constraints": {}, "objective": 0.3, "feasible": True,
                            "status": "feasible", "waveform": False}],
            "verify": [{"x": far, "source": "sim_old", "source_index": 2}],
            "excluded": [{"cause": "units", "reason": "指标口径不同：源任务的效率单位是 %"}],
            "budget": {"verify": 1, "verify_used": 1, "total": 6}})
        state = self.policy.new_state()
        self.policy.observe(state, {"x": far, "phase": "reuse", "label": "历史复验",
                                    "origin": "reuse", "source": "sim_old", "source_index": 2},
                            {"功率 (GW)": 0.6, "频率 (GHz)": 5.9}, 1.0)
        bundle = review_facts.bundle(self.policy, state)
        self.assertEqual((bundle["counts"]["total"], bundle["counts"]["own"], bundle["counts"]["reused"]), (1, 0, 1))
        self.assertEqual(bundle["points"][0]["origin_label"], "本次真实仿真的历史复验点")
        self.assertEqual(bundle["reuse"]["reused_points"], 1)
        self.assertEqual(bundle["reuse"]["tasks"], ["sim_old"])
        self.assertEqual(bundle["reuse"]["budget"]["verify_used"], 1)
        text = review_facts.facts_text(bundle)
        self.assertIn("历史复验 1 条", text)
        self.assertIn("重判不占预算，复验点占", text)
        self.assertIn("指标口径不同", text)


class BestAndChangeFactsTests(unittest.TestCase):
    """可行点、最佳点和真实变化：没有可行点时就说没有，不替模型编一个。"""

    def test_the_best_point_and_its_real_change_from_the_baseline(self):
        policy = ColdBO(config(roles=MANUAL_ROLES, spread=1, search=1))
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        policy.observe(state, policy.propose(state), {"功率 (GW)": 0.6, "频率 (GHz)": 5.9}, 1.0)
        bundle = review_facts.bundle(policy, state)
        best, baseline = bundle["best"], bundle["baseline"]
        self.assertEqual(best["index"], 3)
        self.assertEqual(best["objective"], 0.6)
        self.assertEqual(baseline["index"], 1)
        self.assertEqual(len(bundle["changes"]), 2)
        self.assertEqual({c["name"] for c in bundle["changes"]}, set(policy.names))
        self.assertTrue(all(c["from"] != c["to"] or c["delta"] == 0 for c in bundle["changes"]))
        text = review_facts.facts_text(bundle)
        self.assertIn("最佳可行点 #3", text)
        self.assertIn("最优相对基准的参数变化：", text)

    def test_without_a_feasible_point_the_facts_say_so(self):
        policy = ColdBO(config(roles=MANUAL_ROLES, spread=1, search=1))
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        policy.observe(state, policy.propose(state), {"功率 (GW)": 0.15, "频率 (GHz)": 5.4}, 1.0)
        bundle = review_facts.bundle(policy, state)
        self.assertIsNone(bundle["best"])
        self.assertEqual(bundle["changes"], [])
        self.assertIn("还没有满足全部约束的可行点，不要宣称提升或最优", review_facts.facts_text(bundle))

    def test_phase_and_status_wording_matches_the_task_records(self):
        from engine import task_bo
        self.assertEqual(review_facts.PHASE_LABELS, task_bo.PHASES)
        self.assertEqual(review_facts.STATUS_LABELS, task_bo.STATUSES)


class ReplyCheckTests(unittest.TestCase):
    """模型的复盘对着事实核一遍：对不上的地方逐条写出来，不改写它的文字。"""

    def setUp(self):
        self.policy = ColdBO(config(roles=MANUAL_ROLES, spread=1, search=1))
        self.state = self.policy.new_state()
        for point in self.policy.initial:                     # #1 基准、#2 铺开：都不达标
            self.policy.observe(self.state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        self.policy.observe(self.state, self.policy.propose(self.state),      # #3 达标
                            {"功率 (GW)": 0.6, "频率 (GHz)": 5.9}, 1.0)
        self.facts = review_facts.bundle(self.policy, self.state)

    def kinds(self, notes):
        return [note["kind"] for note in notes]

    def test_a_point_called_feasible_that_the_engine_did_not_call_feasible(self):
        notes = review_facts.check(self.facts, "第 2 点达标，功率读数 0.1 GW。")
        self.assertEqual(self.kinds(notes), ["verdict"])
        self.assertIn("第 2 点被说成达标，实测是未达标", notes[0]["text"])
        self.assertIn("频率 (GHz) 越过下限 0.52", notes[0]["text"])
        # 同一句里说它不可行，就不算错
        self.assertEqual(review_facts.check(self.facts, "第 2 点不可行，第 3 点达标。"), [])

    def test_the_optimum_is_only_accepted_where_the_engine_found_one(self):
        notes = review_facts.check(self.facts, "最佳可行点是第 2 点，功率 0.1 GW。")
        self.assertEqual(self.kinds(notes), ["best", "verdict"])
        self.assertIn("第 3 点（主目标 0.6）", notes[0]["text"])
        self.assertEqual(review_facts.check(self.facts, "本次最佳可行点是第 3 点，功率 0.6 GW。"), [])

    def test_a_fabricated_optimum_when_nothing_is_feasible(self):
        policy = ColdBO(config(roles=MANUAL_ROLES, spread=1, search=1))
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        facts = review_facts.bundle(policy, state)
        notes = review_facts.check(facts, "最优点的第 2 点把功率提到了 0.1 GW。")
        self.assertIn("best", self.kinds(notes))
        self.assertIn("没有满足全部约束的可行点", notes[0]["text"])

    def test_unknown_parameter_names_and_swapped_roles_are_flagged(self):
        notes = review_facts.check(self.facts, "把 r_cathode 调大一点，电压 cathode_r 也往上调。")
        self.assertIn("name", self.kinds(notes))
        self.assertIn("r_cathode", " ".join(n["text"] for n in notes))
        self.assertIn("电压对应的是 Va", " ".join(n["text"] for n in notes))
        self.assertEqual(review_facts.check(self.facts, "把 cathode_r 从 11 调到 13，电压 Va 保持 450000。"), [])

    def test_a_mechanism_without_evidence_is_marked_as_an_inference(self):
        notes = review_facts.check(self.facts, "机理：观察到模式竞争与电子群聚，起振发生在稳态段之前。")
        self.assertIn("mechanism", self.kinds(notes))
        text = " ".join(n["text"] for n in notes)
        self.assertIn("模式竞争", text)
        self.assertIn("电子群聚", text)
        self.assertIn("起振", text)

    def test_contradictory_claims_about_the_same_point_are_reported(self):
        notes = review_facts.check(self.facts, "第 3 点可行，达标。\n第 3 点未达标，频率出带。")
        self.assertIn("contradiction", self.kinds(notes))
        self.assertIn("第 3 点", " ".join(n["text"] for n in notes))

    def test_a_quoted_number_that_is_not_the_reading_is_flagged(self):
        notes = review_facts.check(self.facts, "第 3 点的功率 (GW) 是 0.9 GW，比最佳可行点高。")
        self.assertIn("number", self.kinds(notes))
        self.assertIn("0.9", " ".join(n["text"] for n in notes))
        notes = review_facts.check(self.facts, "把 cathode_r 提到 15 mm。")
        self.assertIn("bound", self.kinds(notes))

    def test_an_unusable_reply_yields_no_notes(self):
        self.assertEqual(review_facts.check(self.facts, ""), [])
        self.assertEqual(review_facts.check(self.facts, None, {"summary": "  ", "failure_modes": []}), [])
        self.assertEqual(review_facts.notes_text([]), "")

    def test_the_notes_read_as_one_paragraph_for_the_task_record(self):
        notes = review_facts.check(self.facts, "第 2 点达标。")
        text = review_facts.notes_text(notes)
        self.assertIn("对照事实清单核了 1 处", text)
        self.assertIn("- ", text)


class ArchivedReportTests(unittest.TestCase):
    """归档里的复盘带着核对结论，检查台的“任务记录”读的是同一份。"""

    def test_the_checks_in_the_file_reach_the_page(self):
        import main
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.json"
            path.write_text(json.dumps({
                "agent_reply": "复盘正文", "tool_calls": [{"tool": "get_task_state"}],
                "facts_check": [{"kind": "number", "text": "第 3 点的功率 (GW) 写成 0.9。"}]},
                ensure_ascii=False), encoding="utf-8")
            payload, text = main._read_review(path)
            self.assertEqual((text, payload["复盘报告"], payload["用过的工具"]),
                             ("复盘正文", "复盘正文", ["get_task_state"]))
            self.assertEqual(payload["对照事实核对"], ["第 3 点的功率 (GW) 写成 0.9。"])
            # 旧记录里没有这一项：键不凭空出现，旧报告照读
            path.write_text(json.dumps({"agent_reply": "旧报告"}), encoding="utf-8")
            self.assertEqual(main._read_review(path)[0], {"复盘报告": "旧报告", "用过的工具": []})


class ResumedAndArchivedFactsTests(unittest.TestCase):
    """续跑与归档都按 JSON 读写：事实清单进得去、出得来，恢复出来的状态算得出同一份。"""

    def test_the_bundle_is_json_clean_and_survives_a_resumed_state(self):
        policy = ColdBO(config(roles=MANUAL_ROLES, spread=1, search=1))
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        policy.observe(state, policy.propose(state), {"功率 (GW)": 0.6, "频率 (GHz)": 5.9}, 1.0)
        first = review_facts.bundle(policy, state)
        self.assertEqual(json.loads(json.dumps(first, ensure_ascii=False)), first)
        resumed = json.loads(json.dumps(state, ensure_ascii=False))       # 断点/归档恢复出来的状态
        self.assertEqual(review_facts.bundle(policy, resumed), first)
        self.assertEqual(review_facts.check(first, "第 3 点达标。"), [])


class ScopedClaimTests(unittest.TestCase):
    def setUp(self):
        cfg = config(roles=MANUAL_ROLES, spread=1, search=1)
        cfg["paramsList"].append(params("V", 0, .5, 1, opt=False))
        cfg["paramsList"][1].update(min=400000, max=600000)
        power, frequency = cfg["targetsList"]
        power.update(name="功率", constraints={"enable": True, "min": 1, "max_fluc": 20})
        frequency.update(name="F", target_val=5.8, tolerance=.1,
                         constraints={"enable": True, "max_side_ratio": 30})
        self.policy = ColdBO(cfg)
        self.raw = {"F": 5.8, "F_side_ratio": .15, "功率": 2, "功率_fluc_rel": .1}
        state = run(self.policy, [(self.policy.anchor, row) for row in (
            self.raw, {**self.raw, "功率": .5}, {**self.raw, "F": None})])
        self.facts = review_facts.bundle(self.policy, state)

    def assertClaim(self, text, kind=None):
        with self.subTest(text=text):
            notes = review_facts.check(self.facts, text)
            if kind is None:
                self.assertEqual(notes, [])
            else:
                self.assertIn(kind, [item["kind"] for item in notes])

    def test_ratios_are_dimensionless_in_both_prompts(self):
        from engine import llm_hooks
        state = run(self.policy, [(self.policy.anchor, self.raw)])
        facts = review_facts.bundle(self.policy, state)
        for text in (review_facts.facts_text(facts), llm_hooks.review_prompt(self.policy, state, [], facts=facts)):
            for key, parent_unit in (("F_side_ratio", "GHz"), ("功率_fluc_rel", "GW")):
                line = next(line for line in text.splitlines() if line.startswith("- 约束 " + key))
                self.assertIn("无量纲", line)
                self.assertNotIn(parent_unit, line)

    def test_numbers_are_tied_to_metric_and_physical_unit(self):
        for claim in ("#1 F=2 GHz", "#1 F=5800 GHz", "#1 F=5.8 GW", "#1 F=5.9 GHz",
                      "#1 F上限=5.8 GHz", "#1 F_side_ratio=15", "#1 F_side_ratio=0.15 GHz",
                      "#1 功率_fluc_rel=20%", "#3 F=5.8 GHz", "#1 功率=2 GW F=2 GHz",
                      "#1: F=2 GHz", "#1 F：2 GHz"):
            self.assertClaim(claim, "number")
        for claim in ("#1 F=5800 MHz", "#1 F=5.8 GHz 功率=2000 MW", "#1 F上限=5900 MHz",
                      "#1 F_side_ratio=15%", "#1 F_side_ratio=0.15", "#1 功率_fluc_rel=10％",
                      "#1 F_side_ratio上限=30%", "#1 功率=2 GW F=5.8 GHz", "#1 杂模比=15%",
                      "#1 相对波动=10%"):
            self.assertClaim(claim)
        self.assertClaim("#1 杂模比=16%", "number")
        self.assertClaim("#1 相对波动=10", "number")

    def test_parameter_boundaries_and_explicit_voltage_units(self):
        for claim in ("电压 Va 为 450 kV", "电压 Va = 450000 V", "电压 Va", "Va=0.45 MV"):
            self.assertClaim(claim)
        self.assertClaim("电压 V", "role")
        for claim in ("Va=450", "Va=450 V", "Va=650 kV", "Va=450000 GHz"):
            self.assertClaim(claim, "bound")

    def test_both_directions_and_individual_verdicts(self):
        for claim in ("#2 频率达标", "#2 F达标。#2 功率未达标。#2 不可行。", "#1 达标", "#3 频率缺读数",
                      "#3 功率达标", "记录全部点", "列出所有点是否达标", "#2 F达标且功率未达标"):
            self.assertClaim(claim)
        for claim in ("#1 未达标", "#1 不可行", "#1 功率未达标", "#2 F未达标", "#2 功率达标",
                      "#2 达标", "#3 频率达标", "#3 频率超限", "#1 频率缺读数"):
            self.assertClaim(claim, "verdict")
        self.assertClaim("全部点都达标", "contradiction")
        self.assertClaim("#2 频率达标。#2 F未达标。", "contradiction")

    def mixed(self, only_reuse=False):
        state = self.policy.new_state()
        for x, phase, label, power, metadata in (
            ([.95, .9], "reuse", "历史复验", 4, {"origin": "reuse"}),
            (self.policy.anchor, "baseline", "基准", .3, {}),
            ([.3, .7], "search", "测试点", .4 if only_reuse else 2, {}),
        ):
            self.policy.observe(state, self.policy._point(x, phase, label, **metadata),
                                {**self.raw, "功率": power}, 1.)
        if not only_reuse:
            self.policy.observe(state, self.policy._point([.3, .7], "confirmation", "最佳候选复算",
                                                         candidate_index=3), {**self.raw, "功率": 5}, 1.)
        self.facts = review_facts.bundle(self.policy, state)
        return state

    def test_confirmation_subject_negation_and_split_metric(self):
        self.mixed()
        self.assertClaim("第 4 点复算通过。第 4 点不是最优点。")
        self.assertClaim("第 4 点是最优点。", "best")
        self.assertClaim("第 3 点，功率为 9999。", "number")
        self.facts["evidence"].update(modes=True,peak_ratio_points=[1])
        self.assertClaim("第 2 点观察到模式竞争。", "mechanism")
        self.assertClaim("第 1 点观察到模式竞争。", "mechanism")
        self.assertClaim("第 1 点可能存在模式竞争，需进一步验证。")

    def test_history_beats_own_but_only_own_is_confirmed(self):
        from engine import llm_hooks
        state = self.mixed()
        facts = self.facts
        self.assertEqual([facts[k]["index"] for k in ("best", "baseline", "own_best", "reuse_best")],
                         [1, 2, 3, 1])
        self.assertEqual(facts["counts"]["feasible"], 3)
        self.assertEqual(facts["counts"]["confirmation"], 1)
        self.assertEqual(facts["changes"][0]["from"], facts["baseline"]["parameters"]["cathode_r"])
        self.assertEqual(facts["own_changes"][0]["to"], facts["own_best"]["parameters"]["cathode_r"])
        for text in (review_facts.facts_text(facts), llm_hooks.review_prompt(self.policy, state, []),
                     review_facts.summary_line(facts)):
            for marker in ("全部最佳可行点 #1", "本次最佳可行点 #3", "复验最佳可行点 #1",
                           "基准点 #2", "复核对象 #3"):
                self.assertIn(marker, text)
            self.assertNotIn("最优相对首点", text)
        self.assertClaim("本次最佳可行点 #3。全部最佳可行点 #1。复验最佳可行点 #1。复核对象 #3。")
        self.assertClaim("本次最优 #1", "best")
        self.assertClaim("复核对象 #1", "confirmation")
        self.assertClaim("#1 已复核", "confirmation")
        self.assertClaim("基准点 #1", "baseline")

    def test_only_reuse_feasible_is_not_confirmed(self):
        from engine import llm_hooks
        state = self.mixed(only_reuse=True)
        facts = self.facts
        self.assertEqual(facts["counts"]["feasible"], 1)
        self.assertEqual(facts["counts"]["own_feasible"], 0)
        self.assertIsNone(facts["own_best"])
        self.assertEqual(facts["own_changes"], [])
        for text in (review_facts.facts_text(facts), llm_hooks.review_prompt(self.policy, state, []),
                     review_facts.summary_line(facts)):
            self.assertIn("全部最佳可行点 #1", text)
            self.assertIn("本次无可行点", text)
            self.assertIn("未复核", text)
        self.assertClaim("复验最佳可行点 #1。#1 未复核。")
        self.assertClaim("本次最优 #1", "best")
        self.assertClaim("#1 已复核", "confirmation")

    def test_summary_and_prompts_keep_prior_confirmation_separate(self):
        from engine import task_bo
        state = self.mixed()
        self.policy.prior_confirmations = 1
        self.policy.observe(state, self.policy._point([.2, .6], "search", "追加搜索"),
                            {**self.raw, "功率": 3}, 1.)
        self.facts = facts = review_facts.bundle(self.policy, state)
        with tempfile.TemporaryDirectory() as folder:
            task_bo._write_summary(Path(folder), self.policy, state, "completed")
            summary = json.loads((Path(folder) / "summary.json").read_text(encoding="utf-8"))
        for key in ("changes", "own_changes", "counts", "confirmations"):
            self.assertEqual(facts[key], summary[key])
        for fact, saved in (("best", "best_feasible"), ("own_best", "pre_confirmation_candidate"),
                            ("baseline", "baseline"), ("reuse_best", "reuse_best")):
            self.assertEqual(facts[fact]["index"], summary[saved]["index"])
        self.assertEqual(summary["pre_confirmation_candidate"]["index"], 5)
        self.assertIsNone(summary["candidate_confirmed"])
        self.assertTrue(summary["confirmations"][0]["prior"])
        self.assertEqual(summary["confirmations"][0]["candidate_index"], 3)
        self.assertIn("追加前 #4", review_facts.facts_text(facts))
        self.assertClaim("追加前复核对象 #3。本轮 #5 未复核。")
        self.assertClaim("本轮 #3 已复核", "confirmation")
        self.assertClaim("本轮 #5 已复核", "confirmation")

    def test_failed_repeat_is_not_the_candidate_verdict_or_a_pass(self):
        state = self.mixed()
        state["records"].pop()
        self.policy.observe(state, self.policy._point([.3, .7], "confirmation", "最佳候选复算",
                                                     candidate_index=3), {**self.raw, "F": None}, 1.)
        self.facts = review_facts.bundle(self.policy, state)
        self.assertClaim("#3 已复核。#3 达标。#3 复核未通过。#4 频率缺读数。")
        self.assertClaim("#3 已通过复核", "confirmation")
        self.assertClaim("#3 复核达标", "confirmation")
        self.assertClaim("#1 已通过复核", "confirmation")

    def test_cross_parameters_do_not_count_as_a_same_design_repeat(self):
        state = self.mixed()
        state["records"].pop()
        self.policy.observe(state, self.policy._point([.8, .7], "confirmation", "基准结构 / 候选电压",
                                                     candidate_index=3), self.raw, 1.)
        self.facts = review_facts.bundle(self.policy, state)
        self.assertClaim("复核对象 #3。#3 未复核。")
        self.assertClaim("#3 已通过复核", "confirmation")
        self.assertClaim("#3 已复核", "confirmation")


class SummaryLineTests(unittest.TestCase):
    """复盘写得再差，归档里也留得下一句可核实的摘要（不靠模型的文字）。"""

    def test_the_summary_only_says_what_the_records_support(self):
        policy = ColdBO(config(roles=MANUAL_ROLES, spread=1, search=1))
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        policy.observe(state, policy.propose(state), {"功率 (GW)": 0.6, "频率 (GHz)": 5.9}, 1.0)
        line = review_facts.summary_line(review_facts.bundle(policy, state))
        self.assertIn("本次 3 条记录（本次 3、历史复验 0）", line)
        self.assertIn("达标 1 条，求解失败 0 条，指标缺失 0 条", line)
        self.assertIn("最佳可行点 #3（本次运行），功率 (GW) 读数 0.6", line)

    def test_without_a_feasible_point_it_says_so_instead_of_inventing_an_optimum(self):
        policy = ColdBO(config(roles=MANUAL_ROLES, spread=1, search=1))
        state = policy.new_state()
        for point in policy.initial:
            policy.observe(state, point, {"功率 (GW)": 0.1, "频率 (GHz)": 5.3}, 1.0)
        line = review_facts.summary_line(review_facts.bundle(policy, state))
        self.assertIn("还没有满足全部约束的可行点", line)
        self.assertNotIn("最佳可行点", line)
        self.assertIn("没说清的", line)               # 角色来源没留档这一条也在摘要里点名


if __name__ == "__main__":
    unittest.main()
