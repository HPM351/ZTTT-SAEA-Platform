from pydantic import BaseModel, Field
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
    stableTime: float
    useStableTime: bool = True

# --- 3. 目标门控配置模型 ---
class FreqTarget(BaseModel):
    enable: bool
    path: str
    target: float
    blindGap: float
    clutterPenalty: float
    decayK: float
    penaltyBase: float

class PowerTarget(BaseModel):
    enable: bool
    mode: str
    path: str
    target: float
    deadThresh: float
    weight: float
    fluc: float

class EffTarget(BaseModel):
    enable: bool
    mode: str
    path: str
    checkPhys: Optional[bool] = True
    target: float
    deadThresh: float
    weight: float
    fluc: float

class MainModeTarget(BaseModel):
    enable: bool
    path: str

class TargetsConfig(BaseModel):
    freq: FreqTarget
    power: PowerTarget
    eff: EffTarget
    mainMode: Optional[MainModeTarget] = None

# ==========================================
# 4. 各算法独立配置子模型 (完美适配前端嵌套结构)
# ==========================================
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
    model: Optional[str] = None            # 覆盖全局默认模型
    thinking: Literal["disabled", "enabled"] = "disabled"
    precheck: bool = True                  # LLM-0 启动前配置体检（纯报告）
    spaceAudit: bool = True                # LLM-1 敏感度断点空间审计
    candidates: bool = False               # LLM-2 候选注入（默认关，等重放数据结论）
    policyInterval: Optional[int] = Field(default=None, ge=2, le=24)  # LLM-3 每 N 点元策略建议
    report: bool = True                    # LLM-5 结束复盘与机制报告


class BoConfig(BaseModel):
    acqFunc: str = "EI"
    useAutoAcq: Optional[bool] = True
    kappa: float = 2.5
    xi: float = 0.01
    objective: Optional[str] = None
    modeMetric: Optional[str] = None
    perturbation: float = Field(default=0.10, gt=0, le=0.50)
    confirmationCount: int = Field(default=3, ge=0, le=3)
    pauseAfterSensitivity: bool = False
    centeredSlot: bool = False
    parameterDecimals: Optional[Literal[2]] = None
    seed: int = Field(default=7, ge=0, lt=2**32)
    llmAssist: Optional[LlmAssistConfig] = None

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