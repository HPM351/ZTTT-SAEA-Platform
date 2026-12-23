"""任务 11 的合成夹具：小样本、无波形、异常峰、无有效频率、迟到稳态与跨单位。

夹具只造曲线与读数，不仿真、不调 CST：

* 曲线是确定性的「起振包络 × 正弦 + 后段漂移 + 抖动」，噪声用 numpy 的固定种子，
  跑两次逐字节一样；
* 读数按 engine/evaluator.py 的口径现算（`x > 稳态起点` 取均值，波动 = 最大绝对偏差与相对偏差，
  再乘目标的量纲系数），所以夹具本身就能当「真实提取路径」的对照；
* 每条夹具写明它钉住哪一条口径，tests/test_bo_gp_window.py 逐条对上。

曲线与读数都由 gp_report.records_from_points 变成引擎形状的记录，
库任务与夹具走同一条路，统计口径才对得上。
"""
from __future__ import annotations

import numpy as np

POWER = "功率 (MW)"
FREQ = "频率 (GHz)"
EFF = "效率 (%)"
DT = 0.5
#: 时域曲线的纵轴一律是 W（CST 的原单位），目标的量纲系数负责把读数换成 outputUnit。
#: 所以夹具里的 baseline=0.5 表示 5e5 W，读出来是 0.5 MW。
POWER_SCALE = 1e6
#: 目标带：频率 5.8 GHz、容差 0.08（与 config 里同一组数），杂模比按 evaluator._side_ratio 的口径算。
BAND_TARGET, BAND_GAP = 5.8, 0.08


def time_curve(*, frequency=0.4, amplitude=0.08, baseline=0.5, onset=0.0, tau=0.0, noise=0.0,
               drift=0.0, spike=None, samples=200, dt=DT, seed=0, phase=0.0,
               scale=POWER_SCALE) -> dict:
    """时域曲线：起振包络 × 正弦，可叠后段漂移、单个异常峰与抖动。

    onset / tau 控制起振（tau=0 表示一开始就满幅），drift 是稳态段之后的线性漂移，
    spike=(位置, 高度, 宽度) 是一个高斯形状的异常峰。x 轴沿用 CST 原时间单位，
    y 轴乘 scale 落到 W：幅值与基线的比例决定相对波动（0.08 / 0.5 ≈ 0.16，在 25% 限值内）。
    """
    rng = np.random.default_rng(seed)
    x = np.linspace(0.0, dt * (samples - 1), samples)
    if tau > 0:
        envelope = np.clip(1.0 - np.exp(-np.maximum(x - onset, 0.0) / tau), 0.0, 1.0)
    else:
        envelope = (x >= onset).astype(float)
    y = baseline + amplitude * envelope * np.sin(2.0 * np.pi * frequency * (x + phase))
    if drift:
        y = y + drift * np.maximum(x - onset, 0.0)
    if noise:
        y = y + noise * rng.standard_normal(samples)
    if spike is not None:
        position, height, width = spike
        y = y + height * np.exp(-((x - position) ** 2) / (2.0 * width ** 2))
    return {"x": [float(value) for value in x], "y": [float(value * scale) for value in y]}


def spectrum(*, peaks=(), samples=512, lo=0.0, hi=20.0, noise=0.0, seed=0) -> dict:
    """频谱曲线：x 是频率（CST 原单位，这里当 GHz 用），y 是幅度。peaks = (峰位, 幅度, 宽度)。"""
    x = np.linspace(lo, hi, samples)
    y = np.zeros_like(x)
    for frequency, amplitude, width in peaks:
        y = y + amplitude * np.exp(-((x - frequency) ** 2) / (2.0 * width ** 2))
    if noise:
        y = y + noise * np.abs(np.random.default_rng(seed).standard_normal(samples))
    return {"x": [float(value) for value in x], "y": [float(value) for value in y]}


def flat_curve(samples=200, dt=DT, *, level=1.0, seed=0) -> dict:
    """一条不起伏的记录：信号诊断该判成 flat（主峰不是载频）。"""
    return {"x": [float(DT * index) for index in range(samples)], "y": [float(level)] * samples}


def mean_reading(curve: dict, stable_start, *, multiplier=1.0) -> dict:
    """按 evaluator.get_time_domain_metric 的口径算读数（同一条判据，不用近似）。

    返回主读数、绝对波动与相对波动；稳态样本 ≤ 10 条时算不出来，三项都是 None。
    乘数与 evaluator 之后 cst_wrapper._scaled 的用法一致。
    """
    x = np.asarray(curve["x"], dtype=float)
    y = np.asarray(curve["y"], dtype=float)
    stable = y if stable_start is None else y[x > stable_start]
    if len(stable) <= 10:
        return {"value": None, "fluc_abs": None, "fluc_rel": None}
    mean = float(np.mean(stable))
    deviation = float(np.max(np.abs(stable - mean)))
    return {"value": mean * multiplier,
            "fluc_abs": deviation * abs(multiplier),
            "fluc_rel": (deviation / abs(mean)) if mean else None}


def peak_reading(curve: dict, *, multiplier=1.0, target=BAND_TARGET, gap=BAND_GAP) -> dict:
    """谱峰读数与杂模比：主峰位（幅度并列时取先出现的）与带外最大峰 / 主峰。

    判据与 evaluator.analyze_spectrum + _side_ratio 一致（正频、正幅度、带外取最大值）；
    峰读不出来时两项都是 None。
    """
    from scipy.signal import find_peaks

    x = np.asarray(curve["x"], dtype=float)
    y = np.asarray(curve["y"], dtype=float)
    peaks, _ = find_peaks(y)
    peaks = peaks[(x[peaks] > 0) & (y[peaks] > 0)]
    if not len(peaks):
        return {"value": None, "side_ratio": None}
    main = peaks[np.argmax(y[peaks])]
    outside = np.abs(x[peaks] - target) > gap
    ratio = float(np.max(y[peaks][outside]) / y[main]) if outside.any() else 0.0
    return {"value": float(x[main]) * multiplier, "side_ratio": ratio}


#: 与 engine.bo_cold.UNIT_SCALES 同一张表（tests 里钉住两边一致）。曲线走 sourceUnit，读数走 outputUnit。
POWER_UNITS = {"mW": 1e-3, "W": 1.0, "kW": 1e3, "MW": 1e6, "GW": 1e9, "TW": 1e12}
FREQUENCY_UNITS = {"Hz": 1e-9, "kHz": 1e-6, "MHz": 1e-3, "GHz": 1.0, "THz": 1e3}
EFFICIENCY_UNITS = {"1": 1.0, "%": 0.01}


def config(*, power_unit="MW", power_source="W", power_min=0.2, max_fluc=25,
           frequency=True, freq_method="freq_peak", n_gen=12, project="gp_window",
           stable_time=30.0, use_stable=True, seed=7) -> dict:
    """两个优化变量 + 一个固定变量的最小配置。跨单位夹具只换功率的单位，量纲系数随之算。

    限值与真实任务同形：功率有下限与相对波动上限，频率是 target + 容差 + 杂模比上限。
    三个指标都写 quantity / sourceUnit / outputUnit，所以 engine 的 `_validate_quantity`
    会核倍率与单位换算是否一致——倍率一律按表算，不手填。
    """
    targets = [
        {"name": f"功率 ({power_unit})", "path": "Result/Power", "quantity": "power",
         "extractMethod": "time_mean", "mode": "maximize",
         "sourceUnit": power_source, "outputUnit": power_unit,
         "multiplier": POWER_UNITS[power_source] / POWER_UNITS[power_unit],
         "constraints": {"enable": True, "min": power_min, "max_fluc": max_fluc,
                         "fluc_type": "relative"}},
        {"name": "频率 (GHz)", "path": "Result/Spectrum", "quantity": "frequency",
         "extractMethod": freq_method, "mode": "target", "target_val": 5.8, "tolerance": 0.08,
         "sourceUnit": "GHz", "outputUnit": "GHz", "sourceFrequencyUnit": "GHz", "multiplier": 1.0,
         "constraints": {"enable": True, "max_diff": 0.15, "max_side_ratio": 80}},
        {"name": EFF, "path": "Result/Eff", "quantity": "efficiency", "extractMethod": "time_mean",
         "mode": "display_only", "sourceUnit": "1", "outputUnit": "%", "multiplier": 100.0,
         "constraints": {}},
    ]
    if not frequency:
        targets[1]["mode"] = "display_only"
        targets[1]["constraints"] = {}
    return {
        "cstPath": f"fixture/{project}.cst",       # 工程身份按文件名认（任务 3 F2 的口径）
        "algo": {"type": "BO-COLD", "nGen": n_gen,
                 "bo": {"objective": targets[0]["name"], "seed": seed, "centeredSlot": False,
                        "parameterDecimals": 2}},
        "paramsList": [
            {"name": "anode_r", "min": 25.0, "max": 32.0, "val": 28.0, "opt": True},
            {"name": "slot_angle", "min": 6.0, "max": 14.0, "val": 10.0, "opt": True},
            {"name": "anode_h", "min": 5.0, "max": 9.0, "val": 7.0, "opt": False},
        ],
        "targetsList": targets,
        "env": {"useStableTime": use_stable, "stableTime": stable_time},
    }


def point(params: dict, *, metrics: dict, curves: dict | None = None, note: str | None = None) -> dict:
    """一个点：参数、读数、（可选）原始时序。curves 是 {指标: {"x":…, "y":…}}。"""
    return {"params": dict(params), "metrics": dict(metrics),
            "curves": {name: dict(value) for name, value in (curves or {}).items()}, "note": note}


def _power_metrics(curve: dict, stable_start, *, multiplier=1.0) -> dict:
    reading = mean_reading(curve, stable_start, multiplier=multiplier)
    return {"value": reading["value"], "fluc_abs": reading["fluc_abs"], "fluc_rel": reading["fluc_rel"]}


def _fill(task: str, cfg: dict, specs: list[dict]) -> dict:
    """把 spec 列表变成带读数与曲线的夹具束。

    spec 需要 params；可选 curve（功率时域曲线）、spectrum（频谱曲线）、
    readings（直接给读数，覆盖现算的）、with_curves（False 表示这条点没有原始时序）。
    """
    objective = cfg["targetsList"][0]["name"]
    multiplier = float(cfg["targetsList"][0].get("multiplier", 1.0))
    freq = cfg["targetsList"][1]["name"]
    freq_multiplier = float(cfg["targetsList"][1].get("multiplier", 1.0))
    stable = (cfg.get("env") or {}).get("stableTime") if (cfg.get("env") or {}).get("useStableTime") else None
    points = []
    for spec in specs:
        curves, metrics = {}, dict(spec.get("readings") or {})
        if spec.get("with_curves", True):
            curve = spec.get("curve")
            if curve is not None:
                curves[objective + "_curve"] = curve
                if "value" not in metrics:
                    found = _power_metrics(curve, stable, multiplier=multiplier)
                    metrics.update({objective: found["value"], objective + "_fluc_abs": found["fluc_abs"],
                                    objective + "_fluc_rel": found["fluc_rel"]})
            spectrum_curve = spec.get("spectrum")
            if spectrum_curve is not None:
                curves[freq + "_curve"] = spectrum_curve
                if "value" not in metrics:
                    found = peak_reading(spectrum_curve, multiplier=freq_multiplier)
                    metrics.update({freq: found["value"], freq + "_side_ratio": found["side_ratio"]})
        points.append(point(spec["params"], metrics=metrics, curves=curves, note=spec.get("note")))
    return {"task": task, "config": cfg, "points": points, "cst_path": cfg.get("cstPath"),
            "stable_start": stable, "objective": objective, "frequency": freq}


def _grid(count, low, high):
    if count == 1:
        return [(low + high) / 2]
    return [low + (high - low) * index / (count - 1) for index in range(count)]


# --------------------------------------------------------------------------------------
# 六条夹具：每条钉一条口径
# --------------------------------------------------------------------------------------

def small_sample() -> dict:
    """小样本：5 个点、3 个有读数、1 个缺测、1 个求解失败。

    够算分母与排除原因，不够拟合梯度（MIN_SLOPE_SAMPLES=6）。
    """
    cfg = config(project="small_sample")
    specs = []
    for index, (anode, slot) in enumerate(zip(_grid(3, 25.0, 32.0), _grid(3, 6.0, 14.0))):
        specs.append({"params": {"anode_r": anode, "slot_angle": slot},
                      "curve": time_curve(frequency=0.35 + 0.02 * index, amplitude=0.08 + 0.01 * index,
                                          baseline=0.5, tau=4.0, onset=8.0, noise=0.005, seed=index),
                      "spectrum": spectrum(peaks=[(5.8, 1.0 + 0.1 * index, 0.05)], noise=0.01, seed=index)})
    specs.append({"params": {"anode_r": 26.5, "slot_angle": 9.0}, "readings": {}})            # 缺测
    specs.append({"params": {"anode_r": 30.0, "slot_angle": 11.0},
                  "readings": {"error": "求解失败：迭代发散"}})                                # 求解失败
    return _fill("fixture_small_sample", cfg, specs)


def no_waveforms() -> dict:
    """无波形：只有汇总读数。没有信号诊断 → 准入报 unreported，按保守口径入模。"""
    cfg = config(project="no_waveforms")
    specs = []
    for index, (anode, slot) in enumerate(zip(_grid(4, 25.0, 32.0), _grid(4, 6.0, 14.0))):
        specs.append({"params": {"anode_r": anode, "slot_angle": slot}, "with_curves": False,
                      "readings": {POWER: 0.4 + 0.05 * index, POWER + "_fluc_rel": 0.1 + 0.02 * index,
                                   POWER + "_fluc_abs": 0.05, FREQ: 5.75 + 0.02 * index,
                                   FREQ + "_side_ratio": 0.2, EFF: 60.0 + index}})
    return _fill("fixture_no_waveforms", cfg, specs)


def anomalous_peak() -> dict:
    """异常峰 + 后段失稳：一条曲线中途窜出一个高峰、另一条后段摆幅拉大，三条干净的当对照。

    异常分组要能认出这两个点；关掉异常处理时它们该整条进训练集。
    """
    cfg = config(project="anomalous_peak")
    specs = []
    for index in range(3):
        specs.append({"params": {"anode_r": 25.5 + 2.0 * index, "slot_angle": 7.0 + 2.0 * index},
                      "curve": time_curve(frequency=0.4, seed=index),
                      "spectrum": spectrum(peaks=[(5.8, 1.0, 0.05)], noise=0.01, seed=index + 10)})
    specs.append({"params": {"anode_r": 28.0, "slot_angle": 9.0},
                  "curve": time_curve(frequency=0.4, seed=20, spike=(70.0, 3.0, 3.0)),
                  "spectrum": spectrum(peaks=[(5.8, 1.0, 0.05)], noise=0.01, seed=30),
                  "note": "中途窜出一个高峰"})
    specs.append({"params": {"anode_r": 30.0, "slot_angle": 11.0},
                  "curve": time_curve(frequency=0.4, seed=21, drift=0.006),
                  "spectrum": spectrum(peaks=[(5.8, 1.0, 0.05)], noise=0.01, seed=31),
                  "note": "后段摆幅拉大"})
    return _fill("fixture_anomalous_peak", cfg, specs)


def no_valid_frequency() -> dict:
    """无有效频率：一个载频没检出的点 + 一个两个峰幅度接近（分不出主峰）的点。

    频率读数为 None 或峰位不可靠时，主目标的准入原因要点名是哪条读数缺。
    """
    cfg = config(project="no_valid_frequency")
    specs = []
    for index in range(2):
        specs.append({"params": {"anode_r": 26.0 + index, "slot_angle": 8.0 + index},
                      "curve": time_curve(frequency=0.4, seed=index),
                      "spectrum": spectrum(peaks=[(5.8, 1.0, 0.05)], noise=0.01, seed=index + 40)})
    specs.append({"params": {"anode_r": 29.0, "slot_angle": 10.0}, "with_curves": False,
                  "readings": {POWER: 0.5, POWER + "_fluc_rel": 0.1, POWER + "_fluc_abs": 0.05,
                               FREQ: None, FREQ + "_side_ratio": None},
                  "note": "载频没检出"})
    specs.append({"params": {"anode_r": 31.0, "slot_angle": 12.0},
                  "curve": time_curve(frequency=0.4, seed=50),
                  "spectrum": spectrum(peaks=[(5.75, 1.0, 0.05), (5.9, 0.97, 0.05)], noise=0.01, seed=51),
                  "note": "两个峰幅度接近"})
    return _fill("fixture_no_valid_frequency", cfg, specs)


def late_settling() -> dict:
    """迟到稳态：用户窗口落在起振段里，诊断的稳态起点比它晚得多。

    换窗口该改读数、改稳态判定，也可能改可行判定；频率（谱峰）不跟着时域窗走。
    """
    cfg = config(project="late_settling", stable_time=6.0)
    specs = []
    for index in range(3):
        specs.append({"params": {"anode_r": 25.5 + 2.0 * index, "slot_angle": 7.0 + 2.0 * index},
                      "curve": time_curve(frequency=0.4, onset=20.0, tau=6.0, noise=0.005, seed=index),
                      "spectrum": spectrum(peaks=[(5.8, 1.0, 0.05)], noise=0.01, seed=index + 60)})
    specs.append({"params": {"anode_r": 30.0, "slot_angle": 11.0},
                  "curve": time_curve(frequency=0.4, onset=40.0, tau=10.0, noise=0.005, seed=63),
                  "spectrum": spectrum(peaks=[(5.8, 1.0, 0.05)], noise=0.01, seed=64),
                  "note": "起振一直拖到窗口之后"})
    return _fill("fixture_late_settling", cfg, specs)


def cross_unit() -> dict:
    """跨单位：同一批设计、同一条曲线，功率写成 MW 与 W（量纲系数 1e6），限值同乘。

    判定与达标结论必须一样，主目标预测只差那个系数。两束共享曲线、共享工程名
    （同一个工程换了单位），所以跨工程留出时它们不互为对方的邻工程。
    """
    specs = _cross_specs()
    base = _fill("fixture_cross_unit_mw", config(project="cross_unit"), specs)
    paired = _fill("fixture_cross_unit_w",
                   config(project="cross_unit", power_unit="W", power_min=0.2 * 1e6), specs)
    return {"task": base["task"], "config": base["config"], "points": base["points"],
            "cst_path": base["cst_path"], "stable_start": base["stable_start"],
            "objective": base["objective"], "frequency": base["frequency"], "paired": paired}


def _cross_specs():
    """四个设计、四条确定性的功率曲线与频谱；读数由 _fill 按各自的量纲系数现算。"""
    specs = []
    for index, (anode, slot) in enumerate(zip(_grid(4, 25.0, 32.0), _grid(4, 6.0, 14.0))):
        specs.append({"params": {"anode_r": anode, "slot_angle": slot},
                      "curve": time_curve(frequency=0.35 + 0.02 * index, amplitude=0.07 + 0.01 * index,
                                          tau=4.0, onset=8.0, noise=0.005, seed=index),
                      "spectrum": spectrum(peaks=[(5.8, 1.0 + 0.1 * index, 0.05)], noise=0.01, seed=index)})
    return specs


def all_fixtures() -> list[dict]:
    """全部夹具，按名字排序（顺序确定，测试结果才对得上）。"""
    return [small_sample(), no_waveforms(), anomalous_peak(), no_valid_frequency(),
            late_settling(), cross_unit()]
