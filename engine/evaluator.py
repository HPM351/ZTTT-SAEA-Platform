import numpy as np
from scipy.signal import find_peaks


def _failure_score(algo_type):
    """Return the algorithm-specific sentinel used for invalid evaluations."""
    return -50000.0 if algo_type == "BO" else -1e7


def _finite_float(value, default=None):
    """Parse a number and reject NaN/Inf instead of letting them poison a run."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if np.isfinite(parsed) else default


def _apply_relative_penalty(score, penalty_ratio):
    """Lower a score by a ratio without ever improving a negative score."""
    return score - abs(score) * penalty_ratio


# ==========================================
# CST 提取。横轴、波形保持原始数值，指标的量纲换算由 cst_wrapper 统一处理。
# ==========================================
def _read_curve(results_obj, path, *, raise_read_errors=False):
    """Accept real 1-D samples only. The caller decides which statistic to extract."""
    try:
        item = results_obj.get_3d().get_result_item(path)
        if item is None:
            return None
        x, y = np.asarray(item.get_xdata()), np.asarray(item.get_ydata())
        if x.ndim != 1 or x.shape != y.shape or not x.size:
            return None
        # A complex scattering parameter has no unique scalar interpretation
        # (real part, magnitude, dB and phase are different measurements).
        if not np.isreal(x).all() or not np.isreal(y).all():
            return None
        x, y = np.real(x).astype(float, copy=False), np.real(y).astype(float, copy=False)
        if not np.isfinite(x).all() or not np.isfinite(y).all():
            return None
        if x.size > 1:
            if np.all(x[1:] < x[:-1]):
                return x[::-1], y[::-1]
            if not np.all(x[1:] > x[:-1]):
                return None
        return x, y
    except InterruptedError:
        raise
    except Exception:
        # Live CST result access can fail independently for each requested curve.
        if raise_read_errors:
            raise
        return None


def _preview(x, y, limit=4000):
    """Downsample only after measurement. Include the actual extrema in the plot."""
    reduced = len(x) > limit
    if len(x) > limit:
        indices = np.linspace(0, len(x) - 1, limit - 2, dtype=int)
        indices = np.unique(np.r_[indices, np.argmin(y), np.argmax(y)])
        x, y = x[indices], y[indices]
    return {"x": x.tolist(), "y": y.tolist(), **({"downsampled": reduced} if len(x) >= limit - 2 or reduced else {})}


def get_time_domain_metric(results_obj, result_path, stable_start, *, raise_read_errors=False):
    """稳态样本的平均值、峰值绝对偏差及相对偏差。关闭稳态截取时使用完整曲线。"""
    res = {"mean": 0.0, "valid": False, "curve": None}
    samples = _read_curve(results_obj, result_path, raise_read_errors=raise_read_errors)
    if samples is None:
        return res
    x, y = samples
    res["curve"] = _preview(x, y, 2000)
    stable_y = y if stable_start is None else y[x > stable_start]
    if len(stable_y) <= 10:
        return res
    with np.errstate(over="ignore", invalid="ignore"):
        mean = float(np.mean(stable_y))
        deviation = float(np.max(np.abs(stable_y - mean)))
    if not np.isfinite(mean) or not np.isfinite(deviation):
        return res
    # A zero mean makes relative deviation undefined. Absolute deviation is
    # still measurable. A small nonzero mean must not switch this check off.
    relative = _finite_float(deviation / abs(mean)) if mean else None
    res.update(mean=mean, fluc_rel=relative, fluc_abs=deviation, valid=True)
    return res


def exceeds(value, limit, scale=0.0):
    """闭边界只容忍量纲相关的舍入误差，不引入绝对阈值。"""
    return value > limit and value - limit > 8 * np.finfo(float).eps * max(abs(value), abs(limit), abs(scale))


def outside_peak_window(frequencies, target, gap):
    """杂模统计区间的闭边界，支持标量和数组，换单位时忽略舍入误差。"""
    rounding = 8 * np.finfo(float).eps * max(abs(target), gap)
    return np.abs(frequencies - target) > gap + rounding


def _side_ratio(frequencies, peaks, main_height, target, gap):
    """Use every positive peak outside the user's closed frequency interval."""
    if target is None or gap is None:
        return None
    target, gap = _finite_float(target), _finite_float(gap)
    if target is None or gap is None or gap < 0:
        return None
    outside = outside_peak_window(frequencies, target, gap)
    return float(np.max(peaks[outside]) / main_height) if outside.any() else 0.0


def positive_peaks(frequency, amplitude):
    """Indices of positive local maxima on the positive-frequency axis, including flat tops."""
    peaks, _ = find_peaks(amplitude)
    return peaks[(frequency[peaks] > 0) & (amplitude[peaks] > 0)]


def analyze_spectrum(results_obj, fft_path, target_freq=None, gap_blind=None, *, raise_read_errors=False,
                     full_curve=False):
    """Read a spectrum once. Callers diagnosing narrow peaks can request the original arrays."""
    samples = _read_curve(results_obj, fft_path, raise_read_errors=raise_read_errors)
    if samples is None:
        return -1, None, None
    x, y = samples
    curve = {"x": x, "y": y} if full_curve else _preview(x, y)
    # The carrier is a positive-frequency local peak, not DC. Include weak
    # peaks as a user may explicitly require a side ratio below 5%.
    peaks = positive_peaks(x, y)
    if not len(peaks):
        return -1, None, curve
    main = peaks[np.argmax(y[peaks])]
    ratio = _side_ratio(x[peaks], y[peaks], y[main], target_freq, gap_blind)
    return float(x[main]), ratio, curve


def analyze_time_spectrum(results_obj, signal_path, stable_start, target_freq=None, gap_blind=None, *, raise_read_errors=False):
    """Sampled CST port signal in ns, returned frequencies in GHz (1/ns)."""
    samples = _read_curve(results_obj, signal_path, raise_read_errors=raise_read_errors)
    if samples is None:
        return -1, None, None
    t, signal = samples
    if stable_start is not None:
        stable = t > stable_start
        t, signal = t[stable], signal[stable]
    if len(t) < 32 or np.all(signal == signal[0]):
        return -1, None, None
    intervals = np.diff(t)
    step = np.median(intervals)
    if step <= 0 or not np.allclose(intervals, step, rtol=0.02, atol=0):
        return -1, None, None
    window = np.hanning(len(t))
    amplitude = 2 * np.abs(np.fft.rfft((signal - np.mean(signal)) * window)) / window.sum()
    frequencies = np.fft.rfftfreq(len(t), step)
    if not np.isfinite(amplitude).all() or not np.isfinite(frequencies).all():
        return -1, None, None
    peaks, _ = find_peaks(amplitude)
    if not len(peaks) or amplitude[peaks].max() <= 0:
        return -1, None, None
    main = peaks[np.argmax(amplitude[peaks])]
    # Interpolate between the three bins around the main peak.
    left, middle, right = amplitude[main - 1:main + 2]
    curvature = left - 2 * middle + right
    offset = 0.5 * (left - right) / curvature if curvature < 0 else 0.0
    frequency = frequencies[main] + offset * (frequencies[1] - frequencies[0])
    peak_frequencies = np.where(peaks == main, frequency, frequencies[peaks])
    ratio = _side_ratio(peak_frequencies, amplitude[peaks], middle, target_freq, gap_blind)
    return float(frequency), ratio, _preview(frequencies, amplitude)


def _extremum_index(y, extremum_type):
    if extremum_type == "min":
        return np.argmin(y)
    if extremum_type == "max":
        return np.argmax(y)
    return None


def extract_freq_extremum(results_obj, result_path, extremum_type='min'):
    """全频带极值及对应频率。"""
    samples = _read_curve(results_obj, result_path)
    if samples is not None:
        x, y = samples
        index = _extremum_index(y, extremum_type)
        if index is not None:
            return dict(value=float(y[index]), freq=float(x[index]), valid=True, curve=_preview(x, y))
    return dict(value=0.0, freq=0.0, valid=False, curve=None)


def extract_bandwidth(results_obj, result_path, threshold, compare='less', freq_range=None, *, raise_read_errors=False):
    """Return the widest contiguous measured band between qualifying samples."""
    res = dict(value=0.0, start_freq=0.0, end_freq=0.0, center_freq=0.0, valid=False, curve=None)
    samples = _read_curve(results_obj, result_path, raise_read_errors=raise_read_errors)
    threshold = _finite_float(threshold)
    if samples is None or compare not in ("less", "greater") or threshold is None:
        return res
    x, y = samples
    res["curve"] = _preview(x, y)
    if freq_range is not None:
        if not isinstance(freq_range, (tuple, list, np.ndarray)) or np.shape(freq_range) != (2,):
            return res
        lo, hi = map(_finite_float, freq_range)
        if lo is None or hi is None or lo > hi:
            return res
        inside = (x >= lo) & (x <= hi)
        x, y = x[inside], y[inside]
    mask = y < threshold if compare == 'less' else y > threshold
    if not mask.any():
        return res
    # Measure widths on the actual grid, including nonuniform frequency steps.
    edges = np.diff(np.r_[0, mask, 0])
    starts = x[np.flatnonzero(edges == 1)]
    ends = x[np.flatnonzero(edges == -1) - 1]
    best = np.argmax(ends - starts)
    start, end = float(starts[best]), float(ends[best])
    res.update(value=end - start, start_freq=start, end_freq=end,
               center_freq=(start + end) / 2, valid=True)
    return res


def extract_freq_point(results_obj, result_path, target_freq, interp=True, extremum_type=None, *, raise_read_errors=False):
    """Read a frequency point without extrapolation. Test extrema on the original samples."""
    res = dict(value=0.0, actual_freq=0.0, valid=False, curve=None)
    samples = _read_curve(results_obj, result_path, raise_read_errors=raise_read_errors)
    target_freq = _finite_float(target_freq)
    if samples is None or target_freq is None:
        return res
    x, y = samples
    res["curve"] = _preview(x, y)
    if not x[0] <= target_freq <= x[-1]:
        return res
    idx = np.argmin(np.abs(x - target_freq))
    if interp:
        res["value"] = float(np.interp(target_freq, x, y))
        res["actual_freq"] = target_freq
    else:
        res["value"] = float(y[idx])
        res["actual_freq"] = float(x[idx])
    if extremum_type is not None:
        best = _extremum_index(y, extremum_type)
        if best is None:
            return res
        # Evaluate the closest measured sample, even for interpolated readings.
        # Tied extrema are equally valid. Never compare to a fixed GHz distance.
        hit = bool(y[idx] == y[best])
        res.update(extremum_val=float(y[best]), extremum_freq=float(x[idx if hit else best]), is_extremum=hit)
    res["valid"] = True
    return res


# ==========================================
# Level 4：算法流派策略模式 (Gateway)
# 也是对外暴露的唯一接口
# ==========================================
def calc_score(metrics, targets_list, algo_type="SAEA-GA"):
    """Preserve the numeric optimizer API for existing callers."""
    return score_and_validity(metrics, targets_list, algo_type)[0]


def score_and_validity(metrics, targets_list, algo_type="SAEA-GA", *, distinguish_missing=False):
    """Penalty magnitude does not determine whether a measurement is valid."""
    # 导入时缺测不参与拟合，约束超限仍需保留批次 BO 的真实惩罚分。
    failed = (None if distinguish_missing else _failure_score(algo_type), False)
    # [Level 0] 致命错误：CST 崩溃或未能提取数据
    if not isinstance(metrics, dict) or 'error' in metrics:
        return failed

    if targets_list is None:
        targets_list = []
    elif not isinstance(targets_list, (list, tuple)):
        return failed

    total_score = 0.0
    any_dead = False

    # 遍历所有目标，执行评估
    for t_cfg in targets_list:
        if not isinstance(t_cfg, dict):
            return failed

        mode = t_cfg.get('mode', 'maximize')

        # 遇到“仅展示模式”，直接放行，不产生任何分数和惩罚
        if mode == 'display_only':
            continue

        if mode not in {'maximize', 'minimize', 'target'}:
            return failed

        t_name = t_cfg.get('name')
        if not t_name:
            return failed

        if t_name not in metrics:
            return failed

        val = _finite_float(metrics[t_name])
        weight = _finite_float(t_cfg.get('weight', 1.0))
        scale = _finite_float(t_cfg.get('reference_scale', 1.0))
        if val is None or weight is None or weight < 0.0 or scale is None or scale <= 0.0:
            return failed

        # [Level 0.5] 检测提取失败的哨兵值 (-1)
        # freq_peak 找不到峰值时返回 -1，这种情况应该直接判为死区
        extract_method = t_cfg.get('extractMethod', 'time_mean')
        if extract_method in {'freq_peak', 'time_fft'} and val <= 0:
            any_dead = True
            depth = 1.0  # 直接判为深度死区
            if algo_type == "BO":
                smooth_penalty = 500.0 * depth
                total_score += (0.0 - smooth_penalty)
            else:
                any_dead = True
            continue
        if extract_method == 'bandwidth' and val == 0:
            return failed
        constraints = t_cfg.get('constraints')
        if constraints is None:
            constraints = {}
        elif not isinstance(constraints, dict):
            return failed

        constraints_enabled = constraints.get('enable', False)
        if not isinstance(constraints_enabled, bool):
            return failed

        is_dead = False
        depth = 0.0
        base_score = 0.0

        # ==========================================
        # Level 1: 计算无视死区的基础得分
        # ==========================================
        if mode == 'maximize':
            base_score = (val / scale) * weight
        elif mode == 'minimize':
            base_score = (1.0 - val / scale) * weight
        elif mode == 'target':
            target_val = _finite_float(t_cfg.get('target_val', 0.0))
            tol = _finite_float(t_cfg.get('tolerance', 0.0))
            if target_val is None or tol is None or tol < 0.0:
                return failed
            diff = abs(val - target_val)
            if not exceeds(diff, tol, target_val):
                base_score = 1.0 * weight
            else:
                base_score = (1.0 - (diff - tol) / scale) * weight

        # ==========================================
        # Level 1.5: 时域波动率软/硬惩罚
        # ==========================================
        if constraints_enabled and constraints.get('max_fluc') is not None:
            fluc_type = constraints.get('fluc_type', 'relative')
            if fluc_type not in {'relative', 'absolute'}:
                return failed
            max_fluc_input = _finite_float(constraints.get('max_fluc'))
            if max_fluc_input is None or max_fluc_input < 0.0:
                return failed

            # 智能分发判定基准
            if fluc_type == 'relative':
                actual_fluc = _finite_float(metrics.get(f"{t_name}_fluc_rel"))
                fluc_A = max_fluc_input / 100.0
                fluc_B = fluc_A * 3.0
            else:
                actual_fluc = _finite_float(metrics.get(f"{t_name}_fluc_abs"))
                fluc_A = max_fluc_input
                fluc_B = fluc_A * 3.0

            if actual_fluc is None or actual_fluc < 0.0:
                return failed

            if exceeds(actual_fluc, fluc_A):
                if not exceeds(actual_fluc, fluc_B):
                    # 加重惩罚梯度！最高削减 95% 基础分，让震荡波形彻底失去竞争力
                    denom = fluc_B - fluc_A
                    if denom <= 0:
                        penalty_ratio = 0.95  # max_fluc=0 时直接给最大惩罚
                    else:
                        penalty_ratio = 0.95 * ((actual_fluc - fluc_A) / denom)
                    base_score = _apply_relative_penalty(base_score, penalty_ratio)
                else:
                    is_dead = True
                    base_score = _apply_relative_penalty(base_score, 0.95)
                    depth += (actual_fluc - fluc_B) / (fluc_B or (scale if fluc_type == 'absolute' else 1.0))

        # ==========================================
        # Level 1.6: 频域杂模抑制软/硬惩罚
        # ==========================================
        side_ratio_key = f"{t_name}_side_ratio"
        if (constraints_enabled and extract_method in {'freq_peak', 'time_fft'}
                and constraints.get('max_side_ratio') is not None and side_ratio_key not in metrics):
            return failed
        if side_ratio_key in metrics and constraints_enabled:
            # 前端如果没传，默认 A 为 10%，B 为 30%
            ratio_A_input = constraints.get('max_side_ratio')
            if ratio_A_input is None:
                ratio_A_input = 10.0
            ratio_A_input = _finite_float(ratio_A_input)
            ratio_B_input = constraints.get('max_side_ratio_B')
            if ratio_A_input is None or ratio_A_input < 0.0:
                return failed

            ratio_A = ratio_A_input / 100.0
            if ratio_B_input is None:
                ratio_B = ratio_A * 3.0
            else:
                ratio_B_input = _finite_float(ratio_B_input)
                if ratio_B_input is None or ratio_B_input < 0.0:
                    return failed
                ratio_B = ratio_B_input / 100.0

            if ratio_B < ratio_A:
                return failed

            actual_ratio = _finite_float(metrics[side_ratio_key])
            if actual_ratio is None or actual_ratio < 0.0:
                return failed
            if exceeds(actual_ratio, ratio_A):
                if not exceeds(actual_ratio, ratio_B):
                    # 缓坡惩罚
                    denom = ratio_B - ratio_A
                    if denom <= 0:
                        p_ratio = 0.5  # max_side_ratio=0 时直接给最大惩罚
                    else:
                        p_ratio = 0.5 * ((actual_ratio - ratio_A) / denom)
                    base_score = _apply_relative_penalty(base_score, p_ratio)
                else:
                    # 杂模超过 B：频域崩溃，触发死区
                    is_dead = True
                    base_score = _apply_relative_penalty(base_score, 0.5)
                    depth += (actual_ratio - ratio_B) / (ratio_B or 1.0)

        # ==========================================
        # Level 1.7: 指定频率点极值约束
        # ==========================================
        is_extremum_key = f"{t_name}_is_extremum"
        if extract_method == 'freq_point' and constraints_enabled and t_cfg.get('require_extremum') and is_extremum_key not in metrics:
            return failed
        if extract_method == 'freq_point' and is_extremum_key in metrics and constraints_enabled:
            require_extremum = t_cfg.get('require_extremum', False)
            if require_extremum:
                is_extremum = _finite_float(metrics.get(is_extremum_key, 0.0))
                if is_extremum is None:
                    return failed
                if is_extremum < 0.5:  # 该点不是极值点
                    # 软惩罚：根据偏离程度递减分数
                    penalty_ratio = 0.8  # 固定惩罚80%
                    base_score = _apply_relative_penalty(base_score, penalty_ratio)

        # ==========================================
        # Level 2: 刚性约束拦截网校验 (原始 min/max)
        # ==========================================
        if constraints_enabled:
            if mode == 'target':
                max_diff = constraints.get('max_diff')
                if max_diff is not None:
                    max_diff = _finite_float(max_diff)
                    if max_diff is None or max_diff < 0.0:
                        return failed
                    if max_diff < tol:
                        return failed
                    if exceeds(abs(val - target_val), max_diff, target_val):
                        is_dead = True
                        depth += (abs(val - target_val) - max_diff) / (max_diff or scale)
            else:
                min_val = constraints.get('min')
                max_val = constraints.get('max')
                if min_val is not None:
                    min_val = _finite_float(min_val)
                    if min_val is None:
                        return failed
                if max_val is not None:
                    max_val = _finite_float(max_val)
                    if max_val is None:
                        return failed

                if min_val is not None and max_val is not None and min_val > max_val:
                    return failed

                if min_val is not None and exceeds(min_val, val):
                    is_dead = True
                    depth += (min_val - val) / (abs(min_val) or scale)
                if max_val is not None:
                    if exceeds(val, max_val):
                        is_dead = True
                        depth += (val - max_val) / (abs(max_val) or scale)

        # ==========================================
        # Level 3: 策略结算与惩罚融合
        # ==========================================
        if is_dead:
            any_dead = True
            if algo_type == "BO":
                # 恢复 BO 的负梯度深渊设计
                smooth_penalty = 500.0 * depth
                total_score += (base_score - smooth_penalty)
        else:
            total_score += base_score

        if not np.isfinite(total_score):
            return failed

    # ==========================================
    # 最终总评与量级放大
    # ==========================================
    if any_dead and algo_type != "BO":
        return failed  # GA/PSO 只要踩到任何红线，直接打入深渊

    final_score = total_score * 100.0
    return (final_score, not any_dead) if np.isfinite(final_score) else failed
