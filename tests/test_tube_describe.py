"""工程建模历史树的读取（engine/tube_describe.py 的 read_project，12-21）：工程文件夹在就读文件夹，不在就从 .cst 文件内部读；
“物理角色”一栏的文字（role_text）和读不出结构时的管型要点（tube_facts）。全程不碰 CST，.cst 是按 CST 的写法现造的。"""
import json
import struct
import unittest
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory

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

    def test_the_project_folder_is_read_when_it_exists(self):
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

    def test_the_folder_wins_where_it_exists_and_the_file_fills_the_rest(self):
        """CST 打开后只写了参数表、历史树还在包里的工程（本机那份 12 腔副本就是这样）：参数表用文件夹里的，历史树从包里取。"""
        write_cst(self.cst, FILES)
        model = self.cst.with_suffix("") / "Model"
        model.mkdir(parents=True)
        (model / "Parameters.json").write_text(json.dumps({"parameters": [{"name": "r", "value": "3"}]}), encoding="utf-8")
        self.assertEqual(tube_describe.read_project(str(self.cst)), ([{"name": "r", "value": "3"}], HISTORY["history"]))

    def test_no_history_anywhere_is_still_a_file_not_found_error(self):
        with self.assertRaises(FileNotFoundError):
            tube_describe.read_project(str(self.cst))                       # 文件本身不存在
        write_cst(self.cst, {"Model/Parameters.json": FILES["Model/Parameters.json"]})
        with self.assertRaisesRegex(FileNotFoundError, "ModelHistory.json"):
            tube_describe.read_project(str(self.cst))                       # 包里也没有历史树
        self.assertEqual(tube_describe._packed_entries(self.folder, ("Model/Parameters.json",)), {})   # 不是文件：不抛


class RoleTextTests(unittest.TestCase):
    ROLES = {"cathode_radius": "rc", "voltage": "U", "anode_inner_radius": "rin", "magnetic_field": "B", "cavity_radius": "cav_r"}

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
