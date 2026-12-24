# 核验与纠错

- 对照 validate_config 的 resolved 核实主目标、两项上下限与波动、路径、显示倍率、频带及带外峰判定半宽、统计起点、变量和策略开关。简易同限配对项为 constraint_only。独立约束按完全模式可呈现两条 maximize 曲线，只有 resolved.strategy.objective 指定的主目标参与 BO 排序。核实真实的开关适用条件。
- 返回 review、blocked 或工具报错时，检查缺失字段、errors、warnings 和 next。类型或依赖错误优先查对应步骤的 get_config_schema。一次修正最早受影响的步骤，再补齐后续步骤。工程换版时重新 inspect_project，从头核实依据。
- 历史匹配检查路径、摘要、变量、固定参数、统计窗、提取身份和参数范围。查看 history.sources 中每项任务的 reason 和 exclusion_reasons。缺少摘要不能自行补写。旧目标未达标与不能复用是两件事。history.models 分别报告建模准入。
- 若要求复用却没有历史查询权限或未确认可复用设计，向用户说明原因。通用接入可重查同工程最新记录，旧版固定接入需更新快照。确需关闭复用时征得用户同意，再关闭 history 并把 verify 设为 0，随后重新核验。不可伪报历史加速。
- 若仅缺少首次结果、工程与预算无误且历史条件明确，validate_config 会返回 review、needs_baseline_check=true 和 next=export_config。此时允许导出 pending_baseline 待验文件。已有结果不可读、路径缺失、历史未核实或存在其他异常时，不能据此放行。不要移除警告、手工构造待验文件或自动运行求解。
- 核对预算的 opening、search、verify_requested、verify_used、confirmation、upper_bound。实际可复验数可少于预留数。总上限不含仅读取的旧数据。MCP 不读取网页工作区中另外保存的角色绑定。网页导入时若已有角色绑定或数据库发生变化，可能重新分配联合扰动和逐点搜索次数。核对导入预览，保留用户指定的总上限。
- 导出会再核验一次。读数、工程或预算发生变化就重新检查。已核验状态仅说明本次检查通过，不能保证新仿真成功或策略全局最优。待首次仿真验证的状态更不能作为读数正确的证明。
