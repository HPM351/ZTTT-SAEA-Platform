"""Compile a typed intent into a fresh, non-executing BO-COLD form."""

import json
import math
import os
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(min_length=1, max_length=1000)]
UNITS = {
    "efficiency": {"1": 1.0, "%": 0.01},
    "power": {"mW": 1e-3, "W": 1., "kW": 1e3, "MW": 1e6, "GW": 1e9, "TW": 1e12},
    "frequency": {"Hz": 1e-9, "kHz": 1e-6, "MHz": 1e-3, "GHz": 1., "THz": 1e3},
}


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)


class Variable(Record):
    name: Text
    low: float
    high: float
    basis: Text = Field(description="可变性和上下限的依据。历史极值不能代替允许范围。")


class Fluctuation(Record):
    enabled: bool | None = Field(default=None, description="明确选择是否限制该项时域波动。")
    mode: Literal["relative", "absolute"] | None = Field(
        default=None, description="relative 用百分数，absolute 用该项目标的显示单位。")
    limit: float | None = Field(default=None, ge=0, description="最大允许波动，5% 填 5。零表示要求零波动。")

    def missing(self):
        if self.enabled is None:
            return ["是否启用主目标波动筛选"]
        if self.enabled and (self.mode is None or self.limit is None):
            return ["主目标波动的类型和上限"]
        return []


class Reading(Record):
    name: Text
    quantity: Literal["efficiency", "power"]
    path: Text
    method: Literal["time_mean", "0d_scalar"]
    source_unit: Text = Field(description="效率用 1 或 %，功率用 mW、W、kW、MW、GW、TW。")
    output_unit: Text
    basis: Text = Field(description="选择该结果路径及原单位的依据。")

    @model_validator(mode="after")
    def compatible_units(self):
        if self.source_unit not in UNITS[self.quantity] or self.output_unit not in UNITS[self.quantity]:
            raise ValueError(f"{self.name} 的原单位或输出单位与物理量不符。")
        return self

    def with_filter(self, fluctuation):
        # Direct Python callers may pass an old Objective subclass to a Reading field.
        if "fluctuation" in self.model_fields_set:
            raise ValueError("请在 constraints 步骤单独提交波动条件。")
        return Objective(**self.model_dump(exclude={"fluctuation"}), fluctuation=fluctuation)


class Objective(Reading):
    """The legacy one-shot endpoint accepts the filter next to the reading."""
    fluctuation: Fluctuation | None = Field(
        default=None, description="只用于时域均值。省略沿用旧版关闭状态，开启须指定类型和上限。")


class Frequency(Record):
    name: Text
    path: Text
    source_unit: Literal["Hz", "kHz", "MHz", "GHz", "THz"]
    ghz: float = Field(gt=0)
    tolerance_ghz: float = Field(gt=0)
    max_diff_ghz: float | None = Field(default=None, gt=0, description="额外最大偏离，也是带外峰判断半宽，单位 GHz。主峰用两种半宽中较小者。")
    max_side_ratio_pct: float | None = Field(default=None, ge=0, description="带外峰值幅度比上限，10% 填 10。")
    basis: Text


class Goal(Record):
    task_name: Text = Field(max_length=120)
    objective: Reading = Field(description="唯一最大化主目标。波动筛选在 constraints 步骤提交。")


class Variables(Record):
    variables: list[Variable] = Field(min_length=1, description="只列出可调变量，其余沿用工程固定值。")

    @model_validator(mode="after")
    def valid_ranges(self):
        if len({v.name for v in self.variables}) != len(self.variables):
            raise ValueError("可调变量名称重复。")
        for v in self.variables:
            if v.low >= v.high:
                raise ValueError(f"{v.name} 的下限须小于上限。")
        return self


class Bounds(Record):
    """功率或效率的闭区间，按该项 output_unit 填写，未限制的方向不填。"""
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def valid_bounds(self):
        if self.min is None and self.max is None:
            raise ValueError("请提供至少一个上限或下限，或省略该项 bounds。")
        if self.min is not None and self.max is not None and self.min >= self.max:
            raise ValueError("下限须小于上限。")
        return self


class Constraints(Record):
    frequency: Frequency | None = Field(description="频谱主峰要求，明确不限制频带时填 null。")
    stable_time: float = Field(ge=0, description="起振统计起点必填，允许 0。")
    time_unit: Text
    objective_bounds: Bounds | None = Field(default=None, description="主目标的上下限。目标仍按其自身排序。")
    fluctuation: Fluctuation = Field(description="主目标的波动要求，必须明确开关。")
    paired: bool | None = Field(default=None, description="相对波动默认同限联动。单独指定另一项波动时省略。")
    companion: Reading | None = Field(default=None, description="另一项功率或效率的结果路径及单位。自定义其上下限或波动时必填。")
    companion_bounds: Bounds | None = Field(default=None, description="另一项指标的硬性上下限，按 companion 的显示单位。")
    companion_fluctuation: Fluctuation | None = Field(default=None, description="另一项独立波动条件。省略时相对波动默认与主目标同限。")
    basis: Text | None = Field(default=None, description="相对波动只筛单项时须说明依据。")

    @model_validator(mode="after")
    def valid_filter(self):
        f, other = self.fluctuation, self.companion_fluctuation
        for condition in (f, other):
            if condition is None:
                continue
            if condition.missing():
                raise ValueError("请明确波动筛选开关。启用时须给出类型和上限。")
            if not condition.enabled and (condition.mode is not None or condition.limit is not None):
                raise ValueError("关闭波动筛选时请移除波动类型和上限。")
        if other is not None and self.paired is not None:
            raise ValueError("指定 companion_fluctuation 时请省略 paired。")
        if (other or self.companion_bounds) and not self.companion:
            raise ValueError("指定另一项上下限或波动时须在 companion 提供其曲线与单位。")
        if self.paired and f.mode != "relative":
            raise ValueError("仅相对波动可以同限联动，独立阈值请使用 companion_fluctuation。")
        if f.mode == "relative" and not self.other_filter() and not self.basis:
            raise ValueError("只检查主目标波动时请在 basis 说明依据。")
        if self.companion and not (self.companion_bounds or self.other_filter()):
            raise ValueError("另一项至少须指定波动或上下限。无需另一项时请移除 companion。")
        if self.companion and self.other_filter() and self.companion.method != "time_mean":
            raise ValueError("另一项筛选波动时须使用时域均值。")
        if self.frequency and (self.frequency.ghz <= self.frequency.tolerance_ghz
                               or not math.isfinite(self.frequency.ghz + self.frequency.tolerance_ghz)):
            raise ValueError("频带的上下限必须是有限正数。")
        return self

    def other_filter(self) -> Fluctuation | None:
        if self.companion_fluctuation:
            return self.companion_fluctuation if self.companion_fluctuation.enabled else None
        if self.fluctuation.mode == "relative" and self.paired is not False:
            return self.fluctuation
        return None


Role = Literal["cathode_radius", "voltage", "anode_inner_radius", "magnetic_field", "cavity_radius", "slot_angle"]
SAFE_INT = 2**53 - 1  # Web uses Number.isSafeInteger.


class Strategy(Record):
    """网页混合 BO 策略。未指定的依赖项只在上级模块打开且条件满足时生效。"""
    llm: bool = Field(description="明确选择是否启用内置 LLM。拟稿和核验不会调用模型。")
    basis: Text = Field(description="所选策略和物理条件的依据，注明已确认的限制。")
    deviation_reasons: dict[str, Text] = Field(default_factory=dict, description="偏离默认值的理由，按策略字段名填写。")
    history: bool = Field(default=True, description="尝试复用已授权的同工程历史。核验确定无可用点时自动关闭本次复用并收回复验预算。未授权或查询失败时不推断为零。")
    joint_perturbation: bool = True
    round_to_2: bool = True
    centered_slot: bool = Field(default=False, description="耦合缝保持中心，须优化终点并将起点列为固定参数，起点由引擎联动。")
    slot_parameters: dict[Literal["start", "end", "height"], Text] | None = Field(
        default=None, description="耦合缝起点、终点及阳极高度的参数名。默认 slot_z1、slot_z2、anode_h。")
    band: bool = Field(default=True, description="进带搜索总开关，控制 pull_in 和 rescue。频带要求由 constraints.frequency 单独决定。")
    pull_in: bool = True
    rescue: bool = True
    lock: bool = Field(default=True, description="锁频搜索。有频带时独立于 band，无频带时默认关闭。")
    challengers: bool = Field(default=True, description="挑战者策略，独立于进带与锁频。关闭时不传门槛。")
    challenge_margin_pct: float = Field(default=15, ge=0, le=1000)
    working_ratio: bool = Field(default=True, description="工作比软约束，需核实物理角色及适用性。无频带时默认关闭。")
    roles: dict[Role, Text] = Field(default_factory=dict, description="仅填写已确认的角色与本工程参数名称。")
    cavities: int | None = Field(default=None, ge=2, le=SAFE_INT, multiple_of=2)
    control: bool = Field(default=False, description="对照试验，禁用 LLM 的本管归档及默认参考资料。")
    precheck: bool = True
    report: bool = True
    after_spread: bool = True
    warm_count: int = Field(default=4, ge=1, le=60, description="占用铺开名额。未指定时取 4 与铺开点数中的较小值。")
    quota: bool = True
    quota_count: int = Field(default=5, ge=1, le=50)
    quota_every: int = Field(default=5, ge=1, le=50)
    seed: int = Field(default=7, ge=0, lt=2**32)

    def requested(self, *fields):
        """Distinguish an explicit incompatible switch from a dependent default."""
        return [k for k in fields if k in self.model_fields_set and getattr(self, k)]

    @model_validator(mode="after")
    def valid_switches(self):
        for name in self.deviation_reasons:
            if name not in type(self).model_fields or name in {"basis", "deviation_reasons"}:
                raise ValueError("偏离理由请使用对应的策略字段名。")
        if self.slot_parameters is not None and not self.centered_slot:
            raise ValueError("指定 slot_parameters 前须开启 centered_slot。")
        if not self.llm and self.requested("control", "precheck", "report", "after_spread", "quota", "warm_count"):
            raise ValueError("LLM 已关闭，请移除体检、复盘、对照试验、开局或搜索名额设置。")
        if (not self.llm or not self.quota) and self.requested("quota_count", "quota_every"):
            raise ValueError("先启用 LLM 和搜索名额才能设置名额数量与间隔。")
        if not self.band and self.requested("pull_in", "rescue"):
            raise ValueError("进带模块关闭时不能启用拉进带或起振修复。")
        if self.band and not (self.pull_in or self.rescue):
            raise ValueError("进带模块须启用拉进带或起振修复，或明确关闭 band。")
        if not self.challengers and "challenge_margin_pct" in self.model_fields_set:
            raise ValueError("关闭挑战者时请移除挑战者门槛。")
        if len(set(self.roles.values())) != len(self.roles):
            raise ValueError("同一参数不能对应多个物理角色。")
        return self


class Budget(Record):
    max_calls: int = Field(ge=3, le=SAFE_INT, description="CST 总仿真次数上限，包含开局、历史复验和搜索。")
    spread: int = Field(default=12, ge=1, le=60, description="铺开名额沿用完全模式范围，含 LLM 开局，不含基准和联合扰动。")
    verify: int = Field(default=0, ge=0, le=12)
    confirm: int = Field(default=0, ge=0, le=0, description="兼容旧字段，固定为 0。MAGIC 仅在任务完成后手动启动。")
    basis: Text

    @model_validator(mode="after")
    def enough_slots(self):
        minimum = 2 + self.spread + self.verify
        if self.max_calls < minimum:
            raise ValueError(f"总仿真次数上限不足，不计联合扰动也至少需要 {minimum} 次。请核对铺开和复验。")
        return self


class Brief(Record):
    """Unknown fields may be omitted. No omitted field is treated as consent."""
    revision: Text
    task_name: Text | None = Field(default=None, max_length=120)
    variables: list[Variable] | None = None
    objective: Objective | None = None
    frequency: Frequency | None = Field(default=None, description="明确不要频率约束时传 null，未决定时省略。")
    stable_time: float | None = Field(default=None, ge=0, description="CST 原单位的统计起点，0 也要显式指定。")
    time_unit: Text | None = None
    max_calls: int | None = Field(default=None, ge=3, description="CST 总仿真次数上限，含开局、复验和搜索。")
    history: bool | None = None
    spread: int | None = Field(default=None, ge=1, description="初始铺开点数，不含基准点。")
    verify: int | None = Field(default=None, ge=0, le=12)
    confirm: int | None = Field(default=0, ge=0, le=0, description="兼容旧字段，省略或填 0。")
    basis: Text | None = Field(default=None, description="目标、统计起点、预算、历史使用和策略选择的依据。")
    unresolved: list[Text] = Field(default_factory=list)

    def missing(self):
        fields = {
            "task_name": "任务名", "objective": "主目标、结果路径与单位", "variables": "可调参数和许可范围",
            "frequency": "是否要求频带", "stable_time": "起振统计起点", "time_unit": "工程时间单位",
            "max_calls": "总仿真次数上限", "history": "是否复用同工程历史", "spread": "初始铺开点数",
            "verify": "历史复验次数", "basis": "配置依据",
        }
        missing = [label for key, label in fields.items()
                   if (key not in self.model_fields_set if key == "frequency" else getattr(self, key) is None)]
        if self.objective and self.objective.fluctuation:
            missing.extend(self.objective.fluctuation.missing())
        return [*missing, *self.unresolved]


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("参考配置存在重复 JSON 键。")
    return result


def reference(path, data):
    """Whitelist facts only. Never copy a task, LLM options or an earlier precheck."""
    if not path:
        return {}
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("参考配置过大，请使用仅含配置的 JSON。")
    doc = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
    if isinstance(doc, dict) and "config" in doc:
        report = doc.get("report")
        inner = doc.get("config")
        if (doc.get("status") != "pending_baseline" or not isinstance(report, dict)
                or report.get("status") != "review" or report.get("needs_baseline_check") is not True
                or report.get("errors") or not isinstance(report.get("results"), dict)
                or report["results"].get("status") != "missing"
                or not isinstance(report.get("project"), dict)
                or report["project"].get("revision") != data["projectRevision"]
                or not isinstance(inner, dict) or inner.get("configType") != "optimization"
                or not isinstance(inner.get("algo"), dict) or inner["algo"].get("type") != "BO-COLD"):
            raise ValueError("待验配置格式或工程版本不符，请重新导出完整 JSON。")
        doc = inner
    if (not isinstance(doc, dict) or doc.get("projectRevision") != data["projectRevision"]
            or not isinstance(doc.get("cstPath"), str)
            or os.path.normcase(os.path.normpath(doc["cstPath"])) != os.path.normcase(data["cstPath"])):
        raise ValueError("参考配置与工程路径或版本不一致。请重新指定同工程的参考文件。")

    def take(row, fields):
        return {key: row[key] for key in fields.split()
                if key in row and isinstance(row[key], (bool, int, float, str))}

    variables, targets = doc.get("paramsList"), doc.get("targetsList")
    if (not isinstance(variables, list) or not isinstance(targets, list)
            or not all(isinstance(r, dict) for r in [*variables, *targets])
            or not isinstance(doc.get("env"), dict)):
        raise ValueError("参考配置缺少标准变量表、目标或环境。")
    out = []
    for row in targets:
        t = take(row, "name path extractMethod multiplier mode target_val tolerance "
                      "quantity sourceUnit outputUnit unit freqUnit sourceFrequencyUnit")
        if isinstance(row.get("constraints"), dict):
            t["constraints"] = take(row["constraints"], "enable min max max_diff max_fluc fluc_type max_side_ratio")
        out.append(t)
    algo = doc.get("algo")
    bo = algo.get("bo") if isinstance(algo, dict) else None
    selection = take(bo, "objective centeredSlot") if isinstance(bo, dict) else {}
    if isinstance(bo, dict) and isinstance(bo.get("slotParameters"), dict):
        selection["slotParameters"] = take(bo["slotParameters"], "start end height")
    return {"env": take(doc["env"], "stableTime useStableTime"), "targets": out, "bo": selection,
            "variables": [take(v, "name min max val opt") for v in variables if v.get("opt") is True]}


def metric(spec, reference_targets):
    frequency = isinstance(spec, Frequency)
    kind = "frequency" if frequency else spec.quantity
    output = "GHz" if frequency else spec.output_unit
    units = UNITS[kind]
    if spec.source_unit not in units or output not in units:
        raise ValueError(f"{spec.name} 的原单位或输出单位与物理量不符。")
    scale = units[spec.source_unit] / units[output]
    target = dict(id="freq" if frequency else "goal", name=spec.name, path=spec.path,
                  extractMethod="freq_peak" if frequency else spec.method, mode="target" if frequency else "maximize",
                  multiplier=scale, weight=1, reference_scale=spec.ghz if frequency else (100 if output == "%" else 1),
                  target_val=spec.ghz if frequency else 0, tolerance=spec.tolerance_ghz if frequency else 0,
                  constraints=dict(enable=False, fluc_type="relative", min=None, max=None,
                                   max_diff=None, max_fluc=None, max_side_ratio=None),
                  bw_threshold=-10, bw_compare="less", bw_freq_range=None, target_freq=None,
                  freq_interp=True, require_extremum=False, extremum_type="min")
    if frequency:
        target["sourceFrequencyUnit"] = spec.source_unit
        if spec.max_diff_ghz is not None or spec.max_side_ratio_pct is not None:
            target["constraints"].update(enable=True, max_diff=spec.max_diff_ghz,
                                         max_side_ratio=spec.max_side_ratio_pct)
    elif spec.fluctuation:
        f = spec.fluctuation
        if f.missing():
            raise ValueError("请明确波动筛选开关，启用时需指定类型和上限。")
        if f.enabled:
            if spec.method != "time_mean":
                raise ValueError("主目标波动筛选仅适用于时域均值，0D 标量无法计算波动。")
            # The engine converts percentages to proportions and scales absolute
            # deviations into result units. Neither conversion belongs here.
            target["constraints"].update(enable=True, fluc_type=f.mode, max_fluc=f.limit)
        elif f.mode is not None or f.limit is not None:
            raise ValueError("已关闭波动筛选，请去掉类型和上限，或明确开启。")
    # Metadata participates in legacy dataset identity. Only preserve it for an
    # explicitly supplied, matching reference and exactly the same extraction.
    for old in reference_targets:
        previous = old.get("multiplier", 1)
        # Acceptance thresholds are not extraction identity. The engine re-evaluates
        # them and checks the full saved spectrum if the sideband window changed.
        if (all(old.get(k) == target.get(k) for k in ("name", "path", "extractMethod"))
                and old.get("sourceFrequencyUnit", "GHz") == target.get("sourceFrequencyUnit", "GHz")
                and type(previous) in (float, int) and math.isclose(previous, scale, rel_tol=1e-12)
                and not any(k in old for k in ("quantity", "sourceUnit", "outputUnit", "unit", "freqUnit"))):
            return target, "沿用同工程旧版提取字段，单位依据另列"
    target.update(quantity=kind, sourceUnit=spec.source_unit, outputUnit=output)
    return target, "结构化单位"


def compile_draft(brief, data):
    if not brief.history and brief.verify:
        raise ValueError("关闭复用时不能安排历史复验。")
    # Reserve the whole requested verification quota until the shared engine
    # determines how many retests are possible for this particular snapshot.
    search = brief.max_calls - 1 - brief.spread - brief.verify
    if search < 1:
        raise ValueError("预算不足以覆盖指定各项和至少一次搜索，请重新分配。")
    limits = {v.name: v for v in brief.variables}
    if not limits or len(limits) != len(brief.variables) or not limits.keys() <= data["parameters"].keys():
        raise ValueError("请选择至少一个本工程可编辑变量，不得重名或选择派生量。")
    params = []
    for i, name in enumerate([*limits, *(k for k in data["parameters"] if k not in limits)]):
        value = data["parameters"][name]
        bound = limits.get(name)
        low, high = (bound.low, bound.high) if bound else (value, value)
        if bound and (not low < high or not low <= value <= high):
            raise ValueError(f"{name} 的上下限无效或不包含工程基准。")
        params.append(dict(id=f"p{i}", name=name, val=value, min=low, max=high, opt=bool(bound)))
    objective, frequency = brief.objective, brief.frequency
    old = data.get("reference", {}).get("targets", [])
    items = [metric(objective, old)]
    if frequency:
        if (frequency.ghz <= frequency.tolerance_ghz or objective.name == frequency.name
                or objective.path == frequency.path or not math.isfinite(frequency.ghz + frequency.tolerance_ghz)):
            raise ValueError("请核对频带和两条曲线的名称、用途及路径。")
        items.append(metric(frequency, old))
    if data["paths"] and any(t["path"] not in data["paths"] for t, _ in items):
        raise ValueError("指定的目标路径在结果树中不存在，请对照 inspect_project 的 paths。")
    time_unit = data["projectUnits"].get("time")
    if time_unit and time_unit.casefold() != brief.time_unit.casefold():
        raise ValueError("统计起点的单位与工程时间单位不符。")
    bo = dict(objective=objective.name, roleMode="project", hybridRandom=brief.spread, jointPerturbation=False,
              confirmationMode="off", confirmationCount=0, maxCalls=brief.max_calls, seed=7, centeredSlot=False,
              parameterDecimals=None, physics={"workingRatio": False}, band=dict(enabled=False, pullIn=False, rescue=False),
              lock=dict(enabled=False), trust=dict(challengers=True), llmAssist=dict(enabled=False),
              reuse=dict(enabled=brief.history, verify=brief.verify))
    config = dict(configType="optimization", taskName=brief.task_name, cstPath=data["cstPath"],
                  projectRevision=brief.revision, env=dict(stableTime=brief.stable_time, useStableTime=True,
                  solverTimeout=1800, pollInterval=15), paramsList=params, targetsList=[t for t, _ in items],
                  algo=dict(type="BO-COLD", nPop=10, nGen=search, bo=bo))
    if data.get("projectParameterStamp"):
        config["projectParameterStamp"] = data["projectParameterStamp"]
    return config, [s for _, s in items]


def _path_key(path):
    return path.strip().replace("/", "\\").casefold()


def _paired_reading(objective, paths):
    # 与网页简易模式相同。禁止仅凭名称含 Power 就选取某个输出端口。
    if objective.quantity == "power":
        allowed = [r"Tables\1D Results\EFF"]
        spec = dict(name="效率 (%)", quantity="efficiency", source_unit="1", output_unit="%")
    else:
        allowed = [r"Tables\1D Results\AVGpower", r"Tables\1D Results\Power"]
        spec = dict(name="功率 (GW)", quantity="power", source_unit="W", output_unit="GW")
    for candidate in allowed:
        matches = [path for path in paths if _path_key(path) == _path_key(candidate)]
        if candidate in matches or len(matches) == 1:
            return Reading(**spec, path=candidate if candidate in matches else matches[0],
                           method="time_mean", basis="同工程标准结果路径，仅计算相对波动。")
        if matches:
            break
    raise ValueError("未找到唯一的配对时域曲线，请在 companion 指定对应路径和单位。"
                     "经确认只筛主目标时可传 paired=false 和 basis。")


def _apply_strategy(bo, strategy, budget, has_frequency, parameters, active):
    if not has_frequency and strategy.requested("band", "pull_in", "rescue", "lock", "working_ratio"):
        raise ValueError("没有频带要求时不能显式启用进带、起振修复、锁频或工作比约束。")
    missing = sorted(set(strategy.roles.values()) - set(parameters))
    if missing:
        raise ValueError("物理角色指定的参数不在工程中，" + "、".join(missing))
    if strategy.roles:
        bo["roles"] = dict(strategy.roles)
    if strategy.cavities is not None:
        bo["cavities"] = strategy.cavities
    if strategy.centered_slot:
        slots = strategy.slot_parameters or {}
        start, end = slots.get("start", "slot_z1"), slots.get("end", "slot_z2")
        if (start not in parameters or start in active or end not in active
                or ("height" in slots and slots["height"] not in parameters)
                or len({start, end, slots.get("height", "anode_h")}) != 3):
            raise ValueError("保持耦合缝中心时须固定起点、优化终点，指定的高度须是不同的工程参数。")
        bo["centeredSlot"] = True
        if slots:
            bo["slotParameters"] = dict(slots)
    bo.update(seed=strategy.seed, parameterDecimals=2 if strategy.round_to_2 else None,
              jointPerturbation=strategy.joint_perturbation)
    if has_frequency and strategy.band:
        bo["band"] = dict(enabled=True, pullIn=strategy.pull_in, rescue=strategy.rescue,
                          ratio=1.05, sigma=[0.85, 3.83])
    bo["lock"]["enabled"] = has_frequency and strategy.lock
    bo["trust"]["challengers"] = strategy.challengers
    if strategy.challengers:
        bo["trust"]["margin"] = strategy.challenge_margin_pct / 100
    if has_frequency and strategy.working_ratio:
        # 实际生效还需引擎确认电压、半径、磁场等物理条件。
        bo["physics"]["workingRatio"] = dict(enabled=True, low=0.9, high=1.3, throughout=True)
    if strategy.llm:
        if strategy.warm_count > budget.spread and "warm_count" in strategy.model_fields_set:
            raise ValueError("LLM 开局设计数不能多于铺开名额。")
        warm = dict(count=min(strategy.warm_count, budget.spread), structure="geometry")
        if strategy.after_spread:
            warm["afterSpread"] = True
        if strategy.control:
            warm.update(archive=False, laws=[], windowTubes=[])
        bo["llmAssist"] = dict(enabled=True, precheck=strategy.precheck, report=strategy.report, warmStart=warm)
        if strategy.quota:
            bo["physics"]["quota"] = dict(count=strategy.quota_count, every=strategy.quota_every)


def compile_decisions(parts: dict, facts: dict):
    """Compile complete typed decisions. Shared preview calculates nGen including joint openings."""
    goal: Goal = parts["objective"]
    variables: Variables = parts["variables"]
    constraints: Constraints = parts["constraints"]
    strategy: Strategy = parts["strategy"]
    budget: Budget = parts["budget"]
    f = constraints.fluctuation
    objective = goal.objective.with_filter(f)
    brief = Brief(revision=facts["projectRevision"], task_name=goal.task_name, variables=variables.variables,
                  objective=objective, frequency=constraints.frequency, stable_time=constraints.stable_time,
                  time_unit=constraints.time_unit, max_calls=budget.max_calls, history=strategy.history,
                  spread=budget.spread, verify=budget.verify, confirm=budget.confirm, basis=budget.basis)
    config, units = compile_draft(brief, facts)
    targets = config["targetsList"]
    if constraints.objective_bounds:
        targets[0]["constraints"].update(enable=True, **constraints.objective_bounds.model_dump())
    peer_filter = constraints.other_filter()
    if peer_filter or constraints.companion_bounds:
        other = constraints.companion or _paired_reading(objective, facts["paths"])
        if other.quantity == objective.quantity:
            raise ValueError("主目标与另一项约束必须分别使用功率和效率。")
        if facts["paths"] and other.path not in facts["paths"]:
            raise ValueError("另一项指标路径不在当前工程结果树中，请核对 companion.path。")
        item, policy = metric(other.with_filter(peer_filter), facts.get("reference", {}).get("targets", []))
        if constraints.companion_bounds or constraints.companion_fluctuation is not None:
            # Match the full editor's independent curves. Only bo.objective ranks
            # candidates. constraint_only is reserved for linked relative filters.
            item.update(id="secondary")
            if constraints.companion_bounds:
                item["constraints"].update(enable=True, **constraints.companion_bounds.model_dump())
        else:
            item.update(id="companion", mode="constraint_only")
        targets.insert(1, item)
        units.insert(1, policy)
    if (len({_path_key(t["path"]) for t in targets}) != len(targets)
            or len({t["name"] for t in targets}) != len(targets)):
        raise ValueError("主目标、另一项约束和频率必须采用不同的曲线和名称。")
    _apply_strategy(config["algo"]["bo"], strategy, budget, constraints.frequency is not None,
                    facts["parameters"], {v.name for v in variables.variables})
    return config, units


def compile_analysis(parts, facts):
    """Only extraction and eligibility matter here. Never store or export this provisional budget."""
    neutral = Strategy(llm=False, history=True, joint_perturbation=False, working_ratio=False,
                       rescue=False, basis="只读试算")
    strategy = parts.get("strategy", neutral)
    spread = strategy.warm_count if strategy.llm else 1
    minimal = Budget(max_calls=spread + 2, spread=spread, confirm=0, basis="只读试算")
    staged = dict(parts, strategy=strategy, budget=parts.get("budget", minimal))
    config, _ = compile_decisions(staged, facts)
    c = parts["constraints"]
    readings = [parts["objective"].objective, c.companion]
    units = {r.name: {"sourceUnit": r.source_unit, "outputUnit": r.output_unit} for r in readings if r}
    if c.frequency:
        units[c.frequency.name] = {"sourceUnit": c.frequency.source_unit, "outputUnit": "GHz"}
    for target in config["targetsList"]:
        if target["id"] == "companion" and target["name"] not in units:
            power = parts["objective"].objective.quantity == "efficiency"
            units[target["name"]] = dict(sourceUnit="W" if power else "1", outputUnit="GW" if power else "%")
    return {"config": config, "time_unit": c.time_unit, "units": units}
