"""逐点信号诊断：只用这一个点已经量到的时序与频谱，判断信号处在什么状态。

不重新仿真、不改用户选的统计窗、不参与选点打分，也不写回原约束。每条诊断都带着
判定依据（reasons）、建议（advice）和阈值来源（basis），资料不够时明确写 unknown。

字段口径（所有后续任务共享，前端与归档读同一份）::

    kind      信号类型，取值见 SIGNAL_KINDS；判定不出时是 "unknown"。
    label     kind 的中文名（KIND_LABELS）。
    reasons   判定依据与未知原因，逐条中文，空列表表示没有要补充的。
    advice    建议，逐条中文；没有可说的就是空列表。
    basis     阈值来源与尺度依赖：thresholds 是这次用的全部阈值，
              scale 说明它们全是本条记录自身的比例或倍数，provenance 指到常量出处。
    samples   参与判定的有限样本数（非有限值已剔除）。
    unit      {"time": 时间轴单位, "value": 指标单位}。时间轴单位在配置里没有声明，
              固定记 "CST 原单位"，与界面上「稳态起点（原时间轴单位）」同一口径。
    snr       主峰幅度与本条记录频谱中位幅度之比；无量纲。资料不足时为 None。
    onset     {"time": 起振时刻（时间轴单位）, "reason": 判定不出时的原因}。
    steady    {"start", "end", "reason"}：可识别的稳态区间（同一时间轴单位）。
    window    {"enabled", "start", "end", "samples", "start_inside", "covers", "reason"}：
              start_inside 标明用户设置的起点是否落在稳态区间，end 是所选末样本的时刻。
              covers=True 表示统计窗整体落在稳态区间内；None 表示无从判断。
    drift     {"ratio", "fluct", "verdict", "reason"}：后段漂移与波动。
              ratio＝后段均值减前段均值，再除以统计窗全程摆幅；
              fluct＝后段自身偏离其后段均值的最大幅度，同样除以全程摆幅；
              verdict ∈ steady / drifting / unstable（DRIFT_LABELS 给中文）。
    peaks     {"main", "in_band", "side_ratio", "ambiguous", "masked",
              "out_of_band_valid", "reason"}：峰值判定；没有频谱时为 None。

缺失值一律是 None 加一条 reason，不用零冒充。旧归档没有这份记录，读回时按
「未记录」处理，不拿当前配置的默认值补写（见 hpm-frontend/src/utils/boPointAnalysis.js）。
"""

import numpy as np

from .evaluator import outside_peak_window, positive_peaks

SIGNAL_SUFFIX = "_signal"   # 指标名 + 这个后缀 = 该指标读数的信号诊断，贯穿测量、记录与归档
SIGNAL_KINDS = ("oscillating", "weak", "anomalous_peak", "flat", "monotone", "unknown")
KIND_LABELS = {
    "oscillating": "有效振荡",
    "weak": "弱信号",
    "anomalous_peak": "异常主峰",
    "flat": "无振荡（读数恒定）",
    "monotone": "无往复（单调变化）",
    "unknown": "资料不足",
}
DRIFT_VERDICTS = ("steady", "drifting", "unstable")
DRIFT_LABELS = {"steady": "平稳", "drifting": "后段漂移", "unstable": "后段失稳"}

# ---- 阈值。全部是本条记录自身的比例或倍数，不写死功率、管型或机器的绝对常数。----
MIN_SAMPLES = 32            # 与 analyze_time_spectrum 的下限一致：少于它谈不起频谱
WINDOW_MIN_SAMPLES = 11     # 与 get_time_domain_metric 的下限一致：稳态窗少于它读数就是缺失
BLOCKS = 16                 # 分块数（按样本序号等分），起振与稳态都在块尺度上判
ONSET_FRACTION = 0.1        # 起振＝摆幅/偏离达到全程最大摆幅的 10%
SUSTAINED_FRACTION = 0.5    # 起振之后须维持在峰值的一半以上
SUSTAINED_BLOCKS = 3        # 「维持」要看后面几块，避免把一次尖峰当成起振
WEAK_SNR = 6.0              # 主峰幅度低于频谱中位幅度的 6 倍记为弱信号：纯噪声记录约 4 倍
MIN_REVERSALS = 4           # 少于 4 次往复就不算振荡（单调变化）
DRIFT_FRACTION = 0.1        # 后段均值偏移超过全程摆幅的 10% 记为漂移
UNSTABLE_RATIO = 2.0        # 后段摆幅达到前段的 2 倍记为失稳
LATE_FRACTION = 0.25        # 后段＝统计窗的最后四分之一
STABLE_SWING_BAND = (0.5, 2.0)   # 稳态块的摆幅须落在参考摆幅的这个区间内
AMBIGUITY_RATIO = 0.9       # 次峰达到主峰的 90%：只凭幅度分不出主峰
MASK_FRACTION = 0.2         # 带内峰达到主峰的 20%：主峰被带外模压过
OUT_OF_BAND_FRACTION = 0.5  # 带外峰达到主峰的一半：是真实竞争模，不是假峰
TIME_UNIT = "CST 原单位"     # 时间轴单位没有在配置里声明，与界面同口径

BASIS = {
    "thresholds": {
        "min_samples": MIN_SAMPLES, "window_min_samples": WINDOW_MIN_SAMPLES, "blocks": BLOCKS,
        "onset_fraction": ONSET_FRACTION, "sustained_fraction": SUSTAINED_FRACTION,
        "sustained_blocks": SUSTAINED_BLOCKS, "weak_snr": WEAK_SNR, "min_reversals": MIN_REVERSALS,
        "drift_fraction": DRIFT_FRACTION, "unstable_ratio": UNSTABLE_RATIO,
        "late_fraction": LATE_FRACTION, "stable_swing_band": list(STABLE_SWING_BAND),
        "ambiguity_ratio": AMBIGUITY_RATIO, "mask_fraction": MASK_FRACTION,
        "out_of_band_fraction": OUT_OF_BAND_FRACTION,
    },
    "scale": ("阈值全取本条记录自身的比例或倍数（最大摆幅、频谱中位幅度、统计窗摆幅），"
              "不含功率、管型或机器的绝对常数；换单位时只有时间轴数值等比例变化"),
    "provenance": "engine/signal_diagnosis.py 的模块常量；MIN_SAMPLES 与 WINDOW_MIN_SAMPLES "
                  "分别沿用 analyze_time_spectrum 与 get_time_domain_metric 的下限",
}


def _finite(x, y):
    """只留成对的有限样本。CST 偶发返回 NaN/Inf，混进来会让均值和频谱整体失效。

    返回 (x, y, 保留数, 丢弃数)：丢弃数写进理由，说明这份判据用了多少实测。
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    keep = np.isfinite(x) & np.isfinite(y)
    return x[keep], y[keep], int(keep.sum()), int(len(keep) - keep.sum())


def _blocks(x, y, count=BLOCKS):
    """按样本序号等分，逐块记摆幅与均值。块是判定起振与稳态的最小尺度。"""
    edges = np.linspace(0, len(y), count + 1).astype(int)
    stats = []
    for index in range(count):
        low, high = int(edges[index]), int(edges[index + 1])
        if high - low < 2:
            continue
        chunk = y[low:high]
        stats.append({"low": low, "high": high, "start": float(x[low]), "end": float(x[high - 1]),
                      "level": float(np.mean(chunk)), "swing": float(np.ptp(chunk))})
    return stats


def _spectrum(t, y):
    """单边幅度谱，与 analyze_time_spectrum 同口径（去均值、汉宁窗、按窗和归一）。

    与那里的区别是有意为之：诊断看整条记录，不先按统计窗切掉起振段。
    采样间隔取中位数，非等间隔时按典型间隔折算（频谱只用来比幅度，不用来读频率）。
    """
    if len(t) < 3:
        return None, None
    step = float(np.median(np.diff(t)))
    if not np.isfinite(step) or step <= 0:
        return None, None
    window = np.hanning(len(t))
    amplitude = 2 * np.abs(np.fft.rfft((y - float(np.mean(y))) * window)) / float(window.sum())
    frequencies = np.fft.rfftfreq(len(t), step)
    if not np.isfinite(amplitude).all() or not np.isfinite(frequencies).all():
        return None, None
    return frequencies, amplitude


def _peak_ratio(frequency, amplitude):
    """与读数使用同一组正频局部峰。直流和负频分量不参与峰值和背景统计。"""
    found = positive_peaks(frequency, amplitude)
    if not len(found):
        return None
    median = float(np.median(amplitude[frequency > 0]))
    return float(amplitude[found].max() / median) if median > 0 else None


def _classify_peaks(frequency, amplitude, band, side_ratio):
    """峰值判定：主峰在哪、带内有没有峰、两个峰分不分得开、带外峰是不是真实竞争模。"""
    peaks = {"main": None, "in_band": None, "side_ratio": side_ratio, "ambiguous": None,
             "masked": None, "out_of_band_valid": None, "reason": None}
    notes = []
    found = positive_peaks(frequency, amplitude) if amplitude is not None else []
    if not len(found):
        peaks["reason"] = "频谱上没有正的局部峰，峰值无从判定"
        notes.append(peaks["reason"])
        return peaks, notes
    heights = amplitude[found]
    top = int(np.argmax(heights))
    main_height = float(heights[top])
    peaks["main"] = float(frequency[found[top]])
    others = [float(h) for i, h in enumerate(heights) if i != top]
    peaks["ambiguous"] = bool(others) and max(others) >= AMBIGUITY_RATIO * main_height
    if peaks["ambiguous"]:
        notes.append(f"次峰幅度达到主峰的 {max(others) / main_height:.0%}，只凭幅度分不出主峰")
    if band is not None and band[1] is not None:
        center, gap = float(band[0]), float(band[1])
        inside = ~outside_peak_window(frequency[found], center, gap)
        peaks["in_band"] = bool(inside[top])
        # 带外峰只要有真实幅度就算有效竞争模，不当假峰读
        outside = heights[~inside]
        peaks["out_of_band_valid"] = bool(outside.size and outside.max() >= OUT_OF_BAND_FRACTION * main_height)
        if peaks["out_of_band_valid"]:
            notes.append(f"带外峰幅度达到主峰的 {outside.max() / main_height:.0%}，是真实竞争模态，不是假峰")
        if inside.any() and not peaks["in_band"]:
            # 主峰在带外而带内另有峰：主峰被压过，不能直接当成载波
            band_height = float(heights[inside].max())
            if band_height >= MASK_FRACTION * main_height:
                peaks["masked"] = True
                notes.append(f"主峰在带外，带内另有幅度为主峰 {band_height / main_height:.0%} 的峰")
            else:
                notes.append("主峰在带外且带内没有够强的峰")
    return peaks, notes


def _empty(**extra):
    """资料不足时的统一形状：字段齐、值全为 None，理由写清楚缺什么。"""
    report = {
        "kind": "unknown", "label": KIND_LABELS["unknown"], "reasons": [], "advice": [],
        "basis": BASIS, "samples": 0, "unit": {"time": TIME_UNIT, "value": None},
        "snr": None,
        "onset": {"time": None, "reason": None},
        "steady": {"start": None, "end": None, "reason": None},
        "window": {"enabled": False, "start": None, "end": None, "start_inside": None,
                   "samples": 0, "covers": None, "reason": None},
        "drift": {"ratio": None, "fluct": None, "verdict": None, "reason": None},
        "peaks": None,
    }
    report.update(extra)
    report["label"] = KIND_LABELS[report["kind"]]
    return report


def unknown_report(value_unit=None, reason=None):
    """读不到数据时的固定形状，给测量层用：字段齐、值全为 None，理由说明缺什么。"""
    report = _empty(unit={"time": TIME_UNIT, "value": value_unit})
    if reason:
        report["reasons"] = [reason]
    return report


def _onset_of(stats, x, y, peak_swing):
    """起振时刻：第一块摆幅过阈、且后续若干块维持住的那一块。

    返回 (时刻, 说明)。起点就在振荡时时刻是记录起点、说明写「全程」；
    起振落在末尾几块时判不出来（后面的块不够看是否维持），说明写原因。
    """
    threshold = ONSET_FRACTION * peak_swing
    baseline = float(np.median(y))
    for index, block in enumerate(stats):
        if block["swing"] < threshold:
            continue
        tail = stats[index + 1:index + 1 + SUSTAINED_BLOCKS]
        if len(tail) < SUSTAINED_BLOCKS:
            return None, "起振出现在记录末尾，后面的块不够判断是否维持"
        if not all(item["swing"] >= SUSTAINED_FRACTION * peak_swing for item in tail):
            continue
        if index == 0:
            return float(block["start"]), "全程"
        # 块内细化：第一处偏离全记录中位数达到阈值的样本才是起振时刻
        span = y[block["low"]:block["high"]]
        crossed = np.flatnonzero(np.abs(span - baseline) >= threshold)
        hit = block["low"] + int(crossed[0]) if len(crossed) else block["low"]
        return float(x[hit]), None
    return None, "全程摆幅都没有超过阈值的起振段"


def _steady_span(stats, onset_index, onset_time=None):
    """稳态区间：起振之后摆幅最接近参考值的最长连续块段。"""
    if onset_index is None:
        return None, "起振时刻未确定，无法确认起振后的稳态区间"
    tail = stats[onset_index:]
    reference = float(np.median([item["swing"] for item in tail])) if tail else 0.0
    if not np.isfinite(reference) or reference <= 0:
        return None, "稳态段的参考摆幅为零，分不出稳态"
    low, high = STABLE_SWING_BAND[0] * reference, STABLE_SWING_BAND[1] * reference
    best, start = None, None
    for index, item in enumerate(tail, start=onset_index):
        if low <= item["swing"] <= high:
            start = index if start is None else start
            if best is None or index - start + 1 > best[1] - best[0] + 1:
                best = (start, index)
        else:
            start = None
    if best is None:
        return None, "没有任何块的摆幅落在参考摆幅的稳态区间内"
    start = stats[best[0]]["start"]
    if onset_time is not None:
        start = max(start, onset_time)
    return {"start": start, "end": stats[best[1]]["end"]}, None


def _drift_of(x, y, stable_start):
    """后段漂移与波动：只比统计窗内部，前一半对最后四分之一。"""
    window = y[x > stable_start] if stable_start is not None else y
    if len(window) < 8:
        return None, "统计窗内样本不足 8 个，后段变化无从判断"
    early, late = window[:len(window) // 2], window[int(len(window) * (1 - LATE_FRACTION)):]
    spread = float(np.ptp(window))
    if not np.isfinite(spread) or spread <= 0:
        return None, "统计窗内读数恒定，没有可比的摆幅"
    ratio = (float(np.mean(late)) - float(np.mean(early))) / spread
    fluct = float(np.max(np.abs(late - float(np.mean(late))))) / spread
    verdict = ("unstable" if np.ptp(late) > 0 and float(np.ptp(late)) >= UNSTABLE_RATIO * float(np.ptp(early))
               else "drifting" if abs(ratio) >= DRIFT_FRACTION else "steady")
    return {"ratio": ratio, "fluct": fluct, "verdict": verdict, "reason": None}, None


def diagnose(x, y, *, stable_start=None, band=None, value_unit=None, side_ratio=None, check_peaks=False):
    """对一条时域读数做信号诊断。

    ``stable_start`` 是用户选的统计窗起点（原时间轴单位），``band`` 是目标频带的
    （中心，半宽），与提取时用同一组数（已按倍率换算到频谱自己的单位）。
    """
    unit = {"time": TIME_UNIT, "value": value_unit}
    x, y, used, dropped = _finite(x, y)
    if len(x) < MIN_SAMPLES:
        report = _empty(unit=unit)
        report["samples"] = used
        report["window"] = _window(x, y, stable_start, None)
        report["reasons"] = [f"只有 {used} 个有限样本，少于 {MIN_SAMPLES} 个，起振与稳态都判不出来"]
        return report
    stats = _blocks(x, y)
    swings = [item["swing"] for item in stats]
    peak_swing = max(swings) if swings else 0.0
    reasons, advice = [], []
    if dropped:
        reasons.append(f"剔除了 {dropped} 个非有限样本，用剩下的 {used} 个判定")

    frequencies, amplitude = _spectrum(x, y)
    snr = None
    if amplitude is not None:
        snr = _peak_ratio(frequencies, amplitude)

    if peak_swing <= 0:
        report = _empty(kind="flat", unit=unit, snr=snr)
        report["samples"] = used
        report["reasons"] = ["全程读数恒定，没有振荡可言"]
        report["window"] = _window(x, y, stable_start, None)
        return report

    reversals = int(np.count_nonzero(np.diff(np.sign(np.diff(y)))))
    if reversals < MIN_REVERSALS:
        report = _empty(kind="monotone", unit=unit, snr=snr)
        report["samples"] = used
        report["reasons"] = [f"记录里只有 {reversals} 次方向反转，看不到往复，按单调变化处理"]
        report["advice"] = ["先确认这条结果路径是不是时域信号；单调上升常见于未起振或仍在建立的过程"]
        report["window"] = _window(x, y, stable_start, None)
        return report

    onset_time, onset_reason = _onset_of(stats, x, y, peak_swing)
    onset_index = None if onset_time is None else next(
        (i for i, item in enumerate(stats) if item["start"] <= onset_time <= item["end"]), None)
    steady, steady_reason = _steady_span(stats, onset_index, onset_time)
    window = _window(x, y, stable_start, steady)
    drift, drift_reason = _drift_of(x, y, stable_start)
    peaks, peak_notes = _classify_peaks(frequencies, amplitude, band, side_ratio) if band is not None or check_peaks \
        else (None, [])

    if peaks and peaks["main"] is None:
        kind = "unknown"
    elif snr is not None and snr < WEAK_SNR:
        kind = "weak"
        reasons.append(f"主峰幅度只有频谱中位幅度的 {snr:.1f} 倍（阈值 {WEAK_SNR:g} 倍），按弱信号处理")
        advice.append("幅度贴着记录自身的抖动，主峰位置不可靠；换更大激励或更长记录再判")
    elif peaks and (peaks["ambiguous"] or peaks["masked"]):
        kind = "anomalous_peak"
    else:
        kind = "oscillating"

    if onset_reason == "全程":
        reasons.append("记录起点就已在振荡，全程未见起振过程")
    elif onset_time is None:
        reasons.append(onset_reason)
    else:
        reasons.append(f"起振时刻 {onset_time:g}（{TIME_UNIT}），之后摆幅维持在峰值一半以上")
    if steady_reason:
        reasons.append(steady_reason)
    elif steady:
        reasons.append(f"稳态区间 {steady['start']:g}–{steady['end']:g}（{TIME_UNIT}）")
    reasons.extend(peak_notes)
    if drift_reason:
        reasons.append(drift_reason)
    elif drift and drift["verdict"] != "steady":
        reasons.append(f"后段{DRIFT_LABELS[drift['verdict']]}：均值偏移 {drift['ratio']:+.1%}、"
                       f"自身波动 {drift['fluct']:.1%}（都以统计窗摆幅为单位）")
    if window["covers"] is False:
        reasons.append(window["reason"])
    elif window["covers"] is None and window["reason"]:
        reasons.append(window["reason"])

    if kind == "weak":
        pass
    elif steady and window["covers"] is True:
        advice.append("统计窗落在稳态区间内，均值与波动读数可直接用")
    elif steady and window["covers"] is False:
        advice.append("统计窗包含稳态区间之外的样本，请核对起振和后段变化。本诊断保留原统计窗")
    if drift and drift["verdict"] == "unstable":
        advice.append("后段摆幅翻倍，均值被后段拉偏；建议缩短统计窗或分段看")

    report = {
        "kind": kind, "label": KIND_LABELS[kind], "reasons": reasons, "advice": advice,
        "basis": BASIS, "samples": used, "unit": unit, "snr": snr,
        "onset": {"time": onset_time, "reason": None if onset_time is not None else onset_reason},
        "steady": {"start": steady["start"] if steady else None,
                   "end": steady["end"] if steady else None, "reason": steady_reason},
        "window": window,
        "drift": {"ratio": drift["ratio"] if drift else None,
                  "fluct": drift["fluct"] if drift else None,
                  "verdict": drift["verdict"] if drift else None,
                  "reason": drift_reason},
        "peaks": peaks,
    }
    return report


def diagnose_spectrum(frequency, amplitude, *, band=None, value_unit=None, side_ratio=None):
    """只有频谱时的入口（freq_peak 一类读的是结果树里的频谱，不是时域信号）。

    字段口径与 diagnose 一致：时域那几项全为 None 加理由，峰值判定照常给出。
    """
    frequency = np.asarray(frequency, dtype=float)
    amplitude = np.asarray(amplitude, dtype=float)
    keep = np.isfinite(frequency) & np.isfinite(amplitude)
    frequency, amplitude = frequency[keep], amplitude[keep]
    unit = {"time": TIME_UNIT, "value": value_unit}
    if len(amplitude) < 3:
        report = _empty(unit=unit)
        report["reasons"] = [f"频谱只有 {len(amplitude)} 个点，峰值无从判定"]
        return report
    snr = _peak_ratio(frequency, amplitude)
    peaks, notes = _classify_peaks(frequency, amplitude, band, side_ratio)
    if peaks["main"] is None:
        kind = "flat" if np.ptp(amplitude) == 0 else "unknown"
    elif peaks["ambiguous"] or peaks["masked"]:
        kind = "anomalous_peak"
    elif snr is not None and snr < WEAK_SNR:
        kind = "weak"
    else:
        kind = "oscillating"
    return {
        "kind": kind, "label": KIND_LABELS[kind], "reasons": notes, "advice": [],
        "basis": BASIS, "samples": len(amplitude), "unit": unit, "snr": snr,
        "onset": {"time": None, "reason": "这条结果路径读的是频谱，没有时域信号，起振时间无从判定"},
        "steady": {"start": None, "end": None, "reason": "频谱没有时域轴，稳态区间无从判定"},
        "window": {"enabled": False, "start": None, "end": None, "start_inside": None,
                   "samples": 0, "covers": None,
                   "reason": "频谱没有时域轴，统计窗覆盖无从判断"},
        "drift": {"ratio": None, "fluct": None, "verdict": None, "reason": "频谱没有时域轴，后段变化无从判断"},
        "peaks": peaks,
    }


def _window(x, y, stable_start, steady):
    """用户统计窗的覆盖情况：窗是 x > stable_start，覆盖＝整窗落在稳态区间内。"""
    if stable_start is None:
        return {"enabled": False, "start": None, "end": float(x[-1]) if len(x) else None,
                "start_inside": None, "samples": int(len(x)), "covers": None,
                "reason": "统计窗未启用，提取用的是整条记录"}
    inside = x > stable_start
    samples = int(inside.sum())
    end = float(x[inside][-1]) if samples else None
    window = {"enabled": True, "start": float(stable_start), "end": end, "samples": samples,
              "start_inside": None if steady is None else bool(steady["start"] <= stable_start <= steady["end"]),
              "covers": None, "reason": None}
    if samples < WINDOW_MIN_SAMPLES:
        window["reason"] = f"统计窗内只有 {samples} 个样本，均值与波动已按缺失处理"
        return window
    if steady is None:
        window["reason"] = "稳态区间判不出来，统计窗覆盖无从判断"
        return window
    first = float(x[inside][0])
    window["covers"] = bool(steady["start"] <= first and end <= steady["end"])
    if not window["covers"]:
        window["reason"] = (f"统计窗从首样本 {first:g} 到末端 {end:g}，未完全落在稳态区间 "
                            f"{steady['start']:g}–{steady['end']:g} 内")
    return window
