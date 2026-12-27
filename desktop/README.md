# HPM-OPT Lab 桌面端

[Windows 下载安装指南](../README.md#1-下载安装) · [回归检查与验收](../tests/README.md)

桌面版使用 Tauri 2、Edge WebView2 和本地 FastAPI 服务。生产模式启动内置 Python，在本机空闲端口提供前端和接口。用户无需安装开发环境。

## 开发和预览

在 Windows x64 上准备好[源码运行环境](../README.md#3-从源码运行)、Rust stable MSVC 工具链、Visual Studio C++ 生成工具、Windows SDK 和 WebView2。从仓库根目录运行。

| 命令 | 用途与数据范围 |
|---|---|
| `.\desktop\dev.ps1` | 启动或复用后端和 Vite，再打开桌面窗口。默认端口为 8000 和 5173。会使用开发环境的数据。 |
| `.\desktop\run_sandbox.ps1` | 用本地源码、开发 Python 和生产前端预览桌面版。默认临时创建数据库、设置、日志和窗口状态。 |
| `.\desktop\build_release.ps1` | 在临时目录组装正式安装包，输出到 `release_out\`。 |

- 要在本机指定桌面编译目录，可在仓库根目录的 `.cargo/config.toml` 中添加 `[build]` 和下一行 `target-dir = 'D:\HPM_Opt_Build\target'`。该文件不提交。开发、沙盒和本地打包共用此目录，显式设置的 `CARGO_TARGET_DIR` 优先。未配置时，脚本继续使用 `%LOCALAPPDATA%\HPM_Opt_Build\target`。
- `dev.ps1` 启动的后端默认监听源码变更，`-NoReloadBackend` 可以关闭监听。复用的服务沿用原来的启动选项。修改 Rust 或启动页后需重启外壳。
- `run_sandbox.ps1` 复用已有的 `dist\` 和桌面程序。可传 `-RebuildFrontend`、`-RebuildShell` 强制重建。`-KeepData` 或显式指定 `-SandboxDir` 时保留数据。预览仍可读取开发环境配置，编译也会使用前端和 Cargo 缓存。不要在预览中联动真实工作区做删除、导入或升级测试。
- 外壳采用单实例模式。切换预览、开发和安装版前，先用托盘菜单「彻底退出」。启动页遇到错误可打开日志，后端日志通常位于数据目录的 `logs\backend.log`。

## 每次更新都要同步的说明

1. 核对本次用户能看到的入口、实际按钮名称、默认行为、文件位置和限制，并在同一次改动中同步[项目说明](../README.md)、[软件内手册](../hpm-frontend/src/content/platformManual.js)及受影响的专项指南。工作流有变化时也更新[验收说明](../tests/README.md)。
2. 发布时核对 `VERSION`、桌面与前端包版本及锁文件的根包。把本次变更和可直达升级的起始版本写入[更新日志](../CHANGELOG.md)。核对[下载页安装指南](../tools/download_page/index.template.html)的运行条件、备份和升级说明。
3. 将更新日志中本版本的条目作为发布工作流的 `notes`。在正式安装包、应用内更新提示、两站发行页和下载页核对版本、功能说明与补丁范围。

## 构建安装包

需要可读取 Git 提交的完整检出目录，以及 npm、PyPI、Python 嵌入式发行包和 Rust 依赖的下载能力或相应缓存。脚本使用项目的 `.venv\Scripts\python.exe` 或 PATH 中的 `python`。建议使用 Python 3.10.11 和较短的可写临时目录。

```powershell
.\desktop\build_release.ps1
# 也可指定版本、更新说明和独立输出目录
.\desktop\build_release.ps1 -Version 1.0.2 -NotesFile .\release_notes.md -OutputDir .\release_out
```

- 提交前运行 `python tools/check_source.py --staged` 检查完整暂存区。正式打包会再执行 `python tools/check_source.py --release`，检查已提交的源码、运行文件和内置索引，拒绝混用未提交代码与旧版内置数据。预览未提交修改可使用 `run_sandbox.ps1`。
- 默认读取根目录的 `VERSION`。版本只写入临时打包副本，源码版本文件保持原样。发布前应核对版本、标签和提交。新建的源码模块需先纳入 Git 跟踪，发布数据需先审核并提交。
- 默认在临时目录执行 `npm ci` 和生产构建。`-SkipFrontendBuild` 会复用本机 `dist\` 的入口及所引用资源，仅适合已确认来源和版本的构建结果。
- 编译使用 `@tauri-apps/cli@2.13.0` 和自定义 [NSIS 模板](src-tauri/installer.nsi)。升级 CLI 时一起核对模板、[可选组件和卸载提示](src-tauri/hpm-addons.nsh)以及 [资源目录映射](src-tauri/tauri.release.conf.json)。请保持 `hpm-addons.nsh` 为带 BOM 的 UTF-8。
- 构建会检查内置 Python 导入、PDF 文本读取、空工作区启动、页面和接口、发布文件及本机路径。成功后生成 `HPM-OPT-Lab_<版本>_x64-setup.exe`、`latest.json`、`latest-gitee.json` 和 `SHA256SUMS.txt`。脚本清理临时工作目录，工具缓存和输出目录保留。
- [发布工作流](../.github/workflows/release-desktop.yml)由 `v*` 标签或手动触发。GitHub 是主下载源，Gitee 为可选镜像。[下载页生成器](../tools/build_download_page.py)根据清单生成单页，工作流将其写到 `site` 分支。本地构建不会发布或更新网站。
- **工作流不往 Gitee 传安装包**：GitHub 的机器传到 Gitee 不到 0.8 Mbps，12-15 和 12-16 两次都超时，所以刚发完时下载页只有 GitHub 链接。发版后在本机运行下面这条命令补镜像：

  ```powershell
  .\.venv\Scripts\python.exe tools\mirror_gitee_local.py --version 1.0.2
  ```

  它从 GitHub 下载发布的安装包、补丁和清单，核对签名和文件后用本机 Git 保存的 Gitee 登录上传。也可以用环境变量 `GITEE_TOKEN` 指定令牌。上传后逐个匿名下载并比对，通过后才在 `site` 分支追加下载页提交。只允许快进推送，远端页面在发布期间变化时请核对后再试。手工在 Gitee 网页上传过时，加 `--page-only` 只核对和生成下载页。之后在 [zttt-lab.com](https://zttt-lab.com/) 复核版本、链接和 SHA256。

## 增量更新与签名

从 0.8.0 开始，发布流程取最近五个不低于 0.7.1 的正式版本，分别制作直达补丁。发布前检查所有指定来源版本的补丁都存在，并在临时 Windows 环境对每个旧版本分别执行补丁安装和整包覆盖，检查历史任务、配置、组件、程序备份和升级后的启动。首次发布需要在 GitHub Actions 配置仓库密钥 `HPM_UPDATE_SIGNING_KEY`。值是 Ed25519 私钥原始 32 字节的 Base64 文本。只将对应的公钥提交到 `desktop/src-tauri/update-public-key.txt`。私钥要在仓库外加密备份。旧客户端内置的公钥不变，替换密钥会使它们拒绝后续更新。

本地打包使用 7-Zip、Windows 自带的 .NET Framework 4.x 编译器和装有 `cryptography` 的 Python。将 7z.exe 加入 PATH 或用 `-SevenZip` 指定路径。本地签名优先从同名环境变量读取私钥，未指定时读取当前用户的 `~\.hpm-opt-release\update-ed25519.key`。构建机只从密钥环境变量读取。示例命令在仓库根目录运行。

```powershell
.\desktop\build_release.ps1 -PatchFrom 1.0.1,1.0.0,0.9.3,0.9.2,0.9.1 -BaseDir "$env:TEMP\hpm-mirror" -OutputDir .\release_out\local-test
.\.venv\Scripts\python.exe -B tools\check_release.py --folder .\release_out\local-test --version 1.0.2 --require-signature
```

- [生成脚本](../tools/build_patches.py)从缓存或 GitHub 读取历史安装包并验证。0.7.1 至 0.7.3 使用已核对的正式版 SHA256，后续版本同时验证签名。按解包后的实际文件比较，包括 Python 依赖和前端分块。体积达到完整包 70% 的补丁会被略过。下载时按来源、大小和内容摘要区分断点，服务器不支持 Range 时从头下载。
- 仅发布同一次构建的完整包、补丁、清单和校验码。同一版本重复构建的二进制可能不同。GitHub 发布完成后，镜像复用这些产物。直接执行不带 `-PatchFrom` 的本地构建仍可用于整包测试，生成的无签名清单不能在新客户端内启动更新。
- [客户端](../engine/desktop_updater.py)按当前版本、目标版本及官方地址选择包，重新读取清单后下载。桌面外壳校验 Ed25519 签名和 SHA256，再检查任务占用并启动独立更新器。签名绑定包类型、起始版本、目标版本和文件摘要，因此两个镜像可以共用签名。它与 Windows Authenticode 代码签名相互独立。
- [独立补丁](updater/Patch.cs)从当前用户的注册表核对安装位置及版本，等待主进程退出，核对旧文件后才替换。只操作清单中指定的程序文件，保留数据和选装组件。普通错误触发回滚，强制中断后再次运行同一补丁可恢复未完成的更新。安装完成时同步 Windows 显示版本。手动运行需要用户确认，应用内启动成功后会自动重启。
- 从 1.0.2 之前的版本跨到 1.0.2 及以上版本时，补丁也更新卸载程序以识别 HPM_Data。发布环境会在签名前从安装包取得卸载程序。旧补丁可能留下更早版本的卸载程序，只有摘要符合已核验版本才允许替换。中断时会按原文件校验并回滚。遇到未知文件请改用完整包覆盖安装。
- 0.7.1 的卸载逻辑不同。仅在干净的 Windows 发布环境中，分别从正式旧包和本次构建提取实际生成的卸载器，参与补丁校验、替换及回滚。0.7.1 至 0.7.3 的旧客户端只能手动下载补丁，软件内更新入口仍指向整包。用过自编译版本、非公开过渡补丁、缺少安装登记或手动改过程序文件时，请使用完整安装包。
- 整包升级会在同一磁盘暂存新程序，将原程序目录和卸载器保留在安装目录下的 `.hpm-program-backups`。原有 `HPM_Data`、`data`、用户配置、组件选择与外部工作区均保留。数据库首次升级时，在实际数据库旁的 `backups/db_upgrades` 创建 SQLite 快照，迁移失败时回滚。请为程序副本和数据库备份预留磁盘空间。

## 安装包内容

[发布资源脚本](../tools/release_payload.py)将程序和数据分开处理。

| 位置 | 来源和用途 |
|---|---|
| `app\` | 后端入口、数据库与配置代码、版本、引擎 Python 模块和两个组件依赖清单。 |
| `app\dist\` | Vue 生产页面、所引用的静态资源和界面图标。下载页和开发预览文件不随包发布。 |
| `app\knowledge\lawlib.db` | 从 Git `HEAD` 的 `knowledge\lawlib.seed.db` 检查并压实。首次使用时初始化到用户数据目录。更新快照可用 `tools\lawlib_export_seed.py`，提交前核对内容。 |
| `app\knowledge\kb_data\` | 从同一提交读取手册向量库和当前有效的向量索引。随程序更新。 |
| `app\models\` | 同一提交中的两个内置代理模型及对应元数据。 |
| `runtime\` | Python 3.10 嵌入式运行时和 `requirements-desktop.txt` 所需依赖。组件安装通过内置 Python 调用 pip。 |

用户任务库、工作区配置、密钥文件、工程、归档、文档、日志、自训练模型和本机扩展目录均不属于发布资源。PyTorch 及本地知识库的运行库和向量模型由用户选择下载，默认存放在数据目录的 `addons\` 下。

## 微信助手与升级

桌面端仅在本机回环地址启用微信助手。绑定信息使用当前 Windows 账户的 DPAPI 加密，保存在 `%LOCALAPPDATA%\HPM-OPT-Lab-WeChat\binding-v2.dpapi`。不要将此目录打包、同步到项目仓库或发送给他人。程序升级和更换数据目录不清除绑定。1.0.2 首次启动按正在使用的数据库路径接续旧版加密会话，保留原有自动连接开关。主动清除后，不再自动导入旧会话。多台电脑请分别管理微信授权。

在「设置 → 微信只读助手」先做本机试问。测试扫码前请确认是否允许替换原 ClawBot。回复与模型数据范围、停止接收和换绑流程见[微信只读助手](../docs/WECHAT_ASSISTANT.md)。

## 数据目录与卸载

在「设置 → 仿真软件」扫描或验证本机 MAGIC3D，点「仅保存求解器」可单独保存。检查时不执行程序。转译和导入无需安装 MAGIC3D。归档默认在数据目录的 `magic_runs` 下，在「数据与存储 → 文件位置与追溯」可查输入、原始结果、报告与导出文件。需要独立归档时，在「高级设置」中选择目标并点「仅保存 MAGIC 归档」。已有文件经确认后复制并逐一校验，旧文件保留。

请将数据库和 MAGIC 归档一起备份。通过本机路径选择的 CST 工程及 BO 归档中的 `magic_review` 快照仍在各自位置，也需保留。卸载时若选择删除用户数据，请先检查这些目录是否位于清理范围内。详见[工作台与复核指南](../docs/MAGIC_BO_REVIEW.md)。

默认引导文件是 `%LOCALAPPDATA%\HPM_Opt\bootstrap.json`。桌面外壳和 Python 后端分别在 [backend.rs](src-tauri/src/backend.rs) 和 [project_config.py](../project_config.py) 决定数据目录。

1. 显式指定的 `HPM_DATA_DIR` 优先，其次是引导文件中的 `data_dir`。
2. 沿用旧版 `%LOCALAPPDATA%\HPM_Opt` 下的工作区或其中的 `HPM_Data`。仅有 `bootstrap.json` 或 `bo-mcp-clients` 时继续查找安装目录中已有的 `data`、`HPM_Data`。
3. 新安装默认使用 `<安装目录>\HPM_Data`，无法写入时回退到 `%LOCALAPPDATA%\HPM_Opt\HPM_Data`。

首次引导和「设置 → 数据与存储」都接受父目录或已有的 `HPM_Data`。新位置在彻底退出并重启后生效。保存时同步桌面设置，覆盖目标设置前先在同目录备份为 `settings.json.bak_时间戳`。切换前请结束仿真和 MAGIC 队列。显式关联的数据库、工程副本、AI 文档和独立 MAGIC 归档继续沿用。若保留独立数据库，已有的默认 MAGIC 归档也会保留关联。

「文件位置与追溯」显示当前使用的文件。只改位置不会移动旧数据库和仿真文件。需要迁移时，重启后展开「导入历史数据」，核对源、目标以及覆盖范围。没有列入导入清单的工程和文档需要单独备份。

升级前先备份工作区。`app\` 和 `runtime\` 由安装器管理，不要把个人文件放进去。普通卸载会移除程序文件和快捷方式，保留数据及上次安装位置。重装时使用原位置即可复用保留的数据。

选择「同时删除数据目录」会删除 `<安装目录>\HPM_Data`、`<安装目录>\data`、`%LOCALAPPDATA%\HPM_Opt`、`%LOCALAPPDATA%\HPM-OPT-Lab-WeChat` 以及该程序的 WebView 缓存。位于这些路径之外的工作区会留下。卸载时不会沿目录联接继续删除目标文件。旧版卸载器的行为可能不同，卸载旧版时请先备份并取消勾选删除数据。
