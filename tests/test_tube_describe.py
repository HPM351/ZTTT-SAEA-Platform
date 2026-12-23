"""工程建模历史读取。直接运行优先使用可编辑目录，副本模式优先使用 .cst 包内成套结构。
“物理角色”一栏的文字（role_text）和读不出结构时的管型要点（tube_facts）。全程不碰 CST，.cst 是按 CST 的写法现造的。"""
import json
import math
import struct
import unittest
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from engine import tube_describe
from engine.bo_cold import ColdBO
from engine.tube_describe import v_bh

PARAMETERS = {"parameters": [{"name": "anode_in_r", "value": "16.9", "expr": "16.9"}, {"name": "cathode_r", "value": "8", "expr": "8"}]}
# 一根只有阴极的历史树：一个实心圆柱，外半径跟着参数 cathode_r 走
HISTORY = {"history": [{"caption": "cathode", "code": [
    "With Cylinder", '.Name "cathode"', '.Component "component1"', '.Material "PEC"',
    '.InnerRadius "0"', '.OuterRadius "cathode_r"', '.Zrange "0", "10"', "End With"]}]}
FILES = {"Model/Parameters.json": json.dumps(PARAMETERS).encode("utf-8"),
         "Model/3D/ModelHistory.json": json.dumps(HISTORY).encode("utf-8")}


def write_cst(path, entries):
    """按 CST 的写法放一个 .cst：zip 的本地文件头，签名里的 PK 换成 DE，日期后面多 4 个字节；条目逐个排下去，没有包尾的目录。"""
    with open(path, "wb") as handle:
        for name, body in entries.items():
            packer = zlib.compressobj(9, zlib.DEFLATED, -15)
            packed = packer.compress(body) + packer.flush()
            raw_name = name.encode("utf-8")
            handle.write(b"DE\x03\x04" + struct.pack(
                "<HHHHHIIIIHH", 20, 0, 8, 0x9D34, 0x5A4C, 0, zlib.crc32(body), len(packed), len(body), len(raw_name), 0) + raw_name + packed)


def params(name, low, base, high, opt=True):
    return {"id": name, "name": name, "min": low, "val": base, "max": high, "opt": opt}


def config(**bo):
    """别的管子的变量名：rc / U / rin / B / cav_r，和引擎的默认名一个都不一样。"""
    variables = [params("cav_r", 25.5, 29.3, 32.5), params("rc", 8, 11, 14), params("U", 390000, 450000, 610000),
                 params("rin", 20, 21, 22, False), params("B", 0.5, 0.5, 0.5, False)]
    return {"cstPath": "tube.cst", "taskName": "roles", "env": {"stableTime": 20}, "paramsList": variables,
            "targetsList": [{"name": "Eff", "path": "eff", "mode": "maximize"},
                            {"name": "Freq", "path": "sig", "mode": "target", "extractMethod": "freq_peak",
                             "target_val": 2.9, "tolerance": 0.1}],
            "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 6, "bo": {"confirmationCount": 3, **bo}}}


class ReadProjectTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.cst = self.folder / "tube.cst"

    @patch("engine.job_files.copies_enabled", return_value=False)
    def test_the_project_folder_is_read_when_it_exists(self, _):
        write_cst(self.cst, FILES)
        model = self.cst.with_suffix("") / "Model"
        (model / "3D").mkdir(parents=True)
        (model / "Parameters.json").write_text(json.dumps({"parameters": [{"name": "r", "value": "3"}]}), encoding="utf-8")
        (model / "3D" / "ModelHistory.json").write_text(json.dumps({"history": []}), encoding="utf-8")
        self.assertEqual(tube_describe.read_project(str(self.cst)), ([{"name": "r", "value": "3"}], []))

    def test_a_bare_cst_file_is_read_from_inside_the_file(self):
        """只拷了 .cst、还没在这台机器上用 CST 打开过的工程：没有工程文件夹，参数表和历史树从文件内部读（12-21）。"""
        write_cst(self.cst, {"Model/3D/Model.mod": b"\x00" * 40, "Result/x.r1d": b"DE\x03\x04 not a header" * 3, **FILES})
        self.assertFalse(self.cst.with_suffix("").exists())
        self.assertEqual(tube_describe.read_project(str(self.cst)), (PARAMETERS["parameters"], HISTORY["history"]))
        text, model, info = tube_describe.describe(str(self.cst))           # describe 也走得通：原来在这里报“文件不存在”
        self.assertEqual(info, {})
        self.assertIn("cathode：实心圆柱", text)

    @patch("engine.job_files.copies_enabled", return_value=False)
    def test_the_folder_wins_where_it_exists_and_the_file_fills_the_rest(self, _):
        """CST 打开后只写了参数表、历史树还在包里的工程（本机那份 12 腔副本就是这样）：参数表用文件夹里的，历史树从包里取。"""
        write_cst(self.cst, FILES)
        model = self.cst.with_suffix("") / "Model"
        model.mkdir(parents=True)
        (model / "Parameters.json").write_text(json.dumps({"parameters": [{"name": "r", "value": "3"}]}), encoding="utf-8")
        self.assertEqual(tube_describe.read_project(str(self.cst)), ([{"name": "r", "value": "3"}], HISTORY["history"]))

    def test_copy_mode_uses_packed_history_for_geometry_and_physical_units(self):
        packed = [*HISTORY["history"], {"code": ['Units.Voltage "kV"']}]
        write_cst(self.cst, {**FILES, "Model/3D/ModelHistory.json": json.dumps({"history": packed}).encode()})
        model = self.cst.with_suffix("") / "Model"
        (model / "3D").mkdir(parents=True)
        (model / "Parameters.json").write_text('{"parameters":[]}', encoding="utf-8")
        (model / "3D" / "ModelHistory.json").write_text('{"history":[]}', encoding="utf-8")
        with patch("engine.job_files.copies_enabled", return_value=True):
            self.assertEqual(tube_describe.read_project(self.cst), (PARAMETERS["parameters"], packed))
            self.assertIn("kV", tube_describe.read_unit_conflict(self.cst))
        with patch("engine.job_files.copies_enabled", return_value=False):
            self.assertEqual(tube_describe.read_project(self.cst), ([], []))
            self.assertIsNone(tube_describe.read_unit_conflict(self.cst))

    def test_no_history_anywhere_is_still_a_file_not_found_error(self):
        with self.assertRaises(FileNotFoundError):
            tube_describe.read_project(str(self.cst))                       # 文件本身不存在
        write_cst(self.cst, {"Model/Parameters.json": FILES["Model/Parameters.json"]})
        with patch("engine.job_files.copies_enabled", return_value=False), \
                self.assertRaisesRegex(FileNotFoundError, "ModelHistory.json"):
            tube_describe.read_project(str(self.cst))                       # 包里也没有历史树
        with patch("engine.job_files.copies_enabled", return_value=True), self.assertRaisesRegex(ValueError, "不完整"):
            tube_describe.read_project(str(self.cst))
        self.assertEqual(tube_describe._packed_entries(self.folder, ("Model/Parameters.json",)), {})   # 不是文件：不抛


class HullCutoffTests(unittest.TestCase):
    def test_cylindrical_reference_voltages_in_kv(self):
        # 从 MIT PFC/JA-78-4 式 (1) 反解。20/10 mm 的有效间隙是 7.5 mm。
        for ra, rc, field, expected in [(20, 10, 0.2, 169.691774), (16.9, 7.99, 0.35, 346.373943),
                                        (21, 11, 0.54, 824.094379)]:
            with self.subTest(ra=ra, rc=rc, field=field):
                self.assertAlmostEqual(tube_describe.v_hull(ra, rc, field), expected, places=4)
                self.assertAlmostEqual(tube_describe.v_hull(ra, rc, -field), expected, places=4)

    def test_zero_and_weak_field_limits(self):
        self.assertEqual(tube_describe.v_hull(20, 10, 0), 0)
        self.assertAlmostEqual(tube_describe.v_hull(20, 10, .2, relativistic=False), 197.867268, places=4)
        # 弱场极限 V = e B² r_a² [1-(r_c/r_a)²]² / (8 m)，并从 V 换算为 kV。
        weak_kv = tube_describe.E_M * 1e-20 * .02**2 * (1 - .5**2)**2 / 8e3
        self.assertAlmostEqual(tube_describe.v_hull(20, 10, 1e-10) / weak_kv, 1, places=6)

    def test_invalid_geometry_is_not_a_cutoff(self):
        for args in [(10, 10, 0.2), (9, 10, 0.2), (20, 0, 0.2), (20, 10, float("nan"))]:
            with self.assertRaises(ValueError):
                tube_describe.v_hull(*args)


class HandbookTests(unittest.TestCase):
    def test_working_line_inverse_keeps_both_algebraic_branches(self):
        # 手册第 67 页 M-530。原书将 d_a 圆整到 3.1 cm，反算时使用未圆整值。
        def diameter(lam):
            return 2 * 8 * lam * math.sqrt(25000 / (1 - .4**2) / (1884 * 8 * lam * 1400 - 4.04e7))

        d = diameter(24)
        self.assertEqual(round(d, 1), 3.1)
        long, short = tube_describe._working_wavelengths(d, 8, .4, 25000, 1400)
        self.assertAlmostEqual(long, 24)
        self.assertTrue(0 < short < long)
        self.assertAlmostEqual(diameter(short), d)
        self.assertAlmostEqual(tube_describe.solve_lambda(d, 8, .4, 25000, 1400), long)
        for sigma, voltage, b in ((1, 25000, 1400), (.4, -1, 1400), (.4, 25000, 1), (.4, 25000, float("inf"))):
            self.assertIsNone(tube_describe.solve_lambda(d, 8, sigma, voltage, b))

    def test_leaf_ratio_ranges_overlap_and_sigma_is_only_empirical(self):
        text = tube_describe.mu_range_note(1.1)
        self.assertIn("约 3 cm", text)
        self.assertIn("约 1 cm", text)
        self.assertIn("不能据此反推波段", text)
        self.assertNotIn("2.5–3.5", text)
        self.assertEqual(tube_describe.sigma_text({"r_tip": float("inf"), "cathode_r": 10, "n": 8}), "")
        sigma = tube_describe.sigma_text({"r_tip": 20, "cathode_r": 8, "n": 8})
        self.assertIn("0.37–0.42", sigma)
        self.assertIn("经验式", sigma)
        self.assertIn("不能推定", sigma)

    def test_bh_real_domain_and_frequency_assumption(self):
        text = tube_describe.bh_derivation_text({"r_tip": 21, "cathode_r": 11, "n": 12}, 5.8, .54)
        self.assertIn("式 7.8", text)
        self.assertIn("应取该模自身频率", text)
        self.assertIn("不给出邻模阈值", text)
        self.assertNotIn("558 kV", text)
        self.assertIn("不能据此判定起振", text)
        with self.assertRaises(ValueError):
            v_bh(20, 21, 11, .54, 1)
        self.assertIsNone(tube_describe.valid_v_bh(20, 21, 11, .54, 1))
        self.assertIsNone(tube_describe.valid_v_bh(5.8, 21, 11, .54, 1.5))


class PromptGeometryTests(unittest.TestCase):
    @staticmethod
    def history(step=60, field='"0", "0", "B"'):
        # 仿照一次重建：删旧发射体，新实体换组件，粒子源同名重建。旋转体先移动 8° 再周向复制。
        return [{"code": c} for c in [
            HISTORY["history"][0]["code"],
            ["With ParticleSource", '.Name "source"', '.ParticleType "electron"', '.AddFace "component1:cathode", "1"', "End With"],
            ['ParticleSource.Delete "source"'], ['Solid.Delete "component1:cathode"'],
            ["With Rotate", '.Name "solid4"', '.Component "a"', '.Material "PEC"', '.Angle "360"',
             '.Point "rc", "0"', '.LineTo "0", "0"', '.LineTo "0", "10"', '.LineTo "rc", "10"', 'End With'],
            ['Solid.ChangeComponent "a:solid4", "b"'],
            ["With ParticleSource", '.Name "source"', '.ParticleType "electron"', '.AddFace "b:solid4", "2"', "End With"],
            ["With Cylinder", '.Name "anode"', '.Material "PEC"', '.InnerRadius "rin"', '.OuterRadius "40"',
             '.Zrange "0", "10"', "End With"],
            ["With Rotate", '.Name "cut"', '.Material "PEC"', '.StartAngle "-10"', '.Angle "20"',
             '.Point "rin", "0"', '.LineTo "40", "0"', '.LineTo "40", "10"', '.LineTo "rin", "10"', "End With"],
            ["With Transform", '.Name "cut"', '.Angle "0", "0", "8"', '.MultipleObjects "False"',
             '.Repetitions "1"', '.Transform "Shape", "Rotate"', "End With"],
            ["With Transform", '.Name "cut"', f'.Angle "0", "0", "{step}"', '.MultipleObjects "True"',
             '.Repetitions "5"', '.Transform "Shape", "Rotate"', "End With"],
            ['Solid.Subtract "anode", "cut"'],
            ["With PredefinedField", '.FieldType "Bconst" ', f'.BFieldVector {field}', "End With"],
        ]]

    def describe(self, **kwargs):
        policy = ColdBO(config(roles=RoleTextTests.ROLES, cavities=6))
        with patch.object(tube_describe, "read_project", return_value=(PARAMETERS["parameters"], self.history(**kwargs))):
            described = tube_describe.describe("", policy)
        return tube_describe.tube_section("", policy, described=described), described[1], described[2]

    def test_shifted_full_circle_and_latest_electron_source(self):
        text, model, info = self.describe()
        self.assertEqual((info["n"], info["cav_center"], info["cathode_r"], info["cathode_r_expr"]), (6, 8, 11, "rc"))
        self.assertNotIn("component1:cathode", text)
        self.assertIn("b:solid4", text)
        self.assertIn("输出形式待核实", text)
        self.assertIn("仅为代数解", text)
        self.assertIn("超出 B-H 适用域", text)
        self.assertIn("Hull 截止", text)
        self.assertNotIn("全腔提取", text)
        for i in range(6):
            self.assertFalse(model.solids["anode"].contains(30, 8 + 60 * i, 5))
            self.assertTrue(model.solids["anode"].contains(30, 38 + 60 * i, 5))

    def test_incomplete_array_is_not_a_cavity_count(self):
        text, _, info = self.describe(step=40)
        self.assertEqual(info, {})
        self.assertNotIn("Buneman-Hartree", text)
        text, _, info = self.describe(step=40, field='"B", "0", "0"')
        self.assertEqual(info, {"field_conflict": True})
        self.assertIn("跳过工作线", text)
        self.assertNotIn("腔数 6 不一致", text)

    def test_signed_voltage_and_ranges_touching_zero_do_not_bias_bo(self):
        from engine import llm_hooks, precheck, task_bo, tube_archive
        for low, value, high, active in [(-610000, -450000, -390000, True), (-610000, 450000, 610000, True),
                                         (0, 450000, 610000, True), (0, -450000, 0, False), (0, 0, 0, False)]:
            with self.subTest(low=low, value=value, active=active):
                cfg = config(roles=RoleTextTests.ROLES, cavities=6, band={"rescue": True, "pullIn": True},
                             physics={"workingRatio": {"n": 6, "rA": 21, "b": .5, "rC": 11}})
                cfg["paramsList"][2] = params("U", low, value, high, active)
                policy = ColdBO(cfg)
                self.assertTrue(policy.voltage_conflict)
                self.assertIsNone(policy.working_ratio_at(policy.anchor))
                self.assertEqual(policy._physics_adjustment([policy.anchor], False).tolist(), [0.])
                self.assertFalse(policy._rescue_ready())
                self.assertEqual(policy._rescue({"x": policy.anchor}), (None, {}))
                self.assertIsNone(precheck.working_ratio_coverage(policy, policy.roles, {}))
                self.assertEqual(tube_archive.working_ratio_window_text(policy, "", {}, tubes=["c10"]), "")
                self.assertNotIn("Buneman-Hartree", tube_describe.tube_facts(policy))
                self.assertIn("工作比填 null", llm_hooks.inrun_prompt(policy, {"records": []}, {"laws": []}))
                self.assertIn("电压幅值（V）", task_bo.startup_reminder(policy, None))
                self.assertTrue(policy.band["pullIn"])
                self.assertIsNotNone(policy.lock_margin)
                self.assertEqual(policy.propose(policy.new_state())["phase"], "baseline")
        cfg["paramsList"][2] = params("U", 0, 450000, 0, False)
        fixed = ColdBO(cfg)
        self.assertFalse(fixed.voltage_conflict)
        self.assertIsNotNone(fixed.working_ratio_at(fixed.anchor))
        self.assertFalse(fixed._rescue_ready())

    def test_contradictory_field_suppresses_magnetic_thresholds(self):
        for field in ('"B", "0", "0"', '"0", "0", "2*B"'):
            text, _, info = self.describe(field=field)
            self.assertTrue(info["field_conflict"])
            self.assertNotIn("Hull 截止", text)
            self.assertNotIn("Buneman-Hartree", text)
            self.assertNotIn("仅为代数解", text)
            self.assertIn("阴-阳极直径比", text)

    def test_hand_filled_physics_is_checked_against_history_even_without_llm(self):
        from engine import task_bo
        for problem in ("磁场", "半径", None):
            with self.subTest(problem=problem):
                roles = dict(RoleTextTests.ROLES)
                cfg = config(roles=roles, cavities=6, band={"rescue": True, "pullIn": True},
                             physics={"workingRatio": {"n": 6, "rA": 21, "b": .5, "rC": 11}})
                history = self.history(field='"B", "0", "0"') if problem == "磁场" else self.history()
                if problem == "半径":
                    # 几何的阳极半径来自 rin=21，角色却指向另一个固定参数。
                    cfg["paramsList"].append(params("other_r", 21, 22, 23, False))
                    roles["anode_inner_radius"] = "other_r"
                policy = ColdBO(cfg)
                candidate = [0., 0., 0.]
                self.assertFalse(policy.needs_tube_parameters())
                self.assertTrue(policy.uses_tube_physics())
                self.assertLess(policy._physics_adjustment([candidate], False)[0], 0.)
                self.assertIsNotNone(policy._rescue({"x": policy.anchor})[0])
                with patch.object(tube_describe, "read_project", return_value=(PARAMETERS["parameters"], history)):
                    task_bo.prepare_warm_start(policy, "", {}, "mock")
                self.assertEqual(policy.field_conflict, problem == "磁场")
                self.assertEqual(policy.radius_conflict, problem == "半径")
                self.assertTrue(policy.band["pullIn"])
                self.assertIsNotNone(policy.lock_margin)
                self.assertEqual(policy.propose(policy.new_state())["phase"], "baseline")
                if problem:
                    self.assertIsNone(policy.working_ratio_at(candidate))
                    self.assertEqual(policy._physics_adjustment([candidate], False).tolist(), [0.])
                    self.assertFalse(policy._rescue_ready())
                    self.assertEqual(policy._rescue({"x": policy.anchor}), (None, {}))
                    reminder = task_bo.startup_reminder(policy, None)
                    for term in (problem, "起振修复", "工作比约束", "保留通用 BO"):
                        self.assertIn(term, reminder)
                else:
                    self.assertLess(policy._physics_adjustment([candidate], False)[0], 0.)
                    self.assertTrue(policy._rescue_ready())
                    self.assertIsNone(task_bo.startup_reminder(policy, None))

    def test_unit_conflicts_and_historical_frequency_units(self):
        self.assertIn("rad", tube_describe.tube_unit_conflict({"angle": "rad"}))
        self.assertIsNone(tube_describe.tube_unit_conflict({"angle": "deg"}))
        h = [{"code": ['Units.Frequency "MHz"']},
             {"caption": "define frequency range", "code": ['Solver.FrequencyRange "1", "20"']},
             {"code": ['Units.Frequency "GHz"']}]
        self.assertIn("1–20 MHz", tube_describe.settings(h)[0])

    def test_box_and_name_tokens(self):
        cell = tube_describe.Cell("box", box=[2, 3, -.1, .1, 10, 20])
        rod = tube_describe.Solid("anode:cathode_rod", "", "PEC", [cell])
        rod.rotations = [0, 90]
        self.assertTrue(rod.contains(2.5, 90, 15))
        self.assertFalse(rod.contains(2.5, 90, 0))
        self.assertFalse(rod.contains(2.5, 45, 15))
        self.assertIn("阴极支撑杆", tube_describe.roles_text({"rod": rod})[-1])
        other = tube_describe.Solid("anode:electrode", "", "PEC", [cell])
        self.assertIn("未匹配", tube_describe.roles_text({"other": other})[-1])


class RoleTextTests(unittest.TestCase):
    ROLES = {"cathode_radius": "rc", "voltage": "U", "anode_inner_radius": "rin", "magnetic_field": "B", "cavity_radius": "cav_r"}

    def test_role_fallback_uses_the_same_values_and_reference_as_the_working_ratio(self):
        wr = {"f0": 2.8, "rA": 20, "rC": 8, "b": .4}
        policy = ColdBO(config(roles=self.ROLES, cavities=6, physics={"workingRatio": wr}))
        policy.set_tube_parameters()
        facts = tube_describe.tube_facts(policy)
        self.assertIn("频率按 2.8 GHz", facts)
        self.assertIn("r_a = 21 mm", facts)
        self.assertIn("基准 11 mm", facts)
        self.assertIn("B = 0.5 T", facts)
        self.assertAlmostEqual(policy.working_ratio_at(policy.anchor), 450 / v_bh(2.8, 21, 11, .5, 3))

    def test_geometry_and_role_fallback_give_the_same_hull_reference(self):
        policy = ColdBO(config(roles=self.ROLES, cavities=6))
        policy.set_tube_parameters()
        described = ("结构", None, {"n": 6, "r_tip": 21., "cathode_r": 11.})
        for text in (tube_describe.tube_section("", policy, described=described), tube_describe.tube_facts(policy)):
            hull, = [line for line in text.splitlines() if "Hull 截止" in line]
            self.assertIn("d_e = (r_a^2 − r_c^2)/(2 r_a)", hull)
            self.assertIn("(e B d_e/(m0 c))^2", hull)
            self.assertIn("740 kV", hull)
            self.assertIn("仅作磁绝缘参考", hull)
            self.assertIn(f"π 模（n = 3）{v_bh(2.9, 21, 11, 0.5, 3):.0f} kV", text)

    def test_role_text_lists_what_is_mapped_and_what_the_user_added(self):
        policy = ColdBO(config(roles=self.ROLES, customRoles=[{"name": "端帽", "param": "B", "note": "挡电子"}]))
        self.assertEqual(tube_describe.role_text(policy).splitlines(), [
            "- 阴极半径：rc（优化变量 8–14，基准 11）", "- 电压：U（优化变量 390000–610000，基准 450000）",
            "- 阳极内半径：rin（固定 21）", "- 轴向磁场：B（固定 0.5）", "- 阳极腔半径：cav_r（优化变量 25.5–32.5，基准 29.3）",
            "用户补充的角色（用户写的说明，告诉你这些参数是什么；只作参考，不是约束）：", "- 端帽（B，固定 0.5）：挡电子"])
        self.assertEqual(tube_describe.role_text(ColdBO(config())), "")             # 默认名一个都不在这根管子的参数表里
        self.assertEqual(tube_describe.role_text(ColdBO(config()), {"voltage": "nope"}), "")          # 参数表里没有的名字不写
        self.assertEqual(tube_describe.role_text(ColdBO(config()), self.ROLES).count("\n"), 4)       # 没有补充角色：只有角色表

    def test_tube_facts_give_the_derivation_the_structure_table_would_give(self):
        """读不出结构时的管型要点：腔数、角色对应的三个数，加上同一段算法算出的间隙、σ 范围、B-H 阈值；写明哪些没读到。"""
        policy = ColdBO(config(roles=self.ROLES, cavities=6))
        policy.set_tube_parameters()
        facts = tube_describe.tube_facts(policy)
        for piece in ("管型要点（没有读出工程的结构", "- 腔数 N = 6（手填）", "- 阳极内半径 r_a：rin，固定 21",
                      "- 阴极半径 r_c：rc，优化变量 8–14，基准 11", "- 轴向磁场 B：B，固定 0.5",
                      "没有读到的：腔的形状和尺寸、开口位置和输出形式",
                      "本地推导（按上面这几个数算出；r_a = 21 mm 是叶片顶端半径，r_c = rc（基准 11 mm），N = 6",
                      "- 互作用间隙 r_a − r_c = 10.00 mm。", "没有 N = 6",
                      f"π 模（n = 3）{v_bh(2.9, 21, 11, 0.5, 3):.0f} kV",
                      "这些量随 r_a、r_c 变化，改 rc、anode 内半径 时请按上面的公式重算"):
            self.assertIn(piece, facts, piece)
        self.assertNotIn("它是优化变量", facts)                                  # rin 是固定参数
        self.assertEqual(tube_describe.tube_info(policy)["b_expr"], "B")          # 磁场参数的本名跟着角色走
        # 缺数就不硬说：没有腔数、没有频率目标
        policy = ColdBO(config(roles=self.ROLES))
        policy.set_tube_parameters()
        self.assertEqual((tube_describe.tube_info(policy), tube_describe.tube_facts(policy)), (None, ""))
        cfg = config(roles=self.ROLES, cavities=6)
        cfg["targetsList"].pop()
        policy = ColdBO(cfg)
        policy.set_tube_parameters()
        self.assertIsNotNone(tube_describe.tube_info(policy))
        self.assertEqual(tube_describe.tube_facts(policy), "")


if __name__ == "__main__":
    unittest.main()
