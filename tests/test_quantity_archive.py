"""归档物理量由目标定义，不依赖用户填写的标签或模板倍率。"""
import unittest
from types import SimpleNamespace

from engine.tube_archive import metric_definition


class QuantityArchiveTests(unittest.TestCase):
    def test_metric_scales_start_at_stored_output_units(self):
        policy = SimpleNamespace(objective="eta", targets={
            "eta": {"quantity": "efficiency", "sourceUnit": "%", "outputUnit": "1", "multiplier": .01},
            "probe": {"quantity": "power", "sourceUnit": "W", "outputUnit": "MW", "multiplier": 1e-6},
        })
        self.assertEqual(metric_definition(policy, "eff"), ("eta", 100.))
        self.assertEqual(metric_definition(policy, "pw"), ("probe", .001))
        policy.targets["probe"].update(outputUnit="mW", multiplier=1000)
        self.assertEqual(metric_definition(policy, "pw"), ("probe", 1e-12))

    def test_typed_metric_never_falls_back_to_a_name_or_template_multiplier(self):
        policy = SimpleNamespace(objective="a", targets={
            "效率 (%)": {"quantity": "power", "outputUnit": "GW"},
            "a": {"quantity": "efficiency", "multiplier": 100},
        })
        self.assertEqual(metric_definition(policy, "eff"), ("a", None))
        self.assertEqual(metric_definition(policy, "pw"), ("效率 (%)", 1.))
        policy.targets["a"]["outputUnit"] = "%"
        policy.targets["b"] = {"quantity": "efficiency", "outputUnit": "1"}
        self.assertEqual(metric_definition(policy, "eff"), ("a", 1.))
        policy.objective = "效率 (%)"
        self.assertEqual(metric_definition(policy, "eff"), (None, None))
