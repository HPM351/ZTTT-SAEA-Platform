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

- `dev.ps1` 启动的后端默认监听源码变更，`-NoReloadBackend` 可以关闭监听。复用的服务沿用原来的启动选项。修改 Rust 或启动页后需重启外壳。
- `run_sandbox.ps1` 复用已有的 `dist\` 和桌面程序。可传 `-RebuildFrontend`、`-RebuildShell` 强制重建。`-KeepData` 或显式指定 `-SandboxDir` 时保留数据。预览仍可读取开发环境配置，编译也会使用前端和 Cargo 缓存。不要在预览中联动真实工作区做删除、导入或升级测试。
- 外壳采用单实例模式。切换预览、开发和安装版前，先用托盘菜单「彻底退出」。启动页遇到错误可打开日志，后端日志通常位于数据目录的 `logs\backend.log`。

## 构建安装包

需要可读取 Git 提交的完整检出目录，以及 npm、PyPI、Python 嵌入式发行包和 Rust 依赖的下载能力或相应缓存。脚本使用项目的 `.venv\Scripts\python.exe` 或 PATH 中的 `python`。建议使用 Python 3.10.11 和较短的可写临时目录。

```powershell
.\desktop\build_release.ps1
# 也可指定版本、更新说明和独立输出目录
.\desktop\build_release.ps1 -Version 0.7.1 -NotesFile .\release_notes.md -OutputDir .\release_out
```

- 默认读取根目录的 `VERSION`。版本只写入临时打包副本，源码版本文件保持原样。发布前应核对版本、标签和提交。新建的源码模块需先纳入 Git 跟踪，发布数据需先审核并提交。
- 默认在临时目录执行 `npm ci` 和生产构建。`-SkipFrontendBuild` 会复用本机 `dist\` 的入口及所引用资源，仅适合已确认来源和版本的构建结果。
- 编译使用 `@tauri-apps/cli@2.13.0` 和自定义 [NSIS 模板](src-tauri/installer.nsi)。升级 CLI 时一起核对模板、[可选组件和卸载提示](src-tauri/hpm-addons.nsh)以及 [资源目录映射](src-tauri/tauri.release.conf.json)。请保持 `hpm-addons.nsh` 为带 BOM 的 UTF-8。
- 构建会检查内置 Python 导入、PDF 文本读取、空工作区启动、页面和接口、发布文件及本机路径。成功后生成 `HPM-OPT-Lab_<版本>_x64-setup.exe`、`latest.json`、`latest-gitee.json` 和 `SHA256SUMS.txt`。脚本清理临时工作目录，工具缓存和输出目录保留。
- [发布工作流](../.github/workflows/release-desktop.yml)由 `v*` 标签或手动触发。GitHub 是主下载源，Gitee 为可选镜像。[下载页生成器](../tools/build_download_page.py)根据清单生成单页，工作流将其写到 `site` 分支。本地构建不会发布或更新网站。
- **工作流不往 Gitee 传安装包**：GitHub 的机器传到 Gitee 不到 0.8 Mbps，12-15 和 12-16 两次都超时，所以刚发完时下载页只有 GitHub 链接。发版后在本机运行下面这条命令补镜像：

  ```powershell
  .\.venv\Scripts\python.exe tools\mirror_gitee_local.py --version 0.7.2
  ```

  它从 GitHub 下载发布的安装包和两份清单并互相核对，用 `git push` 到 gitee.com 时已经保存的登录上传（也可以用环境变量 `GITEE_TOKEN` 指定，令牌不会打印出来），再不带令牌从 Gitee 把安装包下载回来比校验码，一致才带着两个链接重新生成下载页并推到 `site` 分支。手工在 Gitee 网页上传过的，加 `--page-only` 只做核对和下载页。之后在 [zttt-lab.com](https://zttt-lab.com/) 复核版本、链接和 SHA256。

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

## 数据目录与卸载

默认引导文件是 `%LOCALAPPDATA%\HPM_Opt\bootstrap.json`。桌面外壳和 Python 后端分别在 [backend.rs](src-tauri/src/backend.rs) 和 [project_config.py](../project_config.py) 决定数据目录。

1. 显式指定的 `HPM_DATA_DIR` 优先，其次是引导文件中的 `data_dir`。
2. 如果旧版目录 `%LOCALAPPDATA%\HPM_Opt` 已有数据，继续沿用它。只有 `bootstrap.json` 时按新安装处理。
3. 新安装默认使用 `<安装目录>\data`，无法写入时回退到旧版目录。具体位置以「设置 → 数据与存储路径」为准。

升级前先备份工作区。`app\` 和 `runtime\` 由安装器管理，不要把个人文件放进去。普通卸载会移除程序文件和快捷方式，保留数据及上次安装位置。重装时使用原位置即可复用保留的数据。

选择「同时删除数据目录」会删除 `<安装目录>\data`、`%LOCALAPPDATA%\HPM_Opt` 以及该程序的 WebView 缓存。位于这些路径之外的工作区会留下。卸载时不会沿目录联接继续删除目标文件。旧版卸载器的行为可能不同，卸载旧版时请先备份并取消勾选删除数据。
