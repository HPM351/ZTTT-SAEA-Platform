# KNOWLEDGE_GRAPH.md — HPM_OPT_WEB

## 1. 项目概述

**HPM_OPT_WEB** 是一个面向高功率微波（HPM）器件专业优化的全栈 Web 平台。
平台将 **CST Studio Suite 参数扫描**、**多算法优化**（SAEA-GA / PSO / 贝叶斯优化）、**神经网络代理建模**、**LLM 顾问介入** 以及 **MAGIC 跨代码验证** 集成到统一的浏览器工作流中。

- **简称**: HPM = High-Power Microwave（高功率微波）
- **应用领域**: 相对论磁控管及其他真空电子器件
- **研究主线**: 物理先验增强的 LLM-in-the-loop 贝叶斯优化（论文方向）

---

## 2. 架构总览

```
浏览器 (Vue 3 + Naive UI + ECharts)
       |
       | HTTP / WebSocket  (Vite 开发代理 :5173 -> :8000)
       v
FastAPI 后端 (main.py, 37 条路由)
  |-- engine/task_saea.py         --> SAEA-GA/PSO 优化引擎 (Geatpy + CST)
  |-- engine/task_bo.py           --> BO 任务编排 (暂停/LLM 挂钩/断点)
  |-- engine/bo_cold.py           --> ColdBO 核心算法 (GP+ARD / 信赖域 / 约束EI / NN混合)
  |-- engine/task_sweep.py        --> 网格参数扫描引擎 (CST)
  |-- engine/llm_advisor.py       --> LLM 服务层 (OpenAI 兼容 / 思考流式 / 降级 / 落盘)
  |-- engine/llm_hooks.py         --> LLM 五介入点 (体检/审计/候选/策略/复盘)
  |-- engine/optimization_agent.py--> LangGraph ReAct Agent (4 工具 / 3 权限档)
  |-- engine/rag_local.py         --> 本地知识库检索 (chromadb + Qwen3 向量)
  |-- engine/magic_bridge.py      --> MAGIC PIC 仿真桥接 (deck 生成/运行/解析/复算)
  |-- engine/cst_wrapper.py       --> CST COM 互操作层 (含 PIC 验证链与看门狗)
  |-- engine/evaluator.py         --> 物理感知打分函数
  |-- engine/nn_service.py        --> 神经网络代理模型 (PyTorch)
  |-- engine/task_runtime.py / task_chat.py / checkpoint_manager.py / job_files.py / error_packager.py
  |-- database.py                 --> SQLite ORM (SQLAlchemy, 6 张表)
```

平台遵循**全去物理化数据契约**设计：仿真结果、波形字典及各项指标均以动态 JSON 形式存储，不硬编码任何字段名，确保跨器件拓扑的扩展能力。

---

## 3. 仓库目录结构

```
HPM_opt_Web/
├── main.py                  # FastAPI 入口，API 路由，WebSocket，静态文件挂载
├── start.py                 # 一键启动器（同时拉起后端 + 前端）
├── setup_env.py             # CST Python 库路径 + LLM 配置向导（写 .env）
├── project_config.py        # 全局配置（生产/开发模式等）
├── database.py              # SQLAlchemy ORM：6 张表
├── schemas.py               # Pydantic v2 模型（含 BoConfig.llmAssist）
├── requirements.txt          # 后端依赖（pip freeze 全量）
├── README.md                # 用户部署与使用说明
├── SAEA_知识图谱.md          # 110 概念技术栈教学文档
├── KNOWLEDGE_GRAPH.md        # 本文件（跨 AI 迁移认知用）
│
├── engine/                   # 核心引擎（见 §2 架构总览）
│
├── tests/                    # unittest 测试（15 个文件，111 个用例）
│   ├── test_cold_bo.py / test_ensemble.py          # BO 算法与混合代理
│   ├── test_llm_advisor.py / test_llm_hooks.py / test_llm2.py  # LLM 层
│   ├── test_kb_rebuild.py                            # 知识库
│   ├── test_soft_pause.py                            # 软暂停
│   └── test_task_* / test_platform_repairs.py 等     # 任务引擎与平台契约
│
├── tools/                    # 实验与分析工具（研究脚本，非平台运行时依赖）
│   ├── launch_wide_ab.py / night_run_wide_ab.py     # 宽框 A/B 实验与夜跑接力
│   ├── llm_replay/           # LLM 候选离线重放工具链（P1 实验）
│   ├── ab_monitor.py / ab_backend.log               # 实验监控
│   └── kb_search.py 等       # 知识库检索入口
│
├── reports/                  # 实验报告（Markdown）
│   ├── T4A_AB_llm_injection_report.md   # 窄框 LLM 注入 A/B（负结果）
│   └── T4B_BO_vs_GA_comparison.md       # BO vs GA 对比（8.3x 每点评效率）
│
├── backups/                  # 运行数据与归档（gitignore 主体）
│   ├── bo_runs/<任务ID>/     # BO 任务档案（summary.json / llm/ / magic_verify/）
│   ├── ga_runs/ · task_projects/ · zeroshot_cst_test/
│   └── saea_data_backup_*.db
│
├── models/                   # 已训练的神经网络权重 (.pth/.pt)
├── configs/                  # 用户保存的优化配置 (conf_{名}_{hash}.json)
│
├── hpm-frontend/             # Vue 3 + Vite 前端
│   ├── vite.config.js        # 代理 API->:8000，构建输出->../dist
│   └── src/
│       ├── router/index.js   # 6 条路由
│       ├── views/            # Home / CstSweep / CstOpt / NeuralNet / StructOpt / DataCenter
│       └── components/
│           ├── AIPanel.vue   # AI 助手侧栏（对话历史共用任务上下文）
│           └── ScoreSandbox.vue
│
├── dist/                     # 生产构建产物
└── .venv/                    # Python 虚拟环境（gitignore）
```

---

## 4. 运行环境要求

| 组件 | 版本 / 说明 |
|---|---|
| **Python** | 3.10+（实测稳定：3.10.11） |
| **Node.js** | LTS（18.x+），需自带 npm |
| **CST Studio Suite** | 2024+，需安装 **Python COM 库**（`CST_PYTHON_PATH`，默认 `D:\CST Studio Suite 2024\AMD64\python_cst_libraries`） |
| **MAGIC**（可选） | 跨代码验证用，`F:\Magic\magic3d_Dbl.exe`，单实例 |
| **LLM 通道**（可选） | OpenAI 兼容 API；`.env` 或 `~/.hpm_llm.json`（`HPM_LLM_CONFIG` 可指定） |
| **知识库**（可选） | chromadb `magnetron_handbook` + Qwen3-Embedding-0.6B（懒加载） |
| **操作系统** | Windows（CST COM 互操作仅支持 Windows） |

---

## 5. 快速启动

### 5.1 后端配置

```bash
cd HPM_opt_Web
pip install -r requirements.txt
python setup_env.py          # CST 库路径 + LLM 配置向导
```

### 5.2 前端配置

```bash
cd hpm-frontend
npm install
```

### 5.3 一键启动（推荐）

```bash
python start.py    # 同终端拉起 FastAPI(:8000) + Vite(:5173)
```

### 5.4 手动启动（备用）

```bash
python main.py            # 终端 1 — 后端
cd hpm-frontend && npm run dev   # 终端 2 — 前端
```

### 5.5 生产构建

```bash
cd hpm-frontend && npm run build   # 输出至 ../dist
# main.py 中 IS_PRODUCTION_MODE = True 后 python main.py
```

### 5.6 测试

```bash
.venv/Scripts/python.exe -m unittest discover -s tests -q    # 111 个用例
```

---

## 6. 后端核心模块详解

### 6.1 `main.py` — 应用外壳

- FastAPI 应用 + CORS + WebSocket `/ws/{task_id}`
- 任务控制：`start_opt`、`stop_task`、`resume_optimization`、`pause_optimization`、`resume_pause`
- LLM 端点：`POST /api/llm/discuss`（任务助手对话）、`GET /api/llm/history/{task_id}`
- 生产模式自动切换 Vite 代理与静态 `dist/` 服务
- 子路由：`nn_router`（神经网络）、`data_center_router`（数据中心）

### 6.2 `engine/bo_cold.py` — ColdBO 贝叶斯优化核心

- **两种模式**：BO-COLD（直接 BO · GP 代理）/ BO-ONLINE（混合代理 BO · GP+NN），内部类型值向后兼容
- **GP**：ARD 逐维长度尺度、噪声自适应、核先验；可选物理先验均值框架（`PHYSICS_PRIOR_ENABLED=False` 默认关，另设参数覆盖率检查双重保险）
- **初始设计**：基准 + 单变量 ±扰动 + 成对扰动的敏感度注入（一次开局同时得梯度与 GP 锚定样本）
- **搜索**：信赖域（成功扩/失败缩/重启）+ 约束 EI；`extra_candidates` 参数支持外部候选（LLM 注入）与 GP 候选同场打分
- **在线混合**（BO-ONLINE）：18 样本起训小 MLP，滚动验证 <0.95×GP MAE 准入，误差加权融合 + 分歧抬方差
- **持久化契约**：`bo_state` dict（records/radius/network/...）随 checkpoint 落库

### 6.3 `engine/task_bo.py` — BO 任务编排

- 循环头检查软暂停信号（文件轮询，CST 保持打开）
- LLM 挂钩全部走"agent 优先、llm_hooks 兜底"链路
- 每点落 individuals 表 + 归档 `backups/bo_runs/<task_id>/summary.json`

### 6.4 `engine/llm_advisor.py` — LLM 服务层

- OpenAI 兼容 API；思考模式 SSE 流式（非流式 + thinking 会被网关掐断）
- 重试/超时/降级（返回 None 不抛异常）；全量落盘 `llm_log.jsonl`（含 tag/latency/token）
- 配置解析顺序：进程环境变量 > `HPM_LLM_CONFIG` 指定 JSON > `.env` > `~/.hpm_llm.json`

### 6.5 `engine/llm_hooks.py` — LLM 五介入点

| 编号 | 时机 | 作用 | 权限 |
|---|---|---|---|
| LLM-0 | 启动前 | 配置物理合理性体检 | 纯报告 |
| LLM-1 | 敏感度断点 | 可行域 vs 参数框审计 | 报告+提案，人审后执行 |
| LLM-2 | 搜索阶段 | 候选注入（方向+幅度协议，`should_inject` 扳机） | 候选池同场竞分 |
| LLM-3 | 每 N 点 | 信赖域元策略建议 | 纯建议 |
| LLM-5 | 终态 | 机制复盘报告（接 RAG） | 纯报告 |

### 6.6 `engine/optimization_agent.py` — LangGraph Agent

- ReAct 结构，4 个工具：任务状态 / 灵敏度报告 / 调整信赖域 / 检索知识库
- 权限档位：`report_only`(0) / `confirm_each`(1) / `auto_adjust`(2)
- MemorySaver 按 task_id 持久对话（上下文跨轮共用）

### 6.7 `engine/rag_local.py` — 本地知识库

- chromadb `magnetron_handbook`（设计手册 + 相对论磁控管论文集 + HPM2 教材，约 3500 chunks）
- Qwen3-Embedding-0.6B（1024 维；文档 passage / 查询 query 提示）
- `search()` 任何失败返回 `[]`（零侵入降级）

### 6.8 `engine/magic_bridge.py` — MAGIC 跨代码验证

- `generate_deck`（模板参数替换）→ `run_magic`（子进程 + 单实例锁 + 轮询）→ `extract_results`（h*.csv 解析，与 CST 同格式指标）→ `verify_point/verify_best`（一致性对比）
- 结果归档 `backups/bo_runs/<task_id>/magic_verify/comparison.json`

### 6.9 其余模块

| 模块 | 职责 |
|---|---|
| `cst_wrapper.py` | CST COM 参数写入/结果读取/PIC 验证链/看门狗 |
| `evaluator.py` | 时域/频域指标提取 + `calc_score` 打分网关（BO 平滑死区 / GA 断崖死区） |
| `task_saea.py` | GA/PSO 优化（Geatpy，参数哈希缓存） |
| `task_sweep.py` | 网格扫描 |
| `nn_service.py` | PyTorch 代理训练/推理路由 |
| `task_chat.py` | 任务助手对话（基于已存样本与批次） |
| `api_data_center.py` | 历史任务浏览/导出/删除 |
| `checkpoint_manager.py` / `job_files.py` / `error_packager.py` | 断点、任务文件、错误打包 |

---

## 7. 数据库表结构（SQLite）

| 表名 | 用途 | 关键字段 |
|---|---|---|
| `tasks` | 任务注册表 | `id`、`name`、`cst_path`、`status`、`config_json` |
| `generations` | 每代最优快照 | `task_id`、`gen_index`、`best_score` |
| `individuals` | 每个被评估个体 | `task_id`、`gen_index`、`ind_index`、`params_json`、`score`、`metrics_json` |
| `waveforms` | 时域曲线 | `individual_id`、`waves_json` |
| `nn_online_logs` | 网络训练遥测 | `task_id`、`gen_index`、`loss`、`error` |
| `checkpoints` | 断点续跑 | `task_id`、`algo_type`、`gen`、`state_json`（BO 任务含 `bo_state`） |

**设计原则**：指标与波形以 JSON 列存储，不绑定固定字段结构。

---

## 8. 前端路由

| 路径 | 组件 | 说明 |
|---|---|---|
| `/home` | `Home.vue` | 仪表盘 |
| `/cst-sweep` | `CstSweep.vue` | 参数扫描 |
| `/cst-opt` | `CstOpt.vue` | 联合优化（GA/PSO/BO，BO 阶段步骤条 + AI 侧栏挂载） |
| `/struct-opt` | `StructOpt.vue` | 结构优化规划 |
| `/nn` | `NeuralNet.vue` | 代理模型训练与预测 |
| `/data-center` | `DataCenter.vue` | 历史任务与波形查看 |

**技术栈**：Vue 3 组合式 API、Vue Router 4、Naive UI、ECharts 5 + echarts-gl、Axios。组件：`AIPanel.vue`（AI 助手侧栏，对话历史共用任务上下文）、`ScoreSandbox.vue`。

---

## 9. 核心设计决策

### 9.1 去物理化数据契约
所有仿真输出均为动态 JSON，目标运行时经 `targetsList` 定义。同一平台无需迁移即可优化不同 HPM 拓扑。

### 9.2 BO 决策权与 LLM 红线
LLM 无评分权（候选必须过 GP 同场竞分）、可降级（任何 LLM 失败主流程零感知）、决策全量落盘（`llm_log.jsonl` + `selection_audit`）。LLM 是顾问层，GP 是决策层。

### 9.3 候选注入协议
LLM 输出"方向向量（-1~1）+ 幅度（0~1）"，落点 = 信赖域中心 + 幅度×半径×方向，clip + 网格量化。避免 LLM 直接给坐标导致越界/重复。

### 9.4 软暂停 human-in-the-loop
暂停 = 当前点算完存档后进入文件信号等待，CST 保持打开。恢复可携带 Agent 调整（如信赖域半径）继续。

### 9.5 单任务串行执行
CST COM 单线程 + MAGIC 单实例许可，平台强制串行。实验夜跑用接力脚本（`tools/night_run_wide_ab.py`）串行两臂。

### 9.6 参数哈希缓存
`task_saea.py` 以取整参数元组为键跳过重复 CST 仿真（精英保留/收敛期命中）。

### 9.7 WebSocket 任务推流
每任务一个 `/ws/{task_id}`：评估结果、代摘要、波形、错误实时推送；急停走逆向通道。

---

## 10. 开发约定

- **后端**：Python 3.10+，类型注解，路由分离；新引擎能力必须有对应 unittest（当前 111 用例全绿为合入门槛）
- **前端**：Vue 3 `<script setup>`，统一 Naive UI；禁用 emoji（用 CSS/几何/SVG/文字）
- **实验脚本**：落在 `tools/`，报告落在 `reports/`，产物数据落 `backups/`——不污染项目根目录
- **配置持久化**：`configs/conf_{项目名}_{hash8}.json`
- **LLM key**：不入库不入 git（`.env` / `~/.hpm_llm.json`）
- **分支**：功能开发在 feature 分支；`master` 为稳定线

---

## 11. 编码准则（Karpathy Guidelines）

源自 Andrej Karpathy 对 LLM 编码常见错误的总结。以下准则适用于本项目所有代码修改，每次改动必须遵守。

### 1. 先想再写

不假设，不隐藏困惑，始终暴露权衡。

- 动手前先陈述假设。如果不确定，主动追问。
- 如果存在多种解读，全部列出来，不要自己默默选一个。
- 如果有更简单的方案，说出来。必要时合理反驳需求。
- 如果某处不理解，停下来。明确说出哪里不清楚，然后问。

### 2. 极简优先

解决问题的最少代码，不写任何推测性内容。

- 不写需求之外的功能。
- 不为仅一次调用建抽象层。
- 不做未被要求的"灵活性"或"可配置性"。
- 不做不可能场景的错误处理。
- 如果写了 200 行而 50 行就能解决，重写。

自问："资深工程师会说过度设计了吗？" 如果会，就简化。

### 3. 精准修改

只动必须动的，只清理自己弄脏的。

编辑已有代码时：
- 不要"顺便改进"相邻代码、注释或格式。
- 不要重构没坏的东西。
- 匹配已有代码风格，哪怕你不喜欢。
- 如果发现了无关的死代码，提一嘴，但别删。

清理范围仅限于你的改动造成的问题：

- 删除你的改动导致不再使用的 import/变量/函数。
- 不删除改动前就存在的死代码，除非明确要求。

检验标准：能把你改的每一行都追溯到需求。

### 4. 目标驱动

先定义成功标准，然后循环直到验证通过。

把模糊任务转化为可验证目标：
- "加校验" → "为无效输入写测试，然后让测试通过"
- "修 bug" → "写一个能复现 bug 的测试，然后修到通过"
- "重构 X" → "确保重构前后测试全部通过"

多步骤任务给出简要计划：
```
1. [步骤] → 验证：[检查项]
2. [步骤] → 验证：[检查项]
3. [步骤] → 验证：[检查项]
```

强成功标准 = 能自主闭环。弱标准 = 需要反复确认。

权衡提示：这些准则偏向谨慎而非速度。对于无关紧要的小任务，自行判断。

---

## 12. 常见问题与排错

| 现象 | 可能原因 | 解决方案 |
|---|---|---|
| "CST 启动失败" | CST Python 库未入 `sys.path` | 运行 `setup_env.py` 或设 `CST_PYTHON_PATH` |
| 前端无法访问 API | Vite 代理配置错误 | 确认 `vite.config.js` 代理指向 `:8000` |
| 生产模式找不到 `dist/` | 未构建 | `npm run build`（outDir 为 `../dist`） |
| `geatpy` 导入报错 | 依赖未安装 | `pip install -r requirements.txt` |
| 数据库被锁定 | 多个后端进程 | 关闭多余 `python main.py`；SQLite 单写入者 |
| CST 工程打不开/锁死 | 僵尸 CST 用户态进程持锁 | tasklist 查 `CST*.exe`，杀用户态实例（Services 会话的常驻服务不算）后重启后端 |
| LLM 候选/报告全为空 | key 未配置或网络失败 | 看 `backups/bo_runs/<task>/llm/llm_log.jsonl`；主流程不受影响属正常降级 |
| 思考模式响应被掐断 | 非流式长思考触发网关空闲超时 | 已内置 SSE 流式；若自定义调用需走流式 |
| 知识库检索返回空 | embedding 懒加载失败/库未就绪 | `rag_local.search()` 静默降级为 `[]`；检查 chromadb 目录与模型缓存 |
| MAGIC 运行被拒 | 另一实例在跑 | 单实例锁设计；等当前算例结束 |

---

*面向 Codex CLI 及 GitHub 协作者生成。最后更新：2026-11-23（对齐 feature/frontend-redesign @ c329c3e）。*
