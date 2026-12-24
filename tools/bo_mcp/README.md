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
| 测试 | `check_connection` | 通用接入可用。仅测试引擎及获准查询的历史库，不读工程，不清空草稿。 |
| 读取 | `inspect_project` | 通用接入传 project 指定本机工程，按需传 reference 指定参考 JSON。每次调用都会清空原草稿。成功后返回工程信息、可调常量、结果路径、告警和新的 draft_id。 |
| 查历史 | `inspect_history` | 可选。查看同路径任务的工程摘要匹配情况及最近 20 项记录。实际准入点数由后续核验确定。 |
| 查字段 | `get_config_schema` | 可随时查单步 section 的 JSON Schema 或全部步骤。 |
| 目标 | `set_objective` | 提交任务名、功率或效率主目标、读数路径、方法与单位依据。 |
| 变量 | `set_variables` | 提交允许调整的参数及其范围和依据。未选数值常量按工程基准固定。 |
| 约束 | `set_constraints` | 必填统计起点和工程时间单位。频带按 GHz 传中心和半宽，无频带明确传 null。必须说明是否筛选波动。 |
| 策略 | `set_strategy` | 明确选择未来运行是否调用内置模型。按工程条件选择历史复用、联合扰动、物理策略等。 |
| 预算 | `set_budget` | 给总仿真次数上限、铺开名额、历史复验及末尾复算分配，至少保留一次搜索。 |
| 核验 | `validate_config` | 查看 resolved 中自动补全的曲线、倍率与开关，以及工程版本、抽样读数、预算、历史准入和警告。 |
| 交付 | `export_config` | 按 next=export_config 调用，导出前再次核对一致性。区分已核验 ready_for_review 和待首次验证 pending_baseline。 |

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

- 按 `next` 继续。每次接受新决策都会更新标识。改较早步骤会清除后续步骤及核验状态。用 `get_draft` 恢复同一会话进度。重新检查工程或退出进程会清空会话草稿。
- 仅缺首次结果且返回 `needs_baseline_check=true`、`next=export_config` 时，可以导出待验文件。基准点计入总预算，首次求解后核实路径与读数。已有结果不可读或出现其他待核事项时，根据提示修正。历史复用默认开启，未授权历史查询或可复用点数为零时应查明原因，经用户确认后可关闭复用并把历史复验设为 0。
- 相对波动 10% 填 10。默认同时检查功率和效率，另一项仅作约束。非标准路径或尚无结果时显式指定 companion。确认仅检查主目标波动后才能传 paired=false 和依据。绝对上限使用对应显示单位。0D 标量没有时域波动。
- 对照试验默认关闭。进带搜索、锁频和挑战者相互独立，关闭进带不删除目标频带。详见[策略取舍](skills/hpm-bo-optimization/references/strategy.md)和[核验与纠错](skills/hpm-bo-optimization/references/review.md)。
- 若 `can_write_file=true`，调用 `export_config` 时传 `write_file=true` 即可在授权目录新建 JSON，返回绝对路径 file。工具不接受任意文件名或覆盖操作。已核验文件名为 `BO-随机标识.json`，待验文件名为 `BO-pending-随机标识.json`。无文件写入权限时按原样另存为 UTF-8 JSON。已核验时可单独交付 config，待验时必须保留整份导出结果。
- 单工程模式保留旧版 `prepare_bo → check_bo → export_bo`，只用于兼容 [brief.example.json](brief.example.json) 格式的旧客户端。该入口使用旧策略并替换当前草稿，不能混用两条流程。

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

服务没有通用文件读写、HTTP 请求、任务提交或安装工具。预览进程将应用默认数据库指向内存。显式授权的历史库以 SQLite 只读方式打开，通用接入使用只读事务按需查询，单工程备份使用 `immutable=1` 并要求静止完整的快照。请勿仅复制正在运行的 WAL 数据库主文件。进程额外阻止 Python 层常见的写入、联网和求解入口。此保护不能替代系统沙箱，请使用可信的源码、Python 环境和 CST 本机库。
