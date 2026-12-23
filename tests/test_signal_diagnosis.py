"""逐点信号诊断的离线用例：确定性波形，不打开 CST、不求解、不读库。

波形全部由固定的采样步长与固定种子的噪声生成，所以每条断言都是可复现的字面量。
"""
import unittest

import numpy as np

from engine.signal_diagnosis import (
    KIND_LABELS, SIGNAL_KINDS, WEAK_SNR, diagnose, diagnose_spectrum, _steady_span, _window,
)

BAND = (5.75, 0.2)          # 目标频带（中心，半宽），与提取时同一组数

STEP = 0.01                      # 采样间隔，原时间轴单位


def times(n):
    return np.arange(n) * STEP


def rng_noise(n, seed=7):
    """固定种子的噪声：同一台机器上重跑得到同一条曲线。"""
    return np.random.default_rng(seed).normal(0.0, 1.0, n)


def steady(n=1600, freq=5.75):
    """平稳振荡：全程等幅，没有起振过程也没有后段变化。"""
    t = times(n)
    return t, np.sin(2 * np.pi * freq * t)


def delayed(n=1600, freq=5.75, onset=0.4, gain=1.0):
    """延迟起振：前半段只有噪声，onset 之后才起振。"""
    t = times(n)
    cut = int(n * onset)
    y = 0.02 * rng_noise(n)
    y[cut:] += np.sin(2 * np.pi * freq * t[cut:])
    return t, y


def weak(n=1600, freq=5.75):
    """弱信号：振荡幅度远小于记录自身的抖动。"""
    t = times(n)
    return t, 0.02 * np.sin(2 * np.pi * freq * t) + rng_noise(n)


def split_peak(n=1600, freq=5.75):
    """异常多峰：带内主峰旁边有一个几乎同高的竞争模。

    两个频率都落在频谱格点上（记录长 16 s，格点 1/16 GHz），免得泄漏把峰高摊薄。
    """
    t = times(n)
    return t, np.sin(2 * np.pi * freq * t) + 0.95 * np.sin(2 * np.pi * 6.875 * t)


def off_band(n=1600):
    """有效带外峰：能量集中在带外，带内几乎没有峰。"""
    t = times(n)
    return t, np.sin(2 * np.pi * 7.7 * t)


def unstable(n=1600, freq=5.75):
    """后段失稳：最后四分之一段的摆幅比前段大一倍。"""
    t = times(n)
    y = np.sin(2 * np.pi * freq * t)
    y[int(n * 0.75):] *= 3.0
    return t, y


class SteadyTests(unittest.TestCase):
    def test_steady_oscillation_is_neither_weak_nor_anomalous(self):
        t, y = steady()
        report = diagnose(t, y, stable_start=8.0, band=BAND)
        self.assertEqual(report["kind"], "oscillating")
        self.assertEqual(report["label"], KIND_LABELS["oscillating"])
        self.assertEqual(report["samples"], len(y))
        # 全程等幅：没有起振过程，起点就已在振荡
        self.assertAlmostEqual(report["onset"]["time"], float(t[0]))
        self.assertIn("全程", "".join(report["reasons"]))
        # 稳态区间覆盖整条记录
        steady_span = report["steady"]
        self.assertIsNotNone(steady_span["start"])
        self.assertAlmostEqual(steady_span["start"], float(t[0]))
        self.assertGreater(steady_span["end"], float(t[-1]) - STEP)
        self.assertIs(report["window"]["covers"], True)
        self.assertEqual(report["drift"]["verdict"], "steady")

    def test_spectrum_peaks_are_measured_on_the_full_record(self):
        """频谱判定用整条记录，不被用户的统计窗切掉起振段。"""
        t, y = delayed()
        report = diagnose(t, y, stable_start=8.0, band=BAND)
        self.assertAlmostEqual(report["peaks"]["main"], 5.75, places=1)
        self.assertIs(report["peaks"]["in_band"], True)
        self.assertIs(report["peaks"]["ambiguous"], False)


class DelayedOnsetTests(unittest.TestCase):
    def test_a_long_quiet_prefix_cannot_extend_the_steady_section_before_onset(self):
        swings = [0.4] * 6 + [1.0] * 4 + [0.6] * 6
        blocks = [{"start": i * 10, "end": i * 10 + 9, "swing": value}
                  for i, value in enumerate(swings)]
        span, _ = _steady_span(blocks, onset_index=5)
        self.assertEqual(span, {"start": 50, "end": 159})

        samples = np.zeros(160)
        for i, magnitude in enumerate(swings):
            samples[i * 10 + 4:i * 10 + 6] = [-magnitude / 2, magnitude / 2]
        report = diagnose(np.arange(160), samples)
        self.assertEqual(report["onset"]["time"], 54)
        self.assertGreaterEqual(report["steady"]["start"], report["onset"]["time"])

    def test_selected_samples_must_stay_inside_the_steady_section_through_the_end(self):
        x = np.arange(100)
        w = _window(x, x, 20, {"start": 10, "end": 60})
        self.assertIs(w["covers"], False)
        self.assertIs(w["start_inside"], True)
        self.assertEqual((w["samples"], w["start"], w["end"]), (79, 20, 99))
        self.assertIn("末端", w["reason"])
        self.assertIs(_window(x, x, 20, {"start": 10, "end": 99})["covers"], True)

    def test_onset_is_reported_when_the_signal_rises_after_the_window_start(self):
        t, y = delayed()
        report = diagnose(t, y, stable_start=2.0, band=BAND)
        self.assertAlmostEqual(report["onset"]["time"], float(t[int(1600 * 0.4)]), places=2)
        self.assertIsNone(report["onset"]["reason"])

    def test_window_covering_only_the_noise_is_said_so(self):
        t, y = delayed()
        report = diagnose(t, y, stable_start=2.0, band=BAND)
        self.assertIs(report["window"]["covers"], False)
        self.assertIn("稳态", "".join(report["reasons"]))

    def test_a_late_rise_inside_the_last_block_is_not_called_onset(self):
        t, y = delayed(n=400, onset=0.9)
        report = diagnose(t, y, stable_start=None)
        self.assertIsNone(report["onset"]["time"])
        self.assertIn("末尾", "".join(report["reasons"]))


class WeakSignalTests(unittest.TestCase):
    def test_noise_dominated_record_is_called_weak(self):
        t, y = weak()
        report = diagnose(t, y, stable_start=4.0, band=BAND)
        self.assertEqual(report["kind"], "weak")
        self.assertLess(report["snr"], WEAK_SNR)
        self.assertTrue(report["reasons"])

    def test_weak_and_strong_share_one_threshold(self):
        """同一阈值对强弱两种记录给出不同结论，说明判据是记录自身的尺度。"""
        t, strong = steady()
        _, weak_y = weak()
        self.assertGreater(diagnose(t, strong)["snr"], diagnose(t, weak_y)["snr"] * 3)


class AnomalousPeakTests(unittest.TestCase):
    def test_separate_equal_peaks_remain_competitors_and_missing_peaks_are_explicit(self):
        equal = diagnose_spectrum(np.arange(5), [0, 1, 0, 1, 0])
        self.assertIs(equal["peaks"]["ambiguous"], True)
        self.assertEqual(equal["kind"], "anomalous_peak")
        for samples in ([0, 0, 0, 0, 0], [0, 1, 2, 3, 4]):
            result = diagnose_spectrum(np.arange(5), samples)
            self.assertNotEqual(result["kind"], "oscillating")
            self.assertIn("没有正的局部峰", "".join(result["reasons"]))

    def test_closed_boundary_uses_the_same_tolerance_in_ghz_and_hz(self):
        for unit in (1.0, 1e9):
            axis = np.array([1.9, 2.0, 2.1, 2.2, 2.3]) * unit
            report = diagnose_spectrum(axis, [0, 1, 0, .2, 0], band=(2.1 * unit, .1 * unit))
            self.assertIs(report["peaks"]["in_band"], True)
            self.assertIs(report["peaks"]["out_of_band_valid"], False)

    def test_two_equal_peaks_are_flagged_ambiguous(self):
        t, y = split_peak()
        report = diagnose(t, y, stable_start=4.0, band=BAND)
        self.assertEqual(report["kind"], "anomalous_peak")
        self.assertIs(report["peaks"]["ambiguous"], True)

    def test_out_of_band_peak_is_a_valid_mode_and_not_a_false_peak(self):
        t, y = off_band()
        report = diagnose(t, y, stable_start=4.0, band=BAND)
        self.assertIs(report["peaks"]["in_band"], False)
        self.assertIs(report["peaks"]["out_of_band_valid"], True)
        self.assertNotEqual(report["kind"], "weak")
        self.assertIn("带外", "".join(report["reasons"]))

    def test_band_center_masked_by_a_stronger_mode_is_anomalous(self):
        t = times(1600)
        y = np.sin(2 * np.pi * 5.8 * t) + 3.0 * np.sin(2 * np.pi * 7.7 * t)
        report = diagnose(t, y, stable_start=4.0, band=BAND)
        self.assertEqual(report["kind"], "anomalous_peak")
        self.assertIs(report["peaks"]["masked"], True)
        self.assertIs(report["peaks"]["in_band"], False)


class LateInstabilityTests(unittest.TestCase):
    def test_late_swing_growth_is_reported_as_instability(self):
        t, y = unstable()
        report = diagnose(t, y, stable_start=4.0, band=BAND)
        self.assertEqual(report["drift"]["verdict"], "unstable")
        self.assertGreater(report["drift"]["fluct"], 0.1)

    def test_drift_is_measured_against_the_first_half_of_the_window(self):
        t = times(1600)
        y = np.sin(2 * np.pi * 5.75 * t) + 0.5 * t           # 缓慢上漂
        report = diagnose(t, y, stable_start=4.0, band=BAND)
        self.assertEqual(report["drift"]["verdict"], "drifting")
        self.assertGreater(report["drift"]["ratio"], 0.0)


class SamplingAndValueTests(unittest.TestCase):
    def test_short_record_is_unknown_and_says_what_is_missing(self):
        t, y = times(12), np.sin(times(12) * 5.8)
        report = diagnose(t, y, stable_start=None)
        self.assertEqual(report["kind"], "unknown")
        self.assertEqual(report["samples"], 12)
        self.assertTrue(report["reasons"])

    def test_non_finite_samples_are_counted_out(self):
        t, y = steady()
        y = y.copy()
        y[::50] = np.nan
        report = diagnose(t, y, stable_start=None)
        self.assertLess(report["samples"], len(y))
        self.assertIn("非有限", "".join(report["reasons"]))

    def test_constant_reading_has_no_oscillation(self):
        t, y = steady()
        report = diagnose(t, np.full_like(y, 3.0), stable_start=None)
        self.assertEqual(report["kind"], "flat")

    def test_unit_equivalence_scales_times_but_not_the_verdict(self):
        """同一条波形换单位：时间轴乘 1000、幅度乘 1e6，判定与相对量不变。

        频率轴随时间轴反比缩放，所以目标频带也按同一比例换算，才谈得上等价。
        """
        t, y = steady()
        base = diagnose(t, y, stable_start=8.0, band=BAND)
        scaled = diagnose(t * 1000, y * 1e6, stable_start=8000.0, band=(0.00575, 0.0002))
        self.assertEqual(base["kind"], scaled["kind"])
        self.assertIs(base["peaks"]["in_band"], scaled["peaks"]["in_band"])
        self.assertEqual(base["drift"]["verdict"], scaled["drift"]["verdict"])
        self.assertAlmostEqual(scaled["onset"]["time"], base["onset"]["time"] * 1000)
        self.assertAlmostEqual(scaled["drift"]["ratio"], base["drift"]["ratio"])
        self.assertAlmostEqual(scaled["drift"]["fluct"], base["drift"]["fluct"])
        self.assertAlmostEqual(scaled["snr"] / base["snr"], 1.0, places=6)
        # 稳态区间按同样的比例走
        self.assertAlmostEqual(scaled["steady"]["start"], base["steady"]["start"] * 1000)
        self.assertAlmostEqual(scaled["steady"]["end"], base["steady"]["end"] * 1000)
        # 样本数与窗口样本数不随单位变
        self.assertEqual(scaled["samples"], base["samples"])
        self.assertEqual(scaled["window"]["samples"], base["window"]["samples"])

    def test_spectrum_only_entry_points_reuse_the_same_schema(self):
        """只有频谱（freq_peak 一类）时字段口径与时域入口一致。"""
        frequency = np.array([0.0, 5.6, 5.8, 6.0, 6.9, 7.7])
        amplitude = np.array([0.0, 0.4, 1.0, 0.3, 0.96, 0.2])
        report = diagnose_spectrum(frequency, amplitude, band=BAND)
        self.assertEqual(report["kind"], "anomalous_peak")
        self.assertIs(report["peaks"]["ambiguous"], True)
        self.assertIsNone(report["onset"]["time"])
        self.assertEqual(report["samples"], 6)

    def test_every_kind_has_a_label(self):
        for kind in SIGNAL_KINDS:
            self.assertIn(kind, KIND_LABELS)


if __name__ == "__main__":
    unittest.main()
