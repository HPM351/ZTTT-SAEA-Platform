# 用外部 Agent 生成混合 BO 配置

外部 Agent 按 [Skill](skills/hpm-bo-optimization/SKILL.md) 解读用户目标与工程证据，通过 MCP 分五步提交决策。软件从工程提取固定项、计算单位倍率与搜索次数，核验后导出完整 JSON。桌面安装版自带 Python 和 MCP 组件。生成配置不启动求解器，也不需要内置模型的密钥。

## 快速使用

1. 进入「设置 → 外部 Agent 接入」，选择是否允许只读查询历史，点击「生成并复制 Agent 接入提示词」，粘贴到支持本机读写的 Agent 对话中。首次接入不需要选工程。源码用户也可在准备环境后双击 [生成接入配置.cmd](生成接入配置.cmd)，默认不连接历史库。
2. 新开对话，让 Agent 调用 `check_connection`。也可按[客户端接入说明](CLIENT.md)手动加载 `codex.toml` 或 `mcp.json`，并加载整个 `hpm-bo-optimization` 文件夹。不支持 Skill 的客户端可请求同源的 MCP 提示 `bo_guide`。
3. 在对话中给出本机 `.cst` 的绝对路径和优化要求，可附同工程、同版本的参考 JSON 路径。换工程时直接提供新路径，不用重配 MCP 或 Skill。
4. 在「联合优化 → 混合 BO → 导入 JSON」中选取 `exports` 下新生成的文件，点击「核验并比较」，确认差异后再「填入页面」。导入时会用当前数据库和已保存的角色绑定重新核验。历史点数及开局与搜索次数分配可能变化，总次数仍受上限约束。导入不会自动运行仿真。

可以这样开始对话。

> 请帮我给 `D:\CST files\样管.cst` 制定混合 BO 方案。目标是提高效率，新增仿真最多 50 次。先核对结果路径、可调参数及已有历史，汇总需要确认的问题。确认后导出 JSON，并说明预算分配和可复用点数。不要启动仿真。

## Agent 调用顺序

配套 Skill 包含[仿真案例](skills/hpm-bo-optimization/references/cases.md)，覆盖进带、开局建议、普通 BO、主目标取舍和外部历史复用。Agent 按当前工程选择有参考价值的案例，并在导出结果的 basis 中说明选择和差异。案例只用于配置参考，不向优化器注入样本。接入包会复制这些资料，MCP 提示 `bo_guide` 同步提供相同内容。

| 步骤 | MCP 工具 | 输入与反馈 |
|---|---|---|
| 测试 | `check_connection` | 通用接入可用。检查引擎、权限、软件及 Skill 版本、资料摘要，不读工程，不清空草稿。 |
| 指南 | `get_guide` | 按 section 读取 workflow、strategy、review 或 cases 索引。选择案例后再传 case_id。旧客户端可继续用 bo_guide。 |
| 读取 | `inspect_project` | 通用接入传 project 指定本机工程，按需传 reference 指定参考 JSON。每次调用都会清空原草稿。成功后返回工程信息、可调常量、结果路径、告警和新的 draft_id。 |
| 查历史 | `inspect_history` | 按版本统计同路径所有任务及记录数，列出最近 20 项任务。对最近不同版本提供可核实的参数与建模历史差异，缺少证据时标为未知。 |
| 查路径 | `search_result_paths` | 读取工程可传 compact=true 精简结果树。按 query 搜索完整路径，空串列全部，offset 和 limit 分页。 |
| 集中确认 | `analyze_variables` | 读取变量类别、注释、角色线索。按同版本参考配置、同版本已完成 BO 任务范围、扫描极值的顺序提供候选依据，需用户确认。单点不推断范围。 |
| 查字段 | `get_config_schema` | 优先查工具自带的参数说明。可传 section 取单步完整格式，另传 compact=true 仅取字段索引。 |
| 目标 | `set_objective` | 提交任务名、功率或效率主目标、读数路径、方法与单位依据。 |
| 变量 | `set_variables` | 提交允许调整的参数及其范围和依据。未选数值常量按工程基准固定。 |
| 约束 | `set_constraints` | 必填统计起点和工程时间单位。频带按 GHz 传中心和半宽，无频带明确传 null。必须说明是否筛选波动。 |
| 看样本 | `analyze_performance` | 前三步完成后按用户时间窗读取一个已有 Run。优先匹配当前工程基准，区分样本达标、主峰可信和在带内。 |
| 试算 | `simulate_history` | 假设开启复用，按当前设计精度、联动和约束计算入库前后设计与各模型可用点数。未授权查库时增量未知。只读试算不会授予入库权限。 |
| 看建议 | `recommend_strategy` | 结合已读取的样本和试算、网页默认值及内置模型许可，给出建议与案例编号。不改草稿。 |
| 策略 | `set_strategy` | 明确选择未来运行是否调用内置模型，提交策略和 basis。可用 deviation_reasons 按字段注明偏离默认值的原因。修改参数精度或联动后请重新试算。 |
| 预算 | `set_budget` | 分配 CST 总仿真次数上限、铺开名额和历史复验，至少保留一次搜索。省略 `confirm` 或填 0。用户可以在任务完成后手动发起 MAGIC 复核。 |
| 可选预览 | `preview_cst_dataset` | 传最新 draft_id。只读统计已有 CST 结果中的可入库数、达标数、跳过数、重复情况及至多五条样例。 |
| 可选入库 | `import_cst_dataset` | 仅向启用逐次确认的通用连接提供。用户要求入库时传 draft_id 和最新 preview_id，等待本机确认。返回后使用新 draft_id，重查历史并核验。 |
| 核验 | `validate_config` | 查看 resolved 中自动补全的曲线、倍率与开关，strategy_changes 中的默认值差异，以及工程版本、抽样读数、预算、历史准入和警告。 |
| 交付 | `export_config` | 按 next=export_config 调用，导出前再次核对一致性。write_file=true 时可另传 write_report=true 保存同名说明，compact=true 仅精简成功落盘后的回复，待验文件仍保留完整信封。 |

接口 3 保持原有五步和配置文件兼容。接入时用 `service_mode` 区分源码与桌面安装，应用版本和接口版本分别记录。新增分析均使用最新 draft_id，不消耗仿真预算。建议先查历史再分析变量，把用户尚未提供且无法从工程证实的要求集中确认。历史复用默认开启，未授权查询或读取失败时不能把未知当成零。导出的 Markdown 用于审阅，只把 JSON 导入优化页。

每个 `set_*` 都接收最新 `draft_id` 和一个完整的 `decision` 对象。以下是第三步的示例输入，示例取值不作为通用推荐。

```json
{
  "draft_id": "替换为上一步返回的标识",
  "decision": {
    "stable_time": 20,
    "time_unit": "ns",
    "frequency": null,
    "fluctuation": {"enabled": true, "mode": "relative", "limit": 10}
  }
}
```

- 按 `next` 继续。每次接受新决策都会更新标识。改较早步骤会清除后续步骤及核验状态。用 `get_draft` 查看当前服务进程中的进度。重新检查工程或退出进程会清空未保存的会话草稿。
- 仅缺首次结果且返回 `needs_baseline_check=true`、`next=export_config` 时，可以导出待验文件。基准点计入总预算，首次求解后核实路径与读数。已有结果不可读或出现其他待核事项时，根据提示修正。
- 五步流程默认尝试复用。查库确定无可用点时，`cold_start.screening` 保留原筛选说明，导出配置自动关闭本次复用，复验设为 0 并重新分配搜索次数。导出前按最初意图重查，避免漏掉新入库的点。未授权查询或读取失败时仍需先核对。关闭查询且不使用历史时传 history=false 和 verify=0。
- 导入预览仅对当前草稿、工程和已选数据库有效，15 分钟内可用一次。启动导入后，Windows 显示默认拒绝的确认框。确认后重读实际结果，比对源工程、建模证据、数据库文件身份和预览指纹，再通过与网页一致的事务写入。相同数据集不会重复创建。修改草稿、换工程、取消、超时或内容变化后重新预览。查重和可复用资格分别判断。
- 相对波动 10% 填 10。默认同时检查功率和效率，另一项仅作约束。非标准路径或尚无结果时显式指定 companion。确认仅检查主目标波动后才能传 paired=false 和依据。绝对上限使用对应显示单位。0D 标量没有时域波动。
- 对照试验默认关闭。进带搜索、锁频和挑战者相互独立，关闭进带不删除目标频带。详见[策略取舍](skills/hpm-bo-optimization/references/strategy.md)和[核验与纠错](skills/hpm-bo-optimization/references/review.md)。
- 若 `can_write_file=true`，调用 `export_config` 时传 `write_file=true` 即可在授权目录新建 JSON，返回绝对路径 file。工具不接受任意文件名或覆盖操作。已核验文件名为 `BO-随机标识.json`，待验文件名为 `BO-pending-随机标识.json`。无文件写入权限时按原样另存为 UTF-8 JSON。已核验时可单独交付 config，待验时必须保留整份导出结果。
- 单工程模式保留旧版 `prepare_bo → check_bo → export_bo`，只用于兼容 [brief.example.json](brief.example.json) 格式的旧客户端。该入口使用旧策略并替换当前草稿，不能混用两条流程。

## 跨会话保存、恢复和比较

指定 `--export-dir` 的连接可在 `inspect_project` 成功后按用户要求保存五步流程的进度。生成的接入包把存档放在本机 `exports/bo-drafts/`，换客户端或重新生成接入包时请先核对导出目录。同一导出目录的连接可能共享存档。草稿含工程路径、配置和依据，请妥善保管。仅导出的配置 JSON 可交给联合优化页。

| 工具 | 用法 |
|---|---|
| `save_draft(draft_id, label)` | 保存已完成的部分或全部决策，返回独立的 `saved_id`。再次保存会新建存档。 |
| `list_saved_drafts()` | 查看当前工程路径最近 20 份存档。按名称、时间和标识选择，同路径仍要核对版本。 |
| `compare_drafts(draft_id, saved_id)` | 只读比较当前草稿和一份存档。另传 `other_saved_id` 可比较两份存档。 |
| `restore_draft(draft_id, saved_id)` | 从选定存档恢复到新的会话草稿。接下来的操作使用返回的新 `draft_id`。 |

恢复前先保留需要的当前进度。新会话先按用户指定的路径读取原工程，如当初用了参考 JSON，须再次指定同一份有效参考。服务会检查工程路径、摘要和建模证据。工程或参考不匹配时应重新核对需求。存档不能自行指定文件供服务读取。

恢复后用 `get_draft()` 查看进度。修改目标、变量或约束等较早步骤时，按 `next` 补齐受影响的决策。数据库内容、已通过的核验、导入预览和入库许可不会随草稿恢复。按当前连接的权限重查历史、重新分析样本及试算复用，完成五步后通过 `validate_config` 再导出。申请导入须重新预览并逐次确认。

## 如何分别设置功率、效率与频谱限制

假设主目标为提高功率，功率至少 0.2 GW，效率在 40% 到 100% 之间，功率相对波动不超过 12%，效率相对波动不超过 10%。第三步的 decision 可按下例填写，频带及读数路径须按工程确认。

```json
{
  "stable_time": 20,
  "time_unit": "ns",
  "objective_bounds": {"min": 0.2},
  "fluctuation": {"enabled": true, "mode": "relative", "limit": 12},
  "companion": {
    "name": "效率 (%)", "path": "Tables\\1D Results\\EFF",
    "quantity": "efficiency", "method": "time_mean",
    "source_unit": "1", "output_unit": "%", "basis": "本例以比例读取，按百分数显示"
  },
  "companion_bounds": {"min": 40, "max": 100},
  "companion_fluctuation": {"enabled": true, "mode": "relative", "limit": 10},
  "frequency": {
    "name": "频率 (GHz)", "path": "Tables\\1D Results\\FFT", "source_unit": "GHz",
    "ghz": 3.0, "tolerance_ghz": 0.1, "max_diff_ghz": 0.2, "max_side_ratio_pct": 15,
    "basis": "本例主峰允许偏差 0.1 GHz，以 0.2 GHz 半宽统计带外峰值幅度比"
  }
}
```

上下限含等号，单侧限制只填 min 或 max。另一项的独立限制须同时明确 companion 的路径与单位。单独设置 companion_fluctuation 时省略 paired。主峰容差按 tolerance_ghz 与 max_diff_ghz 中较小者判定，带外峰比使用 max_diff_ghz 作为统计半宽，未填时使用 tolerance_ghz。

第四步可通过 `centered_slot=true` 保持耦合缝中心。起点参数不参与独立搜索，随终点变化。终点必须是可调变量。非默认名称须在 `slot_parameters` 中指定 start、end 和相应的 height。配置示例不构成通用优化建议。

## 源码环境准备

在 Windows 上从源码仓库根目录执行。先按[项目说明](../../README.md)配置项目的 `.venv`，确保它能读取本机 CST 结果。MCP SDK 使用独立虚拟环境，不加入应用运行时。

```powershell
py -3.10 -m venv .\tools\bo_mcp\.venv
$python = '.\tools\bo_mcp\.venv\Scripts\python.exe'
& $python -m pip install -r .\tools\bo_mcp\requirements.txt
& $python -I -B -X utf8 -m unittest discover -s .\tools\bo_mcp -p 'test_*.py'
```

测试使用临时的无结果工程验证 stdio 通信、待核状态和过期保护。默认跳过本地真实工程验收。已有独立 SDK 环境时可直接指定其 Python。

## 接入客户端

参考 [mcp.example.json](mcp.example.json)。将 `command` 和 `server.py` 改为实际绝对路径，保留 `--workspace`，即可在支持 stdio MCP 的外部客户端中按其配置格式添加。客户端启动子进程，服务不监听网络端口，也不需要另开终端挂机。此示例不连接历史库且只返回配置内容。要在指定目录生成文件，可使用设置页或 [接入生成器](CLIENT.md)。

| 启动参数 | 作用 |
|---|---|
| `--workspace` | 通用接入。每次拟稿时通过 `inspect_project` 指定工程。和 `--project` 二选一 |
| `--history-db` | 仅限通用接入。可选，本机软件数据库的固定路径，按工程查询最新已提交记录。支持活动 WAL |
| `--allow-dataset-import` | 可选，默认关闭。须与 `--workspace --history-db` 同用，仅允许用户逐次确认后向该库导入已预览的结果，不能写入快照 |
| `--project` | 兼容以前的单工程接入。固定已有本机 `.cst` 文件，调用 `inspect_project()` 时不传路径 |
| `--reference` | 仅限单工程接入。可选，同路径、同版本的完整配置 JSON |
| `--db` | 仅限单工程接入。可选，已关闭的一致 SQLite 历史备份，拒绝有待写入日志的文件 |
| `--export-dir` | 可选，允许在此本机已有目录新建配置文件。省略时只返回数据 |
| `--engine-python` | 可选，指向可信的项目 Python 解释器，默认从源码根目录的 `.venv` 读取 |

通用接入中，下面的工具输入会选定本次拟稿的工程和参考配置。没有参考文件时省略 `reference`。请先保存工程，需要核验已有曲线时保留同名目录下的 Result 并关闭工程。

```json
{
  "project": "D:/CST files/样管.cst",
  "reference": "D:/BO/样管.bo.json"
}
```

**权限和更新**　通用接入允许客户端指定本机不同的 CST 工程。只向可信客户端提供配置，使用云端模型前确认可分享工程路径、变量值、结果路径及历史摘要。历史库由启动参数指定，工具不能更换数据库。新增已提交的结果后可以直接重新查询，不需要更新接入包。若核验至导出期间历史或工程信息有变，请按返回提示重新核验。更换数据库路径或取消历史授权时，请更新客户端配置并重启该服务。

## 本机验收与边界

可选的集成测试使用本机已授权文件，要求有实际可复用设计，且首份意图启用历史复用。它还会断开参考和快照，独立拟稿再核验一轮。将示例路径改成实际文件。

```powershell
$env:BO_TEST_PROJECT = 'C:\projects\sample.cst'
$env:BO_TEST_REFERENCE = 'C:\projects\sample.bo.json'
$env:BO_TEST_DB = 'C:\backups\history.db'
$env:BO_TEST_BRIEF = 'C:\projects\sample.brief.json'
& $python -I -B -X utf8 .\tools\bo_mcp\test_stdio.py
```

服务没有通用文件读写、HTTP 请求、任务提交或安装工具。预览进程将应用默认数据库指向内存。通用接入以 SQLite 只读事务查询历史，单工程备份使用 `immutable=1` 并要求静止完整的快照。请勿仅复制正在运行的 WAL 数据库主文件。独立的导入进程只在本机确认后打开已选数据库，限制为读取和新增数据集所需的表与操作。进程额外阻止 Python 层常见的写入、联网和求解入口。此保护不能替代系统沙箱，请使用可信的源码、Python 环境和 CST 本机库。
