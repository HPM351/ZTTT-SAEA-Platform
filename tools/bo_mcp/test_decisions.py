"""Run with the isolated MCP Python. No CST, network or persistent database needed."""
import copy
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from draft import Budget, Constraints, Goal, Strategy, Variables, compile_decisions  # noqa: E402


class DecisionsTest(unittest.TestCase):
    def setUp(self):
        brief = json.loads((HERE / "brief.example.json").read_text(encoding="utf-8"))
        self.eff = dict(brief["objective"], path=r"Tables\1D Results\Eff")
        self.power = dict(self.eff, name="功率 (GW)", quantity="power", path=r"Tables\1D Results\AVGpower",
                          source_unit="W", output_unit="GW")
        self.frequency = brief["frequency"]
        self.constraints = dict(stable_time=0, time_unit="ns", frequency=self.frequency,
                                fluctuation={"enabled": True, "mode": "relative", "limit": 10})
        self.facts = {"parameters": {"fixed": 1.231, "radius": 10}, "projectRevision": "a" * 64,
                      "cstPath": "D:/example.cst", "projectUnits": {"time": "ns"},
                      "paths": [self.eff["path"], r"Tables\1D Results\Power", self.power["path"],
                                self.frequency["path"]]}
        self.parts = dict(objective=Goal(task_name="演示", objective=self.eff),
                          variables=Variables(variables=brief["variables"]),
                          constraints=Constraints(**self.constraints), strategy=Strategy(llm=True, basis="确认"),
                          budget=Budget(max_calls=48, basis="确认"))

    def compile(self, **kwargs):
        config, units = compile_decisions({**self.parts, **kwargs}, self.facts)
        self.assertEqual(len(config["targetsList"]), len(units))
        return config

    def test_five_seed_defaults_and_fixed_values(self):
        original = copy.deepcopy(self.facts)
        config = self.compile()
        self.assertEqual(self.facts, original)
        self.assertEqual(config["env"]["stableTime"], 0)
        self.assertEqual(config["paramsList"][1], dict(id="p1", name="fixed", opt=False,
                                                      val=1.231, min=1.231, max=1.231))
        bo = config["algo"]["bo"]
        self.assertEqual((bo["hybridRandom"], bo["confirmationMode"], bo["parameterDecimals"]), (12, "off", 2))
        self.assertEqual(bo["confirmationCount"], 0)
        with self.assertRaises(ValueError):
            Budget(max_calls=40, spread=5, confirm=1, basis="不允许自动复核")
        self.assertTrue(bo["jointPerturbation"])
        self.assertEqual(bo["trust"], {"challengers": True, "margin": .15})
        self.assertEqual(bo["reuse"], dict(enabled=True, verify=0))
        self.assertTrue(bo["band"]["pullIn"] and bo["band"]["rescue"] and bo["lock"]["enabled"])
        self.assertEqual(bo["physics"]["workingRatio"], dict(enabled=True, low=.9, high=1.3, throughout=True))
        self.assertEqual(bo["physics"]["quota"], dict(count=5, every=5))
        self.assertEqual(bo["llmAssist"], dict(enabled=True, precheck=True, report=True,
                                              warmStart=dict(count=4, structure="geometry", afterSpread=True)))
        self.assertFalse(set(bo) & {"roles", "cavities", "precheckId"})
        self.assertNotIn("basis", json.dumps(config, allow_nan=False))

    def test_paired_time_signals_and_both_directions(self):
        for main, other in [(self.power, self.eff), (self.eff, self.power)]:
            cfg = self.compile(objective=Goal(task_name="test", objective=main))
            primary, companion, freq = cfg["targetsList"]
            self.assertEqual([primary["mode"], companion["mode"], freq["mode"]],
                             ["maximize", "constraint_only", "target"])
            self.assertEqual(cfg["algo"]["bo"]["objective"], primary["name"])
            self.assertEqual(companion["path"], other["path"])
            self.assertEqual(companion["constraints"], primary["constraints"])
            self.assertEqual(companion["constraints"]["max_fluc"], 10)
            self.assertEqual(companion["constraints"]["fluc_type"], "relative")
            self.assertTrue(all(companion["constraints"][k] is None for k in ("min", "max", "max_diff")))

    def test_missing_standard_path_requires_decision(self):
        self.facts["paths"] = [self.eff["path"], self.frequency["path"], r"Tables\1D Results\O1_AVG"]
        with self.assertRaisesRegex(ValueError, "companion"):
            self.compile()
        with self.assertRaisesRegex(ValueError, "basis"):
            Constraints(**self.constraints, paired=False)
        confirmed = Constraints(**self.constraints, paired=False, basis="已确认仅检查效率")
        self.assertEqual(len(self.compile(constraints=confirmed)["targetsList"]), 2)
        other = dict(self.power, name="总功率", path="custom/total")
        self.facts["paths"].append(other["path"])
        target = self.compile(constraints=Constraints(**self.constraints, companion=other))["targetsList"][1]
        self.assertEqual(target["path"], other["path"])
        for bad in [dict(other, quantity="efficiency"), dict(other, path=self.eff["path"]),
                    dict(other, path=self.frequency["path"]), dict(other, name=self.eff["name"]),
                    dict(other, path="missing"), dict(other, method="0d_scalar")]:
            with self.subTest(case=bad), self.assertRaises(ValueError):
                self.compile(constraints=Constraints(**self.constraints, companion=bad))

    def test_preserves_reference_identity_and_zero(self):
        self.facts["reference"] = {"targets": [
            dict(name=t["name"], path=t["path"], multiplier=scale, extractMethod="time_mean",
                 constraints=dict(enable=True, max_fluc=5)) for t, scale in ((self.eff, 100), (self.power, 1e-9))]}
        updated = dict(self.constraints, fluctuation={"enabled": True, "mode": "relative", "limit": 0})
        for item in self.compile(constraints=Constraints(**updated))["targetsList"][:2]:
            self.assertNotIn("quantity", item)
            self.assertEqual(item["constraints"]["max_fluc"], 0)
        for f in (dict(enabled=False), dict(enabled=True, mode="absolute", limit=3.2)):
            updated["fluctuation"] = f
            self.assertEqual(len(self.compile(constraints=Constraints(**updated))["targetsList"]), 2)

    def test_explicit_small_budget_and_disabled_modules(self):
        constraints = Constraints(**dict(self.constraints, frequency=None))
        strategy = Strategy(llm=False, history=False, basis="预算受限", joint_perturbation=False,
                            round_to_2=False, challengers=False)
        budget = Budget(max_calls=3, spread=1, confirm=0, basis="流程检查")
        cfg = self.compile(strategy=strategy, constraints=constraints, budget=budget)
        self.assertEqual(cfg["algo"]["nGen"], 1)
        bo = cfg["algo"]["bo"]
        for key in ("llmAssist", "reuse", "band", "lock"):
            self.assertFalse(bo[key]["enabled"])
        self.assertEqual(bo["physics"], {"workingRatio": False})
        self.assertIsNone(bo["parameterDecimals"])
        self.assertEqual(bo["trust"], {"challengers": False})
        with self.assertRaisesRegex(ValueError, "频带"):
            self.compile(strategy=Strategy(llm=False, basis="无频带", lock=True), constraints=constraints)
        with self.assertRaisesRegex(ValueError, "复验"):
            self.compile(strategy=strategy, budget=Budget(max_calls=48, verify=1, basis="复验"))

    def test_independent_limits_and_sideband(self):
        requested = dict(self.constraints,
                         frequency=dict(self.frequency, max_side_ratio_pct=0, max_diff_ghz=0.2),
                         objective_bounds={"min": 0, "max": 100},
                         companion=self.power, companion_bounds={"min": 0.2},
                         companion_fluctuation={"enabled": True, "mode": "relative", "limit": 25})
        cfg = self.compile(constraints=Constraints(**requested))
        eff, power, frequency = cfg["targetsList"]
        self.assertEqual([t["mode"] for t in cfg["targetsList"]], ["maximize", "maximize", "target"])
        self.assertEqual(cfg["algo"]["bo"]["objective"], eff["name"])
        for t, values in [(eff, (0, 100, 10)), (power, (0.2, None, 25)), (frequency, (None, None, None))]:
            bounds = t["constraints"]
            self.assertTrue(bounds["enable"])
            self.assertEqual((bounds["min"], bounds["max"], bounds["max_fluc"]), values)
        self.assertEqual(frequency["tolerance"], self.frequency["tolerance_ghz"])
        self.assertEqual(frequency["constraints"]["max_side_ratio"], 0)
        self.assertEqual(frequency["constraints"]["max_diff"], 0.2)
        self.assertEqual(power["multiplier"], 1e-9)
        del requested["companion_fluctuation"]
        same = self.compile(constraints=Constraints(**requested))["targetsList"][1]
        self.assertEqual((same["mode"], same["constraints"]["max_fluc"]), ("maximize", 10))

    def test_primary_and_secondary_limits_are_distinct(self):
        base = dict(self.constraints, fluctuation={"enabled": False},
                    companion=self.eff, companion_bounds={"min": 40})
        power = Goal(task_name="功率", objective=self.power)
        for fluc in [None, {"enabled": True, "mode": "absolute", "limit": 3}]:
            c = Constraints(**dict(base, companion_fluctuation=fluc))
            cfg = self.compile(objective=power, constraints=c)
            primary, secondary = cfg["targetsList"][:2]
            self.assertEqual(cfg["algo"]["bo"]["objective"], primary["name"])
            self.assertFalse(primary["constraints"]["enable"])
            self.assertEqual(secondary["constraints"]["min"], 40)
            self.assertEqual(secondary["constraints"]["max_fluc"], 3 if fluc else None)
            if fluc:
                self.assertEqual(secondary["constraints"]["fluc_type"], "absolute")
        sole = Constraints(**dict(self.constraints, paired=False, basis="用户仅要求主项波动",
                                  companion=self.eff, companion_bounds={"min": 40}))
        extra = self.compile(objective=power, constraints=sole)["targetsList"][1]
        self.assertEqual(extra["constraints"]["min"], 40)
        self.assertIsNone(extra["constraints"]["max_fluc"])

    def test_invalid_bounds_and_secondary_combinations(self):
        for change in [dict(objective_bounds={}), dict(objective_bounds={"min":1,"max":1}),
                       dict(objective_bounds={"min":2,"max":1}), dict(objective_bounds={"min":True}),
                       dict(companion_bounds={"min": 1}), dict(companion_fluctuation={"enabled":True}),
                       dict(companion=self.power, companion_fluctuation={"enabled":False}),
                       dict(companion=self.power, companion_fluctuation={"enabled":False}, paired=True),
                       dict(companion=self.power, companion_bounds={"max":float("nan")}),
                       dict(frequency=dict(self.frequency, max_diff_ghz=0)),
                       dict(frequency=dict(self.frequency, max_side_ratio_pct=-1))]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.compile(constraints=Constraints(**dict(self.constraints, **change)))

    def test_centered_slot(self):
        self.facts["parameters"].update(slot_z1=1., slot_z2=6., length=9.)
        v = Variables(variables=[dict(name="slot_z2", low=4, high=7, basis="已明确")])
        slot = dict(start="slot_z1", end="slot_z2", height="length")
        def make(**args):
            return Strategy(llm=False, basis="固定中心", **args)
        cfg = self.compile(strategy=make(centered_slot=True), variables=v)
        self.assertTrue(cfg["algo"]["bo"]["centeredSlot"])
        cfg = self.compile(strategy=make(centered_slot=True, slot_parameters=slot), variables=v)
        self.assertEqual(cfg["algo"]["bo"]["slotParameters"], slot)
        for invalid in [dict(slot_parameters=slot),
                        dict(centered_slot=True, slot_parameters=dict(slot, height="bad")),
                        dict(centered_slot=True, slot_parameters=dict(slot, end="slot_z1")),
                        dict(centered_slot=True, slot_parameters=dict(slot, start="unknown")),
                        dict(centered_slot=True, slot_parameters=dict(slot, height="slot_z1"))]:
            with self.assertRaises(ValueError):
                self.compile(variables=v, strategy=make(**invalid))
        with self.assertRaises(ValueError):
            self.compile(strategy=make(centered_slot=True))

    def test_custom_roles_and_llm_options(self):
        strategy = Strategy(llm=True, basis="授权范围", control=True, quota=False, after_spread=False,
                            report=False, seed=0, challenge_margin_pct=0, cavities=10, roles=dict(cavity_radius="radius"))
        bo = self.compile(strategy=strategy)["algo"]["bo"]
        self.assertEqual(bo["llmAssist"]["warmStart"], dict(count=4, structure="geometry", archive=False,
                                                           laws=[], windowTubes=[]))
        self.assertNotIn("quota", bo["physics"])
        self.assertEqual((bo["seed"], bo["trust"]["margin"], bo["cavities"]), (0, 0, 10))
        self.assertEqual(bo["roles"], dict(cavity_radius="radius"))
        with self.assertRaisesRegex(ValueError, "物理角色"):
            self.compile(strategy=Strategy(llm=False, basis="角色", roles=dict(cavity_radius="absent")))
        with self.assertRaisesRegex(ValueError, "铺开"):
            self.compile(strategy=Strategy(llm=True, basis="名额", warm_count=15))

    def test_rejects_wrong_step_or_unconfirmed_settings(self):
        for d in (dict(), dict(llm=1), dict(llm=False, control=True), dict(llm=False, quota=True),
                  dict(llm=True, cavities=3), dict(llm=True, roles={"not-a-role": "radius"}),
                  dict(llm=True, roles=dict(voltage="fixed", magnetic_field="fixed")),
                  dict(llm=True, band=False, rescue=True), dict(llm=True, quota=False, quota_every=2),
                  dict(llm=True, seed=2**32), dict(llm=True, precheckId="fake")):
            with self.subTest(fields=d), self.assertRaises(ValueError):
                Strategy(basis="确认", **d)
        with self.assertRaises(ValueError):
            Goal(task_name="test", objective=dict(self.eff, fluctuation={"enabled": False}))
        with self.assertRaises(ValueError):
            Constraints(**self.constraints, companion=dict(self.power, fluctuation={"enabled": False}))
        with self.assertRaises(ValueError):
            Budget(max_calls=3, basis="未留搜索点")
        with self.assertRaises(ValueError):
            Budget(max_calls=100, spread=61, basis="超过完全模式上限")
        with self.assertRaises(ValueError):
            Variables(variables=[dict(name="radius", low=4., high=3., basis="错误边界")])
        for f in (dict(), dict(enabled=False, limit=1), dict(enabled=True, mode="relative")):
            with self.assertRaises(ValueError):
                Constraints(**dict(self.constraints, fluctuation=f))
        with self.assertRaisesRegex(ValueError, "0D"):
            self.compile(objective=Goal(task_name="test", objective=dict(self.eff, method="0d_scalar")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
