"""Sequential constrained BO with a task-local, optional online efficiency model."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from math import isfinite
import warnings

import numpy as np
from scipy.special import log_ndtr, ndtr
from scipy.stats import qmc
from sklearn.exceptions import ConvergenceWarning
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import Matern
from sklearn.neural_network import MLPRegressor


COLD_BO_TYPES = frozenset({"BO-COLD", "BO-ONLINE"})
FREQUENCY_METHODS = frozenset({"freq_peak", "time_fft"})
MIN_RADIUS = 0.035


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
        return max(self.low - value, value - self.high, 0.0)

    def scale(self, values):
        if isfinite(self.low) and isfinite(self.high) and self.high > self.low:
            return self.high - self.low
        finite_limits = [abs(v) for v in (self.low, self.high) if isfinite(v)]
        return max(float(np.ptp(values)) if len(values) else 0.0, *finite_limits, 1e-9)


def gp(x, y, length_scale_prior=None, physics_prior=None):
    """带 ARD、噪声学习与物理先验均值的 GP。

    length_scale_prior: 初始长度尺度向量（敏感度梯度预热）。
    physics_prior: 可调用 (x_norm -> y_physics)，返回物理公式预测值。
        GP 只学 y - physics_prior(x) 的残差；预测时加回物理基线。
        残差比原始信号更平滑，稀疏数据下 GP 表现更好。
    """
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    n_vars = x.shape[1] if x.ndim > 1 else 1
    if length_scale_prior is not None:
        init_ls = np.asarray(length_scale_prior, dtype=float)
    else:
        init_ls = np.full(n_vars, 0.3)
    noise_floor = max(float(np.var(y)) * 0.01, 1e-4)
    if physics_prior is not None:
        baseline = np.array([physics_prior(xi) for xi in x], dtype=float)
        residual = y - baseline
    else:
        baseline = None
        residual = y
    model = GaussianProcessRegressor(
        kernel=Matern(length_scale=init_ls, length_scale_bounds=(1e-2, 1e2), nu=2.5),
        normalize_y=True, alpha=noise_floor, optimizer="fmin_l_bfgs_b",
        n_restarts_optimizer=2, random_state=42,
    ).fit(x, residual)
    if baseline is not None:
        return PhysicsGPWrapper(model, physics_prior)
    return model


class PhysicsGPWrapper:
    """GP + 物理先验均值的透明包装：predict 返回 物理 + GP 残差。"""

    def __init__(self, gp_model, physics_fn):
        self.gp = gp_model
        self.physics = physics_fn

    def predict(self, x, return_std=False):
        x = np.asarray(x, dtype=float)
        base = np.array([self.physics(xi) for xi in x])
        if return_std:
            mu, sd = self.gp.predict(x, return_std=True)
            return mu + base, sd
        return self.gp.predict(x) + base


def log_interval_probability(mu, sd, low, high):
    a, b = (low - mu) / sd, (high - mu) / sd
    # Reflect the positive tail to avoid subtracting two CDF values rounded to one.
    upper = log_ndtr(np.where(a > 0, -a, b))
    lower = log_ndtr(np.where(a > 0, -b, a))
    with np.errstate(divide="ignore", invalid="ignore"):
        return upper + np.log(-np.expm1(lower - upper))


def network_predict(snapshot, x):
    hidden = np.tanh(np.asarray(x) @ snapshot["weights"][0] + snapshot["biases"][0])
    scaled = (hidden @ snapshot["weights"][1] + snapshot["biases"][1]).ravel()
    return snapshot["mean"] + snapshot["scale"] * scaled


class ColdBO:
    def __init__(self, config):
        self.config = config
        self.online = config["algo"]["type"] == "BO-ONLINE"
        options = config["algo"].get("bo") or {}
        self.seed = int(options.get("seed", 7))
        self.search_calls = int(config["algo"]["nGen"])
        self.confirm_calls = int(options.get("confirmationCount", 3))
        self.pause_after_sensitivity = options.get("pauseAfterSensitivity", False)
        self.step = required_number(options.get("perturbation", 0.10), "扰动比例")
        self.centered_slot = bool(options.get("centeredSlot", False))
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
        if len(set(parameter_names)) != len(parameter_names) or any(not n.strip() for n in parameter_names):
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
            self._setup_slot(baseline)

        targets = config.get("targetsList") or []
        names = [t.get("name", "") for t in targets]
        if any(not isinstance(n, str) or not n.strip() or n == "_bo" for n in names) or len(set(names)) != len(names):
            raise ValueError("目标名称必须非空且唯一")
        self.targets = {}
        for t in targets:
            path = t.get("path") or ""
            if not isinstance(path, str):
                raise ValueError("CST 结果路径必须为文本")
            if path.strip():
                multiplier = required_number(t.get("multiplier", 1), t["name"] + "量纲系数")
                if not multiplier or (t.get("extractMethod") in FREQUENCY_METHODS and multiplier < 0):
                    raise ValueError(f"{t['name']} 量纲系数无效")
                self.targets[t["name"]] = {**t, "path": path.strip(), "multiplier": multiplier}
        candidates = [t for t in self.targets.values() if t.get("mode") in {"maximize", "minimize"}]
        primary = options.get("objective") or next(
            (t["name"] for t in candidates if "效率" in t["name"] or "efficien" in t["name"].lower()),
            candidates[0]["name"] if candidates else None,
        )
        if primary not in {t["name"] for t in candidates}:
            raise ValueError("请指定一个带结果路径、模式为最大化或最小化的 BO 主目标")
        self.objective = primary
        self.sign = 1 if self.targets[primary]["mode"] == "maximize" else -1
        self.mode_metric = options.get("modeMetric") or None
        if self.mode_metric and self.mode_metric not in self.targets:
            raise ValueError("目标模式判据必须对应一个配置了结果路径的输出")
        self.limits = self._limits()
        self.frequency = next((t["name"] for t in self.targets.values()
                               if t.get("mode") == "target" and t.get("extractMethod") in FREQUENCY_METHODS), None)
        # 所有"逼近定值"型目标及其中心：方向生成按 mode 驱动，与指标名、提取方法无关
        self.target_centers = {
            t["name"]: float(t["target_val"]) for t in self.targets.values()
            if t.get("mode") == "target" and t.get("target_val") is not None}
        # 开局设计：axial（默认，基准点加轴向扰动加联合扰动）或 hybrid（铺开点加基准点附近的联合扰动）。
        # hybrid 用于可行区只占参数框很小一部分的场合：随机点看全局，联合点给出基准点附近的方向。
        self.init_design = str(options.get("initDesign", "axial")).lower()
        if self.init_design not in {"axial", "hybrid"}:
            raise ValueError("初始设计类型只能是 axial 或 hybrid")
        self.hybrid_random = int(options.get("hybridRandom", 10))
        if self.hybrid_random < 1:
            raise ValueError("混合初始设计的铺开点数须为正")
        self.warm_points = []   # 归一化坐标的开局建议点，由任务运行器在首次读取 initial 之前设置
        # 还没有可行点时生效的有界先验：某变量低于下限的候选，分数乘以 multiplier（0 到 1）
        self.stage_a_priors = []
        for prior in options.get("stageAPriors") or []:
            name = prior.get("name") if isinstance(prior, dict) else None
            below = required_number(prior.get("below"), "先验下限") if isinstance(prior, dict) else None
            multiplier = required_number(prior.get("multiplier"), "先验乘子") if isinstance(prior, dict) else None
            if name not in self.names or not 0 <= below <= 1 or not 0 < multiplier <= 1:
                raise ValueError("可行前先验的变量名、下限或乘子无效")
            self.stage_a_priors.append({"index": self.names.index(name), "below": below, "multiplier": multiplier})
        # 带内靠近偏好：逼近定值型目标（如频率）进了带以后，再按"预测值离带中心的距离"加分，越近分越高，
        # 到带边为止（带外由区间概率负责）。默认关闭；开启时给 {"weight": (0,1], "scale": >0}，scale 是半带宽的倍数。
        self.target_pull_weight = 0.0
        self.target_pulls = {}
        pull = options.get("targetPull")
        if pull is not None:
            weight = required_number(pull.get("weight"), "靠近偏好权重") if isinstance(pull, dict) else None
            scale = required_number(pull.get("scale", 1.0), "靠近偏好尺度") if isinstance(pull, dict) else None
            if weight is None or not 0 < weight <= 1 or scale is None or scale <= 0:
                raise ValueError("靠近偏好须是一个含 weight (0,1] 与正尺度 scale 的对象")
            bands = {b.metric: b for b in self.limits}
            self.target_pull_weight = weight
            self.target_pulls = {metric: ((b.low + b.high) / 2, scale * (b.high - b.low) / 2)
                                 for metric, b in bands.items() if metric in self.target_centers
                                 and np.isfinite(b.low) and np.isfinite(b.high)}
        # 归档的轴向灵敏度（物理单位）：{指标: {变量: 斜率}}。混合开局里没有轴向扰动点，当前运行算不出敏感度时
        # _sensitivities 回退到它——核先验、方向候选、运行中的 LLM 提示词由此拿到敏感度。由任务运行器设置。
        self.archived_slopes = {}
        self._initial = None   # 惰性求值：初始设计在首次访问时生成，
        self._max_calls = None  # 让任务启动时的 agent 语义绑定（配对提案缓存）能赶上

    @property
    def initial(self):
        if self._initial is None:
            self._initial = self._initial_points()
        return self._initial

    @property
    def max_calls(self):
        if self._max_calls is None:
            self._max_calls = len(self.initial) + self.search_calls + self.confirm_calls
        return self._max_calls

    def rebuild_initial(self):
        """按当前的 warm_points 重建初始点表并重算预算，返回 (重建前的点数, 重建后的点数)。
        给“基准点先仿真、之后再请 LLM 给建议点”的流程用：第 1 个点（基准）已经评估过，重建后它仍在第 1 位，
        建议点从第 2 位起；没有建议点时就是纯铺开开局。"""
        before = len(self.initial)
        self._initial, self._max_calls = None, None
        return before, len(self.initial)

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
        if "slot_z2" not in self.names or "slot_z1" not in self.fixed:
            raise ValueError("保持耦合缝中心时须优化 slot_z2，并将 slot_z1 设为固定参数")
        index = self.names.index("slot_z2")
        self.slot_sum = self.fixed["slot_z1"] + baseline[index]
        if self.parameter_decimals is not None:
            self.slot_sum = round(float(self.slot_sum), self.parameter_decimals)
        lower, upper = self.low[index], self.high[index]
        height = self.fixed.get("anode_h")
        if "anode_h" in self.names:
            height = self.low[self.names.index("anode_h")]
        if lower <= self.slot_sum / 2 or upper > self.slot_sum or (
            height is not None and upper > height
        ):
            raise ValueError("slot_z2 范围须保证缝长为正、slot_z1 ≥ 0 且 slot_z2 不超过阳极高度")

    def physical(self, x):
        values = self.low + self.width * x
        if self.grid_steps is not None:
            values = (self.grid_offset + np.rint(self.grid_steps * x)) / self.grid_scale
        parameters = {**self.fixed, **dict(zip(self.names, values.tolist()))}
        if self.centered_slot:
            slot_start = self.slot_sum - parameters["slot_z2"]
            if self.parameter_decimals is not None:
                slot_start = round(float(slot_start), self.parameter_decimals)
            parameters["slot_z1"] = slot_start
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
            bounds = t.get("constraints") or {}
            if name not in self.targets:
                if t.get("mode") == "target" or bounds.get("enable"):
                    raise ValueError(f"约束指标 {name} 缺少 CST 结果路径")
                continue
            if t.get("mode") == "target":
                center = required_number(t.get("target_val"), name + "目标值")
                tol = required_number(t.get("tolerance"), name + "容差")
                if tol <= 0:
                    raise ValueError(f"{name} 的 BO 目标容差须大于零")
                hard_tolerance = bounds.get("max_diff") if bounds.get("enable") else None
                if hard_tolerance is not None:
                    hard_tolerance = required_number(hard_tolerance, name + "最大偏离容差")
                    if hard_tolerance <= 0:
                        raise ValueError(f"{name} 的最大偏离容差须大于零")
                    tol = min(tol, hard_tolerance)
                add(name, name, low=center - tol, high=center + tol)
            if bounds.get("enable"):
                if bounds.get("min") is not None or bounds.get("max") is not None:
                    add(name, name, bounds.get("min"), bounds.get("max"))
                if bounds.get("max_fluc") is not None:
                    if t.get("extractMethod", "time_mean") != "time_mean":
                        raise ValueError(f"{name} 的波动约束需要稳态均值提取规则")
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
        if self.mode_metric:
            add(self.mode_metric, self.mode_metric, low=1.0, required=True)
        return list(limits.values())

    def metric(self, raw, key, parent=None):
        parent = parent or key
        base = number(raw.get(parent))
        if base is None or (self.targets[parent].get("extractMethod") in FREQUENCY_METHODS and base <= 0):
            return None
        return number(raw.get(key))

    def assess(self, raw, status=None):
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

    @staticmethod
    def _point(x, phase, label, **metadata):
        return {"x": np.asarray(x).tolist(), "phase": phase, "label": label, **metadata}

    def _initial_points(self):
        points = [self._point(self.anchor, "baseline", "基准")]
        axis = {}
        if self.init_design == "hybrid":
            # 铺开点（拉丁超立方），其中前几个换成任务运行器给的开局建议点；没有轴向点，
            # 所以搜索阶段没有核先验和梯度方向，只有下面联合扰动给出的方向。
            design = qmc.LatinHypercube(len(self.names), scramble=True, seed=self.seed).random(self.hybrid_random)
            seen = {self._point_key(self.anchor)}
            for k in range(self.hybrid_random):
                if k < len(self.warm_points):
                    x = self._snap(np.clip(np.asarray(self.warm_points[k], dtype=float), 0.0, 1.0))
                    label = "开局建议"
                    if self._point_key(x) in seen:
                        x = self._snap(design[k])
                        label = "铺开"
                else:
                    x = self._snap(design[k])
                    label = "铺开"
                if self._point_key(x) in seen:
                    continue
                seen.add(self._point_key(x))
                points.append(self._point(x, "sensitivity", label))
        else:
            for i, name in enumerate(self.names):
                for direction in (-1, 1):
                    x = self.anchor.copy()
                    x[i] = np.clip(x[i] + direction * self.step, 0.0, 1.0)
                    x = self._snap(x)
                    if np.isclose(x[i], self.anchor[i], atol=1e-9, rtol=0):
                        continue
                    axis[(i, direction)] = x[i]
                    points.append(self._point(x, "sensitivity", f"{name} {'+' if direction > 0 else '−'}", axis=i))
        pairs = []
        if ((self.config.get("algo", {}).get("bo") or {}).get("lawAssist") or {}).get("pairs"):
            # 规律库/agent 提案驱动的配对选择（config 开关保证实验可归因）
            try:
                from .lawlib import suggest_pairs
                pairs = [(self.names.index(a), self.names.index(b))
                         for a, b in suggest_pairs(self.names, values=self.physical(self.anchor))]
            except Exception:  # noqa: BLE001 规律库不可用时回退硬编码
                pairs = []
        if not pairs:
            pairs = [(self.names.index(a), self.names.index(b))
                     for a, b in (("anode_cavity_r", "slot_angle"), ("cathode_r", "Va"))
                     if a in self.names and b in self.names]
        if not pairs and len(self.names) > 1:
            pairs = [(0, 1)]
        for i, j in pairs:
            for d in (-1, 1):
                x = self.anchor.copy()
                if self.init_design == "hybrid":
                    x[i] = np.clip(x[i] + d * self.step, 0.0, 1.0)
                    x[j] = np.clip(x[j] + d * self.step, 0.0, 1.0)
                    x = self._snap(x)
                    if (np.isclose(x[i], self.anchor[i], atol=1e-9, rtol=0)
                            or np.isclose(x[j], self.anchor[j], atol=1e-9, rtol=0)):
                        continue
                elif (i, d) in axis and (j, d) in axis:
                    x[i], x[j] = axis[i, d], axis[j, d]
                else:
                    continue
                points.append(self._point(x, "sensitivity", f"联合扰动 {self.names[i]} / {self.names[j]}", pair=[i, j]))
        return points

    @staticmethod
    def new_state():
        return {"records": [], "pending": None, "radius": 0.35, "successes": 0,
                "failures": 0, "restart": False, "training_seen": 0, "network": None,
                "predictor_errors": []}

    def best(self, records):
        return max((r for r in records if r["feasible"]),
                   key=lambda r: self.sign * r["objective"], default=None)

    def _center(self, records):
        best = self.best(records)
        if best:
            return np.array(best["x"])
        nearest = self._nearest_constraints(records)
        return np.array(nearest["x"]) if nearest else self.anchor

    def _nearest_constraints(self, records):
        if not self.limits:
            return None
        complete = [r for r in records if all(r["constraints"][b.metric] is not None for b in self.limits)]
        scales = [b.scale([r["constraints"][b.metric] for r in complete]) for b in self.limits]
        return min(complete, default=None, key=lambda r: sum(
            b.violation(r["constraints"][b.metric]) / s for b, s in zip(self.limits, scales)
        ))

    def _sensitivities(self, records, metric):
        def response(record):
            return self.metric(record["metrics"], metric)

        base = response(records[0]) if records else None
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
            elif metric in self.archived_slopes and name in self.archived_slopes[metric]:
                # 当前运行在这个变量上没有轴向记录（混合开局）：用同一根管子归档的斜率，换成当前的归一化坐标
                grads[i] = self.archived_slopes[metric][name] * self.width[i]
                known.append(name)
        return grads, known

    def sensitivity_report(self, records):
        output = {}
        for name in self.targets:
            grad, known = self._sensitivities(records, name)
            output[name] = {name_: float(grad[i]) for i, name_ in enumerate(self.names) if name_ in known}
        return output

    def interaction_report(self, records):
        """配对扰动交互项（每指标）。只读 records，不改任何状态。

        返回 {metric: {(name_a, name_b, 方向正负): {"main_a","main_b","joint","interaction","ratio"}}}，
        其中 交互项 = 联合变化 - 主效应a - 主效应b；ratio = |交互| / max(|主效应和|, 1e-12)。
        无配对点或数据不全时返回 {}。
        """
        output = {}
        if not records:
            return output
        base_rec = records[0]
        for metric in self.targets:
            base = self.metric(base_rec.get("metrics") or {}, metric)
            if base is None:
                continue
            axis, pair = {}, {}
            for r in records[1:]:
                v = self.metric(r.get("metrics") or {}, metric)
                if v is None:
                    continue
                if r.get("axis") is not None:
                    axis[(r["axis"], 1 if r["x"][r["axis"]] > base_rec["x"][r["axis"]] else -1)] = v
                elif r.get("pair"):
                    i, j = r["pair"]
                    pair[(i, j, 1 if r["x"][i] > base_rec["x"][i] else -1)] = v
            for (i, j, s), pij in pair.items():
                pi, pj = axis.get((i, s)), axis.get((j, s))
                if pi is None or pj is None:
                    continue
                main_a, main_b = pi - base, pj - base
                joint = pij - base
                inter = joint - main_a - main_b
                output.setdefault(metric, {})[(self.names[i], self.names[j], s)] = {
                    "main_a": main_a, "main_b": main_b, "joint": joint,
                    "interaction": inter,
                    "ratio": abs(inter) / max(abs(main_a + main_b), 1e-12)}
        return output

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
            if np.linalg.norm(tangent) > 1e-10 * max(1, np.linalg.norm(grad)):
                dirs.append(tangent)
        base = self.metric(records[0]["metrics"], self.objective) if records else None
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
        """全部已观测载频都在带外时为真——此时评分退化为可行概率，是 LLM 建议的扳机之一。"""
        frequency_limit = next((b for b in self.limits if b.metric == self.frequency), None)
        return frequency_limit is not None and not any(
            frequency_limit.violation(value) == 0 for r in records
            if (value := r["constraints"].get(self.frequency)) is not None
        )

    # 物理先验总开关：离线验证(2026-11-22)表明 ARD 已隐式学到物理关系，
    # 叠加粗物理公式反而引入偏差(功率 MAE 0.299→0.383)。仅在宽参数框/新器件
    # 场景下手动置 True 启用；默认 False 保证不被意外触发。
    PHYSICS_PRIOR_ENABLED = False

    def _fit_physics_prior(self, records):
        """从已有实算数据拟合物理先验公式，返回 (objective_fn, freq_fn or None)。

        默认不激活（PHYSICS_PRIOR_ENABLED=False），需手动开启。
        激活条件: 变量覆盖范围 > 归一化量程的 40%（窄敏感度数据拟合出的
        系数不稳定，是 2026-11-22 离线验证中先验反而恶化的根因）。
        """
        idx_cav_r = self.names.index("anode_cavity_r") if "anode_cavity_r" in self.names else None
        idx_cav_ang = self.names.index("anode_cavity_angle") if "anode_cavity_angle" in self.names else None
        idx_cath = self.names.index("cathode_r") if "cathode_r" in self.names else None
        idx_slot_z2 = self.names.index("slot_z2") if "slot_z2" in self.names else None
        idx_slot_ang = self.names.index("slot_angle") if "slot_angle" in self.names else None
        idx_va = self.names.index("Va") if "Va" in self.names else None

        def _phys(x):
            p = self.physical(x)
            return p

        obj_fn, freq_fn = None, None
        if not self.PHYSICS_PRIOR_ENABLED:
            return obj_fn, freq_fn

        # 参数覆盖检查：变量实际使用的归一化范围须 > 40%，否则拟合不稳
        if records:
            xs = np.array([r["x"] for r in records])
            coverage = np.ptp(xs, axis=0)
            if np.any(coverage < 0.4):
                return obj_fn, freq_fn

        # 目标先验（功率型）
        if idx_cath is not None and idx_va is not None:
            xs, ys = [], []
            for r in records:
                if r["objective"] is None:
                    continue
                p = _phys(r["x"])
                xs.append(p["cathode_r"] * p["Va"] / 1e6)  # 归一化
                ys.append(r["objective"])
            if len(xs) >= 6:
                a, b = np.polyfit(xs, ys, 1)
                r = abs(np.corrcoef(xs, ys)[0, 1]) if len(set(xs)) > 1 else 0
                if r > 0.5:
                    obj_fn = lambda x, _a=a, _b=b: _a * (_phys(x)["cathode_r"] * _phys(x)["Va"] / 1e6) + _b

        # 频率先验（LC 谐振型）
        freq_limit = next((lim for lim in self.limits if lim.metric == self.frequency), None)
        if freq_limit is not None and idx_cav_r is not None:
            xs, ys = [], []
            for r in records:
                v = r["constraints"].get(self.frequency)
                if v is None:
                    continue
                p = _phys(r["x"])
                cap = p["anode_cavity_r"] * p.get("anode_cavity_angle", 16) / 100
                if idx_slot_z2 is not None:
                    cap += p["slot_z2"] * p.get("slot_angle", 10) / 1000
                xs.append(1.0 / np.sqrt(cap))
                ys.append(v)
            if len(xs) >= 6 and len(set(xs)) > 1:
                a, b = np.polyfit(xs, ys, 1)
                r = abs(np.corrcoef(xs, ys)[0, 1])
                if r > 0.5:
                    freq_fn = lambda x, _a=a, _b=b: _a / np.sqrt(
                        _phys(x)["anode_cavity_r"] * _phys(x).get("anode_cavity_angle", 16) / 100
                        + _phys(x).get("slot_z2", 33) * _phys(x).get("slot_angle", 10) / 1000
                    ) + _b

        return obj_fn, freq_fn

    def _kernel_prior(self, records):
        """敏感度梯度 -> GP 初始长度尺度先验：灵敏度高的变量走小步（短长度尺度）。"""
        grads, known = self._sensitivities(records, self.objective)
        if not known:
            return None
        norm = np.linalg.norm(grads)
        if norm < 1e-9:
            return None
        rel = grads / norm  # 各变量相对灵敏度 ∈ [0,1]
        # 灵敏度高 → 长度尺度小（0.1）；灵敏度低 → 长度尺度大（0.5）
        return np.clip(0.5 - 0.4 * np.abs(rel), 0.1, 0.5)

    def _search(self, state, extra_candidates=(), judge=None):
        """搜索阶段选点。judge 是 list 时，按 extra_candidates 的顺序为每个外部候选追加一条“当时的裁判记录”
        （GP 预测、可行概率、采集值、在全部候选里的名次），用于影子评估：事后区分是 LLM 错还是 GP 错。"""
        records = state["records"]
        center = self._center(records)
        radius = state["radius"]
        ls_prior = self._kernel_prior(records)
        obj_prior, freq_prior = self._fit_physics_prior(records)
        lo, hi = (np.zeros(len(self.names)), np.ones(len(self.names))) if state["restart"] else (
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
        seen = {self._point_key(r["x"]) for r in records}
        pool, labels = [], []
        for x, label in zip(candidates, sources):
            key = self._point_key(x)
            if key not in seen:
                pool.append(x)
                labels.append(label)
                seen.add(key)
        # LLM 建议候选：落点已在 land 阶段完成 clip/量化，这里只做与池的撞车去重
        llm_added = 0
        extra_at = []                       # judge 用：每个外部候选在池里的位置（与已有点撞车的记 None）
        for x in extra_candidates:
            key = self._point_key(x)
            if key not in seen:
                extra_at.append(len(pool))
                pool.append(np.asarray(x))
                labels.append("LLM建议")
                seen.add(key)
                llm_added += 1
            else:
                extra_at.append(None)
        if not pool:
            if self.grid_steps is not None and not state["restart"]:
                state["restart"] = True
                return self._search(state, extra_candidates, judge)
            raise RuntimeError("当前搜索域内没有可用的新候选点")
        pool = np.asarray(pool)
        seeking_band = self.seeking_band(records)
        log_probabilities = np.zeros(len(pool))
        log_pull = np.zeros(len(pool))
        frequency_prediction = None
        frequency_sd = None
        scoring_constraints = []
        for b in self.limits:
            # With every observed carrier off band, the side ratio includes that carrier.
            # Rank these candidates by frequency and the other constraints until in-band evidence exists.
            if seeking_band and b.metric == f"{self.frequency}_side_ratio":
                continue
            scoring_constraints.append(b.metric)
            rows = [r for r in records if r["constraints"][b.metric] is not None]
            if not rows:
                log_probabilities += np.log(0.5)
                continue
            constraint_prior = freq_prior if b.metric == self.frequency else None
            mu, sd = gp([r["x"] for r in rows], [r["constraints"][b.metric] for r in rows],
                       length_scale_prior=ls_prior,
                       physics_prior=constraint_prior).predict(pool, return_std=True)
            if b.metric == self.frequency:
                frequency_prediction, frequency_sd = mu, sd
            log_probabilities += log_interval_probability(mu, np.maximum(sd, 1e-12), b.low, b.high)
            if b.metric in self.target_pulls:
                log_pull += self._target_pull(b.metric, mu)
        best = self.best(records)
        rows = [r for r in records if r["objective"] is not None]
        model = "GP"
        mu = sd = None
        ensemble_weight = None
        if rows:
            x = np.array([r["x"] for r in rows])
            y = np.array([r["objective"] for r in rows])
            mu, sd = gp(x, y, length_scale_prior=ls_prior,
                       physics_prior=obj_prior).predict(pool, return_std=True)
            net = state.get("network")
            if net and net["accepted"]:
                w = self._ensemble_weight(state)
                ensemble_weight = round(float(w), 3)
                residual_mu, residual_sd = gp(x, y - network_predict(net, x)).predict(pool, return_std=True)
                near = np.min(np.max(np.abs(pool[:, None, :] - x[None, :, :]), axis=2), axis=1) <= radius
                hybrid_mu = network_predict(net, pool) + residual_mu
                hybrid_sd = np.maximum(residual_sd, 1e-12)
                # 两成分混合均值，方差含 w(1-w)(mu_h-mu_g)^2 分歧项——两模型打架时自动放大探索
                blend_mu = w * hybrid_mu + (1 - w) * mu
                var = w * hybrid_sd ** 2 + (1 - w) * np.maximum(sd, 1e-12) ** 2 \
                    + w * (1 - w) * (hybrid_mu - mu) ** 2
                mu = np.where(near, blend_mu, mu)
                sd = np.where(near, np.sqrt(var), sd)
                model = "ANN+GP"
        distances = np.min(np.max(np.abs(pool[:, None, :] - np.array([r["x"] for r in records])[None, :, :]), axis=2), axis=1)
        if best and mu is not None:
            sd = np.maximum(sd, 1e-12)
            delta = self.sign * (mu - best["objective"])
            z = delta / sd
            ei = np.maximum(delta * ndtr(z) + sd * np.exp(-0.5 * z * z) / np.sqrt(2 * np.pi), 0.0)
            scores = np.log(np.maximum(ei, np.finfo(float).tiny)) + log_probabilities
            strategy = "cEI"
        else:
            scores = log_probabilities
            strategy = "寻找可行点"
        adjustment = self._stage_a_adjustment(pool, best is not None)
        scores = scores + log_pull + adjustment
        ranking = np.lexsort((distances, log_probabilities, scores))
        index = int(ranking[-1])
        coverage_index = next((int(i) for i in ranking[::-1] if labels[i] == "覆盖"), None)
        if judge is not None:
            # 影子评估的裁判记录：外部候选在当时 GP 眼里的样子。rank 是它在整个候选池里按采集值的名次
            rank_of = {int(i): k + 1 for k, i in enumerate(ranking[::-1])}
            for pos in extra_at:
                if pos is None:
                    judge.append({"duplicate": True})
                    continue
                i = int(pos)
                judge.append({
                    "log_score": number(scores[i]), "log_feasible": number(log_probabilities[i]),
                    "feasible_prob": number(float(np.exp(log_probabilities[i]))),
                    "predicted_frequency": number(frequency_prediction[i]) if frequency_prediction is not None else None,
                    "frequency_sd": number(frequency_sd[i]) if frequency_sd is not None else None,
                    "predicted_objective": number(mu[i]) if mu is not None else None,
                    "objective_sd": number(sd[i]) if sd is not None else None,
                    "ei": number(float(np.exp(scores[i] - log_probabilities[i] - log_pull[i] - adjustment[i]))),
                    "rank": rank_of[i], "pool": len(pool), "strategy": strategy,
                    "selected_label": labels[index], "llm_selected": int(pos) == index,
                    "best_objective": number(best["objective"]) if best else None,
                })

        def describe_choice(i):
            physical = self.physical(pool[i])
            return {
                "parameters": {name: physical[name] for name in self.names},
                "log_score": number(scores[i]),
                **({"target_pull": number(log_pull[i])} if self.target_pulls else {}),
                "predicted_frequency": number(frequency_prediction[i]) if frequency_prediction is not None else None,
                "predicted_objective": number(mu[i]) if mu is not None else None,
            }

        coverage_count = labels.count("覆盖")
        audit = {
            "coverage_count": coverage_count, "sensitivity_count": len(pool) - coverage_count - llm_added,
            "llm_candidates": llm_added,
            "selected_source": labels[index], "scoring_constraints": scoring_constraints,
            "coverage_choice": describe_choice(coverage_index) if coverage_index is not None else None,
            "selected_choice": describe_choice(index),
        }
        if coverage_index is not None:
            audit["changed_choice"] = coverage_index != index
            audit["max_normalized_parameter_difference"] = float(np.max(np.abs(pool[index] - pool[coverage_index])))
        if model == "ANN+GP" and not near[index]:
            model = "GP"
        return self._point(pool[index], "search", labels[index], strategy=strategy, model=model,
                           radius=radius, restart=state["restart"], acquisition=float(np.exp(scores[index])),
                           feasibility=float(np.exp(log_probabilities[index])), prediction=None if mu is None else float(mu[index]),
                           uncertainty=None if sd is None else float(sd[index]), selection_audit=audit,
                           ensemble_weight=ensemble_weight)

    ERROR_WINDOW = 5

    def _target_pull(self, metric, mu):
        """带内靠近偏好的对数加分：预测值在带中心为 0，到带边为 -weight，带外封顶在带边的值。"""
        center, half = self.target_pulls[metric]
        return -self.target_pull_weight * np.minimum(((mu - center) / half) ** 2, 1.0)

    def _stage_a_adjustment(self, pool, has_feasible):
        """还没有可行点时，可行前先验给每个候选的分数增量（有界乘子的对数）；已有可行点则全零。"""
        adjustment = np.zeros(len(pool))
        if has_feasible:
            return adjustment
        for prior in self.stage_a_priors:
            adjustment = adjustment + np.where(pool[:, prior["index"]] < prior["below"],
                                               np.log(prior["multiplier"]), 0.0)
        return adjustment

    def _ensemble_weight(self, state):
        """近 ERROR_WINDOW 个实测点的两预测器误差 -> 混合权重。

        w = err_GP / (err_GP + err_hybrid)：GP 近期误差越大，混合模型话语权越高；
        误差交叉时权重平滑过渡，不再全押一边。无历史时各 0.5。
        """
        errors = state.get("predictor_errors") or []
        if not errors:
            return 0.5
        gp_err = float(np.mean([e["gp"] for e in errors]))
        hybrid_err = float(np.mean([e["hybrid"] for e in errors]))
        if gp_err + hybrid_err <= 0:
            return 0.5
        return float(np.clip(gp_err / (gp_err + hybrid_err), 0.0, 1.0))

    def score_predictors(self, state):
        """在最新实测点上记录 GP 与 ANN+GP（同配方重训）的留出误差，供权重在线更新。

        用"不含最新点的全部历史行"重训两个预测器再预测该点——真实的样本外误差。
        复核点与目标缺失的点不参与统计。
        """
        records = state["records"]
        if len(records) < 2:
            return
        target = records[-1]
        rows = [r for r in records[:-1]
                if r["objective"] is not None and r["phase"] != "confirmation"]
        if target["objective"] is None or target["phase"] == "confirmation" or len(rows) < 4:
            return
        x = np.array([r["x"] for r in rows])
        y = np.array([r["objective"] for r in rows])
        x_new = np.asarray(target["x"])[None, :]
        gp_err = float(abs(gp(x, y).predict(x_new)[0] - target["objective"]))
        mean, scale = float(y.mean()), float(y.std())
        if scale < 1e-9:
            return
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ConvergenceWarning)
            net = MLPRegressor(hidden_layer_sizes=(12,), activation="tanh", solver="lbfgs",
                               alpha=0.05, max_iter=180, random_state=self.seed)
            net.fit(x, (y - mean) / scale)
        snapshot = {"mean": mean, "scale": scale, "weights": [a.tolist() for a in net.coefs_],
                    "biases": [a.tolist() for a in net.intercepts_], "samples": len(rows)}
        residual = y - network_predict(snapshot, x)
        hybrid = network_predict(snapshot, x_new) + gp(x, residual).predict(x_new)
        state.setdefault("predictor_errors", []).append(
            {"index": target["index"], "gp": gp_err,
             "hybrid": float(abs(hybrid[0] - target["objective"]))})
        del state["predictor_errors"][:-self.ERROR_WINDOW]

    def propose(self, state, extra_candidates=(), judge=None):
        records = state["records"]
        count = len(records)
        if count < len(self.initial):
            return self.initial[count]
        confirmation = count - len(self.initial) - self.search_calls
        if confirmation < 0:
            return self._search(state, extra_candidates, judge)
        best = self.best(records[:len(self.initial) + self.search_calls])
        if best is None or confirmation >= self.confirm_calls:
            return None
        point = np.array(best["x"])
        label = "最佳候选复算"
        if self.confirm_calls == 3 and "Va" in self.names:
            index = self.names.index("Va")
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
        metrics = {} if "error" in raw else {name: value for name, v in raw.items()
                                            if (value := number(v)) is not None}
        for name in self.targets:
            if self.metric(raw, name) is None:
                for key in list(metrics):
                    if key == name or (key.startswith(name + "_") and key not in self.targets):
                        del metrics[key]
        observation = {
            **proposal, **self.assess(raw, status), "index": len(records) + 1, "seconds": seconds,
            "metrics": metrics,
            "error": str(raw["error"]) if "error" in raw else None,
        }
        records.append(observation)
        state["pending"] = None
        if proposal["phase"] == "search":
            state["restart"] = False
            improved = observation["feasible"] and (before is None or
                self.sign * (observation["objective"] - before["objective"]) > 1e-8 * max(1, abs(before["objective"])))
            if before is None and not observation["feasible"]:
                improved = self._nearest_constraints(records) is observation
            if improved:
                state["successes"] += 1
                state["failures"] = 0
                if state["successes"] >= 2:
                    state["radius"] = min(0.85, state["radius"] * 1.5)
                    state["successes"] = 0
            else:
                state["successes"] = 0
                state["failures"] += 1
                if state["failures"] >= 4:
                    state["radius"] *= 0.5
                    state["failures"] = 0
                    if state["radius"] < MIN_RADIUS:
                        state["radius"] = 0.35
                        state["restart"] = True
        return observation

    def train_online(self, state):
        if not self.online:
            return None
        rows = [r for r in state["records"] if r["objective"] is not None and r["phase"] != "confirmation"]
        n = len(rows)
        if n < max(16, 2 * len(self.names) + 4) or n - state["training_seen"] < 4:
            return None
        state["training_seen"] = n
        x = np.array([r["x"] for r in rows])
        y = np.array([r["objective"] for r in rows])
        split = n - max(4, n // 5)
        if np.any(np.ptp(x[:split], axis=0) < 1e-8) or np.std(y[:split]) < 1e-9:
            return {"samples": n, "status": "样本覆盖不足，继续使用 GP"}
        train_x, valid_x = x[:split], x[split:]
        train_y, valid_y = y[:split], y[split:]
        mean, scale = float(train_y.mean()), float(train_y.std())
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ConvergenceWarning)
            net = MLPRegressor(hidden_layer_sizes=(12,), activation="tanh", solver="lbfgs",
                               alpha=0.05, max_iter=180, random_state=self.seed)
            net.fit(train_x, (train_y - mean) / scale)
        snapshot = {"mean": mean, "scale": scale, "weights": [a.tolist() for a in net.coefs_],
                    "biases": [a.tolist() for a in net.intercepts_], "samples": n}
        gp_error = float(np.mean(np.abs(gp(train_x, train_y).predict(valid_x) - valid_y)))
        residual = train_y - network_predict(snapshot, train_x)
        hybrid = network_predict(snapshot, valid_x) + gp(train_x, residual).predict(valid_x)
        hybrid_error = float(np.mean(np.abs(hybrid - valid_y)))
        if not isfinite(hybrid_error) or not isfinite(gp_error):
            raise ValueError("在线代理验证误差无效")
        accepted = hybrid_error < 0.95 * gp_error
        snapshot.update({"accepted": accepted, "gp_mae": gp_error, "hybrid_mae": hybrid_error})
        state["network"] = snapshot
        return {"samples": n, "accepted": accepted, "gp_mae": gp_error, "hybrid_mae": hybrid_error,
                "status": "ANN+GP 已启用" if accepted else "已训练，验证后继续使用 GP"}
