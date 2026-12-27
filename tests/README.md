# 前后端回归检查

在仓库根目录用 PowerShell 运行。普通开发建议用第一条，发布验收用第二条。

```powershell
.\.venv\Scripts\python.exe tools\check_project.py
.\.venv\Scripts\python.exe tools\check_project.py --rust --strict
```

命令会显示本次 `reports/checks_时间戳/summary.md` 的位置。该目录已由 Git 忽略。每次运行都会保留独立日志和接口记录，失败的浏览器用例还会尝试保存截图。

## 环境

- 使用安装了 `requirements.txt` 依赖的开发环境，完整套件需要 PyTorch、scikit-learn、geatpy、FastAPI、httpx 等。验证环境为 Windows、Python 3.10.11 和 Node 24.18.0。
- 开发依赖中的 Shapely 2 供 MAGIC 离线几何检查使用。无需把它加入桌面运行时。
- 首次检出或前端锁文件变化后运行 `npm --prefix hpm-frontend ci`。浏览器测试通过开发依赖 `playwright-core` 使用已安装的 Chrome、Edge 或 Chromium。搜索不到时用 `$env:CHROME_PATH` 指定浏览器可执行文件的绝对路径。
- `--rust` 额外运行桌面外壳的 `cargo test --locked --offline -j 4`。需要桌面构建工具和本机 Cargo 依赖缓存。首次准备环境可在 `desktop/src-tauri` 执行 `cargo fetch --locked`。临时目录要有足够的编译空间。
- 无需启动前后端服务，也无需安装真实求解器、提供工程文件或填写大模型密钥。

## 检查提交范围

运行 `python tools/check_source.py --staged` 核对暂存区里下一次提交的全部文件。此命令不添加、删除或改写任何项目文件。未暂存文件不在检查范围内，可另用 `git status --short --untracked-files=all` 查看。

正式构建前执行 `python tools/check_source.py --release`。检查覆盖工程与结果文件、运行配置、本机回放材料、常见凭据、任务编号及内置索引归属。它检查当前提交及构建所需的工作区状态，不清理 Git 历史。规则无法识别所有自定义密钥或任意文件里的敏感内容，提交前仍需人工审阅差异。

## 选择运行范围

| 参数 | 做什么 |
|---|---|
| 无 | Python 全套、Node 前端测试、Vite 生产构建、浏览器联调 |
| `--only backend` | Python unittest 全套，含接口、后台任务、文档、数据库、桌面启动和下载页 |
| `--only frontend` | 运行 `hpm-frontend` 的 `npm test`，包含 Vue 函数测试 |
| `--only browser` | 重新构建到临时目录，通过本机独立服务执行浏览器流程 |
| `--only rust` | 只运行桌面 Rust 测试 |
| `--strict` | 可与上述参数组合。已知问题、跳过项都会使进程返回非零。后端和浏览器同时运行时，还要求每个公开操作至少有一次成功响应或握手 |

### 怎么看结果

- **常规模式**会保留已知问题清单，不把这些用例计入通过数。新的普通失败、执行错误、构建失败、缺少结果或已知失败用例意外通过都会令检查返回非零。常规模式退出码为 0 仍需查看已知问题栏。
- **严格模式**适合发布检查。只要仍有已知失败，即使没有新增失败也会返回 1。先看 `summary.md`，再在 `backend.log` 搜索 `KNOWN:`、`FAIL:`、`ERROR:`，或在 `frontend.log` 搜索 `审阅`。已知用例实际执行了断言。
- `routes.json` 统计主应用 OpenAPI 中的方法和模板路径，以及注册的 WebSocket 路径。`backend.json` 和 `browser.json` 分列各阶段。`observed` 记录收到响应头或 WS 握手/关闭事件的操作，`accepted` 记录至少一次 2xx 或握手成功的操作。路由命中率不能代表分支覆盖率。业务错误也可能通过 HTTP 200 返回。
- 2026-12-13 审阅中的 20 个后端和 7 个前端已知失败用例现已转为普通回归测试。保留原始复现条件和正确行为断言。后续失败先查原因，避免通过新增预期失败或跳过标记绕过检查。

## 覆盖范围

| 文件 | 主要断言 |
|---|---|
| [微信查询与对话](test_wechat_agent.py)、[连接与桌面 API](test_wechat_bot.py)、[协议](test_wechat_ilink.py) | 只读连接、选点与追问、历史查询、BO 顾问与备用模型、敏感字段过滤、桌面试问、模拟扫码、旧会话迁移、跨库重连与清除。自动测试不接触微信账号、外部模型或真实工程 |
| `test_workflow_workspace.py` | HPM_Data 根目录和独立路径、重启前保持旧数据库与归档配对、工作区预览、备份、切库、旧库兼容、配置、会话隔离、历史、波形、训练日志、单位、Excel、旧调用回填 |
| [MAGIC 文件与独立转译](test_magic_library.py)、[手动确认](test_magic_confirmation.py) | 自动扫描与路径核验、按记录追溯、归档迁移和异常回滚、源文件变化、显式确认与重复提交保护 |
| `test_workflow_tasks.py` | 工程副本、参数、配置、预检、扫参、批量算法、互斥、终止与断点恢复、WS、归档与删除 |
| `test_workflow_bo.py` | 逐点任务、暂停撤销与确认、进度读取时序、停止续跑、建议顺序、复盘和调用详情 |
| `test_workflow_assistant.py` | 多任务和文档模式、流中断、模型回退、上下文、历史隔离、排序、Word 与 Markdown |
| `test_workflow_nn.py` | 临时 TorchScript 模型、预测及梯度、三维扫描、离线演化、增量回放、在线训练、重新加载、写库失败 |
| `test_workflow_desktop.py`、`test_workflow_desktop_entry.py` | 登录会话、引导、目录联动、探测、设置、更新与任务互斥，区分导入模块和脚本启动 |
| `test_tube_describe.py`、`test_precheck.py`、`test_cold_bo.py` | 建模历史树从工程文件夹或 `.cst` 文件内部读取；工程结构读不出来时物理角色和手填腔数补齐管子参数；补充角色的校验与提示词；体检记下腔数和阳极内半径的来源，“这次不生效”写明缺的是哪一样 |
| `test_bo_replay.py`、`test_bo_search_replay.py`、`test_bo_gp_window.py`、`test_bo_state_report.py`、`test_bo_history_readonly.py`、`test_bo_report_index.py` | 离线回放：底本冻结与三版本身份、存档轨迹与去重口径、决策重放与开关对照、GP 精度与稳态窗口、复用筛选与追加一致性、只读库快照与 WAL、以及报告分母的汇总索引。真实回放报告仅保存在本机的 `docs/bo_replay/` 中，公开测试使用合成夹具 |
| [Vue 边界回归](../hpm-frontend/tests/contract-regressions.test.cjs) | 使用 Vue 编译器读取视图中的实际函数，在受控环境模拟预检返回顺序、配置重载、手动映射、频谱坐标轴、零概率和跨模型历史 |
| [浏览器工作流](../hpm-frontend/e2e/workflows.test.mjs) | 首页到指定任务、波形和导出，设置保存与重载、默认只显示一个位置、取消切换、新旧目录区分、首次引导回到设置页、MAGIC 归档迁移，扫参和优化分别保存、启动、接收 WS 并回查每条记录，文档上传和流式回答、保存和移除，神经网络加载和预测显示，切换波形后核对图表实际绘制的时间和频率轴，验证 MAGIC 单工程转译、返回核对、归档切换和记录查询 |
| `test_home_summary.py`、`test_rag_model_lifecycle.py` | 首页多单位纪录、104 项混合任务的查询数上限，检索状态、路径隔离与模型生命周期 |

### 测试隔离与边界

[统一入口](../tools/check_project.py) 在临时目录复制后端源码、测试和少量仓库资源，过滤本项目的路径及模型配置环境变量。Vue 在现有前端目录运行测试和构建，构建输出指向临时目录。浏览器服务仅绑定 `127.0.0.1` 的临时端口。使用临时 SQLite、项目副本、合成样本和浏览器上下文。不要直接运行 `check_api.py`，也不要把浏览器测试指向正在使用的服务。

真实 Vue、FastAPI、SQLite、序列化、推送和文件读写参与联调。文件选择、求解器、模型服务和安装器等外部边界在这套回归中采用替身。桌面脚本入口用 TestClient 接管服务启动。Rust 测试覆盖窗口布局和安装后的数据目录选择，包括旧版目录、引导文件和不可写目录。

## Windows 发行验收

每次更新先按[说明同步清单](../desktop/README.md#每次更新都要同步的说明)核对手册、项目说明、专项指南、下载页和本版更新日志。涉及 MAGIC 时，用临时工作区检查单个工程转译后仍在等待确认，重开能看到原输入，未配置求解器也能导出。用模拟任务核对手动运行、文件归档和工作台读取。此项不验证真实求解的物理等价性。

- [补丁测试](test_build_patches.py)在 Windows 编译独立更新器，使用临时安装树和模拟注册信息验证文件替换、意外中断恢复、失败回滚、重复执行、原文件被修改和用户数据保留。签名与镜像测试需要安装开发依赖中的 `cryptography`。
- 进入 1.0.2 的补丁测试还覆盖连续升级遗留的已知卸载程序、未知文件拒绝、备份后断电和回滚。托管发布环境从实际安装中采集卸载程序，核对补丁结果与整包一致，并检查用户选择删除时的本机清理及外部文件保留。
- [注册表隔离测试](IsolatedRegistryPatchHost.cs)在测试进程内将 HKCU 映射到专属临时键，执行正式编译方式生成的补丁。覆盖仅允许写值、拒绝写值、登记版本滞后和单独重试。静默模式返回码 `3` 表示程序更新成功，但 Windows 显示版本未同步。
- [更新客户端测试](test_desktop_updater.py)覆盖匹配补丁、全量回退、官方地址、签名字段、下载体积和散列校验。Rust 另有签名、文件锁和更新任务预留测试。GitHub 发行验收使用 `--require-signature --install --base-dir` 逐个安装旧版、执行对应补丁、检查注册版本及数据，再测试后端和卸载。

- [发布资源测试](test_release_payload.py)使用合成数据验证发布文件清单、规律库隐私检查、前端分块完整性、本机路径排除、内置运行时清理、更新退出权限和清单一致性。
- [安装器测试](test_addon_installer.py)覆盖组件选择、取消、安装目录、模板保护、卸载提示与数据保留规则。[浏览器工作流](../hpm-frontend/e2e/workflows.test.mjs)还覆盖可选组件弹窗和依赖联动。
- [下载页测试](test_download_page.py)覆盖主下载链接、镜像版本与校验码、缺少清单的页面、PowerShell 校验命令、安装与卸载说明。
- [构建脚本](../desktop/build_release.ps1)在生成安装包前用嵌入式 Python 实际检查依赖、PDF 文本提取、空库启动、静态首页和文档接口。

构建后可在仓库根目录只核对本机产物。将版本和目录替换为本次构建的值。此命令不启动安装器。

```powershell
.\.venv\Scripts\python.exe -B tools\check_release.py --version 0.7.1 --folder .\release_out
```

[发布工作流](../.github/workflows/release-desktop.yml)在发布前另用 `--install` 在干净的 GitHub 托管 Windows 环境中运行真实安装器，检查注册信息、安装内容、内置后端启动、默认卸载保留数据、重装复用和显式删除数据。此模式会拒绝个人机器和已有安装环境。发布后，工作流核对公开 GitHub 下载文件的 SHA256，再更新下载页；这时的下载页只有 GitHub 链接。Gitee 镜像由本机的 `tools\mirror_gitee_local.py` 在发版后补上，它上传后以不带令牌下载回来的校验码为准，一致才重新出下载页；[它的测试](test_mirror_gitee_local.py)只用合成文件，不上传也不推送。

人工验收可使用可丢弃的 Windows 用户环境。从[下载页](https://zttt-lab.com/)点击下载，核对校验码，按向导安装。分别检查首次引导、可选组件跳过和补装、设置跨重启保留、托盘退出和两种卸载选项。只改安装路径无法隔离同一用户的注册表、快捷方式和旧数据。真实求解器、外部模型账号和长任务中断恢复仍需独立验证。
