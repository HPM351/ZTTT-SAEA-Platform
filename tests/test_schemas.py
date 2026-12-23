"""任务配置的入口契约：后端入库前做 model_dump()，模型里没声明的字段会被悄悄丢掉，
所以任务运行器要读的键都必须在 schemas 里声明（旧版 skopt BO 的四个采集函数设置、ColdBO 的五个透传开关）。"""
import unittest

from schemas import BoConfig, OptimizationConfig


class ConfigSchemaTests(unittest.TestCase):
    def config(self, bo):
        return OptimizationConfig(
            cstPath=r"F:\models\tube.cst", taskName="契约", env={"stableTime": 1.0},
            paramsList=[{"id": "1", "name": "Va", "min": 400e3, "max": 600e3, "val": 500e3, "opt": True}],
            algo={"type": "BO", "nPop": 2, "nGen": 2, "bo": bo})

    def test_new_optimization_requires_a_numeric_fixed_window_start(self):
        data = self.config({}).model_dump()
        for start in (0, 0.125, 20):
            env = OptimizationConfig(**{**data, "env": {"stableTime": start}}).env
            self.assertTrue(env.useStableTime)
            self.assertEqual(env.stableTime, start)
        for start in (None, False, True, -1, "", "0", float("inf"), float("nan")):
            with self.subTest(start=start), self.assertRaises(ValueError):
                OptimizationConfig(**{**data, "env": {"stableTime": start}})

    def test_dump_keeps_the_fields_the_skopt_bo_reads(self):
        bo = self.config({"useAutoAcq": False, "acqFunc": "LCB", "kappa": 3.0, "xi": 0.02}).model_dump()["algo"]["bo"]
        self.assertEqual({k: bo[k] for k in ("useAutoAcq", "acqFunc", "kappa", "xi")},
                         {"useAutoAcq": False, "acqFunc": "LCB", "kappa": 3.0, "xi": 0.02})

    def test_dump_keeps_the_pass_through_switches_for_cold_bo(self):
        switches = {"band": {"enabled": False}, "lock": {"margin": 0.03, "soft": True, "restartFree": True},
                    "anchor": {"radius": 0.1}, "trust": {"challengers": False, "margin": 0.1, "steps": 2},
                    "roles": {"voltage": "Va"}, "discernible": 0.12, "jointPerturbation": False}
        bo = self.config(dict(switches, physics={"workingRatio": {"low": 0.9}, "quota": {"count": 5, "every": 5}})).model_dump()["algo"]["bo"]
        for key, value in dict(switches, physics={"workingRatio": {"low": 0.9}, "quota": {"count": 5, "every": 5}}).items():
            self.assertEqual(bo[key], value, key)

    def test_dump_keeps_the_cavity_count_and_the_custom_roles(self):
        switches = {"cavities": 12, "customRoles": [{"name": "端帽", "param": "Va", "note": "补充角色"}]}
        bo = self.config(switches).model_dump()["algo"]["bo"]
        for key, value in switches.items():
            self.assertEqual(bo[key], value, key)                              # 12-21 加的两个键：不声明就会在入库前被丢掉
        for bad in ({"cavities": 1}, {"cavities": 2.5}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.config(bad)                                               # 腔数小于 2 或不是整数：入口就拦住

    def test_defaults_survive_the_dump(self):
        bo = self.config({}).model_dump()["algo"]["bo"]
        self.assertEqual(BoConfig().model_dump(), bo)
        self.assertIsNone(bo["band"])          # 不传就是引擎的默认值（模块 1、模块 2、挑战者开着）
        self.assertIsNone(bo["trust"])
        self.assertIsNone(bo["discernible"])   # 不传 = 带宽的 1/3（引擎的默认值）
        self.assertIsNone(bo["jointPerturbation"])   # 不传 = 开局带联合扰动点
        self.assertTrue(bo["useAutoAcq"])

    def test_deleted_keys_are_tolerated_and_dropped(self):
        bo = self.config({"initDesign": "axial", "pauseAfterSensitivity": True, "stageAPriors": [{"name": "Va"}],
                          "targetPull": {"weight": 0.5}, "lawAssist": {"pairs": True}, "tilt": {"share": 0.3}}).model_dump()["algo"]["bo"]
        for key in ("initDesign", "pauseAfterSensitivity", "stageAPriors", "targetPull", "lawAssist", "tilt"):
            self.assertNotIn(key, bo, key)
        assist = self.config({"llmAssist": {"spaceAudit": True, "useKb": True, "policyInterval": 5, "candidates": True,
                                            "model": "x", "thinking": "enabled",
                                            "quota": {"effort": "low", "model": "m2"}}}).model_dump()["algo"]["bo"]["llmAssist"]
        for key in ("spaceAudit", "useKb", "policyInterval", "candidates", "model", "thinking"):
            self.assertNotIn(key, assist, key)           # 旧存档里带着这些键照样能读，读进来就丢掉
        self.assertEqual(assist["quota"], {"effort": "low", "model": "m2"})

    def test_bo_online_remains_a_cold_bo_alias(self):
        from engine.bo_cold import COLD_BO_TYPES, ColdBO
        self.assertIn("BO-ONLINE", COLD_BO_TYPES)
        payload = self.config({}).model_dump()
        payload["algo"]["type"] = "BO-ONLINE"
        payload["targetsList"] = [{"name": "Eff", "path": "eff", "mode": "maximize"}]
        self.assertEqual(ColdBO(payload).config["algo"]["type"], "BO-ONLINE")


if __name__ == "__main__":
    unittest.main()
