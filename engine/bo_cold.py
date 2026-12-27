"""冷启动的约束 BO：GP + 约束可行概率 + 期望改进，在信赖域内逐步选点。

一次运行：混合开局（基准点、铺开点、基准点附近的联合扰动）→ 搜索阶段（模块 1 进带、模块 2 锁频、挑战者、工作比约束
都在这一段）→ 收尾复算。各开关的含义和默认值见 ColdBO.__init__。清洗记录见 模块清洗_最终清单.md。"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from math import isclose, isfinite, prod

import numpy as np
from scipy.special import log_ndtr, ndtr
from scipy.stats import qmc
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import Matern, WhiteKernel

from .signal_diagnosis import SIGNAL_SUFFIX, KIND_LABELS, WEAK_SNR


# BO-ONLINE 是 11 月在线网络实验的类型名，网络已删；留作别名是因为任务库里有 10 个这种类型的历史任务，而后端按这个集合
# 分流（读数据、算进度、恢复任务），拿掉它们就会被当成别的算法。在线网络没有了，这个类型现在和 BO-COLD 跑的是同一套
COLD_BO_TYPES = frozenset({"BO-COLD", "BO-ONLINE"})
# 仅兼容历史配置的默认名。新建工程由用户将物理角色对应到本工程变量。
DEFAULT_ROLES = {"cathode_radius": "cathode_r", "voltage": "Va", "anode_inner_radius": "anode_inner_r",
                 "magnetic_field": "Bz", "cavity_radius": "anode_cavity_r", "slot_angle": "slot_angle"}
# 物理角色的中文名（提示、体检、提示词里的角色表用）；顺序就是界面上的顺序
ROLE_LABELS = {"cathode_radius": "阴极半径", "voltage": "电压", "anode_inner_radius": "阳极内半径",
               "magnetic_field": "轴向磁场", "cavity_radius": "阳极腔半径", "slot_angle": "缝隙张角"}
# 工作比约束要的管子参数（工作比约束里的键 → 物理角色）：管型描述没读到时，按角色对应的参数取（12-21）
TUBE_VALUES = {"rA": ("阳极内半径", "anode_inner_radius"), "b": ("磁场", "magnetic_field"), "rC": ("阴极半径", "cathode_radius")}
TUBE_CONFLICTS = {
    "field_conflict": "工程建模历史与磁场角色冲突",
    "radius_conflict": "工程建模历史与半径角色冲突",
    "unit_conflict": "工程单位与物理角色冲突",
    "voltage_conflict": "电压角色须为正的电压幅值（V），固定值或优化下限必须大于 0",
}
FREQUENCY_METHODS = frozenset({"freq_peak", "time_fft"})
SOURCE_TO_GHZ = {"Hz": 1e-9, "kHz": 1e-6, "MHz": 1e-3, "GHz": 1.0, "THz": 1e3}
UNIT_SCALES = {
    "power": {"mW": 1e-3, "W": 1., "kW": 1e3, "MW": 1e6, "GW": 1e9, "TW": 1e12},
    "efficiency": {"1": 1., "%": .01},
    "frequency": SOURCE_TO_GHZ,
}
MIN_RADIUS = 0.035
# 标准化后核对角为 1。此下限只为双精度分解保留数值余量，不代表仿真精度。
GP_JITTER = float(np.sqrt(np.finfo(float).eps))
NOISE_SOURCES = {"likelihood": "本指标边际似然估计", "replicates": "同点复测方差",
                 "flat": "读数无变化，仅数值稳定", "sparse": "样本不足，仅数值稳定", "fixed": "手动指定"}
# 主读数缺失时只丢弃派生数值，保留 _signal 中的缺测原因。下表也用于校验目标名冲突。
DERIVED_SUFFIXES = {
    "time_mean": ("_fluc_abs", "_fluc_rel", SIGNAL_SUFFIX),
    "freq_peak": ("_side_ratio", SIGNAL_SUFFIX),
    "time_fft": ("_side_ratio", SIGNAL_SUFFIX),
    "bandwidth": ("_start_freq", "_end_freq", "_center_freq"),
    "freq_point": ("_actual_freq", "_extremum_val", "_extremum_freq", "_is_extremum"),
}


# ---- 逐模型准入（12-23 起）：一次运行里有几个代理模型、每个模型用哪个指标，全由配置说话 ----
# 主目标可以是功率也可以是效率，定频指标可以是约束也可以只是参考；准入按每个模型自己的判据走，
# 一个点进了主目标模型不代表它进了频率模型。中文口径与 hpm-frontend/src/utils/boPointAnalysis.js 一致。
MODEL_KIND_LABELS = {"objective": "主目标", "constraint": "约束", "auxiliary": "辅助模型"}
MODEL_DIRECTION_LABELS = {"maximize": "越大越好", "minimize": "越小越好", "interval": "落进区间",
                          "upper": "不超过上限", "lower": "不低于下限", "gradient": "往带内调（梯度）"}
# 一条读数为什么没进这个模型：status 求解未完成、missing 读数缺失、unreliable 信号不可信、
# not_usable 读数在但不满足这个模型的判据、duplicate 同一设计的复测（复测仍入模，只写进提醒）
MODEL_CAUSE_LABELS = {"status": "求解未完成", "missing": "读数缺失", "unreliable": "信号不可信",
                      "not_usable": "不满足本模型判据", "duplicate": "同一设计的复测"}
MODEL_STATUS_CAUSES = {"solve_error": "求解失败", "interrupted": "运行中断", "unavailable": "指标缺失"}
# 与 frequency_moves / _resampled_frequency_models 的下限一致：不同坐标不足它估不出局部斜率
MIN_SLOPE_SAMPLES = 6
# 选点审计里随点存下来的字段（准入结论 + 这一步的预测）。完整报告见 ColdBO.admission 与 summary.json。
LEDGER_FIELDS = ("key", "kind", "role", "metric", "parent", "target", "direction", "unit", "unit_note",
                 "unit_declared", "quantity", "extract", "reliability", "used_by", "band",
                 "count", "total", "training", "sources", "excluded", "duplicates", "notes", "scale",
                 "slope_ready", "slope_reason")


def metric_label(metric):
    """派生指标的中文名。前端 formatConstraintMetricLabel 与它一一对应。"""
    return (metric.replace("_fluc_rel", " 波动（相对）").replace("_fluc_abs", " 波动（绝对）")
            .replace("_side_ratio", " 带外峰值幅度比").replace("_is_extremum", " 是否极值点"))


def ratio_conflict(policy, info=None):
    """选点、体检、归档和提示词使用同一套物理冲突判据。"""
    return any((info and info.get(key)) or getattr(policy, key, False) for key in TUBE_CONFLICTS)


def parameter_roles(options, parameter_names):
    """显式绑定优先，工程模式不补模板名，同一列不会被模板二次占用。"""
    roles = options.get("roles") or {}
    explicit = {k for k, v in roles.items() if k in DEFAULT_ROLES and v in parameter_names}
    assigned = {roles[key] for key in explicit}
    if len(assigned) != len(explicit):
        raise ValueError("同一个参数不能同时用于多个物理角色，请核对物理角色对应表")
    project = options.get("roleMode") == "project"
    resolved = {k: None if project or v in assigned else v for k, v in DEFAULT_ROLES.items()}
    return explicit, {**resolved, **roles}


def default_objective(candidates):
    """显式物理量优先，旧目标缺少声明时才从名称识别效率。"""
    for target in candidates:
        if target.get("quantity") == "efficiency":
            return target["name"]
    for target in candidates:
        if not target.get("quantity") and ("效率" in target["name"] or "efficien" in target["name"].lower()):
            return target["name"]
    return candidates[0]["name"] if candidates else None


def centered_slot_sum(start, end, decimals=None):
    """终点是实际送入求解器的网格值，随后才对两端之和取整。"""
    total = float(start) + float(end)
    return round(total, int(decimals)) if decimals is not None else total


def archived_slot_sum(params, start, end, decimals):
    by_name = {p["name"]: p for p in params}
    item = by_name[end]
    value = float(item["val"])
    if decimals is not None:
        factor = 10 ** int(decimals)
        def tick(v, rounding):
            return int((Decimal(str(v)) * factor).to_integral_value(rounding=rounding))
        value = min(max(tick(value, ROUND_HALF_UP), tick(item["min"], ROUND_CEILING)),
                    tick(item["max"], ROUND_FLOOR)) / factor
    return centered_slot_sum(by_name[start]["val"], value, decimals)


def validate_target_names(targets):
    """原始值、派生量、波形和审计字段共用结果字典，禁止相互覆盖。"""
    names = [t.get("name") if isinstance(t, dict) else None for t in targets]
    if (any(not isinstance(n, str) or not n.strip() for n in names)
            or len({n.strip() for n in names}) != len(names)):
        raise ValueError("目标名称必须非空且唯一")
    reserved = {"error", "_bo", "axis", "__proto__", "constructor", "prototype"}
    for target in targets:
        if target.get("quantity") is not None:
            _validate_quantity(target)
        for suffix in DERIVED_SUFFIXES.get(target.get("extractMethod", "time_mean"), ()):
            reserved.add(target["name"] + suffix)
    for name in names:
        if name.strip() in reserved or name.strip().endswith("_curve"):
            raise ValueError(f"目标名称 {name} 与系统字段或派生指标冲突，请改名")


def _validate_quantity(target):
    """结构化目标中单位是倍率的依据。自定义旧目标仍按用户提供的提取规则运行。"""
    quantity = target["quantity"]
    units = UNIT_SCALES.get(quantity) if isinstance(quantity, str) else None
    source, display = target.get("sourceUnit"), target.get("outputUnit")
    name = target["name"]
    if (not units or not isinstance(source, str) or not isinstance(display, str)
            or source not in units or display not in units):
        raise ValueError(f"{name} 的物理量与原始单位或结果单位不匹配")
    method = target.get("extractMethod", "time_mean")
    if quantity == "frequency":
        if method not in FREQUENCY_METHODS or target.get("sourceFrequencyUnit") != source:
            raise ValueError(f"{name} 的提取方式或原频谱横轴单位与频率定义不一致")
    elif method not in ("time_mean", "0d_scalar"):
        raise ValueError(f"{name} 的提取方式与物理量不匹配")
    multiplier = required_number(target.get("multiplier", 1), name + "量纲系数")
    if not np.isclose(multiplier, units[source] / units[display], rtol=1e-12, atol=0):
        raise ValueError(f"{name} 的倍率与 {source} 到 {display} 的单位换算不一致")


def validate_fluctuation_pair(targets, algo=None):
    """简易模式的第二条时域曲线只提供相对波动约束，不能参与计分或自动选为主目标。"""
    paired = [t for t in targets if isinstance(t, dict) and t.get("mode") == "constraint_only"]
    if not paired:
        return
    if not algo or algo.get("type") not in COLD_BO_TYPES:
        raise ValueError("只有逐点 BO 支持只检查波动的指标")
    if len(paired) != 1:
        raise ValueError("只检查波动的指标只能有一项")
    companion = paired[0]
    objective = (algo.get("bo") or {}).get("objective")
    primary = next((t for t in targets if t.get("name") == objective
                    and t.get("mode") in {"maximize", "minimize"}), None)
    if not primary:
        raise ValueError("配对检查波动时，请明确指定最大化或最小化的 BO 主目标")
    if primary.get("quantity") and primary.get("quantity") == companion.get("quantity"):
        raise ValueError("配对检查波动需要分别读取功率和效率")
    paths = set()
    maxima = []
    for t in (primary, companion):
        path = t.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"{t['name']} 缺少 CST 结果路径")
        paths.add(path.strip().replace("/", "\\").casefold())
        limits = t.get("constraints") or {}
        if (t.get("extractMethod", "time_mean") != "time_mean" or not isinstance(limits, dict)
                or limits.get("enable") is not True or limits.get("fluc_type", "relative") != "relative"
                or limits.get("max_fluc") is None):
            raise ValueError(f"{t['name']} 需要使用时域均值并启用相对波动上限")
        maxima.append(required_number(limits["max_fluc"], t["name"] + "波动上限"))
    if len(paths) != 2:
        raise ValueError("功率和效率的 CST 结果路径不能相同")
    if maxima[0] != maxima[1]:
        raise ValueError("功率和效率的相对波动上限须一致")
    if any(companion["constraints"].get(k) is not None
           for k in ("min", "max", "max_diff", "max_side_ratio", "max_side_ratio_B")):
        raise ValueError("只检查波动的指标不能设置其他约束")


def validate_cst_targets(targets, *, require_paths=False):
    """纯策略可接自定义观测，CST 路径只接受实际实现的提取规则。"""
    validate_target_names(targets)
    for t in targets:
        method = t.get("extractMethod", "time_mean")
        if method not in (*DERIVED_SUFFIXES, "0d_scalar"):
            raise ValueError(f"{t['name']} 的指标提取规则无效")
        if method in FREQUENCY_METHODS and t.get("sourceFrequencyUnit", "GHz") not in SOURCE_TO_GHZ:
            raise ValueError(f"{t['name']} 的原频谱横轴单位无效")
        # 旧优化配置允许无路径的占位项。扫参要求每个指标都有可提取的读数。
        path = t.get("path")
        if path is not None and not isinstance(path, str):
            raise ValueError(f"{t['name']} 的 CST 结果树路径必须是文本")
        if not (path or "").strip():
            if require_paths:
                raise ValueError(f"请填写 {t['name']} 的 CST 结果树路径")
            continue
        if method == "freq_point":
            required_number(t.get("target_freq"), t["name"] + "查询频率")
            if t.get("require_extremum") and t.get("extremum_type", "min") not in ("max", "min"):
                raise ValueError(f"{t['name']} 的极值类型无效")
        if method == "bandwidth":
            required_number(t.get("bw_threshold", -10), t["name"] + "带宽阈值")
            span = t.get("bw_freq_range")
            if t.get("bw_compare", "less") not in ("less", "greater") or (span is not None and (
                    not isinstance(span, (list, tuple)) or len(span) != 2
                    or required_number(span[0], "带宽下限") >= required_number(span[1], "带宽上限"))):
                raise ValueError(f"{t['name']} 的带宽比较方式或统计频段无效")
        multiplier = required_number(t.get("multiplier", 1), t["name"] + "量纲系数")
        if not multiplier:
            raise ValueError(f"{t['name']} 的量纲系数不能为零")
        if method in FREQUENCY_METHODS and multiplier < 0:
            raise ValueError(f"{t['name']} 的频率量纲系数须为正数")


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return value if isfinite(value) else None


def required_number(value, label):
    value = number(value)
    if value is None:
        raise ValueError(f"{label}必须是有限数值")
    return value


@dataclass
class Limit:
    metric: str
    parent: str
    low: float = -np.inf
    high: float = np.inf
    required_for_objective: bool = False

    def violation(self, value):
        from .evaluator import exceeds
        if isfinite(self.low) and exceeds(self.low, value):
            return self.low - value
        if isfinite(self.high) and exceeds(value, self.high):
            return value - self.high
        return 0.0

    def scale(self, values):
        """超限量相对允许区间宽度或单侧限值。零限值没有自身尺度，才借用典型非零读数。"""
        if isfinite(self.low) and isfinite(self.high) and self.high > self.low:
            return self.high - self.low
        limit = self.low if isfinite(self.low) else self.high
        if isfinite(limit) and limit != 0:
            return abs(limit)
        magnitudes = [abs(v) for v in values if v and isfinite(v)]
        return float(np.median(magnitudes)) if magnitudes else 1.0


@dataclass(frozen=True)
class _ConstraintGap:
    record: dict
    distance: float
    blocked: tuple  # (指标名, 上限或下限)，保留越界方向，区分频带两侧
    linked: tuple = ()  # 因主峰本身落入带外统计区而超限的杂模比，达标时仍须逐项检查

    @property
    def single(self):
        # 只差一项且超出不超过一个约束尺度，避免极远的单项超限挤掉近可行点。
        return len(self.blocked) == 1 and self.distance <= 1.0


def _standardize(values, flat_scale):
    if values.ndim != 1 or not values.size or not np.isfinite(values).all():
        raise ValueError("GP 必须使用一维、非空、有限的训练读数")
    # 先缩放再求方差，降低单位换算的尾数对超参数优化的影响。
    magnitude = float(np.max(np.abs(values))) or 1.0
    ratios = values / magnitude
    spread = float(np.std(ratios))
    if spread > 0 and np.ptp(values) > 0:
        centered = ratios - np.mean(ratios)
        return np.round(centered / spread, 11), float(np.mean(ratios)) * magnitude, spread * magnitude
    return np.zeros_like(values), float(values[0]), flat_scale or magnitude


def _estimate_noise(x, y, kernel):
    """仅使用本次入模的标准化读数。复测按组内方差，其余估计等效平滑强度。"""
    if not np.ptp(y):
        return GP_JITTER, "flat", None
    locations, groups, counts = np.unique(x, axis=0, return_inverse=True, return_counts=True)
    dof = len(y) - len(locations)
    if dof:
        groups = groups.ravel()
        means = np.bincount(groups, weights=y) / counts
        residual = y - means[groups]
        return max(GP_JITTER, float(residual @ residual) / dof), "replicates", None

    # 每个变化维度有一个长度尺度，另有噪声参数。样本数不超过参数数时不反推噪声。
    if len(y) <= np.count_nonzero(np.ptp(x, axis=0)) + 1:
        return GP_JITTER, "sparse", None
    # 在精度下限和当前读数的总方差之间，以对数中点起步，联合优化噪声和长度尺度。
    white = WhiteKernel(noise_level=np.sqrt(GP_JITTER), noise_level_bounds=(GP_JITTER, 1.0))
    fitted = GaussianProcessRegressor(
        kernel=kernel + white, normalize_y=False, alpha=0.0,
        n_restarts_optimizer=2, random_state=42,
    ).fit(x, y)
    noise = float(fitted.kernel_.k2.noise_level)
    return max(GP_JITTER, noise), "likelihood", fitted.kernel_.k1


class _ScalarGP(GaussianProcessRegressor):
    """预测潜在响应。均值、标准差和协方差按原指标单位返回。"""

    def predict(self, X, return_std=False, return_cov=False):
        out = super().predict(X, return_std=return_std, return_cov=return_cov)
        if return_std or return_cov:
            mean, uncertainty = out
            factor = self.scale_ ** 2 if return_cov else self.scale_
            return mean * self.scale_ + self.offset_, uncertainty * factor
        return out * self.scale_ + self.offset_


def gp(x, y, *, flat_scale=None, alpha=None):
    """每个指标独立估计。alpha 显式传入时固定，供重采样和离线基线对照使用。"""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    z, offset, scale = _standardize(y, flat_scale)
    if x.ndim != 2 or len(x) != len(z) or not np.isfinite(x).all():
        raise ValueError("GP 训练坐标和读数不匹配或包含非有限值")
    kernel = Matern(length_scale=np.full(x.shape[1], 0.3), length_scale_bounds=(1e-2, 1e2), nu=2.5)
    learned, source = None, "fixed"
    if alpha is None:
        alpha, source, learned = _estimate_noise(x, z, kernel)
    elif number(alpha) is None or float(alpha) <= 0:
        raise ValueError("GP 噪声方差比必须是正的有限数值")
    else:
        alpha = max(GP_JITTER, float(alpha))
    # 白噪声只进入训练矩阵的对角线。采集函数需要潜在响应的不确定度，
    # 不能把未来观测的白噪声再加一次。长度尺度已经联合拟合时仅重做一次分解。
    model = _ScalarGP(
        kernel=learned if learned is not None else kernel, normalize_y=False, alpha=alpha,
        optimizer=None if learned is not None else "fmin_l_bfgs_b",
        n_restarts_optimizer=2, random_state=42,
    ).fit(x, z)
    model.offset_, model.scale_, model.noise_source_ = offset, scale, source
    return model


def gradient(model, x, step=0.01):
    """GP 均值在 x 处的中心差分梯度（按归一化坐标：一个变量走完全量程，预测变多少）。"""
    x = np.asarray(x, dtype=float)
    grad = np.zeros(len(x))
    for i in range(len(x)):
        probe = np.zeros_like(x)
        probe[i] = step
        grad[i] = (float(model.predict((x + probe)[None, :])[0]) - float(model.predict((x - probe)[None, :])[0])) / (2 * step)
    return grad


def log_interval_probability(mu, sd, low, high):
    a, b = (low - mu) / sd, (high - mu) / sd
    # Reflect the positive tail to avoid subtracting two CDF values rounded to one.
    upper = log_ndtr(np.where(a > 0, -a, b))
    lower = log_ndtr(np.where(a > 0, -b, a))
    with np.errstate(divide="ignore", invalid="ignore"):
        return upper + np.log(-np.expm1(lower - upper))


class ColdBO:
    def __init__(self, config):
        self.config = config
        options = config["algo"].get("bo") or {}
        self.gp_alpha = options.get("gpAlpha")
        if self.gp_alpha is not None:
            self.gp_alpha = required_number(self.gp_alpha, "GP 噪声方差比")
            if self.gp_alpha < GP_JITTER:
                raise ValueError(f"GP 噪声方差比不能小于数值稳定下限 {GP_JITTER:.4g}，留空为自动估计")
        self.seed = int(options.get("seed", 7))
        self.search_calls = int(config["algo"]["nGen"])
        self.prior_confirmations = int(config.get("bo_prior_confirmations", 0))
        # max_calls counts only rows in CST history. MAGIC has its own run and archive.
        mode = options.get("confirmationMode")
        if mode not in (None, "magic", "off") or (mode and options.get("confirmationCount", 0)):
            raise ValueError("末尾复核设置冲突")
        self.confirm_calls = 0 if mode else int(options.get("confirmationCount", 0))
        self.magic_calls = int(mode == "magic")
        self.prior_magic_calls = int(config.get("bo_prior_magic_calls", 0))
        if self.prior_magic_calls < 0:
            raise ValueError("历史 MAGIC 次数无效")
        self.step = required_number(options.get("perturbation", 0.10), "扰动比例")
        self.centered_slot = bool(options.get("centeredSlot", False))
        slot = (options.get("slotParameters") or {}) if self.centered_slot else {}
        if not isinstance(slot, dict) or set(slot) - {"start", "end", "height"}:
            raise ValueError("耦合缝参数映射只能指定 start、end、height")
        self.slot_start = slot.get("start", "slot_z1")
        self.slot_end = slot.get("end", "slot_z2")
        self.slot_height = slot.get("height", "anode_h")
        self.parameter_decimals = options.get("parameterDecimals")
        self.grid_steps = None
        env = config.get("env", {})
        if env.get("useStableTime", True) and required_number(env.get("stableTime", 20), "稳态窗口起点") < 0:
            raise ValueError("稳态窗口起点不能为负")
        if not 0 <= self.seed < 2**32 or self.search_calls < 1 or not 0 <= self.confirm_calls <= 3:
            raise ValueError("BO 种子、选点次数或复核次数无效")
        if not 0 < self.step <= 0.5:
            raise ValueError("扰动比例必须在 (0, 0.5] 内")

        parameters = config["paramsList"]
        parameter_names = [p["name"] for p in parameters]
        if (any(not isinstance(n, str) or not n.strip() for n in parameter_names)
                or len({n.strip() for n in parameter_names}) != len(parameter_names)):
            raise ValueError("CST 参数名称必须非空且唯一")
        active = [p for p in parameters if p["opt"]]
        if not active:
            raise ValueError("请至少选择一个优化变量")
        self.names = [p["name"] for p in active]
        self.low = np.array([required_number(p["min"], p["name"] + "下限") for p in active])
        self.high = np.array([required_number(p["max"], p["name"] + "上限") for p in active])
        baseline = np.array([required_number(p["val"], p["name"] + "基准值") for p in active])
        if np.any(self.high <= self.low) or np.any(baseline < self.low) or np.any(baseline > self.high):
            raise ValueError("优化变量须满足下限 < 上限，且基准值在上下限内")
        if self.parameter_decimals is not None:
            baseline = self._parameter_grid(baseline)
        self.width = self.high - self.low
        if not np.all(np.isfinite(self.width)):
            raise ValueError("优化变量范围过大")
        self.anchor = self._snap((baseline - self.low) / self.width)
        self.fixed = {p["name"]: required_number(p["val"], p["name"]) for p in parameters if not p["opt"]}
        if self.centered_slot:
            if (any(not isinstance(n, str) or not n.strip() for n in slot.values())
                    or len({self.slot_start, self.slot_end, self.slot_height}) != 3
                    or ("height" in slot and self.slot_height not in parameter_names)):
                raise ValueError("保持耦合缝中心的起点、终点、高度须对应不同的现有参数")
            self._setup_slot(baseline)

        targets = config.get("targetsList") or []
        validate_target_names(targets)
        validate_fluctuation_pair(targets, config["algo"])
        self.targets = {}
        for t in targets:
            if t.get("mode", "maximize") not in {"maximize", "minimize", "display_only", "target", "constraint_only"}:
                raise ValueError(f"{t['name']} 的目标模式无效")
            if (t.get("extractMethod") in FREQUENCY_METHODS
                    and t.get("sourceFrequencyUnit", "GHz") not in SOURCE_TO_GHZ):
                raise ValueError(f"{t['name']} 的原频谱横轴单位无效")
            path = t.get("path") or ""
            if not isinstance(path, str):
                raise ValueError("CST 结果路径必须为文本")
            if path.strip():
                multiplier = required_number(t.get("multiplier", 1), t["name"] + "量纲系数")
                if not multiplier or (t.get("extractMethod") in FREQUENCY_METHODS and multiplier < 0):
                    raise ValueError(f"{t['name']} 量纲系数无效")
                self.targets[t["name"]] = {**t, "path": path.strip(), "multiplier": multiplier}
        candidates = [t for t in self.targets.values() if t.get("mode") in {"maximize", "minimize"}]
        primary = options.get("objective") or default_objective(candidates)
        if primary not in {t["name"] for t in candidates}:
            raise ValueError("请指定一个带结果路径、模式为最大化或最小化的 BO 主目标")
        self.objective = primary
        self.sign = 1 if self.targets[primary]["mode"] == "maximize" else -1
        self.limits = self._limits()
        self.frequencies = [t["name"] for t in self.targets.values()
                            if t.get("mode") == "target" and t.get("extractMethod") in FREQUENCY_METHODS]
        self.frequency = options.get("frequencyMetric") or next(iter(self.frequencies), None)
        if self.frequency is not None and self.frequency not in self.frequencies:
            raise ValueError("指定的频率指标须是有结果路径的定频频谱目标")
        # 所有"逼近定值"型目标及其中心：方向生成按 mode 驱动，与指标名、提取方法无关
        self.target_centers = {
            t["name"]: float(t["target_val"]) for t in self.targets.values()
            if t.get("mode") == "target" and t.get("target_val") is not None}
        # 物理角色 → 参数名：救活要改哪两个变量、工作比要用哪些参数、联合扰动配哪两对，都从这里取名字。
        # project 模式只接受本工程确认过的角色，不从旧管型别名推断。
        roles = options.get("roles")
        if roles is not None and not isinstance(roles, dict):
            raise ValueError("角色对应表 roles 须是一个对象")
        if any(v is not None and not isinstance(v, str) for v in (roles or {}).values()):
            raise ValueError("物理角色须对应参数名")
        self.explicit_roles, self.roles = parameter_roles(options, parameter_names)
        # 手动把 Bz 指给了别的角色时，旧模板不得再把它解释成磁场。
        # 腔数（12-21）：用户在“物理角色”里手填的，起振修复和工作比约束都用它；管型描述读到的和按角色表补的都不覆盖它。
        # 不填（None）就从管型描述读
        cavities = required_number(options["cavities"], "腔数") if options.get("cavities") is not None else None
        if cavities is not None and (cavities != int(cavities) or cavities < 2 or cavities % 2):
            raise ValueError("腔数须是不小于 2 的偶数")
        self.cavities = int(cavities) if cavities is not None else None
        # 用户补充的角色 [{name, param, note}]（12-21）：用户自己写的“这个参数是什么”，只进提示词，选点逻辑不读它。
        # 参数表里没有的参数名不收（换了管子的旧配置里会带着别的管子的参数名）
        custom = options.get("customRoles")
        if custom is None:
            custom = []
        if not isinstance(custom, list) or any(not isinstance(item, dict) for item in custom):
            raise ValueError("补充角色须是一个列表，每一项是 {name, param, note}")
        self.custom_roles = []
        for item in custom:
            name, param, note = item.get("name"), item.get("param"), item.get("note") or ""
            if not isinstance(name, str) or not isinstance(param, str) or not isinstance(note, str):
                raise ValueError("补充角色的 name、param、note 须是文本")
            if name.strip() and param.strip() and param.strip() in set(self.names) | set(self.fixed):
                self.custom_roles.append((name.strip(), param.strip(), note.strip()))
        # 管子参数各自是从哪来的（手填 / 管型描述 / 角色表 / 配置）：体检拿它告诉用户
        self.tube_sources = {}
        if self.cavities is not None:
            self.tube_sources["cavities"] = "手填"
        self.hybrid_random = int(options.get("hybridRandom", 10))
        if self.hybrid_random < 1:
            raise ValueError("混合初始设计的铺开点数须为正")
        # 开局带不带基准点附近的联合扰动点（腔尺寸配缝角、阴极配电压，各正负一次）。默认带。
        # 关了是纯铺开：基准点 + 铺开点，搜索阶段也就没有联合扰动给的“敏感方向”候选。对照试验里普通 BO 的开局用它。
        # 不给、或后端请求模型补的 null，都按默认带
        self.joint_perturbation = options.get("jointPerturbation")
        if self.joint_perturbation is None:
            self.joint_perturbation = True
        if not isinstance(self.joint_perturbation, bool):
            raise ValueError("联合扰动开关须为布尔值")
        self.warm_points = []   # 归一化坐标的开局建议点，由任务运行器在首次读取 initial 之前设置
        # 建议点排在哪：默认占前几个铺开槽位（基准点之后紧接着出）；warm_last 时占最后几个、排在联合扰动点之后，
        # 那就先仿真铺开点和联合扰动点、轮到了再请 LLM，建议点到手之前先给最后 warm_reserve 个槽位留位。都由任务运行器设置
        self.warm_last = False
        self.warm_reserve = 0
        # 物理约束（12-03 起，数字只来自公式和归档统计，不含本管的经验值）：
        #   workingRatio  候选的工作比 = 电压 ÷ π 模 Buneman-Hartree 阈值，阈值按目标中心频率和候选自己的阴极半径算；
        #                 窗口 [low, high] 之外的候选分数乘 multiplier（对数相加）。默认开、默认全程（throughout 为 False 时
        #                 只在首个可行点之前生效）。阳极内半径、磁场、腔数任务启动时从管型描述自动读
        #   quota         搜索阶段的名额 {count, every}：每 every 个搜索步留 1 个、共 count 个给 LLM 提议，
        #                 不经采集函数裁决、不计信赖域
        self.unit_conflict = None
        self._unit_check_project = None
        self.physics = self._physics_options(options.get("physics"))
        self.quota = self.physics.get("quota")
        # 信赖域（12-10 改）：主搜索的半径固定 RADIUS，成功、失败都不改它。连续 stall 个 GP 步没刷新最佳可行点算卡住，
        # 卡住就开会话换中心（challengers，默认开）：中心先找现成的被挡高价值点（起振、主目标比最佳可行点高 margin 以上、
        # 被不超过两条约束挡住，每个点只试一次），没有就由任务运行器请 LLM 给一个换片区的落点（见 jump_wanted）。
        # 换片区是最后一招（12-10 用户定）：还没有可行点时，进带模块有可拉、可救的近带点就先走它（一次仿真，不调大模型）；
        # 进带模块的步成了离可行最近的点，卡住的计数照样清零（见 observe）。
        # 会话围着中心走 steps 步（被挡点为中心半径 0.175，大模型换片区的落点为中心半径 0.0875），会话里的步不计卡住的计数；
        # 一场会话没刷新最佳就接着换下一个中心，连着 maxFailed 场没刷新才先让常规搜索走满 stall 步。
        # shrink（默认关）：开着 = 12-10 之前的半径规则（连续 2 步有进步放大 1.5 倍、连续 4 步没进步减半、
        # 缩到 0.035 以下放回 0.35 并把下一步设成重启步），用来回放和对照老的运行。
        # margin（默认 0.2，即 20%）和 steps（默认 3）可以改（bo.trust.margin / bo.trust.steps），都不写就是上面的数
        # 老配置里的 deadCenters、llmUnblock 已删，读到了也不报错
        trust = options.get("trust") or {}
        if not isinstance(trust, dict) or set(trust) - {"challengers", "deadCenters", "llmUnblock", "margin", "steps", "shrink"}:
            raise ValueError("信赖域选项只能是 challengers、margin、steps、shrink")
        self.trust = {"challengers": bool(trust.get("challengers", True)), "shrink": bool(trust.get("shrink", False))}
        self.challenger = dict(self.CHALLENGER)
        if trust.get("margin") is not None:
            self.challenger["margin"] = required_number(trust["margin"], "挑战者的主目标改善门槛")
            if self.challenger["margin"] < 0:
                raise ValueError("挑战者的主目标改善门槛不能为负")
        if trust.get("steps") is not None:
            self.challenger["steps"] = int(trust["steps"])
            if self.challenger["steps"] < 1:
                raise ValueError("挑战者的步数须为正整数")
        # 下面这些模块都要有频率带约束；几个距离参数以带宽为尺度（这根管子 0.16 GHz）。没有频率带约束时它们都不生效
        band_limit = next((b for b in self.limits if b.metric == self.frequency), None) if self.frequency is not None else None
        band_width = (band_limit.high - band_limit.low) if band_limit is not None and (
            isfinite(band_limit.low) and isfinite(band_limit.high)) else None
        # 一个变量走完全量程让频率变化不到这个数（目标单位），就认为它对频率没有可辨的影响。默认带宽的 1/3。
        # 拉进带选旋钮、锁频投影动哪些变量、给 LLM 的“频率怎么动”共用这一个数
        self.discernible = (band_width / 3 if band_width else 0.05) if options.get("discernible") is None else (
            required_number(options["discernible"], "可辨影响门槛"))
        if self.discernible <= 0:
            raise ValueError("可辨影响门槛须为正")
        # 模块 1（进带，默认开）：首次可行前，优先调频修正其它约束均已满足的近带活点。
        #   pullIn    在 reach 内，用可辨且方向稳定的变量做单轴或联合修正，按网格取整后再验证预测频移。
        #             同一起点可以换不同坐标再试一次。试算无解的起点在获得新读数后重新考虑。
        #   rescue    死点起振修复（12-12 起界面上的叫法；代码注释和记录里的标签仍写“救活”）：峰在带内或离带不超过 reach 的死点，
        #             几何不动，阴极改成手册 σ = sigma[0] − sigma[1] / N 对应的
        #             半径、电压改成 π 模门槛的 ratio 倍（按新阴极算）。救活出来的点不再当救活的出发点
        #   reach     峰离带多远还算近（目标单位），默认一个带宽
        #   cavities  腔数；不填的话任务启动时从管型描述自动读，读不到就不救活
        #   sigma     手册 σ 公式的两个系数。只有手册出处，只在 12 腔上验证过，ACO 型的两根管子上对不上，换管子时要能改
        raw = options.get("band")
        if raw is not None and not isinstance(raw, (bool, dict)):
            raise ValueError("进带模块配置须为布尔值或对象")
        band = raw if isinstance(raw, dict) else {}
        if set(band) - {"enabled", "pullIn", "rescue", "reach", "cavities", "ratio", "sigma"}:
            raise ValueError("进带模块的选项只能是 enabled、pullIn、rescue、reach、cavities、ratio、sigma")
        module_on = raw is not False and band.get("enabled", True) and band_width is not None
        try:
            sigma = tuple(float(c) for c in (band.get("sigma") or (0.85, 3.83)))
        except (TypeError, ValueError):
            sigma = ()
        if len(sigma) != 2 or any(not (isfinite(c) and c > 0) for c in sigma):
            raise ValueError("σ 公式须是两个正系数 [a, b]，σ = a − b / N")
        self.band = {"pullIn": module_on and bool(band.get("pullIn", True)),
                     "rescue": module_on and bool(band.get("rescue", True)),
                     "reach": required_number(band.get("reach", band_width or 0.05), "进带模块的离带距离"),
                      "cavities": self._cavity_count(band.get("cavities"), "起振修复"),
                     "ratio": required_number(band.get("ratio", 1.05), "起振修复的电压倍数"), "sigma": sigma}
        if self.band["cavities"] is not None and band.get("cavities") is not None:
            self.tube_sources.setdefault("cavities", "配置")     # 进带模块的选项里单独写了腔数
        if self.band["reach"] <= 0 or self.band["ratio"] <= 0:
            raise ValueError("进带模块的离带距离和电压倍数须为正")
        wr = self.physics.get("workingRatio")
        if wr and wr.get("n") and self.band["cavities"] and wr["n"] != self.band["cavities"]:
            raise ValueError("起振修复和工作比的腔数不一致，请核对配置")
        # 锚定预测（默认关，没上过机）：候选点离某个活着的、谱干净的已评估点（切比雪夫距离）不超过 radius 时，频率预测 =
        # 那个点的实测频率 + 重采样 GP 的“候选 − 锚点”差的中位数；没有锚点就退回 GP。只管频率
        anchor = options.get("anchor") or {}
        if not isinstance(anchor, dict) or set(anchor) - {"radius"}:
            raise ValueError("锚定预测的选项只能是 radius")
        self.anchor_radius = required_number(anchor["radius"], "锚定半径") if anchor.get("radius") is not None else None
        if self.anchor_radius is not None and self.anchor_radius <= 0:
            raise ValueError("锚定半径须为正")
        if band_width is None:
            self.anchor_radius = None
        # 模块 2（锁频投影，默认开；真机接力 13 步里 12 步带内）：已有可行点后，预测频率落在 [下缘 + margin, 上缘 − margin]
        # 之外的候选点不参与选点，换成沿重采样频率梯度挪到预测带中心的像（一步最多挪 LOCK_REACH，挪完仍不在带内的不要）。
        # margin 默认带宽的 1/8，上限带宽的 1/4
        #   soft         软限制，默认关（硬砍）。true 是半个带宽，数值用目标单位。预测只出砍线不超过 soft 的候选不砍
        #                也不投影、照常打分，更远的才砍和投影。离线回放里每一档都不如硬砍（reports/LOCK_SOFT_REPLAY_20261207.md）
        #   restartFree  重启步不锁频，默认关（重启步照常锁频）。同一份回放里豁免看不出好处
        raw = options.get("lock")
        if raw is not None and not isinstance(raw, (bool, dict)):
            raise ValueError("锁频投影配置须为布尔值或对象")
        lock = raw if isinstance(raw, dict) else {}
        if set(lock) - {"enabled", "margin", "soft", "restartFree"}:
            raise ValueError("锁频投影的选项只能是 enabled、margin、soft、restartFree")
        self.lock_margin = self.lock_soft = None
        self.lock_restart_free = bool(lock.get("restartFree", False))
        if raw is not False and lock.get("enabled", True) and band_width is not None:
            self.lock_margin = required_number(lock.get("margin", band_width / 8), "锁频余量")
            if self.lock_margin < 0:
                raise ValueError("锁频余量不能为负")
            soft = lock.get("soft", False)
            if soft is not False and soft is not None:
                self.lock_soft = band_width / 2 if soft is True else required_number(soft, "锁频软限制的出带距离")
                if self.lock_soft < 0:
                    raise ValueError("锁频软限制的出带距离不能为负")
        # 归档的轴向灵敏度（物理单位）：{指标: {变量: 斜率}}。混合开局里没有轴向扰动点，当前运行算不出敏感度时
        # _sensitivities 回退到它——方向候选、运行中的 LLM 提示词由此拿到敏感度。由任务运行器设置。
        self.archived_slopes = {}
        self.archived_slope_source = None
        self.field_conflict = False
        self.radius_conflict = False
        # 同一工程改了目标之后复用历史观测（engine/task_reuse.py）：不配就是原启动行为（只读重判、不新增仿真）。
        # reuse_report / reuse_rows / reuse_points 由任务运行器在启动时设置，见 adopt_reuse
        self.reuse = self._reuse_options(options.get("reuse"))
        self.reuse_report = None
        self.reuse_rows = []
        self.reuse_points = []
        self._initial = None   # 惰性求值：初始设计在首次访问时生成，
        self._max_calls = None  # 让任务启动时的 agent 语义绑定（规律里说的参数是哪一个）能赶上
        self._model_plan = None    # 惰性求值：模型表（谁用哪个指标、什么方向、什么单位），见 model_plan
        self._parents = {bound.metric: bound.parent for bound in self.limits}   # 派生指标 → 它的主读数
        # 服务端在首次运行前选定实际复验点，读回和追加都沿用这份计划。
        if config.get("bo_reuse_plan") is not None:
            self.adopt_reuse(config["bo_reuse_plan"])

    def _cavity_count(self, value, label):
        if value is None:
            return self.cavities
        count = required_number(value, label + "腔数")
        if count < 2 or count % 2 or (self.cavities is not None and self.cavities != count):
            raise ValueError(label + "需要不小于 2 的偶数腔数，且与手填腔数一致")
        return int(count)

    def frequency_to_ghz(self, value):
        """先撤销读数量纲系数，再把原频谱或原时间轴的倒数单位换算为 GHz。"""
        if self.frequency is None or value is None:
            return None
        target = self.targets[self.frequency]
        return value / target["multiplier"] * SOURCE_TO_GHZ[target.get("sourceFrequencyUnit", "GHz")]

    def frequency_from_ghz(self, value):
        if self.frequency is None or value is None:
            return None
        target = self.targets[self.frequency]
        return value / SOURCE_TO_GHZ[target.get("sourceFrequencyUnit", "GHz")] * target["multiplier"]

    def _physics_options(self, raw):
        """bo.physics 一节。旧任务配置里已删除的键（阴极下限、物理开局点、物理名额）会被忽略，老配置还能读。"""
        if self.unit_conflict:
            return {}
        raw = raw if isinstance(raw, dict) else {}
        opts = {}
        wr = raw.get("workingRatio")
        wr = {} if wr is None else wr
        if wr is not False:
            if not isinstance(wr, dict):
                raise ValueError("工作比约束须是一个对象")
            values = {key: number(wr.get(key)) for key in ("rA", "b", "n", "rC")}
            for key, default in (("low", 0.9), ("high", 1.3), ("multiplier", 0.1)):
                values[key] = required_number(default if wr.get(key) is None else wr.get(key), "工作比约束的 " + key)
            if not (0 < values["low"] < values["high"] and 0 < values["multiplier"] <= 1):
                raise ValueError("工作比约束的窗口或乘子无效")
            values["n"] = self._cavity_count(wr.get("n"), "工作比约束")
            for key in ("rA", "b", "rC"):
                if values[key] is not None:
                    self.tube_sources[key] = "配置"
            if values["n"] is not None:
                self.tube_sources.setdefault("cavities", "配置")
            if not ((values["rA"] is None or values["rA"] > 0) and (values["b"] is None or values["b"] > 0)
                    and (values["rC"] is None or values["rC"] > 0)
                    and (values["n"] is None or (values["n"] >= 2 and values["n"] % 2 == 0))):
                raise ValueError("工作比约束的阳极内半径、磁场、阴极半径或腔数无效")
            f0 = number(wr.get("f0"))
            if f0 is None:
                f0 = self.frequency_to_ghz(self.target_centers.get(self.frequency))
            # 默认开。阴极是优化变量时用候选自己的半径；阴极固定的管子上用管型描述读到的半径（rC），两者都没有时不生效
            if f0 is not None and f0 > 0 and self.named("voltage") and wr.get("enabled", True):
                opts["workingRatio"] = {**values, "f0": f0, "throughout": bool(wr.get("throughout", True))}
        quota = raw.get("quota")
        if quota is not None and quota is not False:
            if not isinstance(quota, dict):
                raise ValueError("名额须是一个对象")
            count, every = int(quota.get("count", 5)), int(quota.get("every", 5))
            if count < 1 or every < 1:
                raise ValueError("名额的 count 和 every 须为正")
            opts["quota"] = {"count": count, "every": every, "proposer": "llm"}
        return opts

    def named(self, role):
        """扮演这个物理角色的参数名（优化变量或固定参数）；这根管子上没有这个参数时返回 None。"""
        name = self.roles.get(role)
        return name if isinstance(name, str) and (name in self.names or name in self.fixed) else None

    def variable(self, role):
        """扮演这个物理角色的优化变量的参数名；它不是优化变量时返回 None。"""
        name = self.named(role)
        return name if name in self.names else None

    @property
    def voltage_conflict(self):
        """工作比和起振修复均以正的电压幅值为前提。跨零时不能仅给正半区打折，也不擅自取绝对值。"""
        name = self.named("voltage")
        if name is None:
            return False
        lower = self.fixed[name] if name in self.fixed else self.low[self.names.index(name)]
        return bool(lower <= 0)

    def role_value(self, role):
        """扮演这个物理角色的参数在这根管子上的数（物理单位）：固定参数取它的值，优化变量取基准值；没有这个参数返回 None。
        管型描述没读到时，工作比约束的阳极内半径、磁场和阴极半径按它取（12-21）。"""
        name = self.named(role)
        if name is None:
            return None
        value = self.fixed.get(name)
        if value is None:
            value = self.physical(self.anchor).get(name)
        return float(value) if value is not None else None

    def check_project_units(self, project_path):
        """只在任务启动或预检时查一次。策略构造、历史斜率读取和普通数值计算均不访问工程。"""
        from .tube_describe import read_unit_conflict
        if not self.unit_conflict and project_path and self._unit_check_project != str(project_path):
            self._unit_check_project = str(project_path)
            conflict = read_unit_conflict(project_path, self.config.get("cstPath"),
                                          active_roles={k: self.named(k) for k in ROLE_LABELS})
            if conflict:
                self.disable_tube_physics(conflict)
        return self.unit_conflict

    def disable_tube_physics(self, reason):
        """只改变本次运行的物理模块。保留用户配置、通用选点、频率约束、拉进带与锁频。"""
        self.unit_conflict = str(reason)
        self.physics.pop("workingRatio", None)
        self.physics.pop("quota", None)
        self.quota = None
        self.band["rescue"] = False

    def set_tube_parameters(self, cavities=None, anode_inner_radius=None, magnetic_field=None,
                            anode_inner_radius_variable=None, cathode_radius=None):
        """任务启动后由运行器调用：把管型描述里读到的腔数、阳极内半径、磁场、阴极半径交给要用的模块。
        救活用腔数算手册 σ；工作比约束用阳极内半径、磁场、腔数算阈值（阴极固定的管子上还要阴极半径）。
        配置里显式给了的不覆盖。管型描述哪一样没给（读不出工程结构时什么都不给）：阳极内半径和磁场按“物理角色”对应的参数取
        （role_value：固定参数取它的值，优化变量取基准值），腔数用手填的；tube_sources 记下每个数是从哪来的（12-21）。
        anode_inner_radius_variable：阳极内半径是优化变量时它的参数名（管型描述从几何里读出来的），补进角色对应表。"""
        if self.unit_conflict:
            return
        cavities = number(cavities)
        cavities = int(cavities) if cavities is not None and cavities.is_integer() else None
        wr = self.physics.get("workingRatio")
        if cavities is not None and cavities >= 2 and cavities % 2 == 0:
            if self.band["cavities"] is None or (wr is not None and wr.get("n") is None):
                self.tube_sources.setdefault("cavities", "管型描述")
            if self.band["cavities"] is None:
                self.band["cavities"] = cavities
            if wr is not None and wr.get("n") is None:
                wr["n"] = cavities
        if ("anode_inner_radius" not in self.explicit_roles
                and isinstance(anode_inner_radius_variable, str) and anode_inner_radius_variable in self.names
                and not any(self.named(role) == anode_inner_radius_variable for role in self.explicit_roles)):
            # 工程几何识别高于旧模板默认名，低于用户指定角色。
            for role in DEFAULT_ROLES:
                if self.named(role) == anode_inner_radius_variable:
                    self.roles[role] = None
            self.roles["anode_inner_radius"] = anode_inner_radius_variable
        if wr is not None:
            for key, value in (("rA", anode_inner_radius), ("b", magnetic_field), ("rC", cathode_radius)):
                if wr.get(key) is None and value:
                    wr[key] = float(value)
                    self.tube_sources[key] = "管型描述"
            # 管型描述没给的阳极内半径、磁场按角色表补。阴极半径不补：角色对应到了参数，变量取候选自己的值、
            # 固定参数取它的值，都用不着这个数；没对应到参数，角色表也帮不上
            for key in ("rA", "b"):
                if wr.get(key) is None:
                    value = self.role_value(TUBE_VALUES[key][1])
                    if value:
                        wr[key] = value
                        self.tube_sources[key] = "角色表"

    def uses_tube_physics(self):
        """即使参数全部由用户手填，启用这些模块时仍需核对工程几何和场定义。"""
        return self.band["rescue"] or self.physics.get("workingRatio") is not None

    def needs_tube_parameters(self):
        """有模块在等管型描述里的管子参数：救活等腔数，工作比约束等阳极内半径、磁场、腔数（阴极固定时还要阴极半径）。"""
        return not ratio_conflict(self) and ((self.band["rescue"] and self.band["cavities"] is None) or (
            self.physics.get("workingRatio") is not None and not self._tube_inputs_ready()))

    def _tube_inputs_ready(self):
        """工作比约束要的管子参数（阳极内半径、磁场、腔数、阴极半径）都齐了。"""
        wr = self.physics.get("workingRatio")
        return wr is not None and not ratio_conflict(self) and self.named("voltage") is not None and all(wr[k] is not None for k in ("rA", "b", "n")) and bool(
            self.named("cathode_radius") or wr["rC"] is not None)

    def _tube_missing(self):
        """工作比约束还缺的管子参数，每一样带上缺的原因（12-21：原来笼统写“没读到”，角色已经对应到参数时听着像没认出）。"""
        wr = self.physics["workingRatio"]
        missing = []
        if self.named("voltage") is None:
            missing.append("电压：没对应到参数")
        for key, label, role in (("rA", TUBE_VALUES["rA"][0], "anode_inner_radius"), ("b", TUBE_VALUES["b"][0], "magnetic_field"),
                                 ("n", "腔数", None), ("rC", TUBE_VALUES["rC"][0], "cathode_radius")):
            if wr.get(key) is not None:
                continue
            if key == "n":
                missing.append("腔数：没填，管型描述也没读到")
            elif key == "rC":
                if self.named(role) is None:                    # 阴极对应到了参数就不用这个数：变量取候选自己的，固定参数取它的值
                    missing.append("阴极半径：没对应到参数")
            elif self.named(role) is None:
                missing.append(f"{label}：没对应到参数，管型描述也没读到")
            else:
                missing.append(f"{label}：对应到了参数，数值还没取到")
        return missing

    def idle_modules(self):
        """配置里开着、这次却用不上的功能和原因（12-07：任务启动时提醒用）。引擎里本来就是静默跳过，这里只把它们说出来，不改任何状态。
        没有频率带时进带、锁频、锚定都不参与；没认出电压时工作比约束不建；管子参数凑不齐时救活、工作比约束不工作。"""
        def wanted(raw):
            return raw is not False and (not isinstance(raw, dict) or raw.get("enabled", True))

        options = self.config["algo"].get("bo") or {}
        notes = []
        if len(self.frequencies) > 1 and not options.get("frequencyMetric"):
            notes.append(f"存在多个定频目标，进带、锁频和工作比默认使用第一项「{self.frequency}」，其余仍参与约束")
        if self.frequency is None:
            names = [name for name, raw in (("模块 1", options.get("band")), ("模块 2", options.get("lock"))) if wanted(raw)]
            anchor = options.get("anchor")
            if self.anchor_radius is None and isinstance(anchor, dict) and anchor.get("radius") is not None:
                names.append("锚定预测")
            if names:
                notes.append("、".join(names) + "（没有定值模式的频率目标）")
        wr_cfg = (options.get("physics") or {}).get("workingRatio")
        if self.unit_conflict:
            notes.append(f"工作比约束、起振修复和大模型物理建议（{self.unit_conflict}，保留通用 BO 选点与目标约束）")
            return notes
        if wanted(wr_cfg) and self.physics.get("workingRatio") is None:
            notes.append("工作比约束（" + ("没有定值模式的频率目标" if self.frequency is None else "没认出哪个变量是电压") + "）")
        if self.uses_tube_physics() and ratio_conflict(self):
            reasons = "；".join(label for key, label in TUBE_CONFLICTS.items() if getattr(self, key, False))
            modules = [name for name, active in (("起振修复", self.band["rescue"]),
                                                 ("工作比约束", self.physics.get("workingRatio"))) if active]
            notes.append("、".join(modules) + f"（{reasons}，保留通用 BO 选点与目标约束）")
            return notes
        if self.band["rescue"] and (not self._rescue_ready() or self.band["cavities"] is None):
            missing = []
            if not all(self.variable(role) is not None for role in ("cathode_radius", "voltage")):
                missing.append("阴极半径和电压要都是优化变量")
            missing += [f"{TUBE_VALUES[key][0]}：没对应到参数" for key in ("rA", "b")
                        if self.named(TUBE_VALUES[key][1]) is None]
            if self.band["cavities"] is None:
                missing.append("腔数：没填，管型描述也没读到")
            notes.append("起振修复（" + "；".join(missing) + "）")
        wr = self.physics.get("workingRatio")
        if wr is not None and not self._tube_inputs_ready():
            notes.append("工作比约束（" + "；".join(self._tube_missing()) + "）")
        return notes

    def bh_inputs(self):
        """Buneman-Hartree 阈值公式的输入（运行中的提示词逐点算工作比用）：阳极内半径 r_a、阳极内半径是优化变量时的
        变量名 r_a_var、腔数 n、磁场 b（磁场是优化变量时逐点用自己的值，这里的只是兜底）、阴极固定时的半径 r_c。"""
        wr = self.physics.get("workingRatio") or {}
        return {"r_a": wr.get("rA"), "r_a_var": self.variable("anode_inner_radius"), "r_c": wr.get("rC"),
                "n": wr.get("n"), "b": wr.get("b")}

    def working_ratio_at(self, x):
        """候选点的工作比：电压 ÷ π 模 Buneman-Hartree 阈值，阈值按目标中心频率算；
        阳极内半径、阴极半径、磁场是优化变量（或固定参数）时用候选自己的值，否则用管型描述读到的值。
        工作比约束未启用或管子参数还没就绪时返回 None。"""
        if not self._tube_inputs_ready():
            return None
        from .tube_describe import valid_v_bh
        wr = self.physics["workingRatio"]
        physical = self.physical(x)
        anode, cathode, field = (self.roles["anode_inner_radius"], self.roles["cathode_radius"],
                                 self.roles["magnetic_field"])
        r_a = physical.get(anode, wr["rA"])
        r_c = physical.get(cathode, wr["rC"])
        b = physical.get(field, wr["b"])
        voltage = physical[self.roles["voltage"]]
        if not r_a or not r_c or not b or voltage <= 0:
            return None
        threshold = valid_v_bh(wr["f0"], r_a, r_c, b, wr["n"] // 2)
        return voltage / 1e3 / threshold if threshold else None

    def _rescue_ready(self):
        """救活要改阴极半径和电压——这两个必须是优化变量（固定参数改不了）；还要用阳极内半径和磁场，优化变量或固定参数
        都行。这根管子上缺哪个就不救。角色对应表在任务启动时还会由管型描述补全，所以用到的时候再判，不在构造时判。"""
        return not ratio_conflict(self) and all(self.variable(role) is not None for role in ("cathode_radius", "voltage")) and all(
            self.named(role) is not None for role in ("anode_inner_radius", "magnetic_field"))

    @property
    def initial(self):
        if self._initial is None:
            self._initial = self._initial_points()
        return self._initial

    @property
    def opening_count(self):
        # 首次读回时还未恢复开局建议的顺序，先用冻结的预算，避免提前生成另一份点表。
        saved = ((self.reuse_report or {}).get("budget") or {}).get("opening")
        if self._initial is None and type(saved) is int and saved > 0:
            return saved
        return len(self.initial)

    @property
    def max_calls(self):
        if self._max_calls is None:
            self._max_calls = (len(self.reuse_points) + self.opening_count
                               + self.search_calls + self.confirm_calls + self.prior_confirmations)
        return self._max_calls

    @property
    def total_solves(self):
        return self.max_calls + self.magic_calls + self.prior_magic_calls

    def _reuse_options(self, raw):
        """bo.reuse：同一工程改了目标之后复用历史观测。不开、不配都是原启动行为（见 task_reuse.plan）。

        enabled 默认开（找不到可用数据时也不改启动行为）；verify 是要新增的真实仿真点数，默认 0——
        只读重判不占预算，复验才占。"""
        if raw is None:
            return {"enabled": True, "verify": 0}
        if not isinstance(raw, dict):
            raise ValueError("历史复用须是一个对象")
        unknown = sorted(set(raw) - {"enabled", "verify"})
        if unknown:
            raise ValueError("历史复用的未知设置：" + "、".join(unknown))
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("历史复用的开关须为布尔值")
        verify = raw.get("verify", 0) if enabled else 0
        if type(verify) is not int or not 0 <= verify <= 12:
            raise ValueError("历史复验点数必须为 0 到 12 的整数")
        return {"enabled": enabled, "verify": verify}

    def adopt_reuse(self, report):
        """把重判结论交给策略对象：候选点进逐模型准入与拟合，复验点排进本次开局之前。

        复验点与开局点表里的设计重了就不再复验（同一个设计不重测），固定精度时域里放不下也少复验几个；
        少掉的数量记进 reuse_report，界面和日志照实说。返回真正会跑的复验点。"""
        from .task_reuse import REUSE_LABEL, observations      # 循环引用：task_reuse 在模块级读 bo_cold
        report = report if isinstance(report, dict) else {}
        self.reuse_rows = observations(report)
        frozen = report.get("frozen") is True
        taken = set() if frozen else {self._point_key(item["x"]) for item in self.initial}
        points, selected = [], []
        dropped = list(report.get("dropped") or []) if frozen else []
        available = (prod(int(n) + 1 for n in self.grid_steps) - len(self.initial) - self.search_calls
                     if not frozen and self.grid_steps is not None else None)
        for item in report.get("verify") or []:
            x = self._snap(np.asarray(item["x"], dtype=float))
            duplicate = self._point_key(x) in taken
            if not frozen and (duplicate or (available is not None and len(points) >= available)):
                dropped.append({"source": item.get("source"), "source_index": item.get("source_index"),
                                "cause": "opening_or_repeat" if duplicate else "grid"})
                continue
            taken.add(self._point_key(x))
            selected.append({**item, "x": x.tolist()})
            points.append(self._point(x, "reuse", REUSE_LABEL, origin="reuse", source=item.get("source"),
                                      source_index=item.get("source_index"), previous=item.get("previous")))
        budget = report.get("budget") if isinstance(report.get("budget"), dict) else {}
        ids = {(item.get("source"), item.get("source_index")) for item in selected}
        candidates = [{**item, "reverify": (item.get("source"), item.get("source_index")) in ids}
                      for item in report.get("candidates") or []]
        self._max_calls = None
        self.reuse_points = points
        self.reuse_report = report
        self.reuse_report = {**report, "verify_dropped": len(dropped), "dropped": dropped,
                             "frozen": True, "verify": selected, "candidates": candidates,
                             "budget": {**budget, "verify_used": len(points), "opening": self.opening_count,
                                        "search": self.search_calls, "confirm": self.confirm_calls,
                                        "prior_confirmations": self.prior_confirmations,
                                        "total": self.max_calls, "magic": self.magic_calls,
                                        "total_solves": self.total_solves}}
        return points

    def reuse_evaluated(self, state):
        """无结果的新工程先核实基准，旧流程仍将复验排在基准前。"""
        rows = (state or {}).get("records") or []
        start = 0
        if self.config.get("bo_verify_baseline"):
            while start < len(rows) and rows[start].get("phase") == "baseline":
                start += 1
        done = start
        while done < len(rows) and rows[done].get("origin") == "reuse":
            done += 1
        return done - start

    def own_records(self, state):
        """本次运行自己评估的记录（不含历史复验点）。"""
        rows = (state or {}).get("records") or []
        n = self.reuse_evaluated(state)
        if n and rows[0].get("phase") == "baseline":
            return [row for row in rows if row.get("origin") != "reuse"]
        return rows[n:]

    def rebuild_initial(self):
        """按当前的 warm_points 重建初始点表并重算预算，返回 (重建前的点数, 重建后的点数)。
        给“基准点先仿真、之后再请 LLM 给建议点”的流程用：第 1 个点（基准）已经评估过，重建后它仍在第 1 位；
        默认建议点从第 2 位起，warm_last 时建议点占最后几个槽位、它前面的点原地不动（那时已经评估到建议点槽位了）；
        没有建议点时就是纯铺开开局。"""
        before = len(self.initial)
        self._initial, self._max_calls = None, None
        return before, len(self.initial)

    def validate_grid_budget(self):
        """固定精度时，开局和搜索需要不同坐标。复核与历史复验允许复算、也各自占坐标。"""
        if self.grid_steps is not None:
            capacity = prod(int(n) + 1 for n in self.grid_steps)
            needed = len(self.reuse_points) + self.opening_count + self.search_calls
            if capacity < needed:
                raise ValueError(f"当前精度最多有 {capacity} 个不同参数组合，开局和搜索需要 {needed} 个。"
                                 "请关闭固定小数精度、扩大范围或减少选点次数")

    def _parameter_grid(self, baseline):
        self.grid_scale = 10 ** self.parameter_decimals

        def ticks(values, rounding):
            return np.array([float((Decimal(str(value)) * self.grid_scale).to_integral_value(rounding=rounding))
                             for value in values])

        lower = ticks(self.low, ROUND_CEILING)
        upper = ticks(self.high, ROUND_FLOOR)
        if np.any(np.maximum(np.abs(lower), np.abs(upper)) >= 2**52):
            raise ValueError("参数范围过大，无法应用指定小数精度")
        if np.any(upper <= lower):
            raise ValueError("按指定小数精度取整后，优化变量范围须包含至少两个可用值")
        self.grid_offset = lower
        self.grid_steps = upper - lower
        self.low, self.high = lower / self.grid_scale, upper / self.grid_scale
        return np.clip(ticks(baseline, ROUND_HALF_UP), lower, upper) / self.grid_scale

    def _snap(self, x):
        if self.grid_steps is None:
            return x
        return np.rint(self.grid_steps * x) / self.grid_steps

    def _point_key(self, x):
        if self.grid_steps is None:
            return tuple(np.round(x, 10))
        return tuple(np.rint(self.grid_steps * x))

    def _setup_slot(self, baseline):
        if self.slot_end not in self.names or self.slot_start not in self.fixed:
            raise ValueError(f"保持耦合缝中心时须优化 {self.slot_end}，并将 {self.slot_start} 设为固定参数")
        index = self.names.index(self.slot_end)
        self.slot_sum = centered_slot_sum(self.fixed[self.slot_start], baseline[index], self.parameter_decimals)
        lower, upper = self.low[index], self.high[index]
        height = self.fixed.get(self.slot_height)
        if self.slot_height in self.names:
            height = self.low[self.names.index(self.slot_height)]
        if lower <= self.slot_sum / 2 or upper > self.slot_sum or (
            height is not None and upper > height
        ):
            raise ValueError(f"{self.slot_end} 范围须保证缝长为正、{self.slot_start} ≥ 0 且 {self.slot_end} 不超过阳极高度")

    def physical(self, x):
        values = self.low + self.width * x
        if self.grid_steps is not None:
            values = (self.grid_offset + np.rint(self.grid_steps * x)) / self.grid_scale
        parameters = {**self.fixed, **dict(zip(self.names, values.tolist()))}
        if self.centered_slot:
            slot_start = self.slot_sum - parameters[self.slot_end]
            if self.parameter_decimals is not None:
                slot_start = round(float(slot_start), self.parameter_decimals)
            parameters[self.slot_start] = slot_start
        return parameters

    def _limits(self):
        limits = {}

        def add(key, parent, low=None, high=None, required=False):
            bound = limits.setdefault(key, Limit(key, parent))
            if low is not None:
                bound.low = max(bound.low, required_number(low, key + "下限"))
            if high is not None:
                bound.high = min(bound.high, required_number(high, key + "上限"))
            bound.required_for_objective |= required
            if bound.low >= bound.high:
                raise ValueError(f"{key}约束范围须有正宽度")

        for t in self.config.get("targetsList") or []:
            name = t["name"]
            if t.get("mode") == "display_only":
                continue
            bounds = t.get("constraints") or {}
            if not isinstance(bounds, dict) or not isinstance(bounds.get("enable", False), bool):
                raise ValueError(f"{name} 的约束配置无效")
            if name not in self.targets:
                if t.get("mode") == "target" or bounds.get("enable"):
                    raise ValueError(f"约束指标 {name} 缺少 CST 结果路径")
                continue
            if t.get("mode") == "target":
                center = required_number(t.get("target_val"), name + "目标值")
                if t.get("extractMethod") in FREQUENCY_METHODS and center <= 0:
                    raise ValueError(f"{name} 的目标频率须大于零")
                tol = required_number(t.get("tolerance"), name + "容差")
                if tol <= 0:
                    raise ValueError(f"{name} 的 BO 目标容差须大于零")
                hard_tolerance = bounds.get("max_diff") if bounds.get("enable") else None
                if hard_tolerance is not None:
                    hard_tolerance = required_number(hard_tolerance, name + "最大偏离容差")
                    if hard_tolerance <= 0:
                        raise ValueError(f"{name} 的最大偏离容差须大于零")
                    tol = min(tol, hard_tolerance)
                # 先按用户输入的小数计算闭区间，避免 5.8 + 0.1 被舍入到 5.9 以下。
                midpoint, width = Decimal(str(center)), Decimal(str(tol))
                add(name, name, low=float(midpoint - width), high=float(midpoint + width))
            if bounds.get("enable"):
                if bounds.get("min") is not None or bounds.get("max") is not None:
                    add(name, name, bounds.get("min"), bounds.get("max"))
                if bounds.get("max_fluc") is not None:
                    if t.get("extractMethod", "time_mean") != "time_mean":
                        raise ValueError(f"{name} 的波动约束需要稳态均值提取规则")
                    if bounds.get("fluc_type", "relative") not in {"absolute", "relative"}:
                        raise ValueError(f"{name} 的波动类型无效")
                    absolute = bounds.get("fluc_type") == "absolute"
                    key = name + ("_fluc_abs" if absolute else "_fluc_rel")
                    maximum = required_number(bounds["max_fluc"], name + "波动上限")
                    if maximum < 0:
                        raise ValueError(f"{name} 的波动上限不能为负")
                    add(key, name, high=maximum if absolute else maximum / 100, required=True)
                if bounds.get("max_side_ratio") is not None:
                    if t.get("extractMethod") not in FREQUENCY_METHODS or t.get("mode") != "target":
                        raise ValueError(f"{name} 的杂模比约束需要频谱和目标频率")
                    maximum = required_number(bounds["max_side_ratio"], name + "杂模比上限")
                    if maximum < 0:
                        raise ValueError(f"{name} 的杂模比上限不能为负")
                    add(name + "_side_ratio", name, high=maximum / 100)
                    self.targets[name]["constraints"] = {**bounds, "max_diff": bounds.get("max_diff") or tol}
            if t.get("extractMethod") == "freq_point" and t.get("require_extremum"):
                add(name + "_is_extremum", name, low=1.0)
        return list(limits.values())

    def metric(self, raw, key, parent=None):
        parent = parent or key
        base = number(raw.get(parent))
        if base is None or (self.targets[parent].get("extractMethod") in FREQUENCY_METHODS and base <= 0):
            return None
        return number(raw.get(key))

    def assess(self, raw, status=None):
        if status in {"interrupted", "solve_error", "unavailable"}:
            return {"status": status, "objective": None, "feasible": False,
                    "constraints": {b.metric: None for b in self.limits}}
        measured = {b.metric: None if "error" in raw else self.metric(raw, b.metric, b.parent) for b in self.limits}
        known = [b for b in self.limits if measured[b.metric] is not None]
        objective = None if "error" in raw else self.metric(raw, self.objective)
        carrier_detected = self.frequency is None or self.metric(raw, self.frequency) is not None
        usable = objective is not None and carrier_detected and all(
            measured[b.metric] is not None and b.violation(measured[b.metric]) == 0
            for b in self.limits if b.required_for_objective
        )
        feasible = usable and len(known) == len(self.limits) and all(
            b.violation(measured[b.metric]) == 0 for b in known
        )
        if status is None:
            if "error" in raw:
                status = "solve_error"
            elif feasible:
                status = "feasible"
            elif any(b.violation(measured[b.metric]) > 0 for b in known):
                status = "infeasible"
            else:
                status = "unavailable"
        return {"status": status, "objective": objective if usable else None,
                "feasible": feasible, "constraints": measured}

    # ==================== 逐模型准入与逐点预测 ====================
    # 一次运行会拟合哪几个代理模型、每个模型收哪些点、在某个点上预测多少，都从这里出。
    # 选点审计（_search / forced_point）、任务遥测（task_bo）和离线回放共用这一份口径。

    def model_plan(self):
        """这次运行会拟合哪几个代理模型：谁用哪个指标、什么方向、什么单位、可信度看时域均值还是谱峰。

        全部由配置说话：主目标取 mode 为 maximize/minimize 且被指定为 objective 的那一项，
        约束取每条 Limit，辅助模型是频率读数的重采样模型（锁频投影、拉进带、锚定预测共用）。
        不假设功率总是目标、频率总是约束——反过来也成立。"""
        if self._model_plan is not None:
            return self._model_plan
        plan = [self._plan_entry("objective", self.objective, direction="maximize" if self.sign > 0 else "minimize",
                                 sign=self.sign, used_by=["选点打分（期望改进）"])]
        for bound in self.limits:
            direction = ("interval" if isfinite(bound.low) and isfinite(bound.high)
                         else "upper" if isfinite(bound.high) else "lower")
            plan.append(self._plan_entry("constraint", bound.metric, direction=direction,
                                         used_by=["约束打分（可行概率）"]))
        if self.frequency is not None:
            key = f"auxiliary:{self.frequency}"
            if key not in {entry["key"] for entry in plan}:
                plan.append(self._plan_entry("auxiliary", self.frequency, direction="gradient",
                                             used_by=self.frequency_used_by()))
        self._model_plan = plan
        return plan

    def frequency_used_by(self):
        """频率读数还给哪些模块用（拉进带、锁频投影、锚定预测、重采样的频率梯度）。"""
        used = ["频率梯度（重采样）"]
        if self.lock_margin is not None:
            used.append("锁频投影")
        if self.band["pullIn"]:
            used.append("拉进带")
        if self.anchor_radius is not None:
            used.append("锚定预测")
        return used

    def _plan_entry(self, kind, metric, *, direction, sign=0, used_by):
        target = self.targets.get(metric) or {}
        parent = self._parents.get(metric, metric)
        owner = self.targets.get(parent) or {}
        declared = metric == parent and isinstance(owner.get("quantity"), str)
        unit, note = (owner.get("outputUnit") if declared else None), None
        if metric != parent:
            # 派生量：波动绝对值与读数同单位，相对波动、杂模比和是否极值点无量纲
            if metric.endswith("_fluc_abs"):
                unit, note = owner.get("outputUnit"), "绝对波动，与主读数同单位"
            elif metric.endswith("_fluc_rel"):
                note = "无量纲（相对摆幅）"
            elif metric.endswith("_side_ratio"):
                note = "无量纲（带外峰与主峰的幅度比）"
            elif metric.endswith("_is_extremum"):
                note = "取值 0 / 1"
        extract = owner.get("extractMethod", "time_mean")
        bound = next((item for item in self.limits if item.metric == metric), None)
        return {
            "key": f"{kind}:{metric}", "kind": kind, "role": MODEL_KIND_LABELS[kind],
            "metric": metric, "parent": parent, "target": parent if parent in self.targets else None,
            "direction": direction, "sign": sign, "quantity": owner.get("quantity"),
            "unit": unit, "unit_declared": bool(declared and unit), "unit_note": note,
            "extract": extract, "used_by": list(used_by),
            # 双侧限值才是「落进区间」：单侧限值没有区间可言
            "band": (bound.low, bound.high) if bound is not None and isfinite(bound.low)
            and isfinite(bound.high) else None,
            # 谱峰类读数看峰是不是载频，均值类读数看均值可不可信
            "reliability": "peak" if metric.endswith("_side_ratio") or extract in FREQUENCY_METHODS else "mean",
        }

    def _bound_of(self, entry):
        """这个模型对应的约束（主目标模型没有；一条约束的指标就是它自己的 Limit）。"""
        if entry["kind"] == "objective":
            return None
        return next((bound for bound in self.limits if bound.metric == entry["metric"]), None)

    def _row_value(self, entry, record):
        """这个模型在这个点上用的读数（原量纲）。手写的记录缺 constraints 时按缺失处理。"""
        if entry["kind"] == "objective":
            return record.get("objective")
        return (record.get("constraints") or {}).get(entry["metric"])

    def _signal_of(self, record, metric):
        """这个点这条读数的信号诊断。派生指标（波动、杂模比）用它主读数的那一份。"""
        metrics = record.get("metrics") or {}
        report = metrics.get(metric + SIGNAL_SUFFIX)
        if isinstance(report, dict):
            return report
        parent = self._parents.get(metric, metric)
        if parent != metric:
            report = metrics.get(parent + SIGNAL_SUFFIX)
            if isinstance(report, dict):
                return report
        return None

    def _objective_gap(self, record):
        """主目标读数为空的原因：载频没检出，或参与主目标判据的约束没读过、超限。"""
        measured = record.get("constraints") or {}
        gaps = []
        if self.frequency is not None and measured.get(self.frequency) is None:
            gaps.append(f"{metric_label(self.frequency)} 未检出")
        for bound in self.limits:
            if not bound.required_for_objective:
                continue
            value = measured.get(bound.metric)
            if value is None:
                gaps.append(f"{metric_label(bound.metric)} 没有读数")
            elif bound.violation(value) > 0:
                gaps.append(f"{metric_label(bound.metric)} 超限")
        return "主目标判据未过：" + "；".join(gaps) if gaps else None

    def _signal_verdict(self, entry, record):
        """(排除原因, 提醒)。没有诊断记录时两者都是 None：旧记录按保守口径入模。"""
        report = self._signal_of(record, entry["metric"])
        if not isinstance(report, dict):
            return None, None
        kind = report.get("kind")
        peaks, drift, window = report.get("peaks") or {}, report.get("drift") or {}, report.get("window") or {}
        if entry["reliability"] == "peak" and peaks.get("main") is None and peaks.get("reason"):
            return "unreliable", peaks["reason"]
        if kind == "unknown":
            return None, "信号诊断判不出来（资料不足），按保守口径入模"
        reasons = []
        if entry["reliability"] == "peak":
            if kind in ("flat", "monotone"):
                reasons.append(f"{KIND_LABELS.get(kind, kind)}，主峰不是载频")
            if kind == "weak":
                snr = number(report.get("snr"))
                reasons.append(f"主峰幅度只有频谱中位幅度的 {snr:.1f} 倍（阈值 {WEAK_SNR:g} 倍），峰位不可靠"
                               if snr is not None else "主峰幅度贴着记录自身的抖动，峰位不可靠")
            if peaks.get("masked"):
                reasons.append("主峰在带外、带内另有峰，读到的峰可能不是载频")
            if peaks.get("ambiguous"):
                reasons.append("两个峰的幅度接近，分不出主峰")
            if kind == "anomalous_peak" and not reasons:
                reasons.append("信号诊断记录了异常主峰")
            if reasons:
                return "unreliable", "；".join(reasons)
            # 带外峰是真实竞争模：不是假峰，频率响应面仍按它使用
            return None, ("主峰在带外但是真实竞争模，频率响应面仍按它使用"
                          if peaks.get("out_of_band_valid") else None)
        if drift.get("verdict") == "unstable":
            return "unreliable", "后段摆幅翻倍，均值被后段拉偏"
        if kind == "weak":
            snr = number(report.get("snr"))
            ratio = f"（主峰为频谱中位幅度的 {snr:.1f} 倍）" if snr is not None else ""
            return None, "周期成分较弱" + ratio + "，均值和波动按各自读数与约束判断"
        # 分块估算的起振时刻只供查看，不能推翻用户指定的统计起点。
        if kind == "monotone":
            return None, "整段曲线方向反转较少，请核对统计起点与波形"
        if window.get("covers") is False:
            return None, window.get("reason") or "请核对统计起点是否合适"
        return None, None

    def _admission_rows(self, records, keys=None, *, include_history=True):
        """每个模型的准入过程：入模的记录与读数、每个被排除的点为什么、复测和提醒。

        keys 给了就只算那几个模型（选点路径上只要频率模型时用）。返回 {模型键: {plan, report, rows}}。
        排在前面的历史复用观测（reuse_rows，点号带 H 前缀）也算进来：它们是按当前口径重判过的原始读数。"""
        inherited = (self.reuse_rows or []) if include_history else []
        records = [*inherited, *records] if inherited else records
        # 保留旧报告的 H 点号。同号来自多个任务时才在标签中追加来源。
        origins = {}
        for record in inherited:
            origins.setdefault(record.get("index"), set()).add(record.get("source"))
        wanted = set(keys) if keys is not None else None
        out = {}
        for entry in self.model_plan():
            if wanted is not None and entry["key"] not in wanted:
                continue
            report = {**{field: entry.get(field) for field in
                         ("key", "kind", "role", "metric", "parent", "target", "direction", "unit",
                          "unit_note", "unit_declared", "quantity", "extract", "reliability", "used_by",
                          "band")},
                      "values": [], "training": [], "sources": [], "excluded": [], "duplicates": [],
                      "replicates": 0, "unreported": [], "notes": [], "count": 0, "total": len(records),
                      "available": False, "reason": None, "scale": None,
                      "slope_ready": False, "slope_reason": None}
            seen, rows = {}, []
            for record in records:
                index = record.get("index")
                source = {}
                if record.get("source") is not None and record.get("source_index") is not None:
                    source = {"source": record["source"], "source_index": record["source_index"]}
                    if len(origins.get(index, ())) > 1:
                        index = f"{index}@{record['source']}"
                    report["sources"].append({"index": index, **source})
                value = self._row_value(entry, record)
                verdict = None
                if record.get("error") or record.get("status") in ("solve_error", "interrupted"):
                    # 这一次尝试没有跑完：读数是空的，原因在求解本身
                    verdict = ("status", MODEL_STATUS_CAUSES.get(record.get("status"), "求解失败"))
                elif value is None:
                    gap = self._objective_gap(record) if entry["kind"] == "objective" else None
                    verdict = (("not_usable", gap) if gap
                               else ("missing", f"{metric_label(entry['metric'])} 没有读数"))
                else:
                    verdict = self._signal_verdict(entry, record)
                cause, reason = verdict if verdict else (None, None)
                if cause is not None:
                    report["excluded"].append({"index": index, "cause": cause, "reason": reason, **source})
                    continue
                rows.append(record)
                report["training"].append(index)
                report["values"].append([index, value])
                if self._signal_of(record, entry["metric"]) is None:
                    report["unreported"].append(index)
                key = self._point_key(record["x"])
                if key in seen:
                    report["duplicates"].append({"index": index, "of": seen[key]})
                    report["replicates"] += 1
                    report["notes"].append({"index": index,
                                            "reason": f"第 {seen[key]} 点是同一设计的复测，入模后按复测估噪声"})
                seen[key] = index
                if reason:
                    report["notes"].append({"index": index, "reason": reason})
            report["count"] = len(report["training"])
            report["available"] = bool(rows)
            report["reason"] = None if rows else self._admission_reason(report)
            distinct = len({self._point_key(record["x"]) for record in rows})
            report["slope_ready"] = report["count"] >= MIN_SLOPE_SAMPLES and distinct >= MIN_SLOPE_SAMPLES
            report["slope_reason"] = None if report["slope_ready"] else (
                f"入模 {report['count']} 点、{distinct} 个不同坐标，少于 {MIN_SLOPE_SAMPLES} 个，估不出局部斜率")
            if report["count"] >= 2:
                values = [value for _, value in report["values"]]
                try:
                    _, offset, spread = _standardize(np.asarray(values, dtype=float), self._flat_scale(entry, values))
                except ValueError:
                    offset = spread = None
                report["scale"] = ({"offset": offset, "spread": spread,
                                    "standardized": bool(spread)} if offset is not None else None)
            out[entry["key"]] = {"plan": entry, "report": report, "rows": rows}
        return out

    @staticmethod
    def _admission_reason(report):
        """一个点都没准入时，把排除原因按类别数出来。"""
        counts = {}
        for item in report["excluded"]:
            counts[item["cause"]] = counts.get(item["cause"], 0) + 1
        if not counts:
            return "还没有任何已评估的记录"
        return "没有点满足准入：" + "、".join(
            f"{MODEL_CAUSE_LABELS.get(cause, cause)} {count}" for cause, count in counts.items())

    def admission(self, records):
        """每个模型在给定记录上的准入结论（完整报告，可序列化）。

        count 是实际训练样本数，total 是参与判定的点数；excluded 逐点写清为什么没收，
        notes 是收了但要提醒的（带外竞争模、判不出来、同一设计的复测），unreported 是没有
        信号诊断的点（旧记录），scale 是标准化实际用的偏移与幅度。"""
        return [item["report"] for item in self._admission_rows(records).values()]

    def _fit_entry(self, entry, rows):
        """按准入结论拟合一个模型，返回 (模型, 训练读数)。约束模型沿用原有的尺度兜底：
        双侧限值用区间宽度，单侧限值借限值自身或典型读数，主目标模型不传 flat_scale。"""
        values = [self._row_value(entry, record) for record in rows]
        scale = self._flat_scale(entry, values)
        return gp([record["x"] for record in rows], values, flat_scale=scale, alpha=self.gp_alpha), values

    def _flat_scale(self, entry, values):
        bound = self._bound_of(entry)
        scale = None
        if bound is not None:
            scale = bound.scale(values) if isfinite(bound.low) and isfinite(bound.high) else (
                max(abs(values[0]), *(abs(v) for v in (bound.low, bound.high) if isfinite(v))) or 1.0)
        return scale

    def _ledger_item(self, entry, report, fit, index, *, skip=None, raw_frequency=None, anchored=None):
        """一个模型在一个点上的准入与预测记录。fit = (模型, 各候选点的均值, 各候选点的标准差)；
        skip 是这一步没拟合的原因（例如杂模比本步不参与排序）。选点审计与 predict_point 共用。"""
        item = {field: report.get(field) for field in LEDGER_FIELDS}
        model = fit[0] if fit else None
        item["predicted"] = number(fit[1][index]) if fit else None
        item["sd"] = number(fit[2][index]) if fit else None
        if entry["kind"] != "objective" and entry["metric"] == self.frequency:
            item["raw_predicted"] = number(raw_frequency[index]) if raw_frequency is not None else None
            item["anchored"] = anchored is not None and index in anchored
        bound = self._bound_of(entry)
        if fit and bound is not None and entry["kind"] != "objective":
            sd = max(float(fit[2][index]), np.finfo(float).tiny)
            item["probability"] = number(float(np.exp(log_interval_probability(
                np.array([fit[1][index]]), np.array([sd]), bound.low, bound.high)[0])))
        else:
            item["probability"] = None
        item["noise_source"] = model.noise_source_ if model is not None else None
        item["alpha"] = number(model.alpha) if model is not None else None
        item["reason"] = skip or (report.get("reason") if model is None else None)
        return item

    def predict_point(self, records, x, *, with_slope=False):
        """用给定记录（该点被评估之前的那些，不含它自己的观测）拟合每个模型并预测。

        每一项都带预测对象（指标、方向、单位）、实际训练样本数、排除原因、原量纲的预测值与
        不确定度；拟合不了时 predicted 是 None 并写明原因。with_slope 时另给频率辅助模型在各
        变量上的重采样中位梯度与方向稳定度（归一化坐标：变量走完全量程频率变多少）。"""
        admitted = self._admission_rows(records)
        point = np.clip(np.asarray(x, dtype=float).reshape(1, -1), 0.0, 1.0)
        out = []
        frequency_fit = raw_frequency = anchored = None
        models = []
        for entry in self.model_plan():
            item = admitted[entry["key"]]
            fit = None
            is_frequency = entry["kind"] != "objective" and entry["metric"] == self.frequency
            if is_frequency and frequency_fit is not None:
                fit = frequency_fit
            elif item["rows"]:
                model, _ = self._fit_entry(entry, item["rows"])
                mu, sd = model.predict(point, return_std=True)
                if is_frequency:
                    raw_frequency = mu
                    mu, models, anchored = self._frequency_mean(
                        records, item["rows"], model, point, mu, models, with_slope=with_slope)
                    frequency_fit = (model, mu, sd)
                fit = (model, mu, sd)
            row = self._ledger_item(entry, item["report"], fit, 0, raw_frequency=raw_frequency, anchored=anchored)
            if with_slope and entry["kind"] == "auxiliary" and models:
                slope, stable = self._slope_at(models, point[0])
                row["slopes"] = {name: float(slope[i]) for i, name in enumerate(self.names)}
                row["stability"] = {name: float(stable[i]) for i, name in enumerate(self.names)}
            out.append(row)
        return out

    @staticmethod
    def _point(x, phase, label, **metadata):
        return {"x": np.asarray(x).tolist(), "phase": phase, "label": label, **metadata}

    def _initial_points(self):
        """混合开局：基准点 1 个、铺开点（拉丁超立方，占建议点槽位的换成 LLM 的开局建议点）、基准点附近的联合扰动
        （jointPerturbation 关了就不加，是纯铺开）。没有轴向扰动点，搜索阶段的敏感方向只来自联合扰动和归档的轴向斜率。
        建议点默认占前几个铺开槽位（基准点之后紧接着出）；warm_last 时占最后几个、排在联合扰动点之后：建议点到手之前
        这几个槽位先放铺开点占位并标上 warm_slot，轮到它们时任务运行器才去请 LLM。"""
        points = [self._point(self.anchor, "baseline", "基准")]
        design = qmc.LatinHypercube(len(self.names), scramble=True, seed=self.seed).random(self.hybrid_random)
        seen = {self._point_key(self.anchor)}
        seen.update(self._point_key(r["x"]) for r in self.reuse_points)
        # 联合扰动默认两对：腔尺寸配缝角、阴极配电压（按物理角色取名，不写死参数名）；jointPerturbation 关了不加
        pairs = []
        if self.joint_perturbation:
            pairs = [(self.names.index(a), self.names.index(b))
                     for role_a, role_b in (("cavity_radius", "slot_angle"), ("cathode_radius", "voltage"))
                     if (a := self.variable(role_a)) and (b := self.variable(role_b))]
            if not pairs and len(self.names) > 1:
                pairs = [(0, 1)]
        joint = []
        for i, j in pairs:
            for d in (-1, 1):
                x = self.anchor.copy()
                x[i] = np.clip(x[i] + d * self.step, 0.0, 1.0)
                x[j] = np.clip(x[j] + d * self.step, 0.0, 1.0)
                x = self._snap(x)
                if (np.isclose(x[i], self.anchor[i], atol=1e-9, rtol=0)
                        or np.isclose(x[j], self.anchor[j], atol=1e-9, rtol=0)):
                    continue
                if self._point_key(x) not in seen:
                    seen.add(self._point_key(x))
                    joint.append(self._point(x, "sensitivity", f"联合扰动 {self.names[i]} / {self.names[j]}", pair=[i, j]))
        # 建议点占哪几个铺开槽位：默认前几个，数量就是已有的建议点；排在最后时是最后 warm_reserve 个（到手之前先留位）
        offered = len(self.warm_points)
        if self.warm_last:
            offered = min(self.hybrid_random, self.warm_reserve)
        first_warm = self.hybrid_random - offered if self.warm_last else 0
        # 先保留原本可用的铺开槽位。建议点不能抢占另一个槽位或增加网格预算。
        slots = {}
        for k, x in enumerate(design):
            key = self._point_key(self._snap(x))
            if key not in seen:
                slots.setdefault(key, k)

        def take(k):
            """第 k 个铺开槽位上的点。建议点槽位上放着建议点就用它，它和前面已列的点重复时换回这个槽位的铺开点；
            换回来的也重复就没有点（返回 None）。"""
            if slots.get(self._point_key(self._snap(design[k]))) != k:
                return None
            is_warm = first_warm <= k < first_warm + offered
            if is_warm and k - first_warm < len(self.warm_points):
                x = self._snap(np.clip(np.asarray(self.warm_points[k - first_warm], dtype=float), 0.0, 1.0))
                label = "开局建议"
                if self._point_key(x) in seen or slots.get(self._point_key(x), k) != k:
                    x = self._snap(design[k])
                    label = "铺开"
            else:
                x = self._snap(design[k])
                label = "铺开"
            if self._point_key(x) in seen:
                return None
            seen.add(self._point_key(x))
            point = self._point(x, "sensitivity", label)
            if is_warm and self.warm_last:
                point["warm_slot"] = True       # 这个位置留给开局建议点（现在放着占位的铺开点或建议点本身）
            return point

        if not self.warm_last:
            return points + [p for k in range(self.hybrid_random) if (p := take(k)) is not None] + joint
        spread = [p for k in range(first_warm) if (p := take(k)) is not None]
        return points + spread + joint + [p for k in range(first_warm, self.hybrid_random) if (p := take(k)) is not None]

    def warm_pending(self, count):
        """现在该不该请 LLM 给开局建议点：下一个要评估的点落在建议点槽位上。默认顺序下就是基准点落地之后；
        建议点排在最后时，要等它前面的铺开点和联合扰动点都评估完。"""
        if not self.warm_last:
            return count >= 1
        initial = self.initial
        return count < len(initial) and bool(initial[count].get("warm_slot"))

    @classmethod
    def new_state(cls):
        return {"records": [], "pending": None, "radius": cls.RADIUS, "successes": 0, "failures": 0, "restart": False,
                "sessions_failed": 0}

    def best(self, records):
        return max((r for r in records if r["feasible"] and r.get("phase") != "confirmation"),
                   key=lambda r: self.sign * r["objective"], default=None)

    def _center(self, records):
        best = self.best(records)
        if best:
            return np.array(best["x"])
        nearest = self._nearest_constraints(records)
        return np.array(nearest["x"]) if nearest else self.anchor

    ALIVE_SHARE = 0.05
    NEAR_CENTERS = 3      # 限制一轮内分摊候选池的中心数，主中心在内
    RADIUS = 0.35          # 主搜索的信赖域半径：固定，不随成败变
    # 卡住后换中心（会话）：
    #   stall       连续多少个有完整读数的 GP 步没取得进展算卡住
    #   steps       一场会话围着中心走几步
    #   radius      以被挡的高价值点为中心时会话的半径（真机接力验证过的取值）
    #   jumpRadius  以大模型换片区的落点为中心时会话的半径。刚落到的片区里 GP 预测偏低、专挑方框边上的点，
    #               半径大了三步全跑到边上；这片的好点离落点只有 0.04–0.06，所以取小一半
    #   margin      被挡的高价值点：主目标读数比最佳可行点高多少（小数）才算；maxBlocked 它最多被几条约束挡住
    #   minJump     LLM 换片区的落点离当前中心、离之前每个落点至少多远（归一化）
    #   maxFailed   连着多少场会话（含没给出落点的换片区）没刷新最佳后，先让常规搜索走满 stall 步
    CHALLENGER = {"margin": 0.2, "maxBlocked": 2, "steps": 3, "radius": 0.175, "jumpRadius": 0.0875, "stall": 4,
                  "maxFailed": 3, "minJump": 0.2}

    def _value(self, record):
        """主目标的原始读数（不受“可用于目标”的判定影响）：死点、波动超限的点也有读数。"""
        return self.metric(record.get("metrics") or {}, self.objective)

    # 给 LLM 的数取重采样 BOOTSTRAP 次的中位数，不用全量 GP 的：回测（tools/slope_backtest.py，五条真实轨迹 661 组
    # “已评估点 → 后来实测的邻近点”）里全量 GP 的梯度把频率变化平均放大 4 倍，重采样中位梯度基本无偏。
    # 方向稳定度 = 重采样梯度与中位梯度同号的比例，不低于 STABLE 才给位移
    BOOTSTRAP = 24
    STABLE = 0.8

    def _frequency_rows(self, records):
        """频率模型用的记录：按频率模型的准入结论取，与频率约束模型同一份（无效峰不进，
        带外真实竞争模照进）。没有频率指标时是空列表。"""
        if self.frequency is None:
            return []
        return self._admission_rows(records, keys=[f"constraint:{self.frequency}"])[
            f"constraint:{self.frequency}"]["rows"]

    def _slope_ready(self, rows):
        """用和准入账本相同的参数网格计数，复测保留在训练集中。"""
        return len(rows) >= MIN_SLOPE_SAMPLES and len(
            {self._point_key(r["x"]) for r in rows}) >= MIN_SLOPE_SAMPLES

    def frequency_moves(self, records, x, step=0.01, at=None):
        """“频率怎么动”：用引擎选点时的频率 GP，对记录重采样 BOOTSTRAP 次各拟合一个，取中位数——在 x 处对各变量的斜率
        （每参数单位的频率读数变化，电压用 kV）、沿每个坐标轴的频率变化曲线，以及 x 的频率不达标时，单独动某个方向稳定的
        变量、改到哪里频率到带边 / 带中心。at 是 x 处的实测频率（不给就用 GP 的预测）。
        模块 1 还沿稳定方向试联合小步，按实际参数精度复核。复用记录与本次记录共同准入一次。
        缺少频率带约束或有效设计数不足 MIN_SLOPE_SAMPLES 时返回 None。"""
        band = next((b for b in self.limits if b.metric == self.frequency), None) if self.frequency is not None else None
        if band is None:
            return None
        rows = self._frequency_rows(records)
        if not self._slope_ready(rows):
            return None
        X, y = np.array([r["x"] for r in rows]), np.array([r["constraints"][self.frequency] for r in rows])
        x = np.clip(np.asarray(x, dtype=float), 0.0, 1.0)
        grid = np.linspace(0.0, 1.0, 401)
        axes = np.repeat(x[None, :], len(grid) * len(x), axis=0)
        for i in range(len(x)):
            axes[i * len(grid):(i + 1) * len(grid), i] = grid
        axes = self._snap(axes)  # 按实际可提交的坐标预测，避免带边取整后落回带外
        grads, curves = [], []
        full = gp(X, y, alpha=self.gp_alpha)
        models = self._resampled_frequency_models(rows, full, admitted=True)
        for resampled in models:
            grads.append(gradient(resampled, x, step))
            curves.append(np.asarray(resampled.predict(axes)).reshape(len(x), len(grid)) - float(resampled.predict(x[None, :])[0]))
        grad = np.median(np.array(grads), axis=0) if grads else gradient(full, x, step)
        stability = {n: (float(np.mean(np.sign(np.array(grads)[:, i]) == np.sign(grad[i]))) if grads else 0.0)
                     for i, n in enumerate(self.names)}
        span = np.array([w / 1e3 if n == self.roles["voltage"] else w for n, w in zip(self.names, self.width)])
        predicted = float(full.predict(x[None, :])[0]) if at is None else float(at)
        side = -1 if predicted > band.high else (1 if predicted < band.low else 0)       # 要抬频 +1、降频 −1、已在带内 0
        edges = [v for v in (band.low, band.high) if isfinite(v)]
        levels = sorted(edges + [(band.low + band.high) / 2] * (len(edges) == 2), key=lambda v: abs(v - predicted))
        moves, repairs = {}, []
        if side and curves:
            seen = {self._point_key(r["x"]) for r in records}
            seen.add(self._point_key(x))
            shifts = np.array(curves)
            joint_direction = np.zeros_like(x)
            for i, name in enumerate(self.names):
                if abs(grad[i]) < self.discernible or stability.get(name, 0.0) < self.STABLE:
                    continue
                direction = 1 if grad[i] * side > 0 else -1                                # 抬频时斜率为正的变量要增大
                axis = axes[i * len(grid):(i + 1) * len(grid)]
                order = np.flatnonzero((axis[:, i] - x[i]) * direction > 0)[::direction]   # 从现在的值往框边扫
                if not len(order):
                    continue
                joint_direction[i] = grad[i] * side
                points, prediction, delta = self._frequency_curve(
                    x, predicted, axis[order], shifts[:, i, order], side, levels, models)
                repairs.extend(self._rank_repair(x, points, prediction, delta, side, band, seen))
                reach, start = [], 0
                for level in levels:                                                      # 由近到远，各记第一次到达的位置
                    hit = np.nonzero((prediction[start:] - level) * side >= 0)[0]
                    if not len(hit):
                        break
                    start += int(hit[0])
                    reach.append((self.physical(points[start])[name], float(level)))
                moves[name] = {"up": direction > 0, "reach": reach,
                               "edge": (self.physical(points[-1])[name], float(prediction[-1]))}
            if np.count_nonzero(joint_direction) >= 2:
                points = self._joint_frequency_path(x, joint_direction, grid)
                if len(points):
                    # 联合点按完整模型复核，避免把有交互作用的几条单轴响应直接相加。
                    delta = np.array([m.predict(points) - m.predict(x[None, :])[0] for m in models])
                    points, prediction, delta = self._frequency_curve(x, predicted, points, delta, side, levels, models)
                    repairs.extend(self._rank_repair(x, points, prediction, delta, side, band, seen))
        return {"points": len(rows), "predicted": predicted, "slopes": dict(zip(self.names, (grad / span).tolist())),
                "effect": dict(zip(self.names, np.abs(grad).tolist())), "stability": stability, "moves": moves,
                "repairs": [proposal for _, proposal in sorted(repairs, key=lambda item: item[0])]}

    def _joint_frequency_path(self, x, direction, grid):
        """给定一阶频移，归一化欧氏距离最短的有界位移为 clip(λ·方向)。
        达到范围或局部步长上限的轴停下，其余轴继续，沿折线等距取样。"""
        active = direction != 0
        room = np.minimum(np.where(direction > 0, 1.0 - x, x), self.LOCK_REACH)
        turns = np.unique(np.r_[0.0, room[active] / np.abs(direction[active])])
        path = np.clip(turns[:, None] * direction, -room, room)
        length = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))]
        scale = np.interp(grid[1:] * length[-1], length, turns)
        points = self._snap(x + np.clip(scale[:, None] * direction, -room, room))
        distance = np.abs(points - x)
        local = np.max(distance, axis=1) <= self.LOCK_REACH + np.finfo(float).eps
        joint = np.count_nonzero(distance > 0, axis=1) >= 2
        points = points[local & joint]
        # 保留从近到远的次序，参数递减时也能定位首次跨带。
        _, first = np.unique(points, return_index=True, axis=0)
        return points[np.sort(first)]

    def _frequency_curve(self, x, at, points, delta, side, levels, models):
        """若一次采样跨过整个窄带，只在首次跨越处补测一个模型点。插值只定位，频移仍用原模型复核。"""
        prediction = at + np.median(delta, axis=0)
        if len(levels) != 3:
            return points, prediction, delta
        entry, center, exit_level = levels
        beyond = np.flatnonzero((prediction - exit_level) * side > 0)
        if not len(beyond):
            return points, prediction, delta
        k = beyond[0]
        previous = prediction[k - 1] if k else at
        if (previous - entry) * side >= 0:
            return points, prediction, delta
        start = points[k - 1] if k else x
        fraction = (center - previous) / (prediction[k] - previous)
        probe = self._snap(start + fraction * (points[k] - start))
        if self._point_key(probe) in (self._point_key(start), self._point_key(points[k])):
            return points, prediction, delta
        pair = np.array([x, probe])
        change = np.array([np.diff(m.predict(pair))[0] for m in models])
        return (np.insert(points, k, probe, axis=0), np.insert(prediction, k, at + np.median(change)),
                np.insert(delta, k, change, axis=1))

    def _rank_repair(self, x, points, predicted, delta, side, band, seen):
        """每条路径只保留一个尚未实测、频移方向稳定的入带点。先看能否达到中心，再取最小步长。"""
        stable = np.mean(delta * side > 0, axis=0) >= self.STABLE
        valid = stable & (predicted >= band.low) & (predicted <= band.high)
        goal = (band.low + band.high) / 2 if isfinite(band.low) and isfinite(band.high) else (
            band.low if isfinite(band.low) else band.high)
        distance = np.linalg.norm(points - x, axis=1)
        short = (predicted - goal) * side < 0
        for i in np.lexsort((distance, short, ~valid)):
            if not valid[i]:
                break
            if self._point_key(points[i]) not in seen:
                yield (short[i], distance[i]), {"x": points[i].tolist(), "predicted_frequency": float(predicted[i])}
                break

    # ---- 模块 1（进带）、锚定预测、模块 2（锁频投影）：含义和默认值见 __init__ 里的说明 ----

    # 记录里存的点的标签。rescue 在界面上叫“起振修复”（12-12 改的叫法），标签没改：以前的记录都是“救活”，
    # 界面显示时再换名字（前端 boLabelDisplay）
    BAND_LABELS = {"pullIn": "拉进带", "rescue": "救活"}
    BAND_RUN = 3              # 进带模块最多连走这么多步，然后让常规搜索走一步（来回过冲时不至于把搜索步全占掉）
    LOCK_REACH = 0.2          # 锁频投影一步最多挪多远（归一化）：更远的局部梯度不可信

    BAND_ATTEMPTS = 2         # 同一起点最多提交原方案和一个不同坐标的备选
    BAND_REFRESH = 2          # 上次无可走方案或已取得读数后，积累新频率数据再评估

    def _band_step(self, state):
        """未找到可行解时，按优先级试算几个起点。每轮只提交一个未算过的坐标。"""
        records = state["records"]
        if not (self.band["pullIn"] or (self.band["rescue"] and self._rescue_ready())) or self.best(records) is not None:
            return None
        if len(records) >= self.BAND_RUN and all(r.get("band") for r in records[-self.BAND_RUN:]):
            return None
        skipped = []
        seen = {self._point_key(r["x"]) for r in records}
        for _ in range(self.NEAR_CENTERS):
            kind, target = self._band_target(state)
            if target is None:
                break
            state.setdefault("band_tried", []).append(target["index"])
            if kind == "pullIn":
                x, note = self._pull_in(records, target, next(b for b in self.limits if b.metric == self.frequency))
            else:
                x, note = self._rescue(target)
            if x is None or self._point_key(x) in seen:
                skipped.append(target["index"])
                continue
            return self._point(x, "search", self.BAND_LABELS[kind], strategy="进带", model="—",
                               radius=state["radius"], restart=state["restart"],
                               band={"kind": kind, "from": target["index"], **note},
                               **({"band_skipped": skipped} if skipped else {}))
        return None

    def _band_target(self, state):
        """优先只差频率的活点。试算无解不消耗仿真名额，求解失败可立即换方案。"""
        records = state["records"]
        bound = next(b for b in self.limits if b.metric == self.frequency)
        reserved = set(state.get("band_tried") or [])
        attempts = {}
        fresh = 0
        for record in reversed(records):
            measured = self._measured(record)
            if measured:
                fresh += 1
            if fresh < self.BAND_REFRESH:
                reserved.update(record.get("band_skipped") or [])
            note = record.get("band")
            if not note:
                continue
            source = note["from"]
            attempts[source] = attempts.get(source, 0) + 1
            if (note["kind"] == "rescue" or attempts[source] >= self.BAND_ATTEMPTS
                    or (measured and fresh < self.BAND_REFRESH)):
                reserved.add(source)
        living = {id(r) for r in self._living(records)}
        rescue = self.sign > 0 and self.band["rescue"] and self._rescue_ready()
        choices = []
        for item in self._constraint_ranking(records):
            r = item.record
            if r["index"] in reserved:
                continue
            gap = bound.violation(r["constraints"][self.frequency])
            if id(r) in living:
                if not self.band["pullIn"] or not 0 < gap <= self.band["reach"]:
                    continue
                kind = "pullIn"
                priority = (0, len(item.blocked) > 1, item.distance, attempts.get(r["index"], 0), gap)
            elif rescue and gap <= self.band["reach"] and (r.get("band") or {}).get("kind") != "rescue":
                kind = "rescue"
                priority = (1, gap, item.distance)
            else:
                continue
            choices.append((priority, kind, r))
        if not choices:
            return None, None
        _, kind, target = min(choices, key=lambda entry: entry[0])
        return kind, target

    def _pull_in(self, records, target, bound):
        """从实测近带点出发，重试时优先换一组旋钮。保留主变量字段兼容旧版记录。"""
        if not self.band["pullIn"]:
            return None, {}
        info = self.frequency_moves(records, target["x"], at=target["constraints"][self.frequency])
        origin = self._point_key(target["x"])
        used = set()
        for record in records:
            note = record.get("band") or {}
            if note.get("kind") == "pullIn" and note.get("from") == target["index"]:
                used.add(frozenset(note.get("positions") or [note.get("variable")]))
        fallback = None, {}
        for proposal in (info or {}).get("repairs", []):
            if bound.violation(proposal["predicted_frequency"]) > 0:
                continue
            x = np.array(proposal["x"])
            changed = [i for i, key in enumerate(self._point_key(x)) if key != origin[i]]
            if not changed:
                continue
            params = self.physical(x)
            positions = {self.names[i]: params[self.names[i]] for i in changed}
            name = self.names[max(changed, key=lambda i: abs(x[i] - target["x"][i]))]
            result = x, {"variable": name, "position": positions[name], "positions": positions,
                         "predicted_frequency": proposal["predicted_frequency"]}
            if frozenset(positions) not in used:
                return result
            if fallback[0] is None:
                fallback = result
        return fallback

    def _rescue(self, target):
        """救活死在带内（或贴着带边）的点：几何不动，阴极改成手册 σ = a − b / N 对应的半径，
        电压改成按新阴极算的 π 模 Buneman-Hartree 阈值的 ratio 倍。两个数都来自手册和公式，不带这根管子的经验值。"""
        from .tube_describe import valid_v_bh
        cavities = self.band["cavities"]
        if not self._rescue_ready() or cavities is None:
            return None, {}
        inner, field = self.roles["anode_inner_radius"], self.roles["magnetic_field"]
        p = self.physical(target["x"])
        a, b = self.band["sigma"]
        cathode = (a - b / cavities) * p[inner]
        x = np.array(target["x"], dtype=float)
        if not 0 < cathode < p[inner]:
            return None, {}
        i = self.names.index(self.roles["cathode_radius"])
        x[i] = (cathode - self.low[i]) / self.width[i]
        x = self._snap(np.clip(x, 0.0, 1.0))
        cathode = self.physical(x)[self.roles["cathode_radius"]]
        threshold = valid_v_bh(self.frequency_to_ghz(self.target_centers[self.frequency]),
                               p[inner], cathode, p[field], cavities // 2)
        if threshold is None:
            return None, {}
        voltage = self.band["ratio"] * threshold * 1e3
        i = self.names.index(self.roles["voltage"])
        x[i] = (voltage - self.low[i]) / self.width[i]
        x = self._snap(np.clip(x, 0.0, 1.0))
        if self._point_key(x) == self._point_key(target["x"]):
            return None, {}
        return x, {"cathode_radius": float(cathode), "voltage": self.physical(x)[self.roles["voltage"]]}

    def _resampled_frequency_models(self, records, full=None, *, admitted=False):
        """已准入的母集已经包含历史读数，不能再次加入或按坐标删掉真正的复测。"""
        rows = records if admitted else self._frequency_rows(records)
        if not self.BOOTSTRAP or not self._slope_ready(rows):
            return []
        X = np.array([r["x"] for r in rows])
        y = np.array([r["constraints"][self.frequency] for r in rows])
        # 重采样反复抽中同一条记录不代表真实复测。只用抽样前的频率数据估计一次。
        keys = [self._point_key(x) for x in X]
        alpha = (full if full is not None else gp(X, y, alpha=self.gp_alpha)).alpha
        rng = np.random.default_rng(self.seed)
        models = []
        for _ in range(self.BOOTSTRAP):
            pick = rng.integers(0, len(rows), len(rows))
            if len({keys[i] for i in pick}) >= MIN_SLOPE_SAMPLES:
                models.append(gp(X[pick], y[pick], alpha=alpha))
        return models

    def _frequency_mean(self, records, rows, model, points, mu, resampled, *, with_slope=False):
        """选点与单点预测使用同一份频率准入、重采样与锚定规则。"""
        if (with_slope or self.anchor_radius is not None) and not resampled:
            resampled = self._resampled_frequency_models(rows, model, admitted=True)
        if self.anchor_radius is None:
            return mu, resampled, None
        mark = {}
        scored = self._anchored_frequency(records, points, mu, resampled, mark, admitted_rows=rows)
        return scored, resampled, set(mark.get("near", ()))

    def _slope_at(self, models, x):
        """重采样频率 GP 在 x 处的梯度（归一化坐标，取中位数），以及各变量“方向稳定、对频率有可辨影响”的掩码。"""
        grads = np.array([gradient(model, x) for model in models])
        slope = np.median(grads, axis=0)
        stable = np.mean(np.sign(grads) == np.sign(slope), axis=0)
        return slope, (stable >= self.STABLE) & (np.abs(slope) >= self.discernible)

    def _living(self, records):
        """活着的记录：主目标读数不低于目前最大值的 ALIVE_SHARE（“活点”的约定定义，全引擎只有这一份）。
        一个有输出的点都没有时一个都不算。"""
        # 损失等最小化目标和非正主目标不能用“输出越大越活跃”的判据。
        # 缺乏正向输出量时仅依赖已通过准入的读数，不因目标小就触发起振修复。
        top = max((v for v in (self._value(r) for r in records) if v is not None), default=0.0)
        if self.sign < 0 or any((self._value(r) or 0) < 0 for r in records):
            return [r for r in records if r.get("objective") is not None and not r.get("error")]
        return [r for r in records if top > 0 and (v := self._value(r)) is not None and v >= self.ALIVE_SHARE * top]

    def is_alive(self, record, records):
        return any(r is record for r in self._living(records))

    def _anchors(self, records, admitted_rows=None):
        """本次运行的活点中，只有通过频率准入且杂模比在限内的读数可作锚。"""
        rows = self._frequency_rows(records) if admitted_rows is None else admitted_rows
        allowed = {id(r) for r in rows}
        side = next((b for b in self.limits if b.metric == f"{self.frequency}_side_ratio"), None)
        return [r for r in self._living(records) if id(r) in allowed
                and (side is None or (r["constraints"].get(side.metric) is not None
                                      and side.violation(r["constraints"][side.metric]) == 0))]

    def _anchored_frequency(self, records, points, fallback, models, mark=None, *, admitted_rows=None):
        """锚定预测（只管频率）：points 里离某个锚（切比雪夫距离）不超过 anchor_radius 的，预测 = 锚点实测频率 +
        重采样 GP 的“该点 − 锚点”差的中位数；其余保持 fallback。离线验证见 reports/TRUST_CENTER_OFFLINE_20261204.md 9.4、9.5。
        mark 是个字典时，把用了锚定预测的候选点序号记在 mark["near"] 里（给选点审计用）。"""
        anchors = self._anchors(records, admitted_rows)
        if not anchors or not models:
            return fallback
        x0 = np.array([r["x"] for r in anchors])
        f0 = np.array([r["constraints"][self.frequency] for r in anchors])
        points = np.asarray(points, dtype=float)
        distance = np.max(np.abs(points[:, None, :] - x0[None, :, :]), axis=2)
        nearest = np.argmin(distance, axis=1)
        near = np.nonzero(distance[np.arange(len(points)), nearest] <= self.anchor_radius)[0]
        if not len(near):
            return fallback
        if mark is not None:
            mark["near"] = [int(i) for i in near]
        anchor_of = nearest[near]
        diffs = np.array([[float(a - b) for a, b in zip(model.predict(points[near]), model.predict(x0[anchor_of]))]
                          for model in models])
        mu = np.array(fallback, dtype=float)
        mu[near] = f0[anchor_of] + np.median(diffs, axis=0)
        return mu

    def _lock_pool(self, state, pool, labels, seen, resampled, center=None):
        """锁频投影（模块 2）：已有可行点后，候选池里预测频率落在 [下缘 + margin, 上缘 − margin] 之外的不参与选点，
        换成它们沿重采样频率梯度挪到预测带中心的像（只动相关变量；要挪超过 LOCK_REACH 的局部梯度不可信，不换）；
        换完仍不在带内的不要（锚定预测开着时按锚定预测复核）。一个都不剩时原样返回。返回 (候选, 标签, 重采样模型)。
        center 给了就在 center 处求梯度（挑战者会话以被挡点为中心），不给按当前中心。
        软限制（lock.soft）开着时，“之外”放宽成“出砍线超过 soft”：只出一点的候选不砍不投影，照常打分。"""
        records = state["records"]
        bound = next(b for b in self.limits if b.metric == self.frequency)
        if not (isfinite(bound.low) and isfinite(bound.high)):
            return pool, labels, resampled
        rows = self._frequency_rows(records)
        if not self._slope_ready(rows):
            return pool, labels, resampled
        margin = min(self.lock_margin, (bound.high - bound.low) / 4)
        low, high = bound.low + margin, bound.high - margin
        model = gp([r["x"] for r in rows], [r["constraints"][self.frequency] for r in rows], alpha=self.gp_alpha)
        points = np.asarray(pool, dtype=float)
        mu = np.asarray(model.predict(points), dtype=float)
        mu, resampled, _ = self._frequency_mean(records, rows, model, points, mu, resampled)
        soft = self.lock_soft or 0.0
        outside = np.nonzero((mu < low - soft) | (mu > high + soft))[0]
        if not len(outside):
            return pool, labels, resampled
        kept, keys = [], set()
        if not resampled:
            resampled = self._resampled_frequency_models(rows, model, admitted=True)
        if resampled:
            at = self._center(records) if center is None else np.asarray(center, dtype=float)
            slope, relevant = self._slope_at(resampled, at)
            direction = np.where(relevant, slope, 0.0)
            norm = float(direction @ direction)
            if norm > 0:
                # 最速上升的一步 x + (Δf / |g|²) g：一阶近似下预测频率正好落到带中心
                move = (((bound.low + bound.high) / 2 - mu[outside]) / norm)[:, None] * direction[None, :]
                near = np.max(np.abs(move), axis=1) <= self.LOCK_REACH
                # 砍线外的一个都够不着时没有投影可复核，不走下面的预测（拿空数组预测会报错、任务以 error 结束；
                # 12-07 查明，硬砍下 284 个归档状态里 1 个，软限制下更常见），按后面的规矩留带内的原候选或原样返回
                if near.any():
                    projected = np.clip(points[outside[near]] + move[near], 0.0, 1.0)
                    if self.grid_steps is not None:
                        projected = self._snap(projected)
                    again = np.asarray(model.predict(projected), dtype=float)
                    if self.anchor_radius is not None:
                        again = self._anchored_frequency(records, projected, again, resampled, admitted_rows=rows)
                    for x in projected[(again >= low) & (again <= high)]:
                        key = self._point_key(x)
                        if key not in seen and key not in keys:
                            keys.add(key)
                            kept.append(x)
        stay = np.ones(len(pool), dtype=bool)
        stay[outside] = False
        if not stay.any() and not kept:
            return pool, labels, resampled
        staying = {self._point_key(points[i]) for i in np.nonzero(stay)[0]}
        kept = [x for x in kept if self._point_key(x) not in staying]
        return ([points[i] for i in np.nonzero(stay)[0]] + kept,
                [labels[i] for i in np.nonzero(stay)[0]] + ["锁频投影"] * len(kept), resampled)

    def blocked_high_value(self, records):
        """被挡住的高价值点：有输出、不可行、主目标比当前最佳可行点高 margin 以上、被不超过 maxBlocked 条约束挡住。
        按主目标从高到低，返回 [(记录, 挡住它的约束)]。"""
        best = self.best(records)
        if best is None:
            return []
        rule = self.challenger
        out = []
        for r in records:
            value = self._value(r)
            if r.get("feasible") or r.get("error") or value is None or \
                    self.sign * (value - best["objective"]) < rule["margin"] * abs(best["objective"]):
                continue
            c = r.get("constraints") or {}
            blocked = [b for b in self.limits if c.get(b.metric) is None or b.violation(c[b.metric]) > 0]
            if len(blocked) <= rule["maxBlocked"]:
                out.append((r, blocked))
        return sorted(out, key=lambda item: -self.sign * self._value(item[0]))

    def _challenger(self, state):
        """当前的会话（state["challenger"]）；没有会话、已经卡住（连续 stall 个 GP 步没刷新最佳）、还有没试过的被挡高价值点时开一个。
        没有现成的点时由任务运行器请 LLM 给换片区的落点（jump_wanted），落点回来在 observe 里开会话。"""
        session = state.get("challenger")
        if session is None and self.trust["challengers"] and state["failures"] >= self.challenger["stall"] \
                and not state["restart"]:
            tried = state.setdefault("challengers_tried", [])
            pick = next(((r, b) for r, b in self.blocked_high_value(state["records"]) if r["index"] not in tried), None)
            if pick is not None:
                record, blocked = pick
                tried.append(record["index"])
                session = state["challenger"] = self._session(record, "blocked", [b.metric for b in blocked], state["records"])
        return session

    def _session(self, record, source, blocked, records):
        """开一场以 record 为中心的会话。source："blocked"（现成的被挡高价值点）或 "llm"（换片区的落点）。"""
        best = self.best(records)
        return {"source": source, "index": record["index"], "objective": self._value(record), "blocked": blocked,
                "left": self.challenger["steps"], "best_before": best["objective"] if best else None}

    def jump_wanted(self, state):
        """下一步要不要请 LLM 给换片区的落点：卡住了、没有进行中的会话、手头又没有现成的事——有被挡的高价值点就在选点时
        直接围着它开会话；还没有可行点时，进带模块有可拉、可救的近带点就先走它（一次仿真，不调大模型）。
        调 LLM 的是任务运行器。"""
        step = sum(r.get("phase") == "search" for r in self.own_records(state)) + 1
        tried = state.get("challengers_tried") or []
        return (self.trust["challengers"] and state.get("challenger") is None and not state["restart"]
                and state["failures"] >= self.challenger["stall"] and 1 <= step <= self.search_calls
                and self._measured(state["records"][-1])
                and not any(r["index"] not in tried for r, _ in self.blocked_high_value(state["records"]))
                and not self.band_ready(state))

    def band_ready(self, state):
        """进带模块这一步走不走得动：还没有可行点、没连走到上限、有可拉或可救的出发点，并且拉得动、救得动。
        只问不改：在一份只复制了 band_tried 的状态上问 _band_step（它只往 band_tried 里追加）。"""
        probe = {**state, "band_tried": list(state.get("band_tried") or [])}
        return self._band_step(probe) is not None

    def jump_far(self, state, x):
        """换片区的落点够不够远：离当前中心、离之前每个落点（归一化切比雪夫距离）都不小于 minJump。"""
        x = np.asarray(x, dtype=float)
        away = [self._center(state["records"])] + [
            r["x"] for r in state["records"] if (r.get("quota") or {}).get("role") == "jump"]
        return all(float(np.max(np.abs(x - np.asarray(point, dtype=float)))) >= self.challenger["minJump"] for point in away)

    def jump_failed(self, state):
        """LLM 没给出能用的换片区落点：算一场没换成的。"""
        self._session_failed(state)

    def _session_failed(self, state):
        """一场会话没换来更好的可行点。连着 maxFailed 场就把卡住的计数清零：先让常规搜索走满 stall 步再开下一批，
        不把剩下的步全花在换中心上。"""
        state["sessions_failed"] = state.get("sessions_failed", 0) + 1
        if state["sessions_failed"] >= self.challenger["maxFailed"]:
            state["failures"] = state["sessions_failed"] = 0

    def landing_ok(self, record, records):
        """换片区的落点站没站住：起振、并且在带内（没有频率带时不看这一条）。开不开会话、下一个名额按什么问都看它。"""
        band = next((b for b in self.limits if b.metric == self.frequency), None) if self.frequency is not None else None
        frequency = (record.get("constraints") or {}).get(self.frequency)
        return bool(self.is_alive(record, records)
                    and (band is None or (frequency is not None and band.violation(frequency) == 0)))

    def _land(self, state, observation):
        """起振、在带内才开会话。落点已推进首个可行解时，即使仍在带外也不记失败。"""
        progressed = observation.get("progress", {}).get("kind") in {"nearer", "single_constraint", "first_feasible"}
        if self.landing_ok(observation, state["records"]):
            state["challenger"] = self._session(observation, "llm", [], state["records"])
            if progressed:
                state["challenger"]["progressed"] = True
        elif not progressed:
            self._session_failed(state)

    def _close_challenger(self, state, session):
        """会话结束。期间刷新了最佳可行点的，计数在刷新的那一步已经清零；没刷新算一场没换成的。"""
        state.pop("challenger", None)
        if session.get("progressed"):
            return
        best = self.best(state["records"])
        if best is None or not (session["best_before"] is None
                                or self._improved(best["objective"], session["best_before"])):
            self._session_failed(state)

    def _measured(self, record):
        """波动超限的读数仍可比较约束，但缺目标、缺约束或未完成的求解不能参与比较。"""
        if record.get("error") or record.get("status") in {"solve_error", "interrupted", "unavailable"}:
            return False
        measured = record.get("constraints") or {}
        return ((self._value(record) is not None or number(record.get("objective")) is not None)
                and all(number(measured.get(b.metric)) is not None for b in self.limits))

    def _carrier_counted_as_side_peak(self, bound, readings):
        """仅排序去重。主峰在杂模统计窗外时，分子和分母都是主峰，无法区分真实杂模。"""
        if bound.metric != bound.parent + "_side_ratio" or readings[bound.metric] != 1.0:
            return False
        from .evaluator import outside_peak_window
        target = self.targets[bound.parent]
        return outside_peak_window(readings[bound.parent], float(target["target_val"]),
                                   float(target["constraints"]["max_diff"]))

    def _constraint_ranking(self, records):
        """同一批完整读数共用一套尺度，按相对超限量之和排序。相同时优先未过项较少的点。"""
        if not self.limits:
            return []
        complete = [r for r in records if self._measured(r)]
        scales = [b.scale([r["constraints"][b.metric] for r in complete]) for b in self.limits]
        ranked = []
        for record in complete:
            distance, blocked, linked = 0.0, [], []
            for bound, scale in zip(self.limits, scales):
                value = record["constraints"][bound.metric]
                excess = bound.violation(value)
                if excess > 0:
                    if self._carrier_counted_as_side_peak(bound, record["constraints"]):
                        linked.append(bound.metric)
                        continue
                    distance += excess / scale
                    blocked.append((bound.metric, "low" if value < bound.low else "high"))
            ranked.append(_ConstraintGap(record, distance, tuple(blocked), tuple(linked)))
        return sorted(ranked, key=lambda item: (item.distance, len(item.blocked)))

    def _nearest_constraints(self, records):
        ranked = self._constraint_ranking(records)
        return ranked[0].record if ranked else None

    def _near_candidates(self, records, radius):
        """保留最近的主中心。其它起点优先只差一项的设计，兼顾不同超限方向和参数区域。"""
        ranked = self._constraint_ranking(records)
        if not ranked or not ranked[0].blocked:
            return []
        selected = [ranked[0]]
        near = [g for g in ranked[1:] if g.distance <= 1.0]
        while near and len(selected) < self.NEAR_CENTERS:
            signatures = {g.blocked for g in selected}
            choices = [g for g in near if g.blocked not in signatures or all(
                np.max(np.abs(np.asarray(g.record["x"]) - other.record["x"])) > radius for other in selected)]
            if not choices:
                break
            selected.append(min(choices, key=lambda g: (len(g.blocked), g.blocked in signatures, g.distance)))
        return selected

    def _constraint_progress(self, records, observation):
        """只与本步之前的读数比。相同超限项、相同方向重复出现不算新进展。"""
        ranked = self._constraint_ranking(records)
        current = next(g for g in ranked if g.record is observation)
        previous = [g for g in ranked if g.record is not observation]

        def beats(best):
            return best is None or (current.distance < best.distance and not isclose(current.distance, best.distance))

        kind = "no_progress"
        if beats(previous[0] if previous else None):
            kind = "nearer"
        elif current.single and beats(next((g for g in previous if g.blocked == current.blocked), None)):
            kind = "single_constraint"
        return {"kind": kind, "distance": current.distance,
                "blocked": [key for key, _ in current.blocked] + list(current.linked),
                **({"linked_side_ratios": list(current.linked)} if current.linked else {})}

    def _sensitivities(self, records, metric, *, origins=None):
        """敏感度（归一化坐标下每个变量走完全量程指标变多少）。记录里有带 axis 标记的轴向扰动点时按它算——现在的混合开局
        不产生这种点，走这条的是读归档的轴向实验、算归档斜率（archived_slopes.load_archived_slopes）；
        没有的变量用同一根管子归档的轴向斜率（policy.archived_slopes，换成当前的归一化坐标）。"""
        def response(record):
            return self.metric(record["metrics"], metric)

        baseline = next((r for r in records if r.get("phase") == "baseline"), None)
        if baseline is None:
            baseline = next((r for r in records if r.get("origin") != "reuse"), None)
        base = response(baseline) if baseline else None
        grads = np.zeros(len(self.names))
        known = []
        for i, name in enumerate(self.names):
            pts = [(r["x"][i], response(r)) for r in records if r.get("axis") == i]
            if base is not None:
                pts.append((self.anchor[i], base))
            pts = sorted((x, y) for x, y in pts if y is not None)
            if len(pts) >= 2 and pts[-1][0] > pts[0][0]:
                grads[i] = (pts[-1][1] - pts[0][1]) / (pts[-1][0] - pts[0][0])
                known.append(name)
                if origins is not None:
                    origins[name] = "本轮轴向差分"
            elif metric in self.archived_slopes and name in self.archived_slopes[metric]:
                grads[i] = self.archived_slopes[metric][name] * self.width[i]
                known.append(name)
                if origins is not None:
                    origins[name] = "归档轴向差分"
        return grads, known

    def sensitivity_report(self, records):
        output = {}
        for name in self.targets:
            grad, known = self._sensitivities(records, name)
            output[name] = {name_: float(grad[i]) for i, name_ in enumerate(self.names) if name_ in known}
        return output

    def sensitivity_prompt_lines(self, records):
        """和实际方向计算共用端点选择，逐项保留数据来源。"""
        lines, used_history = [], False
        for metric in self.targets:
            origins = {}
            grad, known = self._sensitivities(records, metric, origins=origins)
            if not known:
                continue
            used_history |= "归档轴向差分" in origins.values()
            items = [f"{name}={grad[i]:+.8g}（{origins[name]}）"
                     for i, name in enumerate(self.names) if name in origins]
            lines.append(f"  {metric}: " + ", ".join(items))
        if used_history:
            source = self.archived_slope_source or {}
            lines.append("  归档任务 " + str(source.get("task") or "未记录") + "，仅供参考。")
            if source.get("fixed_diff"):
                lines.append(f"  归档与本轮固定参数差异（原值、当前值）{source['fixed_diff']}，需重新验证。")
        return lines

    def _directions(self, records):
        """候选生成用的搜索方向（归一化到最大分量 1）。

        - 主目标：沿梯度 × sign，保证"沿它走目标更优"
        - 每个逼近定值（mode=target）的指标：梯度带符号，指向"朝目标带走"。
          符号由出发点的实测值在目标带的哪一侧决定——过冲了就反向，
          所以同一个指标在带下方时方向朝上、冲过带后自动朝下。
        - 主目标去掉某个定值指标分量后的切向：在该指标不变的前提下改进主目标
        - 联合扰动中主目标变好的方向
        """
        grad, _ = self._sensitivities(records, self.objective)
        grad *= self.sign
        dirs = []
        if np.linalg.norm(grad) > 0:
            dirs.append(grad)
        start = self._center(records)
        for metric, center in self.target_centers.items():
            fg, _ = self._sensitivities(records, metric)
            if np.linalg.norm(fg) <= 0:
                continue
            # 出发点的实测值：取离该点最近的实测记录（信赖域中心本身若未实测则退回最近邻）
            here = self._value_near(records, start, metric)
            if here is None or center >= here:
                signed = fg                      # 不知道在哪侧、或未高于目标：沿梯度（正负候选都会生成）
            else:
                signed = -fg                     # 已高于目标（过冲）：反向，朝目标带回退
            dirs.append(signed)
            tangent = grad - fg * np.dot(fg, grad) / np.dot(fg, fg)
            if np.linalg.norm(tangent) > 1e-10 * np.linalg.norm(grad):
                dirs.append(tangent)
        baseline = next((r for r in records if r.get("phase") == "baseline"), None)
        if baseline is None:
            baseline = next((r for r in records if r.get("origin") != "reuse"), None)
        base = self.metric(baseline["metrics"], self.objective) if baseline else None
        for r in records:
            if not r.get("pair"):
                continue
            value = self.metric(r["metrics"], self.objective)
            if value is not None and (base is None or self.sign * (value - base) > 0):
                dirs.append(np.array(r["x"]) - self.anchor)
        return [d / np.max(np.abs(d)) for d in dirs if np.max(np.abs(d)) > 0]

    @staticmethod
    def _value_near(records, x, metric):
        """离 x 最近的、且该指标有实测值的记录的指标值；没有则返回 None。"""
        x = np.asarray(x, dtype=float)
        best, best_d = None, np.inf
        for r in records:
            v = r.get("constraints", {}).get(metric)
            if v is None:
                v = (r.get("metrics") or {}).get(metric)
            if v is None:
                continue
            d = float(np.max(np.abs(np.asarray(r["x"], dtype=float) - x)))
            if d < best_d:
                best, best_d = v, d
        return best

    def seeking_band(self, records):
        """仅当所有可信主峰都落在杂模统计窗外时，才暂不按杂模比选点。"""
        from .evaluator import outside_peak_window
        b = next((limit for limit in self.limits if limit.metric == self.frequency), None)
        if b is None:
            return False
        target = self.targets[self.frequency]
        bounds = target.get("constraints") or {}
        gap = bounds.get("max_diff") if bounds.get("enable") and bounds.get("max_side_ratio") is not None else None
        def inside(value):
            if gap is not None and target.get("target_val") is not None:
                return not outside_peak_window(value, float(target["target_val"]), float(gap))
            return b.violation(value) == 0
        return not any(inside(row["constraints"][self.frequency]) for row in self._frequency_rows(records))

    def _candidate_pool(self, state, center=None, radius=None, near_indices=None):
        """搜索阶段的候选池：覆盖点（信赖域内，重启后全域）加敏感方向点，去掉已评估的。返回 (pool, labels, 已评估的键)。
        center / radius 给了就用它们（挑战者会话以被挡点为中心），不给按当前中心与信赖域。"""
        records = state["records"]
        session = center is not None
        radius = state["radius"] if radius is None else radius
        local_radius = min(radius, self.step)
        near = []
        if not session and not state["restart"] and self.best(records) is None:
            near = self._near_candidates(records, local_radius)
        if near:
            center = near[0].record["x"]
        center = self._center(records) if center is None else np.asarray(center)
        lo, hi = (np.zeros(len(self.names)), np.ones(len(self.names))) if state["restart"] and not session else (
            np.maximum(0, center - radius), np.minimum(1, center + radius)
        )
        coverage = qmc.Sobol(len(self.names), scramble=True, seed=(self.seed + len(records)) % 2**32).random_base2(9)
        candidates = [*(lo + coverage * (hi - lo))]
        sources = ["覆盖"] * len(candidates)
        if not state["restart"]:
            for direction in self._directions(records):
                for scale in (-0.85, -0.50, -0.25, 0.25, 0.50, 0.85):
                    candidates.append(np.clip(center + scale * radius * direction, lo, hi))
                    sources.append("敏感方向")
        if self.grid_steps is not None:
            lower_ticks = np.ceil(np.nextafter(lo * self.grid_steps, -np.inf))
            upper_ticks = np.floor(np.nextafter(hi * self.grid_steps, np.inf))
            ticks = np.rint(np.asarray(candidates) * self.grid_steps)
            candidates = np.clip(ticks, lower_ticks, upper_ticks) / self.grid_steps
        local_sources = {}
        if len(near) > 1:
            # 保留前半池覆盖主信赖域，后半池按起点分配。各自按本地网格取整，
            # 避免把异地候选裁回主中心；总候选数、仿真预算和后续采集打分不变。
            start = len(coverage) // 2
            for gap, points in zip(near, np.array_split(coverage[start:], len(near))):
                origin = np.asarray(gap.record["x"])
                offsets = 2 * points - 1
                delta = offsets * local_radius
                if self.grid_steps is not None:
                    # 允许在信赖域内至少试一格；粗精度下的小扰动可能全部舍入回原点。
                    reach = np.minimum(np.maximum(local_radius * self.grid_steps, 1),
                                       radius * self.grid_steps)
                    ticks = np.floor(np.nextafter(reach, np.inf))
                    delta = np.clip(np.rint(offsets * reach), -ticks, ticks) / self.grid_steps
                candidates[start:start + len(points)] = self._snap(np.clip(origin + delta, 0, 1))
                if near_indices is not None:
                    local_sources.update(dict.fromkeys(range(start, start + len(points)), gap.record.get("index")))
                start += len(points)
        evaluated = {self._point_key(r["x"]) for r in records}
        seen_keys = evaluated.copy()
        pool, labels = [], []
        for i, (x, label) in enumerate(zip(candidates, sources)):
            key = self._point_key(x)
            if key not in seen_keys:
                pool.append(x)
                labels.append(label)
                seen_keys.add(key)
                if i in local_sources and local_sources[i] not in near_indices:
                    near_indices.append(local_sources[i])
        if not pool and self.grid_steps is not None and state["restart"] and not session:
            # 全域抽样仍可能错过最后几个空格。逐格反解序号，最多检查已测数加一格。
            sizes = [int(n) + 1 for n in self.grid_steps]
            for cell in range(min(prod(sizes), len(evaluated) + 1)):
                coords = []
                for size in sizes:
                    cell, tick = divmod(cell, size)
                    coords.append(tick)
                if tuple(coords) not in evaluated:
                    pool.append(np.asarray(coords) / self.grid_steps)
                    labels.append("覆盖")
                    break
        return pool, labels, evaluated

    def _search(self, state, extra_candidates=(), judge=None, extra_labels=None):
        """搜索阶段选点。候选池（覆盖点 + 敏感方向点，先过模块 2 的锁频投影）里逐个打分：没有可行点时分数是可行概率，
        有了可行点之后是期望改进 × 可行概率，再加上工作比约束的乘子；平局先比可行概率，再比离已评估点的距离。
        extra_candidates / judge / extra_labels 给名额点用（见 forced_point）：把它的坐标放进池里，换一份“GP 当时怎么判”的记录。
        会话期间（见 _challenger）：中心是被挡的高价值点或 LLM 换片区的落点、半径固定（两种中心各一个取值），采集函数以它的主目标
        为参照，找“可行且主目标不低于它”的点。"""
        records = state["records"]
        radius = state["radius"]
        session = self._challenger(state)
        center = None
        if session is not None:
            center = next(r["x"] for r in records if r["index"] == session["index"])
            radius = self.challenger["jumpRadius"] if session.get("source") == "llm" else self.challenger["radius"]
        near_indices = []
        pool, labels, seen = self._candidate_pool(state, center, radius, near_indices)
        resampled = []                  # 重采样的频率 GP：锁频投影和锚定预测共用，用到才拟合
        # 重启步豁免（lock.restartFree）开着时，重启那一步的候选池是全域的，不砍也不投影
        if len(pool) and self.lock_margin is not None and self.best(records) is not None \
                and not (self.lock_restart_free and state["restart"]):
            # 锁频投影只管引擎自己的候选池：名额点不投影，照原样交给采集函数
            pool, labels, resampled = self._lock_pool(state, pool, labels, seen, resampled, center=center)
        extra_added = 0
        extra_at = []                   # judge 用：每个外部候选在池里的位置（与已有点撞车的记 None）
        for n, x in enumerate(extra_candidates):
            key = self._point_key(x)
            if key not in seen:
                extra_at.append(len(pool))
                pool.append(np.asarray(x))
                labels.append(extra_labels[n] if extra_labels and n < len(extra_labels) else "名额点")
                seen.add(key)
                extra_added += 1
            else:
                extra_at.append(None)
        if not pool:
            if self.grid_steps is not None and not state["restart"]:
                if session is not None:
                    self._close_challenger(state, session)
                state["restart"] = True
                return self._search(state, extra_candidates, judge, extra_labels)
            raise RuntimeError("当前搜索域内没有可用的新候选点")
        pool = np.asarray(pool)
        seeking_band = self.seeking_band(records)
        log_probabilities = np.zeros(len(pool))
        frequency_prediction = raw_frequency = None
        frequency_sd = None
        anchored = None                # 用了锚定预测的候选点序号（开着才有），写进选点审计
        scoring_constraints = []
        constraint_info = {}
        admitted = self._admission_rows(records)      # 每个模型收哪些点，逐点写清为什么
        fits, skipped = {}, {}                        # 已拟合的模型与各候选点的预测；没拟合的原因
        for b in self.limits:
            key = f"constraint:{b.metric}"
            if seeking_band and b.metric == f"{self.frequency}_side_ratio":
                # 全部已观测的载频都在带外时，杂模比里算进了载频本身：先不按它排，等有了带内的证据再说
                skipped[key] = "尚无可信主峰在杂模统计窗内，杂模比可能包含载频本身，本步不按它排"
                continue
            scoring_constraints.append(b.metric)
            report, rows = admitted[key]["report"], admitted[key]["rows"]
            constraint_info[b.metric] = {"count": report["count"], "alpha": None}
            if not rows:
                log_probabilities += np.log(0.5)
                skipped[key] = report["reason"]
                continue
            model, _ = self._fit_entry(admitted[key]["plan"], rows)
            constraint_info[b.metric].update(alpha=model.alpha, noise_source=model.noise_source_)
            mu, sd = model.predict(pool, return_std=True)
            if b.metric == self.frequency:
                raw_frequency = mu
                mu, resampled, anchored = self._frequency_mean(records, rows, model, pool, mu, resampled)
                frequency_prediction, frequency_sd = mu, sd
            fits[key] = (model, mu, sd)
            if f"auxiliary:{b.metric}" in admitted:
                # 锁频投影、拉进带、锚定预测用的是同一份频率模型，准入结论也同一份
                fits[f"auxiliary:{b.metric}"] = (model, mu, sd)
            log_probabilities += log_interval_probability(mu, np.maximum(sd, np.finfo(float).tiny), b.low, b.high)
        best = self.best(records)
        objective = admitted[f"objective:{self.objective}"]
        objective_rows = objective["rows"]
        mu = sd = objective_gp = None
        if objective_rows:
            objective_gp, _ = self._fit_entry(objective["plan"], objective_rows)
            mu, sd = objective_gp.predict(pool, return_std=True)
            fits[f"objective:{self.objective}"] = (objective_gp, mu, sd)
        else:
            skipped[f"objective:{self.objective}"] = objective["report"]["reason"]
        distances = np.min(np.max(np.abs(pool[:, None, :] - np.array([r["x"] for r in records])[None, :, :]), axis=2), axis=1)
        if best and mu is not None:
            sd = np.maximum(sd, np.finfo(float).tiny)
            reference = best["objective"]
            if session is not None and self.sign * session["objective"] > self.sign * reference:
                reference = session["objective"]         # 挑战者会话：目标是可行且主目标不低于被挡点
            delta = self.sign * (mu - reference)
            z = delta / sd
            ei = np.maximum(delta * ndtr(z) + sd * np.exp(-0.5 * z * z) / np.sqrt(2 * np.pi), 0.0)
            scores = np.log(np.maximum(ei, np.finfo(float).tiny)) + log_probabilities
            strategy = "cEI"
        else:
            scores = log_probabilities
            strategy = "寻找可行点"
        adjustment = self._physics_adjustment(pool, best is not None)
        scores = scores + adjustment
        ranking = np.lexsort((distances, log_probabilities, scores))
        index = int(ranking[-1])
        coverage_index = next((int(i) for i in ranking[::-1] if labels[i] == "覆盖"), None)

        def model_ledger(i):
            """这一步选点时，每个模型收了多少点、为什么排除、在这个候选点上预测多少。"""
            return [self._ledger_item(admitted[entry["key"]]["plan"], admitted[entry["key"]]["report"],
                                      fits.get(entry["key"]), i, skip=skipped.get(entry["key"]),
                                      raw_frequency=raw_frequency, anchored=anchored)
                    for entry in self.model_plan()]

        def gp_snapshot(i):
            return {"objective": {"name": self.objective, "count": len(objective_rows),
                                  "alpha": objective_gp.alpha if objective_rows else None,
                                  "noise_source": objective_gp.noise_source_ if objective_rows else None,
                                  "sd": number(sd[i]) if sd is not None else None},
                    "constraints": constraint_info, "frequency": self.frequency,
                    "frequency_sd": number(frequency_sd[i]) if frequency_sd is not None else None}

        if judge is not None:
            # 名额点的裁判记录：它在当时 GP 眼里的样子。rank 是它在整个候选池里按采集值的名次
            rank_of = {int(i): k + 1 for k, i in enumerate(ranking[::-1])}
            for pos in extra_at:
                if pos is None:
                    judge.append({"duplicate": True})
                    continue
                i = int(pos)
                judge.append({
                    "gp": gp_snapshot(i),
                    "models": model_ledger(i),
                    "log_score": number(scores[i]), "log_feasible": number(log_probabilities[i]),
                    "feasible_prob": number(float(np.exp(log_probabilities[i]))),
                    "predicted_frequency": number(frequency_prediction[i]) if frequency_prediction is not None else None,
                    "frequency_sd": number(frequency_sd[i]) if frequency_sd is not None else None,
                    "predicted_objective": number(mu[i]) if mu is not None else None,
                    "objective_sd": number(sd[i]) if sd is not None else None,
                    "ei": number(ei[i]) if strategy == "cEI" else None,
                    "rank": rank_of[i], "pool": len(pool), "strategy": strategy,
                    "selected_label": labels[index], "llm_selected": int(pos) == index,
                    "best_objective": number(best["objective"]) if best else None,
                })

        def describe_choice(i):
            physical = self.physical(pool[i])
            return {
                "parameters": {name: physical[name] for name in self.names},
                "log_score": number(scores[i]),
                "predicted_frequency": number(frequency_prediction[i]) if frequency_prediction is not None else None,
                "predicted_objective": number(mu[i]) if mu is not None else None,
                **({"anchored": i in anchored} if anchored is not None else {}),
            }

        coverage_count = labels.count("覆盖")
        audit = {
            "gp": gp_snapshot(index),
            "models": model_ledger(index),      # 逐模型准入与这一步的预测（该点被评估之前）
            "coverage_count": coverage_count, "sensitivity_count": len(pool) - coverage_count - extra_added,
            "extra_candidates": extra_added,
            "selected_source": labels[index], "scoring_constraints": scoring_constraints,
            "coverage_choice": describe_choice(coverage_index) if coverage_index is not None else None,
            "selected_choice": describe_choice(index),
            **({"near_centers": near_indices} if near_indices else {}),
            **({"anchored_candidates": len(anchored)} if anchored is not None else {}),
        }
        if coverage_index is not None:
            audit["changed_choice"] = coverage_index != index
            audit["max_normalized_parameter_difference"] = float(np.max(np.abs(pool[index] - pool[coverage_index])))
        return self._point(pool[index], "search", labels[index], strategy=strategy, model="GP",
                           radius=radius, restart=state["restart"], acquisition=float(np.exp(scores[index])),
                           feasibility=float(np.exp(log_probabilities[index])), prediction=None if mu is None else float(mu[index]),
                           uncertainty=None if sd is None else float(sd[index]), selection_audit=audit,
                           **({"challenger": dict(session)} if session is not None else {}))

    def _physics_adjustment(self, pool, has_feasible):
        """工作比约束给每个候选的分数增量：工作比不在窗口内的候选乘 multiplier（有界乘子，取对数相加）。
        默认全程生效，throughout 为 False 时只在还没有可行点时生效。管子的参数还没读进来时（任务刚启动、管型描述失败）不生效。"""
        adjustment = np.zeros(len(pool))
        wr = self.physics.get("workingRatio")
        if wr is None or (has_feasible and not wr["throughout"]) or not self._tube_inputs_ready():
            return adjustment
        ratios = [self.working_ratio_at(x) for x in pool]
        return adjustment + np.array([0.0 if r is None or wr["low"] <= r <= wr["high"]
                                      else np.log(wr["multiplier"]) for r in ratios])

    def quota_step(self, state):
        """下一个搜索步的名额序号（1 起）；不在搜索阶段、这一步轮不到名额或名额已用完时返回 None。
        轮不轮得到，从最近一次 LLM 设计的搜索步数起（周期名额、卡住后的换片区都算，12-10）：每隔 every 步一个，
        一次都还没有过就从开局算起。LLM 没给出点、退回了采集函数的那一步不算。"""
        if not self.quota:
            return None
        own = [r for r in self.own_records(state) if r.get("phase") != "confirmation"]
        step = len(own) - len(self.initial) + 1
        if not 1 <= step <= self.search_calls:
            return None
        done = [i - len(self.initial) for i, r in enumerate(own, 1)
                if r.get("phase") == "search" and (r.get("quota") or {}).get("proposer") == "llm"]
        gap = step - (max(done) if done else 0)
        every = self.quota["every"]
        if gap < every or gap % every:
            return None
        ordinal = step // every
        return ordinal if ordinal <= self.quota["count"] else None

    def forced_point(self, state, x, label, quota):
        """名额点、换片区的落点：直接送去仿真，不经采集函数裁决。顺手让 GP 给它打一份裁判记录（当时的预测、可行概率、
        在候选池里的名次、GP 本来会选谁），事后用来区分是提议者错还是 GP 错。"""
        judge = []
        try:
            # 只问 GP 的意见。裁判试算不能消耗一次换中心机会或改写重启标记。
            probe = {**state, "challengers_tried": list(state.get("challengers_tried") or [])}
            self._search(probe, [np.asarray(x, dtype=float)], judge, extra_labels=[label])
        except RuntimeError:
            judge = []
        record = judge[0] if judge else None
        scored = bool(record) and not record.get("duplicate")
        return self._point(x, "search", label, strategy="换片区" if (quota or {}).get("role") == "jump" else "名额",
                           model="GP" if scored else "—",
                           radius=state["radius"], restart=state["restart"],
                           acquisition=float(np.exp(record["log_score"])) if scored and record["log_score"] is not None else 0.0,
                           feasibility=record["feasible_prob"] if scored else 0.0,
                           prediction=record["predicted_objective"] if scored else None,
                           uncertainty=record["objective_sd"] if scored else None,
                           quota=quota, selection_audit={"quota": quota, "gp_judge": record, "selected_source": label,
                                                         **({"gp": record["gp"]} if scored else {})})

    def propose(self, state, forced=None):
        """forced 是 (x, 标签, 名额信息) 时，这一步直接返回名额点（见 forced_point）。
        名额之后、采集函数之前，模块 1 有话要说就先走它（还没有可行点时的拉进带 / 救活）。
        卡住后请不请 LLM 换片区由任务运行器问 jump_wanted：进带模块走得动时它先走，换片区是最后一招。
        首次核验必须在所有复验之前，其他任务仍按原顺序先复验再开局。"""
        records = state["records"]
        if not records and self.config.get("bo_verify_baseline"):
            return self.initial[0]
        reused = self.reuse_evaluated(state)
        if reused < len(self.reuse_points):
            return self.reuse_points[reused]
        own = [r for r in self.own_records(state) if r.get("phase") != "confirmation"]
        count = len(own)
        if count < len(self.initial):
            return self.initial[count]
        if count < len(self.initial) + self.search_calls:
            if forced is not None:
                return self.forced_point(state, forced[0], forced[1], forced[2])
            tried_before = len(state.get("band_tried") or [])
            step = self._band_step(state)
            if step is not None:
                return step
            point = self._search(state)
            if len(state.get("band_tried") or []) > tried_before:
                # 进带模块试过但没走动、退回常规搜索的出发点记进记录里，保证离线从 records 重放时和活运行等价
                point["band_skipped"] = list(state["band_tried"][tried_before:])
            return point
        confirmation = len(records) - reused - count - self.prior_confirmations
        best = self.best(own)
        if best is None or confirmation >= self.confirm_calls:
            return None
        point = np.array(best["x"])
        label = "最佳候选复算"
        voltage = self.variable("voltage")
        if self.confirm_calls == 3 and voltage is not None:
            index = self.names.index(voltage)
            if not np.isclose(point[index], self.anchor[index]) and confirmation < 2:
                if confirmation == 0:
                    proposed = self.anchor.copy()
                    proposed[index] = point[index]
                    point, label = proposed, "基准结构 / 候选电压"
                else:
                    point[index], label = self.anchor[index], "候选结构 / 基准电压"
        return self._point(point, "confirmation", label, candidate_index=best["index"])

    def observe(self, state, proposal, raw, seconds, status=None):
        records = state["records"]
        before = self.best(records)
        metrics = {}
        if "error" not in raw and status not in {"interrupted", "solve_error"}:
            for name, value in raw.items():
                # 缺测时保留诊断原因，数值与绘图波形分别处理。
                if name.endswith(SIGNAL_SUFFIX) and isinstance(value, dict):
                    metrics[name] = value
                elif status != "unavailable" and (reading := number(value)) is not None:
                    metrics[name] = reading
        for name in self.targets:
            if self.metric(raw, name) is None:
                metrics.pop(name, None)
                method = self.targets[name].get("extractMethod", "time_mean")
                for suffix in DERIVED_SUFFIXES.get(method, ()):
                    if suffix != SIGNAL_SUFFIX:
                        metrics.pop(name + suffix, None)
        observation = {
            **proposal, **self.assess(raw, status), "index": len(records) + 1, "seconds": seconds,
            "metrics": metrics,
            "error": str(raw["error"]) if "error" in raw else None,
        }
        records.append(observation)
        state["pending"] = None
        # 本轮预留到此结束，后续重试只看已经落盘的 band / band_skipped。
        state.pop("band_tried", None)
        if proposal["phase"] == "search":
            self._observe_search(state, observation, before)
            observation["progress"]["failures"] = state["failures"]
        return observation

    def _observe_search(self, state, observation, before):
        # 已有解后的挑战者会话只需判断能否胜过当前解。某一项已实测越界就能判负，
        # 即使其它项不全也应消费会话步数，避免卡在同一中心。主搜索停滞计数不增加。
        rejected_in_session = (before is not None and observation.get("challenger")
                               and observation["status"] == "infeasible"
                               and any(b.violation(v) > 0 for b in self.limits
                                       if (v := observation["constraints"].get(b.metric)) is not None))
        if not rejected_in_session and not self._measured(observation):
            # 保留尝试和耗时，不计策略失败，不消费待重启标志或挑战者会话的有效步。
            observation["progress"] = {"kind": "unmeasured"}
            return
        improved = observation["feasible"] and (before is None or
            self._improved(observation["objective"], before["objective"]))
        if improved:
            observation["progress"] = {"kind": "first_feasible" if before is None else "improved"}
            state["sessions_failed"] = 0
        elif before is None and self.limits:
            observation["progress"] = self._constraint_progress(state["records"], observation)
        else:
            observation["progress"] = {"kind": "no_progress"}
        hit = observation["progress"]["kind"] != "no_progress"
        session = state.get("challenger")
        if hit:
            state["failures"] = 0
            if before is None and session is not None:
                session["progressed"] = True
        if observation.get("band"):
            return  # 进带不改信赖域和排队中的重启
        state["restart"] = False
        if (observation.get("quota") or {}).get("role") == "jump":
            self._land(state, observation)
            return
        if observation.get("quota"):
            return
        if observation.get("challenger") and session is not None:
            session["left"] -= 1
            if session["left"] <= 0 or (session.get("source") != "llm" and improved):
                self._close_challenger(state, session)
            return
        self._count(state, hit)

    def _improved(self, current, previous):
        return self.sign * (current - previous) > 1e-8 * abs(previous)

    def _count(self, state, hit):
        """常规搜索的一个 GP 步回来了。刷新了最佳可行点（还没有可行点时：更接近可行）就把卡住的计数清零，不然加一；
        主搜索的半径不变。bo.trust.shrink 开着时另外按 12-10 之前的规则改半径。"""
        if hit:
            state["failures"] = 0
        else:
            state["failures"] += 1
        if not self.trust["shrink"]:
            return
        if hit:
            state["shrink_failures"], state["successes"] = 0, state["successes"] + 1
            if state["successes"] >= 2:
                state["radius"] = min(0.85, state["radius"] * 1.5)
                state["successes"] = 0
        else:
            state["successes"] = 0
            state["shrink_failures"] = state.get("shrink_failures", 0) + 1
            if state["shrink_failures"] >= 4:
                state["radius"] *= 0.5
                state["shrink_failures"] = 0
                if state["radius"] < MIN_RADIUS:
                    state["radius"] = self.RADIUS
                    state["restart"] = True
