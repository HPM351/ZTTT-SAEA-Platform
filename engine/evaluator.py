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
# 基础提取工具 (保留原样，作为纯粹的工具函数)
# ==========================================
def get_time_domain_metric(results_obj, result_path, stable_start):
    """时域曲线稳态提取"""
    res = {'mean': 0.0, 'fluc': 0.0, 'valid': False, 'curve': None}
    try:
        item = results_obj.get_3d().get_result_item(result_path)
        if item is None: return res
        y, x = np.array(item.get_ydata()), np.array(item.get_xdata())

        target_points = 2000
        if len(x) > target_points:
            indices = np.linspace(0, len(x) - 1, target_points).astype(int)
            res['curve'] = {'x': x[indices].tolist(), 'y': y[indices].tolist()}
        else:
            res['curve'] = {'x': x.tolist(), 'y': y.tolist()}

        mask = x > stable_start
        stable_y = y[mask]
        if len(stable_y) > 10:
            p_mean = np.mean(stable_y)
            res['mean'] = p_mean

            max_dev = np.max(np.abs(stable_y - p_mean))
            # 同时提取相对值与绝对值
            res['fluc_rel'] = max_dev / abs(p_mean) if abs(p_mean) > 1e-9 else 0.0
            res['fluc_abs'] = max_dev
            res['valid'] = True
    except:
        pass
    return res


def analyze_spectrum(results_obj, fft_path, target_freq=None, gap_blind=None):
    """频域提取与杂波比计算"""
    res_data = {'main': -1, 'ratio': None, 'curve': None}
    try:
        spec_item = results_obj.get_3d().get_result_item(fft_path)
        if not spec_item: return -1, None, None
        y, x = np.array(spec_item.get_ydata()), np.array(spec_item.get_xdata())

        target_pts = 4000
        if len(x) > target_pts:
            indices = np.linspace(0, len(x) - 1, target_pts).astype(int)
            res_data['curve'] = {'x': x[indices].tolist(), 'y': y[indices].tolist()}
        else:
            res_data['curve'] = {'x': x.tolist(), 'y': y.tolist()}

        max_val = np.max(y)
        if max_val < 1e-9: return -1, None, res_data['curve']

        peaks, _ = find_peaks(y, height=max_val * 0.05)
        if len(peaks) == 0: return -1, None, res_data['curve']

        peak_ys, peak_xs = y[peaks], x[peaks]
        main_freq = peak_xs[np.argmax(peak_ys)]

        if target_freq is None or gap_blind is None:
            return main_freq, None, res_data['curve']

        lower_bound, upper_bound = target_freq - gap_blind, target_freq + gap_blind
        max_side = max([py for px, py in zip(peak_xs, peak_ys) if px < lower_bound or px > upper_bound], default=0.0)

        return main_freq, max_side / max_val, res_data['curve']
    except:
        return -1, None, None


def analyze_time_spectrum(results_obj, signal_path, stable_start, target_freq=None, gap_blind=None):
    """Get the dominant frequency from a sampled CST port signal (time in ns)."""
    item = results_obj.get_3d().get_result_item(signal_path)
    t = np.asarray(item.get_xdata(), dtype=float)
    signal = np.asarray(item.get_ydata())
    stable = t > stable_start
    t, signal = t[stable], signal[stable]
    if len(t) < 32 or np.iscomplexobj(signal) or not np.isfinite(signal).all():
        return -1, None, None
    intervals = np.diff(t)
    step = np.median(intervals)
    if step <= 0 or not np.allclose(intervals, step, rtol=0.02, atol=0):
        return -1, None, None
    window = np.hanning(len(t))
    amplitude = 2 * np.abs(np.fft.rfft((signal - np.mean(signal)) * window)) / window.sum()
    frequencies = np.fft.rfftfreq(len(t), step)
    peaks, _ = find_peaks(amplitude)
    if not len(peaks) or amplitude[peaks].max() <= np.finfo(float).eps:
        return -1, None, None
    main = peaks[np.argmax(amplitude[peaks])]
    # Interpolate between the three bins around the main peak.
    left, middle, right = amplitude[main - 1:main + 2]
    curvature = left - 2 * middle + right
    offset = 0.5 * (left - right) / curvature if curvature < 0 else 0.0
    frequency = frequencies[main] + offset * (frequencies[1] - frequencies[0])
    side_ratio = None
    if target_freq is not None and gap_blind is not None:
        peak_frequencies = np.where(peaks == main, frequency, frequencies[peaks])
        outside = peaks[np.abs(peak_frequencies - target_freq) > gap_blind]
        side_ratio = float(amplitude[outside].max() / middle) if len(outside) else 0.0
    indices = np.linspace(0, len(frequencies) - 1, min(len(frequencies), 4000), dtype=int)
    return float(frequency), side_ratio, {"x": frequencies[indices].tolist(), "y": amplitude[indices].tolist()}


def extract_freq_extremum(results_obj, result_path, extremum_type='min'):
    """
    全频带极值提取：找曲线的最大值或最小值点
    适用于：S11谐振点（最小值）、S21最大传输点等
    返回: dict with 'value', 'freq', 'curve'
    """
    res = {'value': 0.0, 'freq': 0.0, 'valid': False, 'curve': None}
    try:
        item = results_obj.get_3d().get_result_item(result_path)
        if item is None:
            return res
        y, x = np.array(item.get_ydata()), np.array(item.get_xdata())

        # 曲线降采样用于前端展示
        target_pts = 4000
        if len(x) > target_pts:
            indices = np.linspace(0, len(x) - 1, target_pts).astype(int)
            res['curve'] = {'x': x[indices].tolist(), 'y': y[indices].tolist()}
        else:
            res['curve'] = {'x': x.tolist(), 'y': y.tolist()}

        if len(y) == 0:
            return res

        # 根据类型找极值
        if extremum_type == 'min':
            idx = np.argmin(y)
        else:  # 'max'
            idx = np.argmax(y)

        res['value'] = float(y[idx])
        res['freq'] = float(x[idx])
        res['valid'] = True
    except:
        pass
    return res


def extract_bandwidth(results_obj, result_path, threshold, compare='less', freq_range=None):
    """
    带宽提取：计算曲线在阈值以上/以下的频率范围宽度
    适用于：S11 < -10dB 带宽、S21 > -3dB 带宽等
    参数:
        threshold: 阈值 (dB)
        compare: 'less' (小于阈值) 或 'greater' (大于阈值)
        freq_range: [min_freq, max_freq] 可选，限制计算范围
    返回: dict with 'value', 'start_freq', 'end_freq', 'center_freq', 'curve'
    """
    res = {'value': 0.0, 'start_freq': 0.0, 'end_freq': 0.0, 'center_freq': 0.0, 'valid': False, 'curve': None}
    try:
        item = results_obj.get_3d().get_result_item(result_path)
        if item is None:
            return res
        y, x = np.array(item.get_ydata()), np.array(item.get_xdata())

        # 曲线降采样用于前端展示
        target_pts = 4000
        if len(x) > target_pts:
            indices = np.linspace(0, len(x) - 1, target_pts).astype(int)
            res['curve'] = {'x': x[indices].tolist(), 'y': y[indices].tolist()}
        else:
            res['curve'] = {'x': x.tolist(), 'y': y.tolist()}

        if len(y) == 0:
            return res

        # 可选：限制频率范围
        if freq_range is not None:
            mask = (x >= freq_range[0]) & (x <= freq_range[1])
            x = x[mask]
            y = y[mask]
            if len(y) == 0:
                return res

        # 找满足条件的频段
        if compare == 'less':
            mask = y < threshold
        else:  # 'greater'
            mask = y > threshold

        # 找最长连续频段
        bandwidths = []
        in_band = False
        start_idx = 0

        for i in range(len(mask)):
            if mask[i] and not in_band:
                start_idx = i
                in_band = True
            elif not mask[i] and in_band:
                bw = x[i - 1] - x[start_idx]
                bandwidths.append({
                    'start': float(x[start_idx]),
                    'end': float(x[i - 1]),
                    'bw': float(bw),
                    'center': float((x[start_idx] + x[i - 1]) / 2)
                })
                in_band = False

        # 处理末尾
        if in_band:
            bw = x[-1] - x[start_idx]
            bandwidths.append({
                'start': float(x[start_idx]),
                'end': float(x[-1]),
                'bw': float(bw),
                'center': float((x[start_idx] + x[-1]) / 2)
            })

        # 返回最大带宽
        if bandwidths:
            best = max(bandwidths, key=lambda b: b['bw'])
            res['value'] = best['bw']
            res['start_freq'] = best['start']
            res['end_freq'] = best['end']
            res['center_freq'] = best['center']
            res['valid'] = True
    except:
        pass
    return res


def extract_freq_point(results_obj, result_path, target_freq, interp=True):
    """
    指定频率点读取：提取特定频率点的值
    适用于：读取 2.45GHz 处的 S11 值等
    参数:
        target_freq: 目标频率
        interp: 是否插值
    返回: dict with 'value', 'actual_freq', 'curve'
    """
    res = {'value': 0.0, 'actual_freq': 0.0, 'valid': False, 'curve': None}
    try:
        item = results_obj.get_3d().get_result_item(result_path)
        if item is None:
            return res
        y, x = np.array(item.get_ydata()), np.array(item.get_xdata())

        # 曲线降采样用于前端展示
        target_pts = 4000
        if len(x) > target_pts:
            indices = np.linspace(0, len(x) - 1, target_pts).astype(int)
            res['curve'] = {'x': x[indices].tolist(), 'y': y[indices].tolist()}
        else:
            res['curve'] = {'x': x.tolist(), 'y': y.tolist()}

        if len(y) == 0:
            return res

        if interp:
            # 线性插值获取精确值
            res['value'] = float(np.interp(target_freq, x, y))
            res['actual_freq'] = float(target_freq)
        else:
            # 找最近的点
            idx = np.argmin(np.abs(x - target_freq))
            res['value'] = float(y[idx])
            res['actual_freq'] = float(x[idx])

        res['valid'] = True
    except:
        pass
    return res


# ==========================================
# Level 4：算法流派策略模式 (Gateway)
# 也是对外暴露的唯一接口
# ==========================================
def calc_score(metrics, targets_list, algo_type="SAEA-GA"):
    """
    通用大网关：接收扁平化的 metrics 字典和动态目标列表 targets_list。
    根据 algo_type 分发不同的死区惩罚策略。
    """
    # [Level 0] 致命错误：CST 崩溃或未能提取数据
    if not isinstance(metrics, dict) or 'error' in metrics:
        return _failure_score(algo_type)

    if targets_list is None:
        targets_list = []
    elif not isinstance(targets_list, (list, tuple)):
        return _failure_score(algo_type)

    total_score = 0.0
    any_dead = False

    # 遍历所有目标，执行评估
    for t_cfg in targets_list:
        if not isinstance(t_cfg, dict):
            return _failure_score(algo_type)

        mode = t_cfg.get('mode', 'maximize')

        # 遇到“仅展示模式”，直接放行，不产生任何分数和惩罚
        if mode == 'display_only':
            continue

        if mode not in {'maximize', 'minimize', 'target'}:
            return _failure_score(algo_type)

        t_name = t_cfg.get('name')
        if not t_name:
            return _failure_score(algo_type)

        if t_name not in metrics:
            return _failure_score(algo_type)

        val = _finite_float(metrics[t_name])
        weight = _finite_float(t_cfg.get('weight', 1.0))
        scale = _finite_float(t_cfg.get('reference_scale', 1.0))
        if val is None or weight is None or weight < 0.0 or scale is None or scale <= 0.0:
            return _failure_score(algo_type)

        # [Level 0.5] 检测提取失败的哨兵值 (-1)
        # freq_peak 找不到峰值时返回 -1，这种情况应该直接判为死区
        extract_method = t_cfg.get('extractMethod', 'time_mean')
        if extract_method == 'freq_peak' and val == -1:
            is_dead = True
            depth = 1.0  # 直接判为深度死区
            if algo_type == "BO":
                smooth_penalty = 500.0 * depth
                total_score += (0.0 - smooth_penalty)
            else:
                any_dead = True
            continue
        if extract_method == 'bandwidth' and val == 0:
            return _failure_score(algo_type)
        constraints = t_cfg.get('constraints')
        if constraints is None:
            constraints = {}
        elif not isinstance(constraints, dict):
            return _failure_score(algo_type)

        constraints_enabled = constraints.get('enable', False)
        if not isinstance(constraints_enabled, bool):
            return _failure_score(algo_type)

        is_dead = False
        depth = 0.0
        base_score = 0.0

        # ==========================================
        # Level 1: 计算无视死区的基础得分
        # ==========================================
        if mode == 'maximize':
            base_score = (val / (scale + 1e-9)) * weight
        elif mode == 'minimize':
            base_score = (1.0 - (val / (scale + 1e-9))) * weight
        elif mode == 'target':
            target_val = _finite_float(t_cfg.get('target_val', 0.0))
            tol = _finite_float(t_cfg.get('tolerance', 0.0))
            if target_val is None or tol is None or tol < 0.0:
                return _failure_score(algo_type)
            diff = abs(val - target_val)
            if diff <= tol:
                base_score = 1.0 * weight
            else:
                base_score = (1.0 - (diff - tol) / (scale + 1e-9)) * weight

        # ==========================================
        # Level 1.5: 时域波动率软/硬惩罚
        # ==========================================
        if constraints_enabled and constraints.get('max_fluc') is not None:
            fluc_type = constraints.get('fluc_type', 'relative')
            if fluc_type not in {'relative', 'absolute'}:
                return _failure_score(algo_type)
            max_fluc_input = _finite_float(constraints.get('max_fluc'))
            if max_fluc_input is None or max_fluc_input < 0.0:
                return _failure_score(algo_type)

            # 智能分发判定基准
            if fluc_type == 'relative':
                actual_fluc = _finite_float(metrics.get(f"{t_name}_fluc_rel", 0.0))
                fluc_A = max_fluc_input / 100.0
                fluc_B = fluc_A * 3.0
            else:
                actual_fluc = _finite_float(metrics.get(f"{t_name}_fluc_abs", 0.0))
                fluc_A = max_fluc_input
                fluc_B = fluc_A * 3.0

            if actual_fluc is None or actual_fluc < 0.0:
                return _failure_score(algo_type)

            if actual_fluc > fluc_A:
                if actual_fluc <= fluc_B:
                    # 加重惩罚梯度！最高削减 95% 基础分，让震荡波形彻底失去竞争力
                    denom = fluc_B - fluc_A
                    if denom < 1e-9:
                        penalty_ratio = 0.95  # max_fluc=0 时直接给最大惩罚
                    else:
                        penalty_ratio = 0.95 * ((actual_fluc - fluc_A) / denom)
                    base_score = _apply_relative_penalty(base_score, penalty_ratio)
                else:
                    is_dead = True
                    depth += (actual_fluc - fluc_B) / (fluc_B + 1e-6)

        # ==========================================
        # Level 1.6: 频域杂模抑制软/硬惩罚
        # ==========================================
        side_ratio_key = f"{t_name}_side_ratio"
        if side_ratio_key in metrics and constraints_enabled:
            # 前端如果没传，默认 A 为 10%，B 为 30%
            ratio_A_input = constraints.get('max_side_ratio')
            if ratio_A_input is None:
                ratio_A_input = 10.0
            ratio_A_input = _finite_float(ratio_A_input)
            ratio_B_input = constraints.get('max_side_ratio_B')
            if ratio_A_input is None or ratio_A_input < 0.0:
                return _failure_score(algo_type)

            ratio_A = ratio_A_input / 100.0
            if ratio_B_input is None:
                ratio_B = ratio_A * 3.0
            else:
                ratio_B_input = _finite_float(ratio_B_input)
                if ratio_B_input is None or ratio_B_input < 0.0:
                    return _failure_score(algo_type)
                ratio_B = ratio_B_input / 100.0

            if ratio_B < ratio_A:
                return _failure_score(algo_type)

            actual_ratio = _finite_float(metrics[side_ratio_key])
            if actual_ratio is None or actual_ratio < 0.0:
                return _failure_score(algo_type)
            if actual_ratio > ratio_A:
                if actual_ratio <= ratio_B:
                    # 缓坡惩罚
                    denom = ratio_B - ratio_A
                    if denom < 1e-9:
                        p_ratio = 0.5  # max_side_ratio=0 时直接给最大惩罚
                    else:
                        p_ratio = 0.5 * ((actual_ratio - ratio_A) / denom)
                    base_score = _apply_relative_penalty(base_score, p_ratio)
                else:
                    # 杂模超过 B：频域崩溃，触发死区
                    is_dead = True
                    depth += (actual_ratio - ratio_B) / (ratio_B + 1e-6)

        # ==========================================
        # Level 1.7: 指定频率点极值约束
        # ==========================================
        is_extremum_key = f"{t_name}_is_extremum"
        if is_extremum_key in metrics and constraints_enabled:
            require_extremum = t_cfg.get('require_extremum', False)
            if require_extremum:
                is_extremum = _finite_float(metrics.get(is_extremum_key, 0.0))
                if is_extremum is None:
                    return _failure_score(algo_type)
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
                        return _failure_score(algo_type)
                    if max_diff < tol:
                        return _failure_score(algo_type)
                    if abs(val - target_val) > max_diff:
                        is_dead = True
                        depth += (abs(val - target_val) - max_diff) / (max_diff + 1e-6)
            else:
                min_val = constraints.get('min')
                max_val = constraints.get('max')
                if min_val is not None:
                    min_val = _finite_float(min_val)
                    if min_val is None:
                        return _failure_score(algo_type)
                if max_val is not None:
                    max_val = _finite_float(max_val)
                    if max_val is None:
                        return _failure_score(algo_type)

                if min_val is not None and max_val is not None and min_val > max_val:
                    return _failure_score(algo_type)

                if min_val is not None and val < min_val:
                    is_dead = True
                    depth += (min_val - val) / (abs(min_val) + 1e-6)
                if max_val is not None:
                    if val > max_val:
                        is_dead = True
                        depth += (val - max_val) / (abs(max_val) + 1e-6)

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
            return _failure_score(algo_type)

    # ==========================================
    # 最终总评与量级放大
    # ==========================================
    if any_dead and algo_type != "BO":
        return -1e7  # GA/PSO 只要踩到任何红线，直接打入深渊

    final_score = total_score * 100.0
    return final_score if np.isfinite(final_score) else _failure_score(algo_type)
