"""Synthetic model/manifest and historical-data checks, without a live CST or database."""
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import HTTPException
from sklearn.preprocessing import StandardScaler
from engine import nn_service as nn


class HistoryBindingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "dataset.json"
        self.config = {"model_id": "tube", "model_snapshot": {
            "version": "v1", "display_name": "test",
            "input_features": [{"cst_name": "dx"}, {"cst_name": "dy"}],
            "outputs": [{"name": "Power", "display": "输出 (MW)", "model_index": 0}],
        }}

    def read(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8-sig")
        return nn._history_samples(self.path, self.config)

    def test_bound_single_head_dataset_accepts_scalar_labels(self):
        for key in ("Y_power", "Y"):
            self.assertEqual(self.read({**self.config, "X": [[0, 2]], key: [0]}), ([[0, 2]], [[0]]))

    def test_replay_skips_missing_peaks_and_failed_classifications_only(self):
        self.config["model_snapshot"]["outputs"] = [{"name":"Frequency"}, {"name":"Class_Logit"}]
        data = {**self.config, "X": [[0, 1], [2, 4], [5, 7]], "Y": [[-1, 1], [4.8, -1], [4.85, 1]]}
        self.assertEqual(self.read(data), ([[5, 7]], [[4.85, 1]]))

    def test_online_training_threshold_is_stricter_than_batch_penalty(self):
        target = dict(name="Power", mode="maximize", extractMethod="time_mean", path="P",
                      constraints=dict(enable=True, max_fluc=10, fluc_type="relative"))
        for measured, expected in [(.1, True), (.10000000000000002, True), (.20, False), (None, False)]:
            self.assertEqual(nn._verified_reading({"Power": 100, "Power_fluc_rel": measured},
                                                  [target], [{"name":"Power"}])[1], expected)

    def test_unbound_or_wrong_order_units_version_are_never_replayed(self):
        data = {"X": [[0, 2]], "Y_power": [0]}
        wrong_order = deepcopy(self.config)
        wrong_order["model_snapshot"]["input_features"].reverse()
        wrong_unit = deepcopy(self.config)
        wrong_unit["model_snapshot"]["outputs"][0]["display"] = "输出 (W)"
        wrong_version = deepcopy(self.config)
        wrong_version["model_snapshot"]["version"] = "v2"
        for source in ({}, {**self.config, "model_id": "different"}, wrong_order, wrong_unit, wrong_version):
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.read({**source, **data})

    def test_invalid_later_rows_and_mismatched_sample_counts_fail_closed(self):
        for x, y in [([[0, 1], [2, 3]], [1]), ([[0, 1], [2]], [1, 2]),
                     ([[0, 1], [2, 3]], [[0], [1, 2]]), ([[0, 1]], [float("nan")]),
                     ([[float("inf"), 1]], [0])]:
            with self.subTest(x=x, y=y), self.assertRaises(ValueError):
                self.read({**self.config, "X": x, "Y": y})

    def test_frequency_target_requires_explicit_value_and_valid_scale(self):
        with patch.dict(nn.NN_STATE, model_id="model", config={}, outputs_config=[]):
            for value, scale in [(None, 1), (0, 1), (1, 0)]:
                with self.assertRaises(HTTPException) as caught:
                    nn._bind_model_config({"param_names": ["x"], "online": {"targetsList": [
                        {"mode": "target", "name": "f", "extractMethod": "freq_peak",
                         "target_val": value, "reference_scale": scale}]}})
                self.assertEqual(caught.exception.status_code, 422)

    def test_online_monitor_keeps_source_units_and_explicit_frequency_conversion(self):
        target = {"name": "f", "path": "synthetic", "extractMethod": "time_fft",
                  "quantity": "frequency", "sourceUnit": "MHz", "sourceFrequencyUnit": "MHz",
                  "outputUnit": "GHz", "multiplier": 0.001}
        with patch.dict(nn.NN_STATE, model_id="model", config={}, outputs_config=[{"name": "f"}]):
            online = {"enable": True, "useStableTime": False, "targetsList": [target]}
            config = nn._bind_model_config({"param_names": ["x"], "online": online})
            self.assertEqual(nn._monitor_config(config)["online"], online)
            for change in [{"multiplier": -1}, {"sourceFrequencyUnit": "GHz"}]:
                with self.assertRaises(HTTPException) as caught:
                    nn._bind_model_config({"param_names": ["x"], "online": {
                        **online, "targetsList": [{**target, **change}]}})
                self.assertEqual(caught.exception.status_code, 422)

    def test_duplicate_channels_are_rejected(self):
        with self.assertRaises(HTTPException):
            nn._output_map([{"name": "x", "model_index": 1}, {"name": "y", "index": 1}])

    def test_measurement_validity_does_not_depend_on_absolute_score(self):
        targets = [{"name": "loss", "mode": "minimize", "reference_scale": 1},
                   {"name": "freq", "mode": "display_only", "extractMethod": "time_fft"}]
        outputs = [{"name": "loss"}, {"name": "freq"}]
        score, valid = nn._verified_reading({"loss": 1e6, "freq": 10}, targets, outputs)
        self.assertLess(score, -10000)
        self.assertTrue(valid)
        self.assertFalse(nn._verified_reading({"loss": 1, "freq": -1}, targets, outputs)[1])


@unittest.skipUnless(nn.TORCH_AVAILABLE, "Optional PyTorch unavailable")
class ScanPortabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mock = patch.object(nn, "_require_torch")
        mock.start()
        self.addCleanup(mock.stop)
        self.outputs = [{"name": "Frequency", "index": 1, "needs_inverse": False},
                        {"name": "Power", "model_index": 0, "needs_inverse": True}]
        state = patch.dict(nn.NN_STATE, model_id="other-tube", outputs_config=self.outputs,
                           config={"input_features": [{"cst_name": "dx"}, {"cst_name": "dy"}]},
                           model=lambda x: (x[:, :1], x[:, 1:]),
                           scaler_X=StandardScaler().fit([[-1, -1], [1, 1]]),
                           scaler_y=StandardScaler().fit([[8], [12]]))
        state.start()
        self.addCleanup(state.stop)

    async def scan(self, **override):
        data = dict(model_id="other-tube", base_params={"dy": 100, "dx": 3},
                    scan_x="dx", scan_y="dy", x_min=1, x_max=2, y_min=4, y_max=5,
                    target_name="Power", grid_size=2)
        return (await nn.generate_3d_scan(nn.ScanRequest(**{**data, **override})))["surface_data"]

    async def test_manifest_overrules_old_power_index_and_client_key_order(self):
        self.assertEqual(await self.scan(target_index=1, needs_inverse=False),
                         [[1, 4, 12], [2, 4, 14], [1, 5, 12], [2, 5, 14]])
        self.assertEqual((await self.scan(target_name="Frequency", target_index=2, needs_inverse=True))[0],
                         [1, 4, 4])
        single = await nn.predict_single(nn.PredictRequest(features=[1, 4], target_index=0))
        self.assertEqual(single["raw_predictions"], [12, 4])

    async def test_implicit_position_in_multihead_manifest(self):
        self.outputs[:] = [{"name": "a"}, {"name": "b", "needs_inverse": True}]
        single = await nn.predict_single(nn.PredictRequest(features=[1, 4], target_index=1))
        self.assertEqual(single["raw_predictions"], [1, 18])
        self.assertEqual((await self.scan(target_name="b"))[0][-1], 18)

    async def test_single_head_efficiency_and_explicit_scale(self):
        nn.NN_STATE["model"] = lambda x: x[:, :1] / 2
        head = {"name": "Efficiency", "display": "效率(%)", "needs_inverse": False}
        self.outputs[:] = [head]
        self.assertEqual((await self.scan(target_name="Efficiency"))[0][-1], 50)
        head["scale_factor"] = 1
        self.assertEqual((await self.scan(target_name="Efficiency"))[0][-1], .5)

    async def test_wrong_model_and_unknown_names_fail_before_inference(self):
        for changes, status in [({"model_id": "previous"}, 409), ({"target_name": "lost"}, 422),
                                ({"scan_x": "dy"}, 422), ({"base_params": {"dx": 1, "dz": 2}}, 422)]:
            with self.assertRaises(HTTPException) as caught:
                await self.scan(**changes)
            self.assertEqual(caught.exception.status_code, status)
        for changes, status in [({"model_id": "previous"}, 409), ({"param_names": ["dy", "dx"]}, 422)]:
            with self.assertRaises(HTTPException) as caught:
                await nn.predict_single(nn.PredictRequest(features=[1, 4], **changes))
            self.assertEqual(caught.exception.status_code, status)
