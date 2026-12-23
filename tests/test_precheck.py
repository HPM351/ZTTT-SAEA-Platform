"""开跑前的物理体检（engine/precheck.py，清洗清单第 3 条）：认角色的优先级、三项脚本检查、合并调用、按工程保存、
记进任务记录。全程不调真大模型、不开 CST、不碰真的规律库。"""
import copy
import json
import sqlite3
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import main  # noqa: E402
from database import Base, Task  # noqa: E402
from engine import lawlib, precheck, task_bo, tube_describe  # noqa: E402
from engine.bo_cold import ColdBO  # noqa: E402

TUBE = r"F:\models\tube.cst"
LAW_SCHEMA = """
CREATE TABLE laws (law_id TEXT PRIMARY KEY, vars TEXT, relation TEXT, metric TEXT, statement TEXT, status TEXT,
  alpha REAL, beta REAL);
CREATE TABLE law_bindings (vars_key TEXT, law_id TEXT, mapping TEXT, confidence TEXT, adapted TEXT, ts TEXT,
  UNIQUE(vars_key, law_id));
"""


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(parameters=None, window=(0.9, 1.3), **bo):
    """宽框的 12 腔：阴极 8–14、电压 390–610 kV，阳极内半径和磁场是固定参数。"""
    physics = {} if window is None else {"workingRatio": {"enabled": True, "low": window[0], "high": window[1]}}
    return {
        "cstPath": TUBE, "taskName": "precheck", "env": {"stableTime": 20},
        "paramsList": parameters or [params("anode_cavity_r", 25.5, 28, 32.5), params("slot_angle", 12, 16, 22),
                                     params("cathode_r", 8, 10, 14), params("Va", 390000, 450000, 610000),
                                     params("anode_inner_r", 21, 21, 21, False), params("Bz", 0.54, 0.54, 0.54, False)],
        "targetsList": [
            {"name": "Eff", "path": "eff", "mode": "maximize"},
            {"name": "Freq", "path": "sig", "mode": "target", "extractMethod": "freq_peak",
             "target_val": 5.8, "tolerance": 0.1},
        ],
        "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 20, "bo": {"confirmationCount": 3, "physics": physics, **bo}},
    }


INFO = {"n": 12, "r_tip": 21.0, "r_tip_expr": "anode_inner_r", "cathode_r": 10.0, "cathode_r_expr": "cathode_r"}
TUBE_TEXT = ("## 管型描述", None, INFO)          # describe() 的返回：(文字, 模型, 参数)


class FakeAdvisor:
    """记下每次调用，按给定内容回复。"""

    def __init__(self, reply=None, available=True, **kwargs):        # 任务里那样带 task_id、run_root 构造也行
        self.reply, self.available, self.calls = reply, available, []

    def ask(self, system, user, **kwargs):
        self.calls.append((system, user, kwargs))
        if self.reply is None:
            return None
        return {"json": copy.deepcopy(self.reply), "meta": {"model": "fake", "latency_s": 1.5, "fell_back": False}}


class Sandbox(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)                                   # 当作归档根目录（ARCHIVE_ROOT）
        self.db_path = Path(temp.name) / "lawlib.db"
        db = sqlite3.connect(str(self.db_path))
        try:
            db.executescript(LAW_SCHEMA)
            db.execute("INSERT INTO laws (law_id, vars, statement, status, alpha, beta) "
                       "VALUES ('LX','[\"Va\",\"cathode_r\"]','测律','active',3.0,1.0)")
            db.execute("INSERT INTO laws (law_id, vars, statement, status, alpha, beta) "
                       "VALUES ('LW','[\"weird_x\",\"Va\"]','异名律','active',3.0,1.0)")
            db.commit()
        finally:
            db.close()
        for patcher in (patch.object(lawlib, "DB_PATH", self.db_path),
                        patch.object(precheck.llm_store, "record"),
                        patch.object(precheck.llm_store, "explain"),
                        patch.object(tube_describe, "describe", lambda path, policy=None: TUBE_TEXT),
                        patch.object(tube_describe, "tube_section", lambda *a, **k: "（管型节）")):
            patcher.start()
            self.addCleanup(patcher.stop)


class RoleResolutionTests(Sandbox):
    def test_who_says_what_wins(self):
        variables = [params("cathode_r", 8, 10, 14), params("U0", 390000, 450000, 610000), params("Vc", 4e5, 4.5e5, 5e5),
                     params("anode_inner_r", 21, 21, 21, False), params("r_a", 20, 21, 22, False), params("Bz", 0.54, 0.54, 0.54, False)]
        # 只有默认名：电压认 U0 之外的都不行（U0 不是默认名），阳极内半径认默认名
        roles, sources = precheck.resolve_roles(ColdBO(config(variables)), {}, {})
        self.assertEqual((roles["anode_inner_radius"], sources["anode_inner_radius"]), ("anode_inner_r", "默认名"))
        self.assertNotIn("voltage", roles)
        # 管型描述从几何里读出来的比默认名准：叶片顶端半径的表达式是 r_a
        roles, sources = precheck.resolve_roles(ColdBO(config(variables)), {"r_tip_expr": "r_a", "cathode_r_expr": "cathode_r"}, {})
        self.assertEqual((roles["anode_inner_radius"], sources["anode_inner_radius"]), ("r_a", "管型描述"))
        self.assertEqual((roles["cathode_radius"], sources["cathode_radius"]), ("cathode_r", "管型描述"))
        # 上次确认过的 > 默认名；页面上手动指定的 > 上次确认过的；参数表里没有的名字不认
        roles, sources = precheck.resolve_roles(ColdBO(config(variables)), {"r_tip_expr": "r_a"},
                                                {"voltage": "U0", "magnetic_field": "no_such_param"})
        self.assertEqual((roles["voltage"], sources["voltage"]), ("U0", "上次确认的"))
        self.assertEqual((roles["magnetic_field"], sources["magnetic_field"]), ("Bz", "默认名"))
        cfg = config(variables, roles={"voltage": "Vc"})
        roles, sources = precheck.resolve_roles(ColdBO(cfg), {}, {"voltage": "U0"})
        self.assertEqual((roles["voltage"], sources["voltage"]), ("Vc", "手动指定"))

    def test_what_the_model_says_is_checked_before_it_is_used(self):
        policy = ColdBO(config())
        reply = {"roles": {
            "voltage": {"name": "cathode_r", "confidence": "high"},          # 量级不对
            "magnetic_field": {"name": "nope", "confidence": "high"},        # 参数表里没有
            "cavity_radius": {"name": "anode_cavity_r", "confidence": "low"},  # 它自己把握不大
            "slot_angle": {"name": "slot_angle", "confidence": "MEDIUM"},
            "anode_inner_radius": None}}
        taken, rejected = precheck._recognized(policy, list(precheck.ROLE_LABELS), reply)
        self.assertEqual(taken, {"slot_angle": "slot_angle"})
        self.assertEqual(set(rejected), {"voltage", "magnetic_field", "cavity_radius"})
        # 固定参数也可以当角色（角度类只看是不是 0–360 的量级）
        taken, rejected = precheck._recognized(policy, ["cavity_radius"], {"roles": {"cavity_radius": {"name": "anode_inner_r"}}})
        self.assertEqual(taken, {})
        self.assertEqual(rejected, {"cavity_radius": "它自己把握不大"})


class ScriptCheckTests(unittest.TestCase):
    def test_working_ratio_coverage_reproduces_the_numbers_in_the_cleaning_list(self):
        # 清单第 3 条：宽框、阴极 8–14、电压 390–610 kV、阳极内半径 21、磁场 0.54 T、12 腔，窗口 0.9–1.25——
        # 阴极 8 / 10 / 13 / 14 mm 处够得着 49% / 84% / 77% / 42%，整段够得着的是 10.67–12.13 mm
        cfg = config(window=(0.9, 1.25))
        policy = ColdBO(cfg)
        policy.set_tube_parameters(cavities=12, anode_inner_radius=21.0, magnetic_field=0.54)
        roles = {role: ColdBO(cfg).named(role) for role in precheck.ROLE_LABELS}
        coverage = precheck.working_ratio_coverage(policy, roles, {})
        by_cathode = {round(row[0], 3): round(row[1] * 100) for row in coverage["rows"]}
        self.assertEqual([by_cathode[8.0], by_cathode[10.0], by_cathode[13.0], by_cathode[14.0]], [49, 84, 77, 42])
        self.assertAlmostEqual(coverage["full"][0], 10.67, places=1)
        self.assertAlmostEqual(coverage["full"][1], 12.13, places=1)
        self.assertEqual(round(coverage["baseline"] * 100), 84)             # 基准点的阴极 10 mm 处
        finding = precheck.coverage_finding(coverage)
        self.assertEqual(finding["severity"], "warn")                      # 基准点自己都不在整个窗口里
        for piece in ("10.67–12.13 mm", "24%", "42%", "84%", "0.9–1.25", "390–610 kV"):
            self.assertIn(piece, finding["text"])

    def test_fully_covered_or_unusable_says_nothing(self):
        wide = [params("Va", 300000, 450000, 700000), params("cathode_r", 8, 10, 14),
                params("anode_inner_r", 21, 21, 21, False), params("Bz", 0.54, 0.54, 0.54, False)]
        cfg = config(wide, window=(0.9, 1.2))                             # 电压够宽：整个阴极范围都够得着
        policy = ColdBO(cfg)
        policy.set_tube_parameters(cavities=12, anode_inner_radius=21.0, magnetic_field=0.54)
        roles = {role: ColdBO(cfg).named(role) for role in precheck.ROLE_LABELS}
        coverage = precheck.working_ratio_coverage(policy, roles, {})
        self.assertEqual(coverage["full_share"], 1.0)
        self.assertIsNone(precheck.coverage_finding(coverage))
        # 工作比约束关着、管子参数没到齐：不算
        self.assertIsNone(precheck.working_ratio_coverage(ColdBO(config()), roles, {}))
        self.assertIsNone(precheck.working_ratio_coverage(ColdBO(config(window=None)), roles, {}))
        # 阴极固定（固定参数）：按一个点算
        variables = [params("Va", 390000, 450000, 610000), params("cathode_r", 9.5, 9.5, 9.5, False),
                     params("Bz", 0.54, 0.54, 0.54, False)]
        cfg = config(variables)
        policy = ColdBO(cfg)
        policy.set_tube_parameters(cavities=12, anode_inner_radius=21.0, magnetic_field=0.54)
        roles = {role: ColdBO(cfg).named(role) for role in precheck.ROLE_LABELS}
        coverage = precheck.working_ratio_coverage(policy, roles, {})
        self.assertEqual(len(coverage["rows"]), 1)
        self.assertIn("在阴极 9.5 mm 处对应工作比", precheck.coverage_finding(coverage)["text"])

    def test_radius_order(self):
        ok = ColdBO(config())
        self.assertEqual(precheck.order_checks(ok, {r: ok.named(r) for r in precheck.ROLE_LABELS}, INFO), [])
        # 阴极上限 22 越过了阳极内半径 21：越过的那一段是 (22 − 21) / (22 − 8)
        crossed = ColdBO(config(parameters=[params("cathode_r", 8, 10, 22), params("Va", 390000, 450000, 610000),
                                           params("anode_inner_r", 21, 21, 21, False), params("Bz", 0.54, 0.54, 0.54, False)]))
        roles = {r: crossed.named(r) for r in precheck.ROLE_LABELS}
        finding, = precheck.order_checks(crossed, roles, INFO)
        self.assertEqual((finding["severity"], finding["kind"]), ("info", "order"))
        self.assertIn("阴极半径 8–22 mm，阳极内半径最小 21 mm", finding["text"])
        self.assertIn("7%", finding["text"])
        # 管型描述读到的阴极比阳极内半径还大：整个不成立，是提醒
        upside = ColdBO(config(parameters=[params("Va", 390000, 450000, 610000)]))
        finding, = precheck.order_checks(upside, {}, {"cathode_r": 23.0, "r_tip": 21.0})
        self.assertEqual(finding["severity"], "warn")
        self.assertIn("阴极半径 23 mm 不小于阳极内半径 21 mm", finding["text"])

    def test_baseline_near_a_bound(self):
        clean = ColdBO(config())
        self.assertEqual(precheck.baseline_checks(clean), [])
        touching = ColdBO(config(parameters=[params("Va", 390000, 610000, 610000), params("gap", 12, 12.5, 22),
                                            params("middle", 0, 0.5, 1)]))
        finding, = precheck.baseline_checks(touching)
        self.assertIn("Va 的基准值 610000 贴着上限（差 0，全量程的 0%）", finding["text"])
        self.assertEqual(finding["severity"], "info")


class RunTests(Sandbox):
    def roles(self, report):
        return {r["role"]: (r["name"], r["source"]) for r in report["roles"]}

    def test_roles_and_law_binding_share_one_call(self):
        variables = [params("cathode_r", 8, 10, 14), params("U0", 390000, 450000, 610000), params("anode_in_r", 20, 21, 22, False),
                     params("B0", 0.5, 0.54, 0.6), params("weird_length", 1, 2, 3), params("plug_angle", 15, 17, 19)]
        cfg = config(variables, roles={"cathode_radius": "cathode_r"})
        advisor = FakeAdvisor({"roles": {
            "voltage": {"name": "U0", "confidence": "high"},
            "anode_inner_radius": {"name": "anode_in_r", "confidence": "high"},
            "magnetic_field": {"name": "B0", "confidence": "medium"},
            "cavity_radius": {"name": "plug_angle", "confidence": "high"},     # 角度量级当半径：不采用
            "slot_angle": None},
            "bindings": [{"law_id": "LW", "mapping": {"weird_x": "weird_length", "Va": "U0"}, "confidence": "high",
                          "adapted_statement": "已适配"}],
            "note": "腔半径拿不准"})
        report = precheck.run(cfg, advisor=advisor, run_root=self.root)
        self.assertEqual(report["state"], "findings")
        self.assertEqual(len(advisor.calls), 1)                            # 认角色和规律绑定是同一次调用
        system, prompt, kwargs = advisor.calls[0]
        self.assertEqual((kwargs["tag"], kwargs["thinking"]), ("precheck", "disabled"))
        self.assertIn("（管型节）", prompt)
        for piece in ("U0：390000–610000，基准 450000（优化变量）", "anode_in_r：固定 21", "认物理角色", "规律绑定", "LW"):
            self.assertIn(piece, prompt)
        self.assertEqual(self.roles(report), {
            "cathode_radius": ("cathode_r", "手动指定"), "voltage": ("U0", "大模型"),
            "anode_inner_radius": ("anode_in_r", "大模型"), "magnetic_field": ("B0", "大模型"),
            "cavity_radius": (None, None), "slot_angle": (None, None)})
        texts = [f["text"] for f in report["findings"]]
        self.assertIn("没认出的物理角色：阳极腔半径（它对到了 plug_angle，量级不对）、缝隙张角", texts)
        # 认出电压之后工作比约束才建得起来，覆盖才算得出来
        self.assertTrue(any("工作比窗口" in t and "磁场 0.54 T" in t for t in texts), texts)
        self.assertEqual(report["findings"][0]["severity"], "warn")         # 提醒排在前面
        self.assertEqual((report["llm"]["model"], report["llm"]["note"]), ("fake", "腔半径拿不准"))
        self.assertNotIn("prompt", report["llm"])
        # 规律绑定已经存进规律库，任务启动时不用再调
        laws = {law["law_id"]: law for law in lawlib.load_laws(ColdBO(cfg).names, scope=cfg["cstPath"])}
        self.assertTrue(laws["LW"]["bound"])
        self.assertEqual(laws["LW"]["statement"], "异名律")
        # 这一次的结果按工程存了一份（给用户确认之后启动任务时用）
        staged = json.loads((precheck.staging_folder(TUBE, self.root) / "last.json").read_text(encoding="utf-8"))
        self.assertEqual(staged["prompt"], prompt)
        self.assertEqual([r["name"] for r in staged["roles"]], [r["name"] for r in report["roles"]])

    def test_without_a_model_it_says_so_and_still_runs_the_script_checks(self):
        cfg = config(parameters=[params("cathode_r", 8, 10, 14), params("U0", 390000, 450000, 610000)])
        for advisor in (None, FakeAdvisor(available=False), FakeAdvisor()):
            with self.subTest(advisor=advisor):
                report = precheck.run(cfg, advisor=advisor, run_root=self.root)
                self.assertEqual(report["state"], "findings")
                self.assertEqual(report["roles"][1]["name"], None)            # 电压认不出来，不硬认
                self.assertEqual(len(report["notes"]), 1)
                self.assertIn("大模型", report["notes"][0])
                texts = [f["text"] for f in report["findings"]]
                # 电压认不出来就不硬认；不硬认的后果由引擎自己说的那句交代
                self.assertIn("没认出的物理角色：电压、阳极内半径、轴向磁场、阳极腔半径、缝隙张角", texts)
                self.assertIn("这次不生效：工作比约束（没认出哪个变量是电压）", texts)
                self.assertIn("这次不生效：起振修复（阴极半径和电压要都是优化变量；阳极内半径：没对应到参数；磁场：没对应到参数）", texts)
                self.assertTrue(any(t.startswith("开局的联合扰动只有 0 对，改成同时扰动前两个变量") for t in texts), texts)
                self.assertEqual(report["roles"][1]["name"], None)

    def test_a_clean_configuration_passes(self):
        cfg = config(window=(0.9, 1.2), parameters=[
            params("anode_cavity_r", 25.5, 28, 32.5), params("slot_angle", 12, 16, 22), params("cathode_r", 8, 10, 14),
            params("Va", 300000, 450000, 700000), params("anode_inner_r", 21, 21, 21, False), params("Bz", 0.54, 0.54, 0.54, False)])
        report = precheck.run(cfg, advisor=None, run_root=self.root)
        self.assertEqual((report["state"], report["findings"]), ("passed", []))
        self.assertEqual({r["name"] for r in report["roles"]},
                         {"anode_cavity_r", "slot_angle", "cathode_r", "Va", "anode_inner_r", "Bz"})
        self.assertIn("开局的联合扰动", " ".join(f["text"] for f in precheck.run(
            config(parameters=[params("Va", 300000, 450000, 700000), params("cathode_r", 8, 10, 14)]),
            advisor=None, run_root=self.root)["findings"]))                 # 只有阴极配电压一对：也说出来

    def test_a_broken_configuration_is_unavailable_not_an_error(self):
        cfg = config()
        cfg["paramsList"][3]["val"] = 7e5                                   # 基准值在上下限之外
        report = precheck.run(cfg, advisor=FakeAdvisor(), run_root=self.root)
        self.assertEqual(report["state"], "unavailable")
        self.assertIn("基准值在上下限内", report["reason"])
        self.assertFalse((precheck.staging_folder(TUBE, self.root) / "last.json").exists())

    def test_tube_description_that_cannot_be_read_is_only_a_note(self):
        cfg = config()
        with patch.object(tube_describe, "describe", side_effect=OSError("no such project")):
            report = precheck.run(cfg, advisor=None, run_root=self.root)
        self.assertEqual(report["state"], "findings")
        self.assertTrue(report["notes"][0].startswith("管型描述没读出来"))
        # 管型描述读不到：阳极内半径和磁场按“物理角色”对应的参数取到了（两个都是固定参数），腔数没处取。
        # 12-21 以前这里笼统地写“没读到 阳极内半径、腔数”，角色明明对应到了参数，看着像没认出
        self.assertEqual(report["tube"], {"cavities": None, "anode_inner_radius": 21.0, "sources": {"rA": "角色表", "b": "角色表"}})
        texts = [f["text"] for f in report["findings"]]
        self.assertIn("这次不生效：起振修复（腔数：没填，管型描述也没读到）", texts)
        self.assertIn("这次不生效：工作比约束（腔数：没填，管型描述也没读到）", texts)
        self.assertFalse(any("工作比窗口" in t for t in texts))                # 没有腔数，覆盖算不了
        # 手填了腔数就齐了：没有不生效的模块，工作比的覆盖照常算
        cfg["algo"]["bo"]["cavities"] = 12
        with patch.object(tube_describe, "describe", side_effect=OSError("no such project")):
            report = precheck.run(cfg, advisor=None, run_root=self.root)
        self.assertEqual(report["tube"], {"cavities": 12, "anode_inner_radius": 21.0,
                                          "sources": {"cavities": "手填", "rA": "角色表", "b": "角色表"}})
        self.assertEqual([f["text"] for f in report["findings"] if f["kind"] == "idle"], [])
        self.assertTrue(any("12 腔的 π 模算" in f["text"] for f in report["findings"]), report["findings"])
        self.assertNotIn("没认出的物理角色", " ".join(f["text"] for f in report["findings"]))

    def test_resolved_and_custom_roles_go_into_the_prompt_and_the_record(self):
        """12-21：已经对应的角色和用户补充的角色写进体检那一次调用的提示词（规律绑定按它对应）；
        确认启动后，腔数和阳极内半径用的是多少、从哪来的记进任务记录。"""
        cfg = config(parameters=[params("cathode_r", 8, 10, 14), params("U0", 390000, 450000, 610000),
                                 params("anode_in_r", 20, 21, 22, False), params("B0", 0.5, 0.54, 0.6)],
                     cavities=12, roles={"voltage": "U0", "anode_inner_radius": "anode_in_r"},
                     customRoles=[{"name": "端帽", "param": "B0", "note": "测试用"}])
        advisor = FakeAdvisor({"roles": {"magnetic_field": {"name": "B0", "confidence": "high"}}})
        with patch.object(tube_describe, "describe", side_effect=OSError("no such project")):
            report = precheck.run(cfg, advisor=advisor, run_root=self.root)
        system, prompt, _kwargs = advisor.calls[0]
        self.assertNotIn("## 管型结构", prompt)
        self.assertLess(prompt.index("## 参数表"), prompt.index("## 已确定的物理角色"))
        for piece in ("## 已确定的物理角色", "- 阴极半径：cathode_r（优化变量 8–14，基准 10）", "- 电压：U0（优化变量 390000–610000，基准 450000）",
                      "- 阳极内半径：anode_in_r（固定 21）", "用户补充的角色", "- 端帽（B0，优化变量 0.5–0.6，基准 0.54）：测试用"):
            self.assertIn(piece, prompt, piece)
        listed = prompt.split("## 已确定的物理角色")[1].split("## 一、认物理角色")[0]
        self.assertNotIn("轴向磁场", listed)                                 # 还没认出的不写
        self.assertEqual(report["tube"], {"cavities": 12, "anode_inner_radius": 21.0,
                                          "sources": {"cavities": "手填", "rA": "角色表", "b": "角色表"}})
        staged = json.loads((precheck.staging_folder(TUBE, self.root) / "last.json").read_text(encoding="utf-8"))
        self.assertEqual(staged["tube"], report["tube"])
        text = precheck.report_text(staged, "skipped")
        self.assertIn("管子参数用的是：腔数 12（手填）；阳极内半径 21 mm（角色表）", text)

    def test_a_failed_call_falls_back_to_the_separate_binding_call(self):
        variables = [params("cathode_r", 8, 10, 14), params("U0", 390000, 450000, 610000), params("weird_length", 1, 2, 3)]
        cfg = config(variables)
        calls = []

        def ask(system, user, **kwargs):
            calls.append(kwargs["tag"])
            if kwargs["tag"] == "precheck":
                return None
            return {"json": {"bindings": [{"law_id": "LW", "mapping": {"weird_x": "weird_length", "Va": "U0"},
                                           "confidence": "high"}]}, "meta": {}}

        report = precheck.run(cfg, advisor=SimpleNamespace(available=True, ask=ask), run_root=self.root)
        self.assertEqual(calls, ["precheck", "law_binding"])              # 合并的那次没成，规律绑定单独补一次
        self.assertIn("没答上来", report["notes"][0])


class ConfirmTests(Sandbox):
    def stage(self, cst_path=TUBE):
        report = {"state": "findings", "roles": [
            {"role": "voltage", "label": "电压", "name": "U0", "source": "大模型"},
            {"role": "cathode_radius", "label": "阴极半径", "name": "cathode_r", "source": "管型描述"},
            {"role": "slot_angle", "label": "缝隙张角", "name": None, "source": None}],
            "findings": [{"kind": "order", "severity": "warn", "text": "阴极太大了"}], "notes": ["没跑成的一步"]}
        precheck._stage(cst_path, self.root, report, "提示词")
        return report

    def test_confirming_saves_the_roles_and_writes_one_record_into_the_task(self):
        self.stage()
        self.assertTrue(precheck.record_in_task("sim_x", {"cstPath": TUBE}, "skipped", self.root))
        # 和引擎默认名一样的不用存（cathode_r 就是默认名）
        self.assertEqual(precheck.saved_roles(TUBE, self.root), {"voltage": "U0"})
        entry, = [json.loads(line) for line in (self.root / "sim_x" / "llm" / "llm_log.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(entry["tag"], "precheck")
        self.assertEqual(entry["prompt"], "提示词")
        for piece in ("用户的选择：看过这些发现，选择跳过、照常跑", "电压 = U0（大模型）", "缝隙张角：没认出",
                      "1. [提醒] 阴极太大了", "没跑成的步骤：没跑成的一步"):
            self.assertIn(piece, entry["response"])

    def test_saved_roles_apply_to_the_next_start_unless_set_by_hand(self):
        self.stage()
        precheck.record_in_task("sim_x", {"cstPath": TUBE}, "passed", self.root)
        cfg = config(parameters=[params("cathode_r", 8, 10, 14), params("U0", 390000, 450000, 610000), params("Bz", .5, .54, .6, False)])
        self.assertIs(precheck.with_saved_roles(cfg, self.root), cfg)
        self.assertEqual(ColdBO(cfg).named("voltage"), "U0")
        # 手动指定的优先；参数表里已经没有的名字不用
        cfg["algo"]["bo"]["roles"] = {"voltage": "Bz"}
        precheck.with_saved_roles(cfg, self.root)
        self.assertEqual((ColdBO(cfg).named("voltage"), ColdBO(cfg).named("cathode_radius")), ("Bz", "cathode_r"))
        cfg["paramsList"] = [p for p in cfg["paramsList"] if p["name"] != "cathode_r"]
        cfg["algo"]["bo"]["roles"] = {}
        precheck.with_saved_roles(cfg, self.root)
        self.assertIsNone(ColdBO(cfg).named("cathode_radius"))

    def test_nothing_is_saved_or_written_without_a_staged_result(self):
        self.assertFalse(precheck.record_in_task("sim_y", {"cstPath": TUBE}, "skipped", self.root))
        self.assertEqual(precheck.saved_roles(TUBE, self.root), {})
        self.assertFalse((self.root / "sim_y").exists())


class LawlibPiecesTests(Sandbox):
    def test_the_pieces_add_up_to_what_agent_bind_does(self):
        var_names = ["cathode_r", "Va", "weird_length"]
        payload = {"bindings": [{"law_id": "LW", "mapping": {"weird_x": "weird_length", "Va": "Va"}, "confidence": "medium",
                                 "adapted_statement": "已适配"}]}
        work, block = lawlib.binding_block(var_names)
        self.assertEqual([t["law_id"] for t in work[0]], ["LW"])            # 规则层对不上的那条
        self.assertIn("LW: 变量 ['weird_x', 'Va']", block)
        self.assertIn("规则层已给出的映射", block)                          # LX 规则层对上了，交给大模型复核
        self.assertIn("- LX: {'Va': 'Va', 'cathode_r': 'cathode_r'}", block)
        self.assertEqual(lawlib.store_binding(var_names, work, payload), 1)
        laws = {law["law_id"]: law for law in lawlib.load_laws(var_names)}
        self.assertTrue(laws["LW"]["bound"])
        # 没有规律库（或库里没有规律）：不出这一节
        with patch.object(lawlib, "DB_PATH", self.root / "nope.db"):
            self.assertEqual(lawlib.binding_block(var_names), (None, ""))


class EndpointAndRunnerTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / "original.cst"
        self.source.write_bytes(b"archive")
        self.root = self.folder / "runs"
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(main, "SessionLocal", self.session))
        stack.enter_context(patch.object(task_bo, "SessionLocal", self.session))
        stack.enter_context(patch.object(precheck.llm_store, "SessionLocal", self.session))
        stack.enter_context(patch("engine.checkpoint_manager.SessionLocal", self.session))
        stack.enter_context(patch.object(task_bo, "ARCHIVE_ROOT", self.root))
        stack.enter_context(patch.object(main, "ARCHIVE_ROOT", self.root))
        stack.enter_context(patch.dict(main.task_status_flags, clear=True))
        stack.enter_context(patch.dict("sys.modules", {"cst.interface": SimpleNamespace(DesignEnvironment=Mock())}))
        self.run = stack.enter_context(patch.object(task_bo, "run_single_simulation", return_value={"Eff": 50.0, "Freq": 5.8}))
        self.advisor_class = stack.enter_context(patch.object(task_bo, "LLMAdvisor", FakeAdvisor))   # “可用”但什么都答不上来
        self.bind = stack.enter_context(patch.object(lawlib, "agent_bind"))
        stack.enter_context(patch.object(lawlib, "DB_PATH", self.folder / "none.db"))
        stack.enter_context(patch.object(tube_describe, "describe", side_effect=OSError("没有这个工程")))

    def payload(self, **assist):
        body = config(search=1, confirmations=0, hybridRandom=2)
        body["cstPath"] = str(self.source)
        body["algo"]["bo"]["llmAssist"] = {"enabled": True, "report": False, **assist}   # 不写复盘：不去碰复盘代理
        return body

    def test_endpoint_answers_unavailable_instead_of_failing(self):
        body = self.payload()
        body["algo"]["type"] = "PSO"
        response = self.client.post("/api/precheck", json=body)
        self.assertEqual(response.json()["precheck"]["state"], "unavailable")
        body = self.payload(precheck=False)
        self.assertIn("没有打开", self.client.post("/api/precheck", json=body).json()["precheck"]["reason"])
        with patch.object(main, "precheck_advisor", return_value=None), \
                patch.object(main, "run_precheck", side_effect=RuntimeError("boom")):
            response = self.client.post("/api/precheck", json=self.payload())
        self.assertEqual(response.status_code, 200)                        # 体检出错不挡启动
        self.assertIn("boom", response.json()["precheck"]["reason"])
        with patch.object(main, "precheck_advisor", return_value=None), \
                patch.object(main, "run_precheck", return_value={"state": "passed", "roles": [], "findings": []}) as run:
            response = self.client.post("/api/precheck", json=self.payload())
        self.assertEqual(response.json()["precheck"]["state"], "passed")
        self.assertEqual(run.call_args.kwargs["run_root"], self.root)

    def test_starting_after_a_precheck_records_it_and_does_not_bind_laws_again(self):
        body = self.payload()
        precheck._stage(str(self.source), self.root, {
            "state": "findings", "roles": [{"role": "voltage", "name": "Va", "source": "默认名"}],
            "findings": [], "notes": []}, "", main.OptimizationConfig(**body).model_dump())
        # Older clients omit the report ID. Accept only the last matching configuration.
        body["algo"]["bo"]["precheckDecision"] = "skipped"                # 页面在体检弹窗上选了“跳过，照常跑”
        changed = copy.deepcopy(body)
        changed["algo"]["nGen"] += 1
        self.assertEqual(self.client.post("/api/start_optimization", json=changed).status_code, 422)
        self.run.assert_not_called()
        response = self.client.post("/api/start_optimization", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        task_id = response.json()["task_id"]
        with self.session() as db:
            self.assertEqual(db.get(Task, task_id).status, "completed")
        records = self.client.get(f"/api/llm/records/{task_id}").json()["records"]
        self.assertEqual([r["tag"] for r in records], ["precheck"])
        self.assertEqual(records[0]["source"], "log")
        self.bind.assert_not_called()                                      # 绑定已经在体检里做完
        self.assertEqual(precheck.saved_roles(str(self.source), self.root), {})
        detail = self.client.get(f"/api/llm/records/{task_id}/{records[0]['id']}").json()
        self.assertIn("用户的选择：看过这些发现，选择跳过、照常跑", detail["response"])

    def test_explicit_default_role_overrides_a_saved_mapping_before_and_after_precheck(self):
        body = self.payload()
        precheck._save_roles(str(self.source), self.root, {"voltage": "Bz"})
        body["algo"]["bo"]["roles"] = {"voltage": "Va"}
        cfg = main.OptimizationConfig(**body).model_dump()
        precheck.with_saved_roles(cfg, self.root)
        self.assertEqual(cfg["algo"]["bo"]["roles"]["voltage"], "Va")
        with patch.object(main, "precheck_advisor", return_value=None):
            report = self.client.post("/api/precheck", json=body).json()["precheck"]
        self.assertEqual(next(r["name"] for r in report["roles"] if r["role"] == "voltage"), "Va")
        cfg["algo"]["bo"].update(precheckId=report["precheckId"],
                                  precheckDecision="passed" if report["state"] == "passed" else "skipped")
        precheck.validate_precheck(cfg, self.root)
        self.assertEqual(cfg["algo"]["bo"]["roles"]["voltage"], "Va")

    def test_starting_without_a_precheck_still_binds_laws_at_task_start(self):
        response = self.client.post("/api/start_optimization", json=self.payload())
        self.assertEqual(response.status_code, 200, response.text)
        self.bind.assert_called_once()
        self.assertEqual(self.client.get(f"/api/llm/records/{response.json()['task_id']}").json()["records"], [])

    def test_incompatible_units_disable_model_calls_but_keep_numeric_runner(self):
        tree = self.source.with_suffix("") / "Model" / "3D" / "ModelHistory.json"
        tree.parent.mkdir(parents=True)
        tree.write_text(json.dumps({"history": [{"code": ['Units.Voltage "kV"']}]}), encoding="utf-8")
        body = self.payload(warmStart={"count": 1})
        body["algo"]["bo"].update(cavities=12, physics={
            "workingRatio": {"rA": 21, "b": .54}, "quota": {"count": 1, "every": 1}})
        with patch.object(FakeAdvisor, "ask") as ask:
            response = self.client.post("/api/start_optimization", json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.run.assert_called()
            self.bind.assert_not_called()
            ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
