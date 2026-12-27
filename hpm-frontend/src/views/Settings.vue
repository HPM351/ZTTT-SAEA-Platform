<template>
  <div ref="settingsPage" class="settings-page" @scroll.passive="syncSection">
    <div class="settings-container">
      <!-- 顶部标题栏 -->
      <header class="page-head">
        <div class="head-left">
          <div class="head-title-row">
            <h1 class="page-title">系统设置</h1>
            <n-tag
              :type="runtime.is_desktop_mode ? 'info' : 'default'"
              size="small"
              round
              :bordered="false"
            >
              {{ desktopWindow ? "桌面版" : "网页版" }}
            </n-tag>
            <n-tag
              :type="runtime.cst_alive ? 'success' : 'warning'"
              size="small"
              round
              :bordered="false"
            >
              {{ runtime.cst_alive ? `CST 在线 · ${shortCstVersion}` : "CST 未识别" }}
            </n-tag>
          </div>
          <p class="page-subtitle">
            统一管理仿真软件安装路径、数据库与工作目录、大模型凭据、可选扩展组件{{ desktopWindow ? "、微信助手及桌面更新偏好" : "及界面外观" }}。
          </p>
        </div>

        <div class="head-actions">
          <n-button secondary :loading="loading" @click="fetchSettings">
            <template #icon><RefreshCw :size="15" /></template>
            刷新状态
          </n-button>
          <n-button type="primary" :loading="saving" :disabled="!settingsLoaded || loading" @click="saveAllSettings">
            <template #icon><Save :size="15" /></template>
            保存设置
          </n-button>
        </div>
      </header>

      <!-- 重启提示条（修改数据库或数据根目录后显示） -->
      <div v-if="restartRequired" class="notice-banner is-warn" role="status">
        <AlertTriangle :size="16" class="notice-icon" />
        <span>
          部分路径更改已保存，<strong>重启应用</strong>后生效。
        </span>
      </div>

      <div class="settings-layout">
        <!-- 左侧分组导航 -->
        <aside class="settings-nav" aria-label="设置分区">
          <button
            v-for="sec in sections"
            :key="sec.id"
            type="button"
            class="sec-nav-btn"
            :class="{ 'is-active': activeSection === sec.id }"
            :aria-controls="sec.id"
            :aria-current="activeSection === sec.id ? 'location' : undefined"
            @click="scrollToSection(sec.id)"
          >
            <component :is="sec.icon" :size="16" :stroke-width="1.8" aria-hidden="true" />
            <span>{{ sec.label }}</span>
          </button>
        </aside>

        <!-- 右侧设置卡片列 -->
        <main class="settings-content">
          <!-- ==================== 1. 仿真软件路径 ==================== -->
          <section id="sec-sim" class="settings-card">
            <div class="card-head">
              <div>
                <h2 class="card-title">仿真软件路径</h2>
                <p class="card-desc">扫描或验证 CST Studio Suite。独立转译 CST 工程无需启动 CST。</p>
              </div>
              <n-button size="small" quaternary @click="openCstWizard">
                重新打开首次引导
              </n-button>
            </div>

            <div class="field-block">
              <div class="field-label-row">
                <label class="field-label">CST Studio Suite 安装目录或 Python 库路径</label>
                <div class="inline-actions">
                  <n-button size="tiny" quaternary :loading="scanningCst" @click="scanCstPaths">
                    <template #icon><Search :size="13" /></template>
                    自动扫描本机
                  </n-button>
                  <n-button
                    size="tiny"
                    secondary
                    type="primary"
                    :loading="verifyingCst"
                    :disabled="!form.cst_install_dir.trim()"
                    @click="verifyCurrentCst"
                  >
                    验证识别
                  </n-button>
                </div>
              </div>

              <div class="path-row">
                <n-input
                  v-model:value="form.cst_install_dir"
                  placeholder="例如：D:\CST Studio Suite 2024 或其 AMD64\python_cst_libraries"
                  clearable
                  @update:value="cstPathEdited"
                />
                <n-button secondary @click="pickDir('cst_install_dir', '选择 CST Studio Suite 安装目录')">
                  <template #icon><FolderOpen :size="15" /></template>
                  浏览
                </n-button>
              </div>

              <!-- 扫描出的候选列表 -->
              <div v-if="detectedCst.length > 0" class="chip-list">
                <button
                  v-for="item in detectedCst"
                  :key="item.python_path"
                  type="button"
                  class="path-chip"
                  @click="selectDetectedCst(item)"
                >
                  <span class="chip-ver">{{ item.version }}</span>
                  <span class="chip-path">{{ item.install_dir }}</span>
                </button>
              </div>

              <div class="status-note" :class="cstCheckState.ok ? 'is-ok' : 'is-muted'">
                <CheckCircle2 v-if="cstCheckState.ok" :size="14" />
                <AlertCircle v-else :size="14" />
                <span>{{ cstCheckState.text }}</span>
              </div>
              <div v-if="cstNeedsUnverifiedConfirm" class="unverified-confirm-row">
                <n-checkbox :checked="Boolean(cstTrustPath)" size="small" @update:checked="onCstTrustToggled">
                  我确认该目录为本机真实 CST，跳过离线签名校验仍然信任并使用
                </n-checkbox>
                <n-button size="tiny" secondary type="warning" :loading="verifyingCst" @click="verifyCurrentCst">
                  以手动信任重新验证
                </n-button>
              </div>
              <div v-if="runtime.cst_python_path" class="mono-meta">
                已解析 Python 接口库：{{ runtime.cst_python_path }}
              </div>
            </div>

          </section>

          <section id="sec-magic" class="settings-card">
            <MagicSettings ref="magicPanel" :form="form" :runtime="runtime" :saving="saving"
              @pick-file="pickFile" @pick-dir="pickDir" />
          </section>

          <!-- ==================== 2. 数据与存储路径 ==================== -->
          <section id="sec-storage" class="settings-card">
            <div class="card-head">
              <div>
                <h2 class="card-title">数据与存储路径</h2>
                <p class="card-desc">
                  程序本体与用户仿真数据分离存放，软件更新不会覆盖您的实验记录。
                  在 PyCharm 开发模式下留空将自动使用项目根目录。
                </p>
              </div>
              <span class="db-size-pill">当前库体积：{{ runtime.db_size_mb }} MB</span>
            </div>

            <div class="field-block">
              <label class="field-label">数据库文件路径（<code>saea_data.db</code>）</label>
              <div class="path-row">
                <n-input
                  v-model:value="form.db_path"
                  :placeholder="runtime.db_path || '留空则默认存放在数据根目录下的 saea_data.db'"
                  clearable
                />
                <n-button secondary @click="pickFile('db_path', '选择已有数据库文件 (.db)', ['db'])">
                  选文件
                </n-button>
                <n-button secondary @click="pickDbFolder">
                  选目录
                </n-button>
              </div>
              <span class="field-hint">
                选择已有库会校验表结构并关联同目录的归档和配置。选择新目录会在重启后建库。需要复制旧数据，请用下方的导入功能。
              </span>
            </div>

            <div class="field-block">
              <label class="field-label">用户数据根目录（配置、归档、日志、错误包）</label>
              <div class="path-row">
                <n-input
                  v-model:value="form.data_dir"
                  :placeholder="runtime.data_dir || '留空使用默认数据目录'"
                  clearable
                />
                <n-button secondary @click="pickDir('data_dir', '选择用户数据根目录')">
                  <template #icon><FolderOpen :size="15" /></template>
                  浏览
                </n-button>
              </div>
              <span class="field-hint">重启后生效。桌面版会把当前设置同步到新目录，已有 settings.json 会先另存备份。此操作不搬迁历史库和归档。</span>
            </div>

            <div class="field-block">
              <label class="field-label">工程副本</label>
              <n-select v-model:value="form.project_copy_mode" :options="PROJECT_COPY_OPTIONS" />
              <span class="field-hint">{{ projectCopyHint }}</span>
            </div>

            <div v-if="form.project_copy_mode !== 'none'" class="field-block">
              <label class="field-label">工程副本目录（建议大容量磁盘）</label>
              <div class="path-row">
                <n-input
                  v-model:value="form.work_dir"
                  :placeholder="runtime.work_dir || '默认位于数据目录下的 task_projects'"
                  clearable
                />
                <n-button secondary @click="pickDir('work_dir', '选择工程副本目录')">
                  <template #icon><FolderOpen :size="15" /></template>
                  浏览
                </n-button>
              </div>
              <span class="field-hint">
                留空：联合扫参、原批次算法和神经网络在线任务的副本在数据目录的 task_projects 下，混合 BO 和普通 BO 的副本在各自的归档目录下。
                填了目录：所有任务的副本都放到它的 <code>&lt;任务号&gt;</code> 子目录。
                程序只复制 <code>.cst</code> 这一个文件，工程文件夹里 GB 级的内容是仿真跑出来的结果和缓存。有任务运行时，更改将在重启后生效。
              </span>
            </div>

            <div class="field-block">
              <label class="field-label">AI 助手文档保存位置（Word / Markdown）</label>
              <div class="path-row">
                <n-input
                  v-model:value="form.assistant_docs_dir"
                  :placeholder="runtime.assistant_docs_dir || '留空使用数据目录下的 assistant_docs'"
                  clearable
                />
                <n-button secondary @click="pickDir('assistant_docs_dir', '选择 AI 助手文档的保存位置')">
                  <template #icon><FolderOpen :size="15" /></template>
                  浏览
                </n-button>
              </div>
              <span class="field-hint">
                AI 助手里点“存为 Word / 存为 Markdown”的文件放在这里。保存设置后立即生效，不用重启；要填本地磁盘上的完整路径。
              </span>
            </div>

            <div class="card-divider"></div>

            <!-- 一键导入旧项目全部数据（saea_data.db + bo_runs + configs + lawlib.db） -->
            <div class="field-block">
              <div class="field-label-row">
                <label class="field-label">从已有项目一键导入全部历史数据（数据库 + 归档 + 配置）</label>
              </div>
              <div class="path-row">
                <n-input
                  v-model:value="importSourcePath"
                  placeholder="选择旧工作区目录或其中的 saea_data.db 文件"
                  clearable
                />
                <n-button secondary @click="pickImportSourceDir">选项目目录</n-button>
                <n-button secondary :loading="previewingImport" :disabled="!importSourcePath.trim()" @click="previewWorkspaceImport">
                  预览清单
                </n-button>
              </div>
              <span class="field-hint">
                通过 SQLite 在线备份复制数据库，同时迁入 BO 和 MAGIC 归档、页面配置和规律库。MAGIC 归档默认从旧数据库旁的 <code>magic_runs</code> 读取。
              </span>
              <span v-if="runtime.import_backups?.count > 0" class="field-hint">
                数据目录里已有 {{ runtime.import_backups.count }} 个导入备份，共 {{ formatMb(runtime.import_backups.size_mb) }}。备份不会自动清理，确认不再需要后可手动删除：<code>{{ runtime.data_dir }}</code>
              </span>

              <div v-if="importPreview" class="import-preview-box">
                <div class="import-preview-summary">
                  <div>
                    将从 <code>{{ importPreview.source.base_dir }}</code> 导入到 <code>{{ importPreview.target_data_dir }}</code>：
                    数据库 <strong>{{ importPreview.source.size_mb }} MB</strong>（{{ importPreview.source.task_count }} 个任务 / {{ importPreview.source.individual_count }} 条样本）
                    <span v-if="importPreview.source.sibling_bo_runs">
                      、BO 归档 <strong>{{ importPreview.source.sibling_bo_runs_count }}</strong> 份（{{ importPreview.source.sibling_bo_runs_mb }} MB）
                    </span>
                    <span v-if="importPreview.source.magic_run_count">
                      、MAGIC 记录 <strong>{{ importPreview.source.magic_run_count }}</strong> 份
                    </span>
                    <span v-if="importPreview.source.sibling_configs">
                      、页面配置 <strong>{{ importPreview.source.sibling_configs_count }}</strong> 份
                    </span>
                  </div>
                  <div v-if="importPreview.source.magic_problem" class="backup-warn-note">
                    MAGIC 归档无法迁移。{{ importPreview.source.magic_problem }}
                  </div>
                  <div v-if="importPreview.source.magic_run_count" class="path-row">
                    <code>{{ importPreview.source.sibling_magic_runs }} → {{ importPreview.target_magic_runs }}</code>
                    <n-button secondary size="small" @click="pickMagicArchiveDir">另选 MAGIC 归档目录</n-button>
                  </div>
                  <div v-if="importPreview.source.lawlib_problem" class="backup-warn-note">
                    规律库无法使用，已暂停导入。{{ importPreview.source.lawlib_problem }}
                  </div>
                  <div v-if="importPreview.target_conflicts?.length" class="backup-warn-note">
                    将先备份 {{ importPreview.target_conflicts.length }} 个同名归档和配置，再完整替换。原任务目录会单独保留。
                    <details><summary>查看冲突路径</summary><div v-for="p in importPreview.target_conflicts" :key="p"><code>{{ p }}</code></div></details>
                  </div>
                  <div v-if="importPreview.source_conflicts?.length" class="backup-warn-note">
                    两处归档中存在同名任务 {{ importPreview.source_conflicts.join("、") }}。选择同名时使用的目录，其他任务都会导入。
                    <n-radio-group v-model:value="importPreview.archive_preference">
                      <n-radio value="backups">backups/bo_runs</n-radio>
                      <n-radio value="direct">bo_runs</n-radio>
                    </n-radio-group>
                  </div>
                  <div v-if="importPreview.target_existing?.has_data && !importPreview.same_db" class="backup-warn-note">
                    目标目录已有数据库（{{ importPreview.target_existing.size_mb }} MB / {{ importPreview.target_existing.task_count }} 个任务 /
                    {{ importPreview.target_existing.chat_count || 0 }} 条对话消息 / {{ importPreview.target_existing.llm_call_count || 0 }} 条模型调用）。
                    导入前会为该数据库创建带时间戳的备份，备份失败则取消导入。
                  </div>
                </div>
                <div class="import-preview-actions">
                  <n-button
                    type="primary"
                    size="small"
                    :loading="importingWorkspace"
                    :disabled="!!(importPreview.same_db || importPreview.source.magic_problem || importPreview.source.lawlib_problem || (importPreview.source_conflicts?.length && !importPreview.archive_preference))"
                    @click="executeWorkspaceImport"
                  >
                    {{ importPreview.same_db ? "源与目标为同一数据库" : "确认导入并立即生效" }}
                  </n-button>
                </div>
              </div>
            </div>

            <div class="readonly-paths-box">
              <div class="readonly-title">当前生效运行路径（只读参考）</div>
              <div class="readonly-grid">
                <div class="ro-item"><span>程序目录</span><code :title="runtime.app_root">{{ runtime.app_root }}</code></div>
                <div class="ro-item"><span>生效数据库</span><code :title="runtime.db_path">{{ runtime.db_path }}</code></div>
                <div class="ro-item"><span>工程副本目录</span><code :title="runtime.work_dir">{{ runtime.project_copy_mode === "none" ? "不复制，直接在源工程上跑" : runtime.work_dir }}</code></div>
                <div class="ro-item"><span>归档与 LLM 记录</span><code :title="runtime.bo_runs_dir">{{ runtime.bo_runs_dir }}</code></div>
                <div class="ro-item"><span>MAGIC 归档</span><code :title="runtime.magic_runs_dir">{{ runtime.magic_runs_dir }}</code></div>
                <div class="ro-item"><span>MAGIC 导出文件</span><code :title="runtime.magic_exports_dir">{{ runtime.magic_exports_dir }}</code></div>
                <div class="ro-item"><span>设置文件</span><code :title="runtime.settings_file">{{ runtime.settings_file }}</code></div>
                <div class="ro-item"><span>日志目录</span><code :title="runtime.logs_dir">{{ runtime.logs_dir }}</code></div>
              </div>
            </div>
          </section>

          <!-- ==================== 3. 后端 BO 顾问 (LLM) ==================== -->
          <section id="sec-llm" class="settings-card">
            <div class="card-head">
              <div>
                <h2 class="card-title">后端 BO 顾问（LLM）</h2>
                <p class="card-desc">在设置中固定确定，用于混合 BO 开局设计、参数物理体检、动态名额建议与结项复盘（OpenAI 兼容协议）。</p>
              </div>
              <div class="inline-actions">
                <n-tag size="small" round :bordered="false" :type="llmSourceMeta.type">
                  {{ llmSourceMeta.label }}
                </n-tag>
                <n-button size="small" secondary :loading="testingLlm" @click="testLlmConnection">
                  测试连通性
                </n-button>
              </div>
            </div>

            <div class="field-grid-2">
              <div class="field-block">
                <label class="field-label">厂商</label>
                <n-select
                  v-model:value="llmProvider"
                  :options="llmProviderOptions"
                  placeholder="选一家厂商，或填自定义地址"
                />
                <span class="field-hint">选好后填这家厂商的 API Key，模型列表会自动从厂商接口拉取。</span>
              </div>

              <div class="field-block">
                <label class="field-label">API Base URL</label>
                <n-input
                  :value="form.llm.base_url"
                  @update:value="editProviderAddress(form.llm, $event)"
                  placeholder="例如：https://api.deepseek.com/v1"
                  clearable
                  @blur="onLlmUrlEdited"
                />
                <span class="field-hint">改了地址要重新填这个地址的 API Key，旧密钥不会发往新地址。</span>
              </div>
            </div>

            <div class="field-grid-2">
              <div class="field-block">
                <div class="field-label-row">
                  <label class="field-label">API Key</label>
                  <button
                    v-if="advisorHasSavedKey"
                    type="button"
                    class="text-danger-btn"
                    @click="clearSavedApiKey"
                  >
                    清空已存密钥
                  </button>
                </div>
                <n-input
                  v-model:value="form.llm.api_key"
                  type="password"
                  show-password-on="click"
                  :placeholder="advisorHasSavedKey ? `已保存（${llmKeyMeta.masked}），留空则保持不变` : '请输入 API Key'"
                  @blur="onLlmKeyEdited"
                />
              </div>

              <div class="field-block">
                <div class="field-label-row">
                  <label class="field-label">主模型</label>
                  <n-button
                    text
                    size="tiny"
                    :loading="llmModelState.loading"
                    @click="fetchLlmModels(true)"
                  >
                    刷新列表
                  </n-button>
                </div>
                <n-select
                  v-model:value="form.llm.model"
                  :options="llmModelOptions"
                  filterable
                  tag
                  clearable
                  :loading="llmModelState.loading"
                  placeholder="先选厂商；列表里没有的可以直接输入模型名"
                />
                <span class="field-hint">{{ llmModelHint }}</span>
              </div>
            </div>

            <div class="field-grid-2">
              <div class="field-block">
                <label class="field-label">备用模型（可选）</label>
                <n-select
                  v-model:value="fallbackModel"
                  :options="llmModelOptions"
                  filterable
                  tag
                  clearable
                  placeholder="留空则用内置备用"
                />
                <span class="field-hint">主模型被限流或回复乱码时改用它，只留一个；不选时后端会自动用内置的 glm-5.3-flash 兜底。</span>
              </div>
            </div>
          </section>

          <!-- ==================== 3.5 前端 AI 优化助手 ==================== -->
          <section id="sec-chat-llm" class="settings-card">
            <div class="card-head">
              <div>
                <h2 class="card-title">前端 AI 优化助手</h2>
                <p class="card-desc">用于工作台侧栏对话与快照分析。可与后端顾问共用 API Key，或完全独立配置一套凭据与默认模型。</p>
              </div>
              <div class="inline-actions">
                <n-tag size="small" round :bordered="false" :type="chatSourceMeta.type">
                  {{ chatSourceMeta.label }}
                </n-tag>
                <n-button size="small" secondary :loading="testingChatLlm" @click="testChatLlmConnection">
                  测试连通性
                </n-button>
              </div>
            </div>

            <div class="field-block">
              <div class="field-label-row">
                <label class="field-label">凭据与接口模式</label>
                <SegmentedToggle
                  :model-value="form.chat_llm.mode"
                  :options="CHAT_MODE_OPTIONS"
                  @update:model-value="onChatModeChanged"
                />
              </div>
              <span class="field-hint">
                {{
                  form.chat_llm.mode === "shared"
                    ? "已复用后端 BO 顾问的接口地址与 API Key，模型列表会自动从厂商拉取并直接在前端助手输入框中按需切换，无需在此重复选择模型。"
                    : "当前使用前端助手独立凭据，与后端顾问完全隔离。"
                }}
              </span>
            </div>

            <template v-if="form.chat_llm.mode === 'custom'">
              <div class="field-grid-2">
                <div class="field-block">
                  <label class="field-label">厂商</label>
                  <n-select
                    v-model:value="chatLlmProvider"
                    :options="llmProviderOptions"
                    placeholder="选一家厂商，或填自定义地址"
                  />
                  <span class="field-hint">选好后填这家厂商的 API Key，模型列表会自动从厂商接口拉取。</span>
                </div>

                <div class="field-block">
                  <label class="field-label">API Base URL</label>
                  <n-input
                    :value="form.chat_llm.base_url"
                    @update:value="editProviderAddress(form.chat_llm, $event)"
                    placeholder="例如：https://api.deepseek.com/v1"
                    clearable
                    @blur="onChatLlmUrlEdited"
                  />
                  <span class="field-hint">改了地址要重新填这个地址的 API Key，旧密钥不会发往新地址。</span>
                </div>
              </div>

              <div class="field-grid-2">
                <div class="field-block">
                  <div class="field-label-row">
                    <label class="field-label">API Key</label>
                    <button
                      v-if="chatHasSavedKey"
                      type="button"
                      class="text-danger-btn"
                      @click="clearSavedChatApiKey"
                    >
                      清空已存密钥
                    </button>
                  </div>
                  <n-input
                    v-model:value="form.chat_llm.api_key"
                    type="password"
                    show-password-on="click"
                    :placeholder="chatHasSavedKey ? `已保存（${chatKeyMeta.masked}），留空则保持不变` : '请输入 API Key'"
                    @blur="onChatLlmKeyEdited"
                  />
                </div>

                <div class="field-block">
                  <div class="field-label-row">
                    <label class="field-label">主模型（可选）</label>
                    <n-button
                      text
                      size="tiny"
                      :loading="chatModelState.loading"
                      @click="fetchChatLlmModels(true)"
                    >
                      刷新列表
                    </n-button>
                  </div>
                  <n-select
                    v-model:value="form.chat_llm.model"
                    :options="chatModelOptions"
                    filterable
                    tag
                    clearable
                    :loading="chatModelState.loading"
                    placeholder="留空则前端自动拉取全部可用模型供选择"
                  />
                  <span class="field-hint">{{ chatModelHint }}</span>
                </div>
              </div>

              <div class="field-grid-2">
                <div class="field-block">
                  <label class="field-label">备用模型（可选）</label>
                  <n-select
                    v-model:value="chatFallbackModel"
                    :options="chatModelOptions"
                    filterable
                    tag
                    clearable
                    placeholder="留空则不额外指定备用模型"
                  />
                  <span class="field-hint">对话模型请求失败（被限流、超时等）时自动改用它，只留一个。</span>
                </div>

                <div class="field-block">
                  <label class="field-label">默认思考强度</label>
                  <n-select
                    v-model:value="form.chat_llm.thinking_effort"
                    :options="CHAT_EFFORT_OPTIONS"
                  />
                  <span class="field-hint">助手输入框可以切换思考强度，浏览器会记住上次选择。</span>
                </div>
              </div>
            </template>

            <template v-else>
              <div class="field-grid-2">
                <div class="field-block">
                  <label class="field-label">默认思考强度</label>
                  <n-select
                    v-model:value="form.chat_llm.thinking_effort"
                    :options="CHAT_EFFORT_OPTIONS"
                  />
                  <span class="field-hint">模型直接在前端 AI 助手输入框中按需选择，此处仅设定初始思考强度。</span>
                </div>
              </div>
            </template>
          </section>

          <!-- ==================== 3.8 多家模型厂商库 ==================== -->
          <section id="sec-llm-accounts" class="settings-card">
            <div class="card-head">
              <div>
                <h2 class="card-title">多家模型厂商库（前端助手按需选择）</h2>
                <p class="card-desc">导入并管理多家 OpenAI 兼容模型厂商的 API Key 与模型列表。保存后，前端 AI 优化助手可在对话输入框里按需切换任意厂商与模型。</p>
              </div>
              <div class="inline-actions">
                <n-button size="small" secondary @click="openBatchImportModal">
                  <template #icon><Upload :size="14" /></template>
                  批量导入 JSON
                </n-button>
                <n-button size="small" type="primary" secondary @click="addProviderAccount(null)">
                  <template #icon><Plus :size="14" /></template>
                  添加自定义厂商
                </n-button>
              </div>
            </div>

            <div v-if="llmProviders.length > 0" class="provider-quick-bar">
              <span class="quick-bar-label">快捷导入预设：</span>
              <button
                v-for="preset in llmProviders"
                :key="preset.id"
                type="button"
                class="path-chip"
                @click="addProviderAccount(preset)"
              >
                <span class="chip-ver">+</span>
                <span>{{ preset.label }}</span>
              </button>
            </div>

            <div v-if="form.llm_accounts.length === 0" class="account-empty">
              尚未添加额外模型厂商。点击上方快捷预设或「批量导入 JSON」即可一次导入多家厂商（如智谱、DeepSeek、Kimi、MiniMax、Z.ai 或自建网关），随后在前端助手输入框中自由切换。
            </div>

            <div v-else class="account-list">
              <div
                v-for="(acc, idx) in form.llm_accounts"
                :key="acc.id"
                class="account-card"
                :class="{ 'is-disabled': !acc.enabled }"
              >
                <div class="account-card-head">
                  <div class="account-head-left">
                    <span class="account-index">#{{ idx + 1 }}</span>
                    <strong class="account-name">{{ acc.name || "未命名厂商" }}</strong>
                    <n-tag
                      size="tiny"
                      round
                      :bordered="false"
                      :type="(accountHasSavedKey(acc) || acc.api_key.trim()) ? 'success' : 'warning'"
                    >
                      {{ acc.api_key.trim() ? "待保存新密钥" : accountHasSavedKey(acc) ? `已存密钥 (${acc.api_key_masked})` : "未填密钥" }}
                    </n-tag>
                  </div>
                  <div class="account-head-actions">
                    <n-switch v-model:value="acc.enabled" size="small" />
                    <n-button
                      size="tiny"
                      secondary
                      :loading="Boolean(accountStates[acc.id]?.fetching)"
                      @click="fetchAccountModels(acc)"
                    >
                      拉取模型
                    </n-button>
                    <n-button
                      size="tiny"
                      secondary
                      :loading="Boolean(accountStates[acc.id]?.testing)"
                      @click="testAccountConnection(acc)"
                    >
                      测试连通
                    </n-button>
                    <n-button
                      size="tiny"
                      quaternary
                      type="error"
                      aria-label="删除厂商"
                      @click="removeProviderAccount(idx)"
                    >
                      <template #icon><Trash2 :size="13" /></template>
                    </n-button>
                  </div>
                </div>

                <div class="field-grid-2">
                  <div class="field-block">
                    <label class="field-label">厂商名称</label>
                    <n-input v-model:value="acc.name" placeholder="例如：DeepSeek / 智谱 BigModel" clearable />
                  </div>
                  <div class="field-block">
                    <label class="field-label">API Base URL</label>
                    <n-input :value="acc.base_url" @update:value="editProviderAddress(acc, $event)" placeholder="例如：https://api.deepseek.com/v1" clearable />
                  </div>
                </div>

                <div class="field-grid-2">
                  <div class="field-block">
                    <div class="field-label-row">
                      <label class="field-label">API Key</label>
                      <button
                        v-if="accountHasSavedKey(acc)"
                        type="button"
                        class="text-danger-btn"
                        @click="clearAccountApiKey(acc)"
                      >
                        清空密钥
                      </button>
                    </div>
                    <n-input
                      v-model:value="acc.api_key"
                      type="password"
                      show-password-on="click"
                      :placeholder="accountHasSavedKey(acc) ? `已保存（${acc.api_key_masked}），留空则保持不变` : '请输入 API Key'"
                      @blur="onAccountKeyBlur(acc)"
                    />
                  </div>
                  <div class="field-block">
                    <label class="field-label">指定展示模型（可选，留空自动拉取全部）</label>
                    <n-select
                      v-model:value="acc.models"
                      :options="accountModelOptions(acc)"
                      multiple
                      filterable
                      tag
                      clearable
                      placeholder="留空时前端自动拉取该厂商全部模型；也可手动筛选常用型号"
                    />
                  </div>
                </div>
              </div>
            </div>
          </section>

          <!-- 批量导入厂商 JSON 弹窗 -->
          <n-modal
            v-model:show="batchImportVisible"
            preset="card"
            title="批量导入模型厂商（JSON）"
            style="width: min(640px, 92vw)"
          >
            <p class="modal-desc">
              粘贴 JSON 数组（或包含 <code>providers</code> / <code>accounts</code> 的对象），每条包含 <code>name</code>、<code>base_url</code>、<code>api_key</code> 和可选的 <code>models</code>。导入后请点击页面右上角「保存设置」落盘。
            </p>
            <n-input
              v-model:value="batchImportText"
              type="textarea"
              :autosize="{ minRows: 8, maxRows: 16 }"
              placeholder='[{"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "api_key": "sk-...", "models": ["deepseek-flash", "deepseek-v4-pro"]}]'
            />
            <div class="modal-footer-bar">
              <n-button size="small" quaternary @click="fillBatchImportTemplate">填入示例模板</n-button>
              <div class="inline-actions">
                <n-button size="small" @click="batchImportVisible = false">取消</n-button>
                <n-button size="small" type="primary" @click="applyBatchImport">解析并导入列表</n-button>
              </div>
            </div>
          </n-modal>

          <section id="sec-bo-agent" class="settings-card">
            <div class="card-head">
              <div>
                <h2 class="card-title">外部 Agent 接入</h2>
                <p class="card-desc">Codex、ZCode 等客户端只需接入一次。换工程时在对话里给出本机 .cst 文件的完整路径即可，也可附上同工程的参考 JSON 路径。Agent 可预览已有结果并生成 BO 配置，不启动仿真。</p>
              </div>
            </div>
            <BoAgentAccess :database-path="runtime.db_path" :data-dir="runtime.data_dir" :workspace-revision="workspaceRevision" />
          </section>

          <!-- ==================== 4. 可选功能组件 ==================== -->
          <section id="sec-addons" class="settings-card">
            <div class="card-head">
              <div>
                <h2 class="card-title">可选功能组件（选装）</h2>
                <p class="card-desc">
                  PyTorch 和本地知识库的运行库不在安装包里：安装时勾选的，第一次启动时下载；当时跳过了，在这里点「下载安装」。
                  未安装时不影响 CST 扫参、混合 BO、数据库与 LLM 助手核心功能。
                </p>
              </div>
              <span class="mono-meta">扩展目录：{{ addons.addons_dir || "—" }}</span>
            </div>

            <!-- PyTorch 卡片 -->
            <div class="addon-row">
              <div class="addon-info">
                <div class="addon-title-row">
                  <span class="addon-name">PyTorch 神经网络代理模型</span>
                  <n-tag
                    size="small"
                    round
                    :bordered="false"
                    :type="addons.pytorch.ready ? 'success' : addons.pytorch.installed ? 'warning' : 'default'"
                  >
                    {{
                      addons.pytorch.ready
                        ? `已就绪 · ${addons.pytorch.version}${addons.pytorch.cuda ? " (CUDA)" : " (CPU)"}`
                        : addons.pytorch.installed
                          ? "已安装（已禁用）"
                          : "未安装"
                    }}
                  </n-tag>
                </div>
                <p class="addon-desc">
                  用于「神经网络」页面的代理模型加载、快速正演预测、3D 参数地形扫描与在线微调演化。装到扩展目录后立即生效，不用重启。
                </p>
                <div v-if="addons.pytorch.location" class="mono-meta">
                  组件路径：{{ addons.pytorch.location }}
                </div>
              </div>
              <div class="addon-control">
                <n-button
                  v-if="!addons.pytorch.installed"
                  size="small"
                  secondary
                  @click="openAddonWizard(['pytorch'])"
                >
                  下载安装
                </n-button>
                <span class="switch-label">启用</span>
                <n-switch v-model:value="form.addons.pytorch_enabled" />
              </div>
            </div>

            <!-- Embedding 卡片 -->
            <div class="addon-row">
              <div class="addon-info">
                <div class="addon-title-row">
                  <span class="addon-name">本地 Embedding 知识库（RAG）</span>
                  <n-tag
                    size="small"
                    round
                    :bordered="false"
                    :type="embeddingStatus.type"
                  >
                    {{ embeddingStatus.label }}
                  </n-tag>
                </div>
                <p class="addon-desc">
                  下方仅检查运行库和目录。检索结果来自本次启动后，已保存路径下最近一次本地查询。
                  <span v-if="addons.embedding.last_search?.at">
                    {{ new Date(addons.embedding.last_search.at * 1000).toLocaleString() }}
                    {{ addons.embedding.last_search.reason || "" }}
                  </span>
                </p>
                <div class="addon-pills">
                  <span class="mini-pill" :class="{ 'is-ok': addons.embedding.packages_ready }">
                    运行库 {{ addons.embedding.packages_ready ? "✓" : "✗" }}
                  </span>
                  <span class="mini-pill" :class="{ 'is-ok': addons.embedding.model_ready }">
                    模型文件 {{ addons.embedding.model_ready ? "✓" : "✗" }}
                  </span>
                  <span class="mini-pill" :class="{ 'is-ok': addons.embedding.kb_ready }">
                    索引目录 {{ addons.embedding.kb_ready ? "✓" : "✗" }}
                  </span>
                </div>
                <p v-if="addons.embedding.model_custom" class="addon-desc">当前使用自定义模型。此处检查文件结构，实际加载以检索结果为准。安装内置模型前请先清空自定义路径并保存。</p>
                <p v-if="addons.embedding.model_issues?.length" class="addon-desc">缺失或异常文件 {{ addons.embedding.model_issues.join("、") }}</p>
                <p v-if="addons.embedding.kb_dir && !addons.embedding.kb_ready" class="addon-desc">
                  索引目录（kb_data）不在下载范围里：把它整个文件夹放到 {{ addons.embedding.kb_dir }}。
                </p>
              </div>
              <div class="addon-control">
                <n-button
                  v-if="!addons.embedding.installed && (!addons.embedding.model_custom || !addons.embedding.packages_ready)"
                  size="small"
                  secondary
                  @click="openAddonWizard(['embedding'])"
                >
                  {{ addons.embedding.packages_ready ? "修复模型" : "下载安装" }}
                </n-button>
                <span class="switch-label">启用</span>
                <n-switch v-model:value="form.addons.embedding_enabled" />
              </div>
            </div>

            <div class="field-grid-2" style="margin-top: 4px">
              <div class="field-block">
                <label class="field-label">自定义 Embedding 模型目录（可选）</label>
                <div class="path-row">
                  <n-input
                    v-model:value="form.embedding_model_dir"
                    :placeholder="addons.embedding.model_dir || '留空自动从扩展目录查找'"
                    clearable
                  />
                  <n-button secondary @click="pickDir('embedding_model_dir', '选择本地 Embedding 模型目录')">
                    <template #icon><FolderOpen :size="15" /></template>
                    浏览
                  </n-button>
                </div>
              </div>

              <div class="field-block">
                <label class="field-label">自定义向量知识库目录（可选）</label>
                <div class="path-row">
                  <n-input
                    v-model:value="form.embedding_kb_dir"
                    :placeholder="addons.embedding.kb_dir || '留空自动从扩展或数据目录查找'"
                    clearable
                  />
                  <n-button secondary @click="pickDir('embedding_kb_dir', '选择向量知识库 kb_data 目录')">
                    <template #icon><FolderOpen :size="15" /></template>
                    浏览
                  </n-button>
                </div>
              </div>
            </div>
          </section>

          <section v-if="desktopWindow" id="sec-wechat" class="settings-card">
            <div>
              <h2 class="card-title">微信只读助手</h2>
              <p class="card-desc">
                在微信里向 ClawBot 询问任务进度。仅回复绑定本人的私聊，不主动推送，不调用大模型，也不能控制任务。
              </p>
            </div>
            <WechatAssistant />
          </section>

          <!-- ==================== 5. 桌面行为与更新推送 ==================== -->
          <section id="sec-desktop" class="settings-card">
            <div class="card-head">
              <div>
                <h2 class="card-title">{{ desktopWindow ? "外观与桌面更新" : "界面外观" }}</h2>
                <p class="card-desc">
                  {{ desktopWindow ? "管理外观、系统托盘、任务通知与安装包更新。下载时检查来源，并在清单提供 SHA256 时核对文件。" : "切换当前浏览器中的浅色或深色主题。" }}
                </p>
              </div>
              <n-tag v-if="runtime.app_version" size="small" round :bordered="false">
                当前版本 v{{ runtime.app_version }}
              </n-tag>
            </div>

            <div class="toggle-list">
              <div class="toggle-item">
                <div>
                  <div class="toggle-title">界面外观主题</div>
                  <div class="toggle-sub">与顶部导航栏主题开关实时同步。</div>
                </div>
                <SegmentedToggle
                  :model-value="isDarkMode"
                  :options="THEME_MODE_OPTIONS"
                  size="small"
                  aria-label="界面外观主题"
                  @update:model-value="switchTheme"
                />
              </div>

              <div v-if="desktopWindow" class="toggle-item">
                <div>
                  <div class="toggle-title">关闭窗口时最小化到系统托盘</div>
                  <div class="toggle-sub">适合夜间后台挂机运行 CST 优化任务，避免误关打断仿真。</div>
                </div>
                <n-switch v-model:value="form.desktop.minimize_to_tray" />
              </div>

              <div v-if="desktopWindow" class="toggle-item">
                <div>
                  <div class="toggle-title">任务结束时推送系统通知</div>
                  <div class="toggle-sub">当前台检测到运行任务全部结束时，由 Windows 显示通知。</div>
                </div>
                <n-switch v-model:value="form.desktop.notify_on_finish" />
              </div>

              <div v-if="desktopWindow" class="toggle-item">
                <div>
                  <div class="toggle-title">启动时自动检查更新</div>
                  <div class="toggle-sub">启动后在后台检查，发现新版时弹窗提醒。确认后才会下载。下载中断可重试续传，整包可直接覆盖原安装目录。</div>
                </div>
                <n-switch v-model:value="form.desktop.auto_check_update" />
              </div>
            </div>

            <div v-if="desktopWindow" class="update-source-row">
              <div class="field-block" style="flex: 1">
                <label class="field-label">更新源</label>
                <div class="update-source-controls">
                  <n-select
                    v-model:value="form.desktop.update_url"
                    :options="updateSourceOptions"
                    :disabled="installingUpdate"
                    placeholder="选择更新源"
                    style="flex: 1"
                  />
                  <n-button
                    secondary
                    :loading="checkingUpdate"
                    :disabled="installingUpdate || checkingUpdate"
                    @click="checkForUpdates"
                  >
                    立即检查更新
                  </n-button>
                </div>
                <div class="field-hint mono-hint">
                  当前清单：{{ form.desktop.update_url || DEFAULT_GITHUB_UPDATE_URL }}
                </div>
              </div>
            </div>

            <div v-if="desktopWindow && updateResult" class="update-result-box" :class="{ 'is-has-update': updateResult.has_update, 'is-err': updateResult.status === 'error' }">
              <div class="update-result-head">
                <span class="update-result-title">
                  {{ updateResult.message }}{{ updateResult.cached ? "（1 分钟内已检查）" : "" }}
                </span>
                <n-tag v-if="updateResult.source_label" size="tiny" round :bordered="false">
                  {{ updateResult.fallback_used ? `${updateResult.source_label}（自动回退）` : updateResult.source_label }}
                </n-tag>
              </div>
              <pre v-if="updateResult.has_update && updateResult.notes" class="update-notes">{{ updateResult.notes }}</pre>
              <div v-if="updateResult.has_update && !updateResult.installerLaunched" class="field-hint" role="status">
                <template v-if="installingUpdate">正在下载并校验更新包，请稍候。</template>
                <template v-else-if="updateResult.can_install">校验通过后将退出应用并安装更新。请先保存工作。</template>
                <template v-else>此版本缺少可验证的官方更新包，请前往发布页下载。</template>
              </div>
              <div v-if="updateResult.has_update" class="update-actions">
                <n-button
                  v-if="updateResult.can_install && !updateResult.installerLaunched"
                  type="primary"
                  size="small"
                  :disabled="installingUpdate || checkingUpdate"
                  @click="installAvailableUpdate()"
                >
                  {{ updateDownloadLabel(updateResult) }}
                </n-button>
                <n-button
                  v-if="updateResult.kind === 'patch' && updateResult.full_sha256 && !updateResult.installerLaunched"
                  size="small"
                  secondary
                  :disabled="installingUpdate || checkingUpdate"
                  @click="installAvailableUpdate('full')"
                >
                  {{ updateDownloadLabel(updateResult, "full") }}
                </n-button>
                <n-button
                  v-if="updateResult.release_page_url"
                  size="small"
                  secondary
                  tag="a"
                  :href="updateResult.release_page_url"
                  target="_blank"
                  rel="noopener"
                >
                  打开发布页
                </n-button>
              </div>
            </div>
          </section>
        </main>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import axios from "axios";
import { useMessage } from "naive-ui";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  Bot,
  CheckCircle2,
  Cpu,
  FolderOpen,
  HardDrive,
  Layers,
  MessageCircle,
  MessageSquare,
  Monitor,
  PlugZap,
  Plus,
  Puzzle,
  RefreshCw,
  Save,
  Search,
  Trash2,
  Upload,
} from "lucide-vue-next";
import { browseDirectory, browseFile, isTauriDesktop } from "../utils/desktopBridge";
import { installDesktopUpdate, updateDownloadLabel } from "../utils/desktopUpdate";
import SegmentedToggle from "../components/SegmentedToggle.vue";
import WechatAssistant from "../components/WechatAssistant.vue";
import BoAgentAccess from "../components/BoAgentAccess.vue";
import MagicSettings from "../components/magic/MagicSettings.vue";
import { useRoute } from "vue-router";
const settingsRoute = useRoute();
const magicPanel = ref(null);

const THEME_MODE_OPTIONS = [
  { label: "浅色模式", value: false },
  { label: "深色模式", value: true },
];

const CHAT_MODE_OPTIONS = [
  { label: "与后端顾问共用 API Key", value: "shared" },
  { label: "单独配置", value: "custom" },
];

const CHAT_EFFORT_OPTIONS = [
  { label: "默认（按接口默认，最快）", value: "auto" },
  { label: "关闭思考（极速直出）", value: "off" },
  { label: "低思考强度（low）", value: "low" },
  { label: "高思考强度（high）", value: "high" },
  { label: "极高思考强度（max）", value: "max" },
];
// 工程副本（同后端 project_config.PROJECT_COPY_MODES）：任务开始前要不要把源 .cst 复制一份到副本目录。
// 程序只复制 .cst 这一个文件，工程文件夹里 GB 级的内容是仿真跑出来的
const PROJECT_COPY_OPTIONS = [
  { label: "复制并保留（默认）", value: "keep" },
  { label: "复制，任务成功结束后删除", value: "clean" },
  { label: "不复制，直接在源工程上跑", value: "none" },
];
const PROJECT_COPY_HINTS = {
  keep: "每个任务在副本目录里有自己的一份 .cst，跑完留着。",
  clean: "同上；任务正常跑完后自动删掉这个任务的副本，中途停下或出错的任务留着给续跑。",
  none: "源工程会被改写并存盘：参数停在最后一次仿真的值，结果写进源工程文件夹（每个任务 1 GB 上下）。自己另存了原件再用。",
};

const DEFAULT_GITHUB_UPDATE_URL =
  "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/latest/download/latest.json";
const DEFAULT_GITEE_UPDATE_URL =
  "https://gitee.com/api/v5/repos/HPM-ZTTT/ZTTT-SAEA-Platform/releases/latest";

const DEFAULT_UPDATE_SOURCES = [
  {
    id: "github",
    label: "GitHub 官方源（默认 · 需代理环境）",
    url: DEFAULT_GITHUB_UPDATE_URL,
  },
  {
    id: "gitee",
    label: "Gitee 国内源（无代理推荐）",
    url: DEFAULT_GITEE_UPDATE_URL,
  },
];

const message = useMessage();
const isDarkMode = inject("globalTheme", ref(false));
const setGlobalTheme = inject("setGlobalTheme", null);
const openCstSetupModal = inject("openCstSetupModal", null);
const openAddonSetupModal = inject("openAddonSetupModal", null);
const desktopWindow = isTauriDesktop();

const sections = [
  { id: "sec-sim", label: "仿真软件路径", icon: Cpu },
  { id: "sec-magic", label: "MAGIC 求解与归档", icon: Activity },
  { id: "sec-storage", label: "数据与存储", icon: HardDrive },
  { id: "sec-llm", label: "后端 BO 顾问", icon: Bot },
  { id: "sec-chat-llm", label: "前端 AI 助手", icon: MessageSquare },
  { id: "sec-llm-accounts", label: "多厂商模型库", icon: Layers },
  { id: "sec-bo-agent", label: "外部 Agent 接入", icon: PlugZap },
  { id: "sec-addons", label: "可选功能组件", icon: Puzzle },
  ...(desktopWindow ? [{ id: "sec-wechat", label: "微信只读助手", icon: MessageCircle }] : []),
  { id: "sec-desktop", label: desktopWindow ? "外观与桌面更新" : "界面外观", icon: Monitor },
];
const activeSection = ref("sec-sim");
const settingsPage = ref(null);
let sectionObserver;
let scrollAnchor = null;

const loading = ref(false);
const settingsLoaded = ref(false);
const saving = ref(false);
const scanningCst = ref(false);
const verifyingCst = ref(false);
const testingLlm = ref(false);
const testingChatLlm = ref(false);
const restartRequired = ref(false);
const detectedCst = ref([]);
const clearKeyPending = ref(false);
const clearChatKeyPending = ref(false);
const batchImportVisible = ref(false);
const batchImportText = ref("");
const accountStates = reactive({});
const importSourcePath = ref("");
const importMagicDir = ref("");
const importPreview = ref(null);
const workspaceRevision = ref(0);
const invalidateAccess = () => { workspaceRevision.value += 1; };
watch(importSourcePath, () => { importPreview.value = null; importMagicDir.value = ""; }, { flush: "sync" });
const previewingImport = ref(false);
const importingWorkspace = ref(false);
const cstNeedsUnverifiedConfirm = ref(false);
// 手动信任只对勾选时填的那个目录有效；目录一改就得重新勾，后端也按目录核对
const cstTrustPath = ref("");

const form = reactive({
  cst_install_dir: "",
  cst_python_path: "",
  magic_exe_path: "",
  magic_template_dir: "",
  magic_runs_dir: "",
  data_dir: "",
  db_path: "",
  work_dir: "",
  project_copy_mode: "keep",
  assistant_docs_dir: "",
  embedding_model_dir: "",
  embedding_kb_dir: "",
  llm: {
    base_url: "",
    api_key: "",
    model: "",
    fallback_models: [],
  },
  chat_llm: {
    mode: "shared",
    base_url: "",
    api_key: "",
    model: "",
    fallback_models: [],
    thinking_effort: "auto",
  },
  llm_accounts: [],
  desktop: {
    minimize_to_tray: true,
    notify_on_finish: true,
    auto_check_update: true,
    update_url: DEFAULT_GITHUB_UPDATE_URL,
  },
  addons: {
    pytorch_enabled: true,
    embedding_enabled: true,
  },
});

const llmKeyMeta = reactive({
  hasKey: false,
  masked: "",
  source: "none",
});

const chatKeyMeta = reactive({
  hasKey: false,
  hasOwnKey: false,
  masked: "",
  source: "none",
});

const runtime = reactive({
  app_version: "",
  is_desktop_mode: false,
  is_production_mode: false,
  app_root: "",
  data_dir: "",
  db_path: "",
  db_size_mb: 0,
  import_backups: { count: 0, size_mb: 0 },
  project_copy_mode: "keep",
  project_copy_dir: "",
  work_dir: "",
  bo_runs_dir: "",
  configs_dir: "",
  assistant_docs_dir: "",
  logs_dir: "",
  error_packages_dir: "",
  models_dir: "",
  addons_dir: "",
  settings_file: "",
  bootstrap_file: "",
  cst_alive: false,
  cst_version: "",
  cst_detail: "",
  cst_python_path: "",
  cst_install_dir: "",
});

const addons = reactive({
  addons_dir: "",
  pytorch: {
    installed: false,
    enabled: true,
    ready: false,
    version: "",
    cuda: false,
    location: "",
  },
  embedding: {
    installed: false,
    enabled: true,
    ready: false,
    packages_ready: false,
    model_ready: false,
    kb_ready: false,
    model_dir: "",
    kb_dir: "",
    last_search: { state: "untested" },
  },
});

const embeddingStatus = computed(() => {
  const { last_search: last, ready } = addons.embedding;
  if (!form.addons.embedding_enabled) return { type: "default", label: "已禁用" };
  if (last?.state === "degraded") return { type: "warning", label: "最近检索已降级" };
  if (!ready) return { type: "warning", label: "配置不完整" };
  if (last?.state === "success") return { type: "success", label: `最近检索成功，命中 ${last.count} 条` };
  if (last?.state === "empty") return { type: "info", label: "最近检索无命中" };
  return { type: "default", label: "配置齐全，尚未检索" };
});

const cstCheckState = reactive({
  ok: false,
  text: "等待检测 CST 环境...",
});

// ---- 大模型：厂商下拉 + 从厂商接口拉模型列表 ----
// 厂商表（地址和内置的常用型号）由后端给；选“自定义地址”时手填
const CUSTOM_PROVIDER = "__custom__";
const updateSources = ref([...DEFAULT_UPDATE_SOURCES]);
const checkingUpdate = ref(false);
const installingUpdate = ref(false);
const updateResult = ref(null);
watch(() => form.desktop.update_url, () => { updateResult.value = null; }, { flush: "sync" });

const updateSourceOptions = computed(() => {
  const base = (updateSources.value.length ? updateSources.value : DEFAULT_UPDATE_SOURCES).map((item) => ({
    label: item.label,
    value: item.url,
  }));
  const current = String(form.desktop.update_url || "").trim();
  if (current && !base.some((opt) => opt.value === current)) {
    base.push({ label: `自定义源（${current}）`, value: current });
  }
  return base;
});

const checkForUpdates = async () => {
  if (checkingUpdate.value || installingUpdate.value) return;
  const source = form.desktop.update_url || DEFAULT_GITHUB_UPDATE_URL;
  checkingUpdate.value = true;
  try {
    const res = await axios.post("/api/desktop/check_update", {
      update_url: source, allow_fallback: true, reuse_recent: true,
    }, { timeout: 6500 });
    if (source !== (form.desktop.update_url || DEFAULT_GITHUB_UPDATE_URL)) return;
    updateResult.value = res.data;
    if (res.data.status === "success") {
      if (res.data.has_update) {
        message.info(`发现新版本 v${res.data.latest_version}（来源：${res.data.source_label}）`);
      } else {
        message.success(res.data.message || "当前已是最新版本");
      }
    } else {
      message.warning(res.data.message || "检查更新失败");
    }
  } catch (err) {
    if (source !== (form.desktop.update_url || DEFAULT_GITHUB_UPDATE_URL)) return;
    const msg = err.response?.data?.message || err.message || "检查更新失败";
    updateResult.value = { status: "error", has_update: false, message: msg };
    message.error(msg);
  } finally {
    checkingUpdate.value = false;
  }
};

const installAvailableUpdate = async (kind) => {
  const info = updateResult.value;
  if (!desktopWindow || !info?.can_install || info.installerLaunched || installingUpdate.value) return;
  installingUpdate.value = true;
  try {
    await installDesktopUpdate(info, kind);
    info.installerLaunched = true;
    info.message = "更新程序已启动，正在退出应用。";
    message.success(info.message);
  } catch (err) {
    message.error(err.response?.data?.message || err.message || "下载安装更新失败");
  } finally {
    installingUpdate.value = false;
  }
};

const llmProviders = ref([]);
// 下拉里的模型：当前填着的排最前，后面是厂商接口实时返回的，再后面是内置的常用型号
const llmModelList = ref([]);
const llmModelState = reactive({ loading: false, remote: false, total: 0, reason: "" });
// 上次是按哪个地址、哪把密钥拉的：地址和密钥都没变就不重复请求厂商
let llmModelsFetchedFor = "";
let llmModelRequest = 0;

const trimUrl = (url) => String(url || "").trim().replace(/\/+$/, "").toLowerCase();
const providerOf = (url) => llmProviders.value.find((item) => trimUrl(item.base_url) === trimUrl(url));

const editProviderAddress = (config, value) => {
  if (config.base_url !== value) config.api_key = "";
  config.base_url = value;
};
const advisorHasSavedKey = computed(() => llmKeyMeta.hasKey && llmKeyMeta.baseUrl === form.llm.base_url);
const chatHasSavedKey = computed(() => chatKeyMeta.hasOwnKey && chatKeyMeta.baseUrl === form.chat_llm.base_url);
const accountHasSavedKey = (account) => account.has_api_key && account.savedBaseUrl === account.base_url;

const llmProviderOptions = computed(() => [
  ...llmProviders.value.map((item) => ({ label: item.label, value: item.base_url })),
  { label: "自定义地址", value: CUSTOM_PROVIDER },
]);

const llmProvider = computed({
  get: () => {
    const url = form.llm.base_url.trim();
    if (!url) return null;
    return providerOf(url) ? providerOf(url).base_url : CUSTOM_PROVIDER;
  },
  set: (val) => {
    // 选“自定义地址”时不动输入框里已有的地址
    if (!val || val === CUSTOM_PROVIDER || trimUrl(val) === trimUrl(form.llm.base_url)) return;
    form.llm.base_url = val;
    // 换了厂商：上一个地址的模型和刚输入的密钥都不能带过去
    form.llm.api_key = "";
    form.llm.model = "";
    form.llm.fallback_models = [];
    fetchLlmModels();
  },
});

// 备用模型只选一个；后端那边的格式还是列表
const fallbackModel = computed({
  get: () => (form.llm.fallback_models || [])[0] || null,
  set: (val) => {
    form.llm.fallback_models = val ? [val] : [];
  },
});

const uniqueModels = (...groups) => {
  const seen = new Set();
  const out = [];
  for (const group of groups) {
    for (const name of group || []) {
      const value = String(name || "").trim();
      if (value && !seen.has(value)) {
        seen.add(value);
        out.push(value);
      }
    }
  }
  return out;
};
const llmModelOptions = computed(() =>
  uniqueModels([form.llm.model, fallbackModel.value], llmModelList.value).map((value) => ({ label: value, value }))
);

const llmModelHint = computed(() => {
  if (!form.llm.base_url.trim()) return "先选厂商或填地址";
  if (llmModelState.loading) return "正在向厂商获取模型列表…";
  if (llmModelState.remote) return `已从厂商接口获取 ${llmModelState.total} 个模型；列表里没有的可以直接输入模型名`;
  return llmModelState.reason ? `${llmModelState.reason}。下面是内置的常用型号，也可以直接输入模型名` : "";
});

const projectCopyHint = computed(() => PROJECT_COPY_HINTS[form.project_copy_mode] || PROJECT_COPY_HINTS.keep);

const fetchLlmModels = async (force = false) => {
  const base_url = form.llm.base_url.trim();
  if (!base_url) return;
  const fetchedFor = `${trimUrl(base_url)}|${form.llm.api_key.trim() ? "typed" : "saved"}`;
  if (!force && fetchedFor === llmModelsFetchedFor) return;
  llmModelsFetchedFor = fetchedFor;
  llmModelList.value = [];
  Object.assign(llmModelState, { loading: true, remote: false, total: 0, reason: "" });
  const request = ++llmModelRequest;
  try {
    const res = await axios.post("/api/settings/list_models", { base_url, api_key: form.llm.api_key.trim() });
    if (request !== llmModelRequest) return; // 等待期间地址又改了：这次的结果不要
    llmModelList.value = Array.isArray(res.data.models) ? res.data.models : [];
    Object.assign(llmModelState, {
      remote: Boolean(res.data.remote),
      total: res.data.remote_count || 0,
      reason: res.data.reason || "",
    });
  } catch (err) {
    if (request !== llmModelRequest) return;
    llmModelState.reason = err.response?.data?.message || err.message || "获取失败";
  } finally {
    if (request === llmModelRequest) llmModelState.loading = false;
  }
};

const onLlmUrlEdited = () => {
  fetchLlmModels();
};

const onLlmKeyEdited = () => {
  if (form.llm.api_key.trim()) fetchLlmModels();
};

// ---- 前端 AI 助手独立模型列表与多厂商管理 ----
const chatModelList = ref([]);
const chatModelState = reactive({ loading: false, remote: false, total: 0, reason: "" });
let chatModelsFetchedFor = "";
let chatModelRequest = 0;

const chatLlmProvider = computed({
  get: () => {
    const url = form.chat_llm.base_url.trim();
    if (!url) return null;
    return providerOf(url) ? providerOf(url).base_url : CUSTOM_PROVIDER;
  },
  set: (val) => {
    if (!val || val === CUSTOM_PROVIDER || trimUrl(val) === trimUrl(form.chat_llm.base_url)) return;
    form.chat_llm.base_url = val;
    form.chat_llm.api_key = "";
    form.chat_llm.model = "";
    form.chat_llm.fallback_models = [];
    fetchChatLlmModels();
  },
});

const chatFallbackModel = computed({
  get: () => (form.chat_llm.fallback_models || [])[0] || null,
  set: (val) => {
    form.chat_llm.fallback_models = val ? [val] : [];
  },
});

const chatModelOptions = computed(() =>
  uniqueModels([form.chat_llm.model, chatFallbackModel.value], chatModelList.value).map((value) => ({
    label: value,
    value,
  }))
);

const chatModelHint = computed(() => {
  if (!form.chat_llm.base_url.trim()) return "先选厂商或填地址";
  if (chatModelState.loading) return "正在向厂商获取模型列表…";
  if (chatModelState.remote) return `已从厂商接口获取 ${chatModelState.total} 个模型；列表里没有的可以直接输入模型名`;
  return chatModelState.reason ? `${chatModelState.reason}。下面是内置的常用型号，也可以直接输入模型名` : "";
});

const chatSourceMeta = computed(() => {
  if (form.chat_llm.mode === "shared") {
    return advisorHasSavedKey.value || form.llm.api_key.trim()
      ? { label: "共用后端顾问密钥", type: "info" }
      : { label: "共用顾问（未配置）", type: "default" };
  }
  if (form.chat_llm.api_key.trim()) return { label: "独立配置（待保存）", type: "warning" };
  return chatHasSavedKey.value
    ? { label: "独立配置 · 设置页", type: "success" }
    : { label: "独立配置（未填密钥）", type: "default" };
});

const fetchChatLlmModels = async (force = false) => {
  if (form.chat_llm.mode !== "custom") return;
  const base_url = form.chat_llm.base_url.trim();
  if (!base_url) return;
  const fetchedFor = `${trimUrl(base_url)}|${form.chat_llm.api_key.trim() ? "typed" : "saved"}`;
  if (!force && fetchedFor === chatModelsFetchedFor) return;
  chatModelsFetchedFor = fetchedFor;
  chatModelList.value = [];
  Object.assign(chatModelState, { loading: true, remote: false, total: 0, reason: "" });
  const request = ++chatModelRequest;
  try {
    const res = await axios.post("/api/settings/list_models", {
      base_url,
      api_key: form.chat_llm.api_key.trim(),
      scope: "chat",
    });
    if (request !== chatModelRequest) return;
    chatModelList.value = Array.isArray(res.data.models) ? res.data.models : [];
    Object.assign(chatModelState, {
      remote: Boolean(res.data.remote),
      total: res.data.remote_count || 0,
      reason: res.data.reason || "",
    });
  } catch (err) {
    if (request !== chatModelRequest) return;
    chatModelState.reason = err.response?.data?.message || err.message || "获取失败";
  } finally {
    if (request === chatModelRequest) chatModelState.loading = false;
  }
};

const onChatModeChanged = (mode) => {
  form.chat_llm.mode = mode === "custom" ? "custom" : "shared";
  if (form.chat_llm.mode === "custom" && form.chat_llm.base_url.trim()) {
    fetchChatLlmModels();
  }
};

const onChatLlmUrlEdited = () => {
  fetchChatLlmModels();
};

const onChatLlmKeyEdited = () => {
  if (form.chat_llm.api_key.trim()) fetchChatLlmModels();
};

const clearSavedChatApiKey = () => {
  form.chat_llm.api_key = "";
  clearChatKeyPending.value = true;
  chatKeyMeta.hasOwnKey = false;
  chatKeyMeta.masked = "";
  message.info("已标记清空前端助手独立密钥，点击右上角「保存设置」后生效");
};

const testChatLlmConnection = async () => {
  testingChatLlm.value = true;
  try {
    const isCustom = form.chat_llm.mode === "custom";
    const res = await axios.post("/api/settings/test_llm", {
      base_url: isCustom ? form.chat_llm.base_url.trim() : form.llm.base_url.trim(),
      api_key: isCustom ? form.chat_llm.api_key.trim() : form.llm.api_key.trim(),
      model: String((isCustom ? form.chat_llm.model : form.llm.model) || "").trim(),
      scope: isCustom ? "chat" : "advisor",
    });
    message.success(res.data.message || "前端助手接口连通正常");
  } catch (err) {
    message.error(err.response?.data?.message || err.message);
  } finally {
    testingChatLlm.value = false;
  }
};

const nextAccountId = (prefix = "prov") => `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;

const ensureAccountState = (id) => {
  if (!accountStates[id]) {
    accountStates[id] = { fetching: false, testing: false, fetchedModels: [] };
  }
  return accountStates[id];
};

const accountModelOptions = (acc) => {
  const preset = providerOf(acc.base_url);
  const st = accountStates[acc.id];
  return uniqueModels(acc.models, st?.fetchedModels, preset?.models).map((value) => ({ label: value, value }));
};

const addProviderAccount = (preset) => {
  const id = nextAccountId(preset?.id || "custom");
  ensureAccountState(id);
  form.llm_accounts.push({
    id,
    name: preset?.label || "",
    base_url: preset?.base_url || "",
    api_key: "",
    has_api_key: false,
    api_key_masked: "",
    clear_api_key: false,
    models: Array.isArray(preset?.models) ? [...preset.models] : [],
    enabled: true,
  });
};

const removeProviderAccount = (idx) => {
  const removed = form.llm_accounts.splice(idx, 1)[0];
  if (removed?.id) delete accountStates[removed.id];
};

const clearAccountApiKey = (acc) => {
  acc.api_key = "";
  acc.clear_api_key = true;
  acc.has_api_key = false;
  acc.api_key_masked = "";
  message.info(`已标记清空「${acc.name || "该厂商"}」密钥，点击右上角「保存设置」后生效`);
};

const onAccountKeyBlur = (acc) => {
  if (String(acc.api_key || "").trim() && String(acc.base_url || "").trim() && (!acc.models || acc.models.length === 0)) {
    fetchAccountModels(acc);
  }
};

const fetchAccountModels = async (acc) => {
  const base_url = String(acc.base_url || "").trim();
  if (!base_url) {
    message.warning("请先填写该厂商的 API Base URL");
    return;
  }
  const st = ensureAccountState(acc.id);
  st.fetching = true;
  try {
    const res = await axios.post("/api/settings/list_models", {
      base_url,
      api_key: String(acc.api_key || "").trim(),
      scope: "account",
      account_id: acc.id,
    });
    const list = Array.isArray(res.data.models) ? res.data.models : [];
    st.fetchedModels = list;
    if ((!acc.models || acc.models.length === 0) && list.length > 0) {
      acc.models = list.slice(0, 12);
    }
    if (res.data.remote) {
      message.success(`已从「${acc.name || base_url}」获取 ${res.data.remote_count} 个模型`);
    } else if (res.data.reason) {
      message.warning(res.data.reason);
    }
  } catch (err) {
    message.error(err.response?.data?.message || err.message || "获取模型列表失败");
  } finally {
    st.fetching = false;
  }
};

const testAccountConnection = async (acc) => {
  const st = ensureAccountState(acc.id);
  st.testing = true;
  try {
    const res = await axios.post("/api/settings/test_llm", {
      base_url: String(acc.base_url || "").trim(),
      api_key: String(acc.api_key || "").trim(),
      model: String((acc.models || [])[0] || "").trim(),
      scope: "account",
      account_id: acc.id,
    });
    message.success(res.data.message || "接口连通正常");
  } catch (err) {
    message.error(err.response?.data?.message || err.message || "测试连通失败");
  } finally {
    st.testing = false;
  }
};

const openBatchImportModal = () => {
  batchImportText.value = "";
  batchImportVisible.value = true;
};

const fillBatchImportTemplate = () => {
  batchImportText.value = JSON.stringify(
    [
      {
        name: "DeepSeek",
        base_url: "https://api.deepseek.com/v1",
        api_key: "sk-your-deepseek-key",
        models: ["deepseek-flash", "deepseek-v4-pro"],
      },
      {
        name: "智谱 BigModel",
        base_url: "https://open.bigmodel.cn/api/paas/v4",
        api_key: "your-zhipu-key",
        models: ["glm-5.4", "glm-5.3-flash"],
      },
    ],
    null,
    2
  );
};

const applyBatchImport = () => {
  const raw = batchImportText.value.trim();
  if (!raw) {
    message.warning("请先粘贴厂商配置 JSON");
    return;
  }
  try {
    const parsed = JSON.parse(raw);
    const items = Array.isArray(parsed)
      ? parsed
      : Array.isArray(parsed?.providers)
        ? parsed.providers
        : Array.isArray(parsed?.accounts)
          ? parsed.accounts
          : Array.isArray(parsed?.llm_accounts)
            ? parsed.llm_accounts
            : null;
    if (!items || items.length === 0) {
      message.error("JSON 中未找到厂商数组（请提供数组或含 providers/accounts 字段的对象）");
      return;
    }
    let added = 0;
    for (const item of items) {
      if (!item || typeof item !== "object") continue;
      const base_url = String(item.base_url || item.baseUrl || item.url || "").trim();
      if (!base_url) continue;
      const preset = providerOf(base_url);
      const name = String(item.name || item.label || preset?.label || base_url).trim();
      const api_key = String(item.api_key || item.apiKey || item.key || "").trim();
      const rawModels = Array.isArray(item.models)
        ? item.models
        : item.model
          ? [item.model]
          : preset?.models || [];
      const models = uniqueModels(rawModels);
      const existing = form.llm_accounts.find((a) => trimUrl(a.base_url) === trimUrl(base_url) && a.name === name);
      if (existing) {
        if (api_key) {
          existing.api_key = api_key;
          existing.clear_api_key = false;
        }
        if (models.length) existing.models = uniqueModels(existing.models, models);
      } else {
        const id = nextAccountId(preset?.id || "imp");
        ensureAccountState(id);
        form.llm_accounts.push({
          id,
          name,
          base_url,
          api_key,
          has_api_key: false,
          api_key_masked: "",
          clear_api_key: false,
          models,
          enabled: item.enabled !== false,
        });
      }
      added++;
    }
    if (added === 0) {
      message.warning("没有解析到有效的厂商条目（每条需包含 base_url）");
      return;
    }
    batchImportVisible.value = false;
    message.success(`已导入 ${added} 家模型厂商，点击右上角「保存设置」生效`);
  } catch (err) {
    message.error(`JSON 解析失败：${err.message}`);
  }
};

const shortCstVersion = computed(() => {
  const m = String(runtime.cst_version || "").match(/(\d{4})/);
  return m ? m[1] : "已就绪";
});

const llmSourceMeta = computed(() => {
  const map = {
    settings: { label: "来源：设置页", type: "success" },
    env: { label: "来源：.env / 环境变量", type: "info" },
    HPM_LLM_CONFIG: { label: "来源：HPM_LLM_CONFIG", type: "info" },
    home_json: { label: "来源：~/.hpm_llm.json", type: "info" },
    none: { label: "未配置", type: "default" },
  };
  return map[llmKeyMeta.source] || map.none;
});

const sectionTop = (page, card) =>
  page.scrollTop + card.getBoundingClientRect().top - page.getBoundingClientRect().top;

const syncSection = () => {
  const page = settingsPage.value;
  if (!page) return;
  // A user scroll always wins, including when a resize notification is pending.
  if (scrollAnchor && Math.abs(page.scrollTop - scrollAnchor.position) > 1) scrollAnchor = null;
  const cards = page.querySelectorAll(".settings-content > .settings-card");
  if (!cards.length) return;
  const remaining = page.scrollHeight - page.clientHeight - page.scrollTop;
  if (page.scrollTop > 0 && remaining <= 1) {
    // The last card can be too short to reach the top of the scroll container.
    scrollAnchor ??= { card: null, position: page.scrollTop };
    activeSection.value = scrollAnchor.card?.id || cards[cards.length - 1].id;
    return;
  }
  const readingLine = page.getBoundingClientRect().top + Math.min(page.clientHeight / 4, 144);
  let current = cards[0];
  for (const card of cards) {
    if (card.getBoundingClientRect().top > readingLine) break;
    current = card;
  }
  activeSection.value = current.id;
};

const syncSectionLayout = () => {
  const page = settingsPage.value;
  if (!page) return;
  // The WeChat preview expands only once it enters the viewport. Recompute
  // the destination using the new height while the reader is still there.
  if (scrollAnchor && Math.abs(page.scrollTop - scrollAnchor.position) <= 1) {
    const card = scrollAnchor.card;
    page.scrollTop = card ? sectionTop(page, card) : page.scrollHeight;
    scrollAnchor.position = page.scrollTop;
  }
  syncSection();
};

const scrollToSection = (id) => {
  const page = settingsPage.value;
  const card = page?.querySelector("#" + id);
  if (!card) return;
  const top = sectionTop(page, card);
  scrollAnchor = null;
  if (id === "sec-desktop" || top >= page.scrollHeight - page.clientHeight - 1) {
    page.scrollTop = top;
    scrollAnchor = { card, position: page.scrollTop };
    syncSection();
  } else if (id === activeSection.value) {
    // Align the section already being read immediately. A trailing smooth-scroll
    // frame can otherwise override the next wheel event near the destination.
    page.scrollTop = top;
    syncSection();
  } else {
    page.scrollTo({ top, behavior: "smooth" });
  }
};

const switchTheme = (nextDark) => {
  if (typeof setGlobalTheme === "function") {
    setGlobalTheme(nextDark);
  } else {
    isDarkMode.value = nextDark;
  }
};

const openCstWizard = () => {
  if (typeof openCstSetupModal === "function") {
    openCstSetupModal();
  }
};

// 下载窗口关掉后重读一次，状态标签跟着变
const openAddonWizard = (names) => {
  if (typeof openAddonSetupModal === "function") {
    openAddonSetupModal(names);
  }
};

const applyResponse = (data) => {
  const s = data.settings || {};
  const r = data.runtime || {};
  const a = data.addons || {};

  form.cst_install_dir = s.cst_install_dir || r.cst_install_dir || "";
  form.cst_python_path = s.cst_python_path || r.cst_python_path || "";
  resetCstTrust();
  form.magic_exe_path = s.magic_exe_path || "";
  form.magic_template_dir = s.magic_template_dir || "";
  form.magic_runs_dir = s.magic_runs_dir || "";
  form.data_dir = s.data_dir || "";
  form.db_path = s.db_path || "";
  form.work_dir = s.work_dir || "";
  form.project_copy_mode = s.project_copy_mode || "keep";
  form.assistant_docs_dir = s.assistant_docs_dir || "";
  form.embedding_model_dir = s.embedding_model_dir || "";
  form.embedding_kb_dir = s.embedding_kb_dir || "";

  const llm = s.llm || {};
  form.llm.base_url = llm.base_url || "";
  form.llm.model = llm.model || "";
  form.llm.api_key = "";
  form.llm.fallback_models = Array.isArray(llm.fallback_models) ? [...llm.fallback_models] : [];
  llmKeyMeta.hasKey = Boolean(llm.has_api_key);
  llmKeyMeta.baseUrl = form.llm.base_url;
  llmKeyMeta.masked = llm.api_key_masked || "";
  llmKeyMeta.source = llm.source || "none";
  clearKeyPending.value = false;

  llmProviders.value = data.llm_providers || [];
  // 地址已经配好：一进页面就把厂商的模型列表拉下来，厂商新出的型号会自动出现在下拉里
  llmModelsFetchedFor = "";
  fetchLlmModels();

  const chatLlm = s.chat_llm || {};
  form.chat_llm.mode = chatLlm.mode === "custom" ? "custom" : "shared";
  form.chat_llm.base_url = chatLlm.base_url || "";
  form.chat_llm.model = chatLlm.model || "";
  form.chat_llm.api_key = "";
  form.chat_llm.fallback_models = Array.isArray(chatLlm.fallback_models) ? [...chatLlm.fallback_models] : [];
  form.chat_llm.thinking_effort = chatLlm.thinking_effort || "auto";
  chatKeyMeta.hasKey = Boolean(chatLlm.has_api_key);
  chatKeyMeta.hasOwnKey = Boolean(chatLlm.has_own_api_key);
  chatKeyMeta.baseUrl = form.chat_llm.base_url;
  chatKeyMeta.masked = chatLlm.api_key_masked || "";
  chatKeyMeta.source = chatLlm.source || "none";
  clearChatKeyPending.value = false;
  chatModelsFetchedFor = "";
  if (form.chat_llm.mode === "custom" && form.chat_llm.base_url.trim()) {
    fetchChatLlmModels();
  }

  const rawAccounts = Array.isArray(s.llm_accounts) ? s.llm_accounts : [];
  form.llm_accounts = rawAccounts.map((acc) => {
    ensureAccountState(acc.id);
    return {
      id: acc.id,
      name: acc.name || "",
      base_url: acc.base_url || "",
      savedBaseUrl: acc.base_url || "",
      api_key: "",
      has_api_key: Boolean(acc.has_api_key),
      api_key_masked: acc.api_key_masked || "",
      clear_api_key: false,
      models: Array.isArray(acc.models) ? [...acc.models] : [],
      enabled: acc.enabled !== false,
    };
  });

  if (Array.isArray(data.update_sources) && data.update_sources.length) {
    updateSources.value = data.update_sources;
  }
  Object.assign(form.desktop, s.desktop || {});
  if (!String(form.desktop.update_url || "").trim()) {
    form.desktop.update_url = DEFAULT_GITHUB_UPDATE_URL;
  }
  Object.assign(form.addons, s.addons || {});
  Object.assign(runtime, r);
  magicPanel.value?.refresh();

  addons.addons_dir = a.addons_dir || "";
  Object.assign(addons.pytorch, a.pytorch || {});
  Object.assign(addons.embedding, { last_search: { state: "untested" } }, a.embedding || {});

  cstCheckState.ok = Boolean(r.cst_alive);
  cstCheckState.text = r.cst_detail || (r.cst_alive ? "CST 接口已就绪" : "尚未识别到可用 CST 路径");
};

const fetchSettings = async () => {
  loading.value = true;
  try {
    const res = await axios.get("/api/settings");
    if (res.data.status === "success") {
      applyResponse(res.data);
      settingsLoaded.value = true;
    }
  } catch (err) {
    message.error(`加载设置失败：${err.response?.data?.message || err.message}`);
  } finally {
    loading.value = false;
  }
};

// 选装组件的下载窗口装完后只重读组件状态，不动表单里还没保存的改动
const refreshAddons = async () => {
  try {
    const res = await axios.get("/api/settings");
    if (res.data.status !== "success") return;
    const a = res.data.addons || {};
    addons.addons_dir = a.addons_dir || "";
    Object.assign(addons.pytorch, a.pytorch || {});
    Object.assign(addons.embedding, { last_search: { state: "untested" } }, a.embedding || {});
  } catch {
    // 读不到就保持原来的显示
  }
};

const scanCstPaths = async () => {
  scanningCst.value = true;
  try {
    const res = await axios.post("/api/setup/detect_cst");
    detectedCst.value = res.data.detected_cst || [];
    if (detectedCst.value.length > 0) {
      message.success(`扫描到 ${detectedCst.value.length} 个 CST 安装目录`);
    } else {
      message.warning("未自动扫描到 CST 安装目录，请手动点击「浏览」选择");
    }
  } catch (err) {
    message.error(`扫描失败：${err.message}`);
  } finally {
    scanningCst.value = false;
  }
};

const selectDetectedCst = (item) => {
  form.cst_install_dir = item.install_dir;
  form.cst_python_path = item.python_path;
  resetCstTrust();
  verifyCurrentCst();
};

const resetCstTrust = () => {
  cstTrustPath.value = "";
  cstNeedsUnverifiedConfirm.value = false;
};

// 绑在目录输入框上：用户一改目录，上次解析出的库路径和上次勾的信任都不算数了。
// 库路径不清掉的话，保存时后端会优先用它，改过的新目录就被悄悄换回旧的。
const cstPathEdited = () => {
  form.cst_python_path = "";
  resetCstTrust();
};

const onCstTrustToggled = (checked) => {
  cstTrustPath.value = checked ? (form.cst_install_dir.trim() || form.cst_python_path.trim()) : "";
};

const formatMb = (mb) => {
  const value = Number(mb) || 0;
  if (value >= 1024) return `${(value / 1024).toFixed(1)} GB`;
  if (value >= 10) return `${Math.round(value)} MB`;
  return `${value.toFixed(1)} MB`;
};

const verifyCurrentCst = async () => {
  const target = form.cst_install_dir.trim() || form.cst_python_path.trim();
  if (!target) return;
  verifyingCst.value = true;
  try {
    const res = await axios.post("/api/setup/verify_cst", {
      path: target,
      allow_unverified: Boolean(cstTrustPath.value),
      trust_path: cstTrustPath.value,
    });
    if (target !== (form.cst_install_dir.trim() || form.cst_python_path.trim())) return;
    cstCheckState.ok = Boolean(res.data.valid);
    cstCheckState.text = res.data.detail || "";
    cstNeedsUnverifiedConfirm.value = Boolean(res.data.requires_confirm && !res.data.valid);
    if (res.data.valid) {
      form.cst_install_dir = res.data.install_dir || form.cst_install_dir;
      form.cst_python_path = res.data.python_path || "";
      runtime.cst_python_path = res.data.python_path || "";
      message.success(res.data.detail || "CST 路径验证通过");
    } else {
      message.warning(res.data.detail || "CST 路径验证失败");
    }
  } catch (err) {
    if (target !== (form.cst_install_dir.trim() || form.cst_python_path.trim())) return;
    cstCheckState.ok = false;
    cstNeedsUnverifiedConfirm.value = Boolean(err.response?.data?.requires_confirm);
    cstCheckState.text = err.response?.data?.message || err.message;
  } finally {
    verifyingCst.value = false;
  }
};

const pickDir = async (field, title) => {
  try {
    const res = await browseDirectory({ title, initialDir: form[field] || "" });
    if (res.status === "success" && res.path) {
      form[field] = res.path;
      if (field === "cst_install_dir") {
        form.cst_python_path = "";
        resetCstTrust();
        verifyCurrentCst();
      }
    } else if (res.status === "error") {
      message.warning(res.message || "无法打开目录选择框，请手动输入路径");
    }
  } catch (err) {
    message.warning(`浏览目录失败：${err.message}`);
  }
};

const pickDbFolder = async () => {
  try {
    const res = await browseDirectory({
      title: "选择数据库存放文件夹（将使用该目录下的 saea_data.db）",
      initialDir: form.data_dir || runtime.data_dir || "",
    });
    if (res.status === "success" && res.path) {
      const sep = res.path.includes("\\") ? "\\" : "/";
      form.db_path = `${res.path.replace(/[\\/]+$/, "")}${sep}saea_data.db`;
    } else if (res.status === "error") {
      message.warning(res.message || "无法打开目录选择框");
    }
  } catch (err) {
    message.warning(`浏览目录失败：${err.message}`);
  }
};

const pickFile = async (field, title, extensions) => {
  try {
    const res = await browseFile({ title, extensions });
    if (res.status === "success" && res.path) {
      form[field] = res.path;
    } else if (res.status === "error") {
      message.warning(res.message || "无法打开文件选择框，请手动输入路径");
    }
  } catch (err) {
    message.warning(`浏览文件失败：${err.message}`);
  }
};

const pickImportSourceDir = async () => {
  try {
    const res = await browseDirectory({ title: "选择旧项目根目录（含 saea_data.db）" });
    if (res.status === "success" && res.path) {
      importSourcePath.value = res.path;
      await previewWorkspaceImport();
    } else if (res.status === "error") {
      message.warning(res.message || "无法打开目录选择框");
    }
  } catch (err) {
    message.warning(`浏览目录失败：${err.message}`);
  }
};

const pickMagicArchiveDir = async () => {
  const src = importSourcePath.value.trim();
  try {
    const res = await browseDirectory({ title: "选择旧数据目录中的 magic_runs 文件夹" });
    if (res.path && src === importSourcePath.value.trim()) {
      importMagicDir.value = res.path;
      await previewWorkspaceImport();
    } else if (res.status === "error") message.warning(res.message || "无法打开目录选择框");
  } catch (err) {
    message.warning(`浏览目录失败。 ${err.message}`);
  }
};

const previewWorkspaceImport = async () => {
  const src = importSourcePath.value.trim();
  const magicDir = importMagicDir.value;
  if (!src) return;
  previewingImport.value = true;
  importPreview.value = null;
  try {
    const res = await axios.post("/api/settings/import_workspace", {
      source_path: src,
      ...(magicDir ? { magic_runs_dir: magicDir } : {}),
      dry_run: true,
    });
    if (src === importSourcePath.value.trim() && magicDir === importMagicDir.value) {
      importPreview.value = { ...res.data, requestedPath: src, requestedMagicDir: magicDir };
    }
  } catch (err) {
    message.error(err.response?.data?.message || err.response?.data?.detail || err.message);
  } finally {
    previewingImport.value = false;
  }
};

const executeWorkspaceImport = async () => {
  const src = importSourcePath.value.trim();
  if (!src || importPreview.value?.requestedPath !== src ||
      importPreview.value.requestedMagicDir !== importMagicDir.value || importPreview.value.same_db ||
      importPreview.value.source?.magic_problem || importingWorkspace.value) return;
  importingWorkspace.value = true;
  try {
    const res = await axios.post("/api/settings/import_workspace", {
      source_path: src,
      ...(importMagicDir.value ? { magic_runs_dir: importMagicDir.value } : {}),
      dry_run: false,
      ...(importPreview.value?.archive_preference ? { archive_preference: importPreview.value.archive_preference } : {}),
    });
    message.success(res.data.message || "历史数据导入成功");
    importPreview.value = null;
    window.dispatchEvent(new CustomEvent("hpm-workspace-changed"));
    await fetchSettings();
    if (typeof window !== "undefined" && typeof CustomEvent === "function") {
      window.dispatchEvent(new CustomEvent("hpm-llm-settings-updated"));
    }
  } catch (err) {
    if (err.response?.data?.target_replaced) {
      importPreview.value = null;
      window.dispatchEvent(new CustomEvent("hpm-workspace-changed"));
      await fetchSettings();
    }
    message.error(err.response?.data?.message || err.response?.data?.detail || err.message);
  } finally {
    importingWorkspace.value = false;
  }
};

const clearSavedApiKey = () => {
  form.llm.api_key = "";
  clearKeyPending.value = true;
  llmKeyMeta.hasKey = false;
  llmKeyMeta.masked = "";
  message.info("已标记清空密钥，点击右上角「保存设置」后生效");
};

const testLlmConnection = async () => {
  testingLlm.value = true;
  try {
    const res = await axios.post("/api/settings/test_llm", {
      base_url: form.llm.base_url.trim(),
      api_key: form.llm.api_key.trim(),
      model: String(form.llm.model || "").trim(),
    });
    message.success(res.data.message || "LLM 接口连通正常");
  } catch (err) {
    message.error(err.response?.data?.message || err.message);
  } finally {
    testingLlm.value = false;
  }
};

const saveAllSettings = async () => {
  saving.value = true;
  try {
    // 更新通道在页面上不列了（只留一个更新源）；后端里那个字段不碰
    const desktop = { ...form.desktop };
    delete desktop.update_channel;
    const payload = {
      cst_install_dir: form.cst_install_dir.trim(),
      cst_python_path: form.cst_python_path.trim(),
      cst_allow_unverified: Boolean(cstTrustPath.value),
      cst_trust_path: cstTrustPath.value,
      magic_exe_path: (form.magic_exe_path || "").trim(),
      magic_template_dir: (form.magic_template_dir || "").trim(),
      magic_runs_dir: (form.magic_runs_dir || "").trim(),
      data_dir: form.data_dir.trim(),
      db_path: form.db_path.trim(),
      work_dir: form.work_dir.trim(),
      project_copy_mode: form.project_copy_mode,
      assistant_docs_dir: form.assistant_docs_dir.trim(),
      embedding_model_dir: form.embedding_model_dir.trim(),
      embedding_kb_dir: form.embedding_kb_dir.trim(),
      llm: {
        base_url: form.llm.base_url.trim(),
        // 下拉清空后是 null，按空字符串存
        model: String(form.llm.model || "").trim(),
        // 备用模型只留一个；后端的格式是列表
        fallback_models: form.llm.fallback_models.slice(0, 1),
        api_key: form.llm.api_key.trim(),
        clear_api_key: clearKeyPending.value && !form.llm.api_key.trim(),
      },
      addons: { ...form.addons },
    };
    if (desktopWindow) payload.desktop = desktop;
    if (form.chat_llm) {
      payload.chat_llm = {
        mode: form.chat_llm.mode || "shared",
        thinking_effort: form.chat_llm.thinking_effort || "auto",
        clear_api_key: clearChatKeyPending.value && !String(form.chat_llm.api_key || "").trim(),
      };
      if (form.chat_llm.mode === "custom") {
        Object.assign(payload.chat_llm, {
          base_url: String(form.chat_llm.base_url || "").trim(),
          model: String(form.chat_llm.model || "").trim(),
          fallback_models: (form.chat_llm.fallback_models || []).slice(0, 1),
          api_key: String(form.chat_llm.api_key || "").trim(),
        });
      }
    }
    if (Array.isArray(form.llm_accounts)) {
      payload.llm_accounts = form.llm_accounts.map((acc) => ({
        id: acc.id,
        name: String(acc.name || "").trim(),
        base_url: String(acc.base_url || "").trim(),
        api_key: String(acc.api_key || "").trim(),
        clear_api_key: Boolean(acc.clear_api_key) && !String(acc.api_key || "").trim(),
        models: Array.isArray(acc.models) ? acc.models.map((m) => String(m || "").trim()).filter(Boolean) : [],
        enabled: acc.enabled !== false,
      }));
    }

    const migration = await magicPanel.value?.confirmChange(payload.magic_runs_dir);
    if (migration === false) return;
    if (migration) payload.magic_plan_id = migration;
    const res = await axios.post("/api/settings", payload);
    restartRequired.value = Boolean(res.data.restart_required);
    if (res.data.cst_verification && !res.data.cst_verification.valid && form.cst_install_dir.trim()) {
      message.warning(`设置已保存，但 CST 路径未验证通过：${res.data.cst_verification.detail}`);
    } else {
      message.success(res.data.message || "设置已保存");
    }
    await fetchSettings();
    if (typeof window !== "undefined" && typeof CustomEvent === "function") {
      window.dispatchEvent(new CustomEvent("hpm-llm-settings-updated"));
    }
  } catch (err) {
    if (err.response?.data?.requires_confirm) {
      cstNeedsUnverifiedConfirm.value = true;
      cstCheckState.ok = false;
      cstCheckState.text = err.response.data.message || "CST 离线签名未通过，请确认后勾选信任再保存。";
    }
    message.error(`保存设置失败：${err.response?.data?.detail || err.response?.data?.message || err.message}`);
  } finally {
    saving.value = false;
  }
};

onMounted(() => {
  const page = settingsPage.value;
  sectionObserver = new ResizeObserver(syncSectionLayout);
  sectionObserver.observe(page);
  sectionObserver.observe(page.querySelector(".settings-container"));
  page.querySelectorAll(".settings-content > .settings-card").forEach(card => sectionObserver.observe(card));
  syncSection();
  fetchSettings().then(() => {
    if (settingsRoute.query.section === "magic") scrollToSection("sec-magic");
  });
  window.addEventListener("hpm-addons-changed", refreshAddons);
  window.addEventListener("hpm-workspace-changed", invalidateAccess);
});

onBeforeUnmount(() => {
  sectionObserver?.disconnect();
  scrollAnchor = null;
  window.removeEventListener("hpm-addons-changed", refreshAddons);
  window.removeEventListener("hpm-workspace-changed", invalidateAccess);
});
</script>

<style scoped>
.settings-page {
  height: calc(100vh - var(--app-header-height));
  overflow-y: auto;
  padding: 28px 36px 48px;
  box-sizing: border-box;
}

.settings-container {
  max-width: 1140px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.head-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.page-title {
  margin: 0;
  font-size: var(--fs-page);
  font-weight: 600;
  color: var(--text-primary);
  letter-spacing: -0.02em;
}

.page-subtitle {
  margin: 6px 0 0;
  font-size: var(--fs-body);
  color: var(--text-secondary);
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.notice-banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  border-radius: var(--radius-card);
  font-size: var(--fs-body);
}

.notice-banner.is-warn {
  background-color: rgba(180, 83, 9, 0.12);
  color: #b45309;
}

:global(.dark-mode) .notice-banner.is-warn {
  background-color: rgba(251, 191, 36, 0.14);
  color: #fbbf24;
}

.notice-icon {
  flex-shrink: 0;
}

.settings-layout {
  display: grid;
  grid-template-columns: 204px minmax(0, 1fr);
  gap: 24px;
  align-items: start;
}

.settings-nav {
  position: sticky;
  top: 0;
  display: flex;
  flex-direction: column;
  max-height: calc(100dvh - 112px);
  overflow-y: auto;
  scrollbar-width: thin;
  gap: 4px;
  padding: 10px;
  border-radius: var(--radius-card);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-card);
}

.sec-nav-btn {
  flex-shrink: 0;
  appearance: none;
  border: 0;
  background: transparent;
  display: flex;
  align-items: center;
  gap: 10px;
  height: 40px;
  padding: 0 12px;
  border-radius: var(--radius-control);
  color: var(--text-secondary);
  font-family: inherit;
  font-size: var(--fs-label);
  font-weight: 500;
  cursor: pointer;
  text-align: left;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out);
}

.sec-nav-btn:hover {
  background-color: var(--surface-subtle);
  color: var(--text-primary);
}

.sec-nav-btn.is-active {
  background-color: var(--pill-active-bg);
  color: var(--pill-active-text);
  font-weight: 600;
}

.settings-content {
  display: flex;
  flex-direction: column;
  gap: 20px;
  min-width: 0;
}

.settings-card {
  padding: var(--pad-card);
  border-radius: var(--radius-card);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-card);
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.card-title {
  margin: 0;
  font-size: var(--fs-title);
  font-weight: 600;
  color: var(--text-primary);
}

.card-desc {
  margin: 4px 0 0;
  font-size: var(--fs-caption);
  color: var(--text-secondary);
  line-height: 1.5;
}

.card-divider {
  height: 1px;
  background-color: var(--table-divider);
}

.field-block {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
}

.field-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.field-label {
  font-size: var(--fs-label);
  font-weight: 500;
  color: var(--text-primary);
}

.field-label code,
.field-hint code {
  font-family: var(--font-mono);
  font-size: 12.5px;
  padding: 1px 5px;
  border-radius: 5px;
  background-color: var(--surface-subtle);
}

.field-hint {
  font-size: var(--fs-caption);
  color: var(--text-muted);
  line-height: 1.5;
}

.inline-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.path-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.field-grid-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.chip-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.path-chip {
  appearance: none;
  border: 1px solid var(--border-default);
  background-color: var(--surface-subtle);
  color: var(--text-primary);
  border-radius: var(--radius-control);
  padding: 6px 10px;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  font-family: inherit;
  font-size: var(--fs-caption);
  max-width: 100%;
  transition: background-color var(--dur-fast) var(--ease-out);
}

.path-chip:hover {
  background-color: var(--surface-subtle-hover);
}

.chip-ver {
  font-weight: 600;
  white-space: nowrap;
}

.chip-path {
  font-family: var(--font-mono);
  color: var(--text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.status-note {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-caption);
  line-height: 1.5;
}

.status-note.is-ok {
  color: #157347;
}

:global(.dark-mode) .status-note.is-ok {
  color: #34d399;
}

.status-note.is-muted {
  color: var(--text-secondary);
}

.mono-meta {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text-muted);
  word-break: break-all;
}

.db-size-pill {
  font-size: var(--fs-caption);
  font-weight: 500;
  padding: 4px 10px;
  border-radius: var(--radius-pill);
  background-color: var(--surface-subtle);
  color: var(--text-secondary);
}

.readonly-paths-box {
  padding: 14px 16px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.import-preview-box {
  margin-top: 6px;
  padding: 12px 14px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.import-preview-summary {
  font-size: var(--fs-caption);
  color: var(--text-secondary);
  line-height: 1.55;
  flex: 1;
  min-width: 220px;
}

.import-preview-summary code {
  font-family: var(--font-mono);
  font-size: 12px;
}

.import-preview-actions {
  flex-shrink: 0;
}

.backup-warn-note {
  margin-top: 6px;
  color: #b45309;
  font-weight: 500;
}

:global(.dark-mode) .backup-warn-note {
  color: #fbbf24;
}

.unverified-confirm-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 12px;
  border-radius: var(--radius-control);
  background-color: rgba(180, 83, 9, 0.1);
}

.readonly-title {
  font-size: var(--fs-caption);
  font-weight: 600;
  color: var(--text-secondary);
}

.readonly-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 16px;
}

.ro-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.ro-item span {
  font-size: 12.5px;
  color: var(--text-muted);
}

.ro-item code {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.text-danger-btn {
  appearance: none;
  border: 0;
  background: transparent;
  padding: 0;
  font-family: inherit;
  font-size: var(--fs-caption);
  color: #c81e1e;
  cursor: pointer;
}

:global(.dark-mode) .text-danger-btn {
  color: #f87171;
}

.text-danger-btn:hover {
  text-decoration: underline;
}

.addon-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 16px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.addon-info {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  flex: 1;
}

.addon-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.addon-name {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.addon-desc {
  margin: 0;
  font-size: var(--fs-caption);
  color: var(--text-secondary);
  line-height: 1.55;
}

.addon-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 2px;
}

.mini-pill {
  font-size: 12.5px;
  padding: 2px 8px;
  border-radius: var(--radius-pill);
  background-color: var(--surface-card);
  color: var(--text-muted);
}

.mini-pill.is-ok {
  color: #157347;
  font-weight: 500;
}

:global(.dark-mode) .mini-pill.is-ok {
  color: #34d399;
}

.addon-control {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  padding-top: 2px;
}

.switch-label {
  font-size: var(--fs-caption);
  color: var(--text-secondary);
}

.toggle-list {
  display: flex;
  flex-direction: column;
}

.toggle-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 0;
  border-bottom: 1px solid var(--table-divider);
}

.toggle-item:first-child {
  padding-top: 0;
}

.toggle-item:last-child {
  padding-bottom: 0;
  border-bottom: 0;
}

.toggle-title {
  font-size: var(--fs-body);
  font-weight: 500;
  color: var(--text-primary);
}

.toggle-sub {
  margin-top: 2px;
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.theme-pills {
  display: inline-flex;
  gap: 8px;
  flex-shrink: 0;
}

.update-source-row {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid var(--table-divider);
}

.update-source-controls {
  display: flex;
  align-items: center;
  gap: 10px;
}

.mono-hint {
  margin-top: 6px;
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-muted);
  word-break: break-all;
}

.update-result-box {
  margin-top: 12px;
  padding: 12px 14px;
  border-radius: var(--radius-control);
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.update-result-box.is-has-update {
  border-left: 3px solid var(--accent-primary);
}

.update-result-box.is-err {
  border-left: 3px solid var(--accent-amber);
}

.update-result-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.update-result-title {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-primary);
}

.update-notes {
  margin: 8px 0 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--surface-card);
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: 13px;
  line-height: 1.55;
  white-space: pre-wrap;
  max-height: 160px;
  overflow-y: auto;
}

.update-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
}

.provider-quick-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
}

.quick-bar-label {
  font-size: 12.5px;
  color: var(--text-muted);
}

.account-empty {
  padding: 16px 18px;
  border-radius: var(--radius-control);
  background: var(--tray-bg);
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1.6;
}

.account-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.account-card {
  padding: 14px 16px;
  border-radius: var(--radius-control);
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  display: flex;
  flex-direction: column;
  gap: 12px;
  transition: opacity 0.16s ease;
}

.account-card.is-disabled {
  opacity: 0.62;
}

.account-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.account-head-left,
.account-head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.account-index {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-muted);
}

.account-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.modal-desc {
  margin: 0 0 12px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.modal-desc code {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--tray-bg);
  font-family: var(--font-mono);
  font-size: 12px;
}

.modal-footer-bar {
  margin-top: 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

@media (max-width: 900px) {
  .settings-page {
    padding: 20px 16px 36px;
  }

  .settings-layout {
    grid-template-columns: 1fr;
  }

  .settings-nav {
    position: static;
    flex-direction: row;
    overflow-x: auto;
  }

  .sec-nav-btn {
    white-space: nowrap;
  }

  .field-grid-2,
  .readonly-grid {
    grid-template-columns: 1fr;
  }
}
</style>
