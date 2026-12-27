from pydantic import BaseModel, Field, field_validator, model_validator
from typing import List, Optional, Dict, Any, Literal

# --- 1. 变量参数模型 ---
class ParamItem(BaseModel):
    id: str
    name: str
    min: float
    max: float
    val: float
    opt: bool

# --- 2. 环境配置模型 ---
class EnvConfig(BaseModel):
    # 新优化必须明确给出统计起点。续跑直接读取原任务配置，仍保留旧任务的提取方式。
    stableTime: float = Field(ge=0, strict=True, allow_inf_nan=False)
    useStableTime: Literal[True] = True
    # 单次求解的等待上限和轮询间隔，单位为秒。沿用包装器的兼容默认值。
    solverTimeout: float = Field(default=1800.0, gt=0, allow_inf_nan=False)
    pollInterval: float = Field(default=15.0, gt=0, allow_inf_nan=False)

# --- 3. 各算法独立配置子模型 (完美适配前端嵌套结构) ---
# （旧版固定目标门控模型 FreqTarget/PowerTarget/EffTarget/MainModeTarget/TargetsConfig
#   已随 targetsList 动态化退役删除，2026-11-22 死代码清理）
class GaConfig(BaseModel):
    recCode: str
    pc: float
    mutCode: str
    pm: float
    useAutoMut: Optional[bool] = False
    autoMutRange: Optional[List[int]] = [30, 70]

class PsoConfig(BaseModel):
    w: float
    c1: float
    c2: float

class LlmAssistConfig(BaseModel):
    """LLM 辅助开关（key/通道在后端本地配置，不由前端下发）。"""
    enabled: bool = False
    # 12-07 删了没人读的 model、thinking（原本想整体换模型、整体开关思考）：每处调用各自决定，名额的走 quota
    precheck: bool = True                  # 开跑前的物理体检（纯报告，不阻断任务）
    quota: Optional[Dict[str, Any]] = None            # 名额的 LLM 提议者的调用设置（effort、model、maxTokens、timeout）
    report: bool = True                    # 收尾的复盘与机制报告
    warmStart: Optional[Dict[str, Any]] = None   # 混合开局：基准点落地后请 LLM 给开局建议点（count、structure、sensitivitiesFrom、effort、thinking）


class BoConfig(BaseModel):
    # 下面四个是旧版 skopt BO（任务类型 BO，engine/task_saea.py）的采集函数设置，ColdBO 不读。后端入库前做 model_dump()，
    # 模型里没声明的字段会被丢掉（12-05 清洗时误删过一次，界面上的开关就全成了摆设）
    acqFunc: str = "EI"
    useAutoAcq: Optional[bool] = True
    kappa: float = 2.5
    xi: float = 0.01
    objective: Optional[str] = None
    frequencyMetric: Optional[str] = None  # 多个定频目标时，供进带、锁频及物理模块使用
    gpAlpha: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False, strict=True)  # 留空按指标估计
    perturbation: float = Field(default=0.10, gt=0, le=0.50)
    # Retain legacy JSON keys for old clients. New jobs never schedule a
    # second solver or reserve a tail of repeated CST points.
    confirmationMode: Optional[Literal["magic", "off"]] = "off"
    confirmationCount: int = Field(default=0, ge=0, le=3)

    @model_validator(mode="after")
    def resolve_confirmation(self):
        self.confirmationMode = "off"
        self.confirmationCount = 0
        return self

    # 逐点 BO 的真实仿真总上限。未锁定时保留旧配置及体检摘要的形状。
    maxCalls: Optional[int] = Field(default=None, ge=1, strict=True, exclude_if=lambda v: v is None)
    hybridRandom: int = Field(default=10, ge=1)        # 混合开局里铺开点（含开局建议点）的个数
    jointPerturbation: Optional[bool] = None           # 开局带不带基准点附近的联合扰动点；不传 = 带，false 是纯铺开
    physics: Optional[Dict[str, Any]] = None             # workingRatio（工作比约束，默认开）、quota（搜索阶段的 LLM 名额）
    # 下面几个原样交给 ColdBO，键的合法性由引擎校验；不传就是引擎的默认值
    band: Optional[Dict[str, Any]] = None               # 模块 1 = 拉进带 + 起振修复（默认开）：enabled / pullIn / rescue / reach / cavities / ratio / sigma
    lock: Optional[Dict[str, Any]] = None               # 模块 2 = 锁频投影（默认开）：enabled / margin / soft（软限制，默认关）/ restartFree（默认关）
    anchor: Optional[Dict[str, Any]] = None             # 锚定预测（默认关）：radius
    trust: Optional[Dict[str, Any]] = None              # 卡住后换中心（默认开）：challengers / margin（读数门槛，默认 0.2）/ steps（步数，默认 3）/ shrink（老的半径收缩规则，默认关）
    roles: Optional[Dict[str, Any]] = None              # 物理角色 → 参数名（cathode_radius、voltage、anode_inner_radius、magnetic_field…）
    roleMode: Optional[Literal["project"]] = None     # 只使用本工程的映射，未声明时兼容历史任务
    cavities: Optional[int] = Field(default=None, ge=2)   # 腔数：用户手填的，优先于管型描述读到的；不传就从管型描述读
    customRoles: Optional[List[Dict[str, Any]]] = None    # 用户补充的角色 [{name, param, note}]：只进提示词，告诉大模型这个参数是什么
    precheckDecision: Optional[Literal["passed", "skipped"]] = None   # 这次启动之前做过开跑前体检、用户确认过角色对应表；值是对发现的选择
    precheckId: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    centeredSlot: bool = False
    slotParameters: Optional[Dict[str, str]] = None
    parameterDecimals: Optional[Literal[2]] = None
    discernible: Optional[float] = None                 # 与频率目标同单位，默认带宽的 1/3
    reuse: Optional[Dict[str, Any]] = None              # 同一工程改目标后复用历史观测：enabled / verify（复验点数，默认 0）
    seed: int = Field(default=7, ge=0, lt=2**32)
    llmAssist: Optional[LlmAssistConfig] = None

    @field_validator("reuse")
    @classmethod
    def validate_reuse(cls, value):
        if value is not None and value.get("enabled") is False:
            return {**value, "verify": 0}
        if value is not None and "verify" in value:
            count = value["verify"]
            if type(count) is not int or not 0 <= count <= 12:
                raise ValueError("历史复验点数必须为 0 到 12 的整数")
        return value

class AlgoConfig(BaseModel):
    type: str = "SAEA-GA"  # ✨ 核心修复 1：注册算法类型，确保 BO 和 PSO 能被识别
    nPop: int
    nGen: int
    injectJson: Optional[str] = ""

    # 核心修复 2：以嵌套子模型的方式注册专属参数
    # 使用 Optional 确保在旧数据加载时即使没有某些模块也不会崩溃
    ga: Optional[GaConfig] = None
    pso: Optional[PsoConfig] = None
    bo: Optional[BoConfig] = None

# --- 5. 总体请求配置模型 (对应前端的 config) ---
class OptimizationConfig(BaseModel):
    selectedHistoryPath: Optional[str] = None
    cstPath: str
    projectRevision: Optional[str] = None
    projectParameterStamp: Optional[str] = None
    selectedHistoryTask: Optional[str] = None
    taskName: str
    env: EnvConfig
    paramsList: List[ParamItem]
    targetsList: Optional[List[Dict[str, Any]]] = []  #允许接收任意结构的动态目标列表
    algo: AlgoConfig

    # 允许额外字段，防止前端传了意外参数导致报错
    model_config = {
        "extra": "ignore"
    }


class BoPreviewRequest(BaseModel):
    # 配置交给共用入口校验，保证网页和只读 Agent 得到同一份带字段名的错误报告。
    config: Dict[str, Any]
    maxCalls: Optional[int] = Field(default=None, strict=True)
    sampleResult: bool = Field(default=False, strict=True)
