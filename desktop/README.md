# HPM-OPT Lab 桌面端框架 (`desktop/`)

基于 **Tauri 2 (Rust + Edge WebView2)** 构建的 Windows 桌面外壳，保留现有 PyCharm 全栈开发工作流 100% 不变。

## 两种日常使用方式

### 1. 热重载开发模式（边看独立桌面窗口，边改代码实时生效）

```powershell
.\desktop\dev.ps1
```

- **Vue / CSS / Naive UI / ECharts**：保存即热更新（Vite HMR），无需重启桌面窗口。
- **Python / FastAPI 后端**：代码保存自动热重载；如果 PyCharm 里已经跑了 `8000` 端口后端，脚本会自动复用且退出时不会关闭它。
- **Rust 外壳 / 启动画面 (`desktop/src-tauri` 或 `desktop/splash`)**：修改后关闭桌面窗口重新执行 `.\desktop\dev.ps1`（增量编译仅需数秒）。

### 2. 独立隔离沙盒预览（模拟全新安装的 `.exe`，零污染原项目数据）

```powershell
.\desktop\run_sandbox.ps1
```

常用参数：
- `-KeepData`：退出后保留 `%TEMP%\hpm_desktop_sandbox_*` 目录，方便检查 `settings.json` 与 `logs\backend.log`。
- `-RebuildFrontend`：强制重新 `npm run build` 更新 `dist/` 后再启动。
- `-RebuildShell`：强制重新编译 Rust 桌面壳后再启动。

> 注意：桌面壳内置单实例锁（防止双击启动多个重复主窗口）。在启动沙盒预览前，请先通过系统托盘“彻底退出”正在运行的热重载桌面窗口。

## 内置桌面体验特性

- **莱茵生命几何线条启动页** (`desktop/splash/index.html`)：无边框圆角、双色逆向环轨与标尺进度，主界面首屏绘制完成后无缝淡出切换（零白屏闪烁），异常时原地展示“打开日志 / 重试 / 退出”。
- **多分辨率与多 DPI 自适应窗口** (`desktop/src-tauri/src/window_layout.rs`)：
  - 小屏 / 高缩放笔记本自动最大化；标准 1080p / 2K / 4K 按逻辑工作区约 84% 居中打开；
  - 记住上次位置、尺寸、最大化状态与深浅主题；拔掉外接显示器后自动拉回主屏可见区域；
  - 原生 Windows 标题栏随深浅色主题自动同步，保留 Win11 分屏贴靠。
- **系统托盘与任务守护**：关闭窗口遵循“设置 → 桌面与托盘”中的最小化到托盘选项；彻底退出前若检测到仿真任务仍在运行会弹窗确认；内置 Windows Job Object 防止遗留孤儿 Python 进程。
- **桌面增强交互**：支持 `Ctrl+` / `Ctrl-` / `Ctrl0` 缩放、任务完成系统原生通知、直接把 `.cst` 文件拖进“联合优化 / 联合扫参”窗口自动载入路径。

## 安装包里带什么（`build_release.ps1`）

打包按白名单暂存，不是把整个项目目录拷进去。安装目录下的 `app\` 只有：

- **后端源码**：`main.py`、`database.py`、`project_config.py`、`schemas.py`、`VERSION` 和 `engine\`（不带 `__pycache__`）。
- **前端构建产物** `dist\`（`dist\download` 是下载页，不带）。
- **规律库** `knowledge\lawlib.db`，取自仓库里的发布快照 `knowledge\lawlib.seed.db`：只含整理好的规律（`laws` 表），本机的绑定缓存和用法账本不带。本机在用的 `lawlib.db` 不入库，CI 打包时只有这份快照；规律改过后跑 `python tools\lawlib_export_seed.py` 重新导出。全新安装时后端会把它复制一份到数据目录。
- **两个内置代理模型**（`S_Band Six_Cavities`、`trihead_magnetron_model` 各三份文件）。桌面模式下数据目录里找不到模型时，后端到 `app\models` 里找。
- **知识库内容**（向量库 `knowledge\kb_data`）：装好的程序直接用 `app\knowledge\kb_data` 这一份，随版本更新。它在仓库里（12-14 起入库，向量加各段正文），出包时从检出的目录里取；找不到时构建会停下来。

`runtime\` 是独立的嵌入式 Python 3.10 加上 `requirements-desktop.txt` 里的依赖。

本机的数据库、任务归档（`backups\`）、embedding 模型、自己训练的模型、报告和笔记都不在名单里。`engine\` 里的东西会原样进包，别往里放数据。

PyTorch 运行库和本地知识库的运行库、向量模型不进包：安装器的“可选组件”页勾选后，程序第一次启动时下载到数据目录（`engine\addon_installer.py`）。

## 数据目录在哪

数据库、任务归档、设置、日志和下载的组件都在一个数据目录里。桌面外壳（`src-tauri\src\backend.rs`）和后端单独启动时（`project_config.py`）按同一条规则定它的位置，改一处要改两处：

1. 0.7.0 及更早版本留下的 `%LOCALAPPDATA%\HPM_Opt` 里已经有东西（只有 `bootstrap.json` 不算）：接着用它，升级后数据不动。
2. 否则是 `<安装目录>\data`。升级只换 `app\` 和 `runtime\`，卸载默认也不动它，重装后接着用。
3. `<安装目录>\data` 建不出来或写不了（比如装在普通用户没有写权限的目录）：退回 `%LOCALAPPDATA%\HPM_Opt`。

`bootstrap.json` 始终在 `%LOCALAPPDATA%\HPM_Opt`。卸载时勾了“同时删除数据目录”才会删：`<安装目录>\data` 和 `%LOCALAPPDATA%\HPM_Opt` 两处都删；在设置页里改到别处的目录不会去找。这两处是整个递归删除的，NSIS 会顺着目录联接（junction）删到它指向的地方，所以数据目录里不要放联接，要借用别处的文件夹就走设置页的路径项或 `bootstrap.json`。
