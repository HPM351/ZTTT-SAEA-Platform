<template>
  <div class="data-center-container" @dragover.prevent @drop.prevent="acceptTranslationDrop" :class="isDarkMode ? 'dark-mode' : 'light-mode'">
<!-- ================= 模块 1: 左侧任务档案列表与分类过滤 (Sidebar) ================= -->
    <div class="sidebar">
      <div class="sider-header">
        <div class="archive-title-row">
          <n-h3 class="archive-title">
            <n-icon color="var(--accent-primary)"><Database /></n-icon> 任务归档
          </n-h3>
          <n-button size="small" secondary type="primary" style="margin-left: auto"
            @click="router.push({ name: 'CstOpt', query: { bo: 'online' } })" title="前往联合优化，选择工程和目标，导入已有结果">
            导入 CST
          </n-button>
          <n-button secondary circle size="small" :loading="taskListLoading" @click="fetchTasks" title="刷新任务列表">
            <template #icon><n-icon><RefreshCw /></n-icon></template>
          </n-button>
        </div>

        <div class="magic-library-link">
          <n-button block secondary type="primary" size="small" @click="openMagic()">
            <template #icon><n-icon><Activity /></n-icon></template>MAGIC 工作台
          </n-button>
          <n-button secondary size="small" @click="openMagic('', 'translate')" title="按 CST 工程原参数转译，核对后可选运行">
            <template #icon><n-icon><FileOutput /></n-icon></template>CST 转 MAGIC
          </n-button>
          <n-button secondary size="small" @click="openMagic('', 'import')">导入结果</n-button>
        </div>
        <div class="task-filter-rail" role="tablist" aria-label="归档类型筛选" :style="{ '--filters': TASK_FILTER_OPTIONS.length }">
          <span
            class="task-filter-slider"
            :style="taskFilterSliderStyle"
            aria-hidden="true"
          ></span>
          <button
            v-for="opt in TASK_FILTER_OPTIONS"
            :key="opt.value"
            type="button"
            role="tab"
            class="task-filter-pill"
            :class="{ 'is-active': taskFilter === opt.value }"
            :aria-selected="taskFilter === opt.value"
            @click="taskFilter = opt.value"
          >
            {{ opt.label }}
          </button>
        </div>
      </div>

      <div class="task-list-tray">
        <n-scrollbar class="task-scrollbar">
          <div class="task-card-list">
            <div
              v-for="task in filteredTasks"
              :key="task.id"
              class="task-card-item"
              :class="{ 'active-task': selectedTaskId === task.id }"
              role="button"
              tabindex="0"
              @click="selectTask(task)"
              @keydown.enter="selectTask(task)"
            >
              <div class="task-card-title" :title="task.name">{{ task.name }}</div>
              <div class="task-card-id" :title="task.id">{{ task.id }}</div>
              <div class="task-meta">
                <span class="task-time">{{ formatDate(task.created_at) }}</span>
              </div>
              <div class="task-actions">
                <n-tag :type="getStatusType(task.status)" size="tiny" :bordered="false" round>
                  {{ taskStatusLabels[task.status] || task.status }}
                </n-tag>
                <n-button
                  v-if="isExtendable(task)"
                  size="tiny"
                  type="info"
                  secondary
                  :bordered="false"
                  :disabled="!!resumingTaskId || !!extendingTaskId"
                  :loading="extendingTaskId === task.id"
                  @click.stop="extendTask(task)"
                >
                  <template #icon><n-icon :size="14"><PlusCircle /></n-icon></template>
                  追加 1{{ extendUnit(task) }}
                </n-button>
                <n-button
                  v-if="isResumable(task)"
                  size="tiny"
                  type="warning"
                  secondary
                  :bordered="false"
                  :disabled="!!resumingTaskId"
                  :loading="resumingTaskId === task.id"
                  @click.stop="resumeTask(task)"
                >
                  <template #icon><n-icon :size="14"><RotateCcw /></n-icon></template>
                  断点续跑
                </n-button>
              </div>
            </div>

            <div v-if="taskListError" class="task-list-empty" role="status">{{ taskListError }}</div>
            <div v-else-if="taskListLoading && !tasks.length" class="task-list-empty">正在读取任务归档…</div>
            <div v-else-if="filteredTasks.length === 0" class="task-list-empty">
              {{ taskFilter === 'dataset' ? '暂无数据集。点击「导入 CST」，配置变量和目标后预览工程中的已有结果。' : '暂无符合条件的归档任务' }}
            </div>
          </div>
        </n-scrollbar>
      </div>
    </div>

    <div class="main-content">
      <div v-if="selectedTask" class="detail-container">
<!-- ================= 模块 2: 任务明细头部与核心统计卡片 (Header & Stats) ================= -->
        <div class="detail-header">
          <div>
            <n-h1 style="margin: 0">{{ selectedTask.name }}</n-h1>
            <n-text v-if="!isLogArchive" depth="3" class="detail-path">项目路径: {{ selectedTask.cst_path }}</n-text>
          </div>
          <n-space>
            <n-button v-if="isDataset" type="primary"
              @click="router.push({ name: 'CstOpt', query: { dataset: selectedTask.id } })">
              带入 BO 配置
            </n-button>
            <n-button
              v-else-if="!isLogArchive"
              type="info"
              secondary
              @click="aiPanelVisible = !aiPanelVisible"
            >
              <template #icon
                ><n-icon><Sparkles /></n-icon
              ></template>
              AI 分析
            </n-button>
            <n-button
              v-if="!isLogArchive"
              type="primary"
              secondary
              :disabled="!individualData.length || !!exportingTaskId"
              :loading="exportingTaskId === selectedTask.id"
              :title="individualData.length ? '下载 Excel 工作簿' : '任务需要有已保存的样本才能导出'"
              @click="exportTaskFile(selectedTask.id)"
            >
              <template #icon
                ><n-icon><Download /></n-icon
              ></template>
              导出 Excel
            </n-button>
            <n-button
              v-if="selectedTask.status === 'completed' && !isLogArchive && isColdBoConfig(selectedTask.config_json)"
              secondary type="primary" :disabled="!individualData.length"
              title="从实测点生成输入，或在本机并行复核"
              @click="openMagic(selectedTask.id, 'new')">
              <template #icon><n-icon><Activity /></n-icon></template>MAGIC 复核
            </n-button>
            <n-button type="error" secondary :disabled="!canDeleteTask" @click="showDeleteDialog = true">
              <template #icon><n-icon><Trash2 /></n-icon></template>
              彻底删除
            </n-button>
          </n-space>
        </div>

        <n-modal
          :key="selectedTask.id"
          v-model:show="showDeleteDialog"
          preset="dialog"
          type="error"
          transform-origin="center"
          style="width: min(500px, calc(100vw - 32px))"
          :title="deleteTitle"
          :aria-label="deleteTitle"
          :closable="false"
          :mask-closable="!deleting"
          :close-on-esc="!deleting"
          :loading="deleting"
          negative-text="取消"
          positive-text="确认删除"
          :negative-button-props="{ size: 'medium', disabled: deleting }"
          :positive-button-props="{ size: 'medium' }"
          @positive-click="deleteTask(selectedTask.id)"
        >
          <template #icon><Trash2 /></template>
          <div class="archive-delete">
            <div class="archive-delete-target">
              <strong>{{ selectedTask.name || selectedTask.id }}</strong>
              <small v-if="selectedTask.name && selectedTask.name !== selectedTask.id">{{ selectedTask.id }}</small>
            </div>
            <template v-if="isDataset">
              <p>数据集和已保存的波形将永久删除，无法恢复。新任务将不能再复用这份数据。</p>
              <p>原始 CST 工程和结果目录会保留。</p>
            </template>
            <template v-else>
              <p>数据库中的迭代记录、样本、波形、断点、在线学习日志、大模型调用和关联的 AI 对话将永久删除，无法恢复。</p>
              <p>磁盘上的归档文件夹会保留。已完成的 MAGIC 记录会转为独立数据集。</p>
            </template>
            <small>删除后将尝试压缩数据库，并提示压缩结果。</small>
          </div>
        </n-modal>

        <n-alert v-if="isDataset" type="info" :bordered="false">
          同一工程的 BO 任务开启历史复用后会自动筛选兼容样本。「带入 BO 配置」仅载入变量、目标和算法设置，不会启动求解。
        </n-alert>
        <MagicRunStrip v-if="!isLogArchive && isColdBoConfig(selectedTask.config_json)"
          :task-id="selectedTask.id" :revision="reviewRevision"
          @open="id => openMagic(selectedTask.id, 'view', id)" />
        <MagicReviewPanel v-if="selectedTaskStats.magicReview" :key="selectedTaskStats.magicReview.run_id"
          :report="selectedTaskStats.magicReview" />

        <n-grid v-if="!isLogArchive" :x-gap="24" :y-gap="24" :cols="isSweepTask || isDataset || missingObjective(selectedTask?.config_json) ? 3 : 4" class="stats-grid">
          <n-gi>
            <n-card v-if="isDataset" size="small" title="原工程运行数" class="stat-card">
              <span class="stat-value">{{ selectedTask.config_json?.cstDataset?.total ?? '—' }}</span>
            </n-card>
            <n-card v-else size="small" title="最新记录代数" class="stat-card">
              <span class="stat-value">{{ selectedTaskStats.totalInds ? (selectedTaskStats.totalGens ?? "—") : "—" }}</span>
            </n-card>
          </n-gi>

          <n-gi v-if="!isSweepTask && !isDataset && !missingObjective(selectedTask?.config_json)">
            <n-card
              size="small"
              :title="championTitle"
              class="stat-card champion-card"
            >
              <div class="champion-content">
                <span
                  class="stat-value text-neon-white"
                  style="font-size: 22px"
                >
                  {{ formatScore(trueScore(selectedTaskStats.topScore, selectedTask?.config_json)) }}
                </span>
                <div v-if="Object.keys(selectedTaskStats.bestMetrics).length" class="best-metrics">
                  <span
                    v-for="(val, key) in selectedTaskStats.bestMetrics"
                    :key="key"
                    class="text-neon-green metric-chip"
                  >
                    {{ key }}:
                    {{
                      typeof val === "number" ? Number(val.toPrecision(8)) : val
                    }}
                  </span>
                </div>
              </div>
            </n-card>
          </n-gi>

          <n-gi>
            <n-card size="small" title="样本总数" class="stat-card">
              <span class="stat-value">{{ selectedTaskStats.totalInds ?? "—" }}</span>
            </n-card>
          </n-gi>
          <n-gi>
            <n-card size="small" title="数据库占用" class="stat-card">
              <span class="stat-value">{{ selectedTaskStats.storage == null ? "—" : selectedTaskStats.storage + " MB" }}</span>
            </n-card>
          </n-gi>
        </n-grid>
<!-- ================= 模块 3: 多维度数据视图切换 (数据表/JSON/微调监控) ================= -->
        <div class="data-tabs-card">
          <n-tabs
            ref="mainTabsRef"
            v-model:value="activeMainTab"
            type="segment"
            animated
            @update:value="handleMainTabChange"
            class="data-tabs"
          >
            <n-tab-pane v-if="!isLogArchive" name="data" tab="详细数据列表" display-directive="show">
              <div v-if="selectedTaskStats.error" class="table-hint-bar" role="status">{{ selectedTaskStats.error }}</div>
              <div v-else-if="!individualData.length" class="table-hint-bar">
                {{ selectedTaskStats.totalInds == null ? "正在读取任务样本…" : "这个任务还没有保存样本。" }}
              </div>
              <div v-else class="table-hint-bar">
                点击数据行或「详情 / 波形」可查看样本详情。已保存波形的样本可在详情中切换曲线。
              </div>
              <n-data-table
                :columns="columns"
                :data="individualData"
                :pagination="pagination"
                :bordered="false"
                :row-props="tableRowProps"
                class="archive-table"
              />
            </n-tab-pane>
            <n-tab-pane v-if="!isLogArchive" name="config" tab="原始配置快照 (JSON)">
              <div class="json-code-wrap">
                <div class="json-code">
                  <pre>{{ JSON.stringify(selectedTask.config_json, null, 2) }}</pre>
                </div>
              </div>
            </n-tab-pane>
            <n-tab-pane v-if="isNnTask" name="monitor" tab="神经网络微调监控" display-directive="show">
              <div v-if="nnLogNotice" class="table-hint-bar" role="status">{{ nnLogNotice }}</div>
              <div v-show="!nnLogNotice" ref="nnLogChartRef" class="nn-log-chart"></div>
            </n-tab-pane>
            <!-- 大模型调用：这个任务里大模型每次调用的输入和输出。正文按排版显示（回复、提示词是 markdown，
                 剖面图、点表、公式画出来，JSON 回复排成卡片）；先转义再排版，大模型写的网页代码一律当文字；
                 右上角能切回原文 -->
            <n-tab-pane v-if="!isLogArchive && llmCalls.length" name="llm" tab="大模型调用" display-directive="show">
              <div class="table-hint-bar">
                这个任务里大模型每次调用的输入和输出（开局设计、体检、名额建议、复盘），新的在前。点左边一条，右边看回复、推理过程和给它的提示词。
              </div>
              <div class="llm-layout">
                <div class="llm-list">
                  <button
                    v-for="call in llmCalls"
                    :key="call.id"
                    type="button"
                    class="llm-item"
                    :class="{ 'is-active': call.id === activeLlmCallId }"
                    @click="activeLlmCallId = call.id"
                  >
                    <b>{{ llmStageLabel(call) }}</b>
                    <span>{{ llmMetaText(call) }}</span>
                    <span class="llm-explain">{{ call.explanation || call.error || "" }}</span>
                  </button>
                </div>
                <div class="llm-body">
                  <template v-if="activeLlmCall">
                    <div class="llm-toolbar">
                      <div v-if="activeLlmCall.imported || activeLlmCall.fell_back" class="llm-tags">
                        <n-tag v-if="activeLlmCall.imported" size="small" :bordered="false">从任务归档导入的旧记录</n-tag>
                        <n-tag v-if="activeLlmCall.fell_back" size="small" type="warning" :bordered="false">自动切换到备用模型</n-tag>
                      </div>
                      <SegmentedToggle
                        v-model="llmView"
                        :options="llmViewOptions"
                        size="small"
                        aria-label="正文显示方式"
                      />
                    </div>
                    <div
                      v-if="activeLlmCall.explanation"
                      class="llm-note"
                      :class="{ 'is-clamped': !llmNoteOpen }"
                    >
                      <span>怎么被采用：{{ activeLlmCall.explanation }}</span>
                      <button
                        v-if="activeLlmCall.explanation.length > 90"
                        type="button"
                        class="llm-note-toggle"
                        @click="llmNoteOpen = !llmNoteOpen"
                      >
                        {{ llmNoteOpen ? "收起" : "展开全文" }}
                      </button>
                    </div>
                    <div v-if="activeLlmCall.error" class="llm-note is-error">这一条没有成功：{{ activeLlmCall.error }}</div>
                    <div v-for="part in llmParts" :key="part.title" class="llm-part">
                      <div class="llm-part-head">
                        <button
                          type="button"
                          class="llm-part-toggle"
                          :aria-expanded="isLlmPartOpen(part) ? 'true' : 'false'"
                          @click="toggleLlmPart(part.title)"
                        >
                          <NIcon :size="15" class="llm-caret" :class="{ 'is-open': isLlmPartOpen(part) }">
                            <ChevronRight />
                          </NIcon>
                          <span class="llm-part-title">{{ part.title }}</span>
                          <span class="llm-part-size">{{ llmSizeText(part.text) }}</span>
                        </button>
                        <button
                          v-if="isLlmPartOpen(part)"
                          type="button"
                          class="llm-copy"
                          @click="copyLlmText(part.text)"
                        >
                          复制
                        </button>
                      </div>
                      <template v-if="isLlmPartOpen(part)">
                        <LlmJsonCards
                          v-if="llmView === 'rich' && part.json"
                          :model="part.json"
                          :picked="activeLlmCall.meta?.picked_role"
                          :picked-params="activeLlmCall.meta?.item?.params"
                          :point-index="activeLlmCall.point_index"
                        />
                        <LlmDocument v-else-if="llmView === 'rich'" :text="part.text" :dark="isDarkMode" />
                        <div v-else class="json-code-wrap">
                          <div class="json-code">
                            <pre>{{ part.text }}</pre>
                          </div>
                        </div>
                      </template>
                    </div>
                    <div v-if="llmToolSteps.length" class="llm-part">
                      <div class="llm-part-head">
                        <span class="llm-part-toggle is-static">
                          <span class="llm-part-title">复盘时查过的资料</span>
                          <span class="llm-part-size">{{ llmToolSteps.filter((step) => step.kind === 'tool').length }} 次</span>
                        </span>
                      </div>
                      <ol class="llm-tools">
                        <li v-for="(step, idx) in llmToolSteps" :key="idx">
                          <template v-if="step.kind === 'tool'">
                            <button
                              type="button"
                              class="llm-tool-row"
                              :aria-expanded="openLlmTool === idx ? 'true' : 'false'"
                              @click="openLlmTool = openLlmTool === idx ? null : idx"
                            >
                              <NIcon :size="15" class="llm-caret" :class="{ 'is-open': openLlmTool === idx }">
                                <ChevronRight />
                              </NIcon>
                              <b>{{ step.label }}</b>
                              <span class="llm-tool-query">{{ step.query || JSON.stringify(step.args) }}</span>
                              <span class="llm-tool-size">{{ llmSizeText(step.result) }}</span>
                            </button>
                            <LlmDocument
                              v-if="openLlmTool === idx && llmView === 'rich'"
                              class="llm-tool-result"
                              :text="step.result"
                              :dark="isDarkMode"
                            />
                            <div v-else-if="openLlmTool === idx" class="json-code-wrap">
                              <div class="json-code">
                                <pre>{{ step.result }}</pre>
                              </div>
                            </div>
                          </template>
                          <p v-else class="llm-tool-said">{{ step.text }}</p>
                        </li>
                      </ol>
                    </div>
                    <div v-if="llmFactsCheck.length" class="llm-part">
                      <div class="llm-part-head">
                        <span class="llm-part-toggle is-static">
                          <span class="llm-part-title">对照事实清单核出来的</span>
                          <span class="llm-part-size">{{ llmFactsCheck.length }} 处</span>
                        </span>
                      </div>
                      <ul class="llm-facts">
                        <li v-for="(note, idx) in llmFactsCheck" :key="idx">
                          <span class="llm-fact-kind">{{ note.label }}</span>{{ note.text }}
                        </li>
                      </ul>
                    </div>
                    <span v-if="!llmParts.length && !llmToolSteps.length && !llmFactsCheck.length" class="llm-empty">这一条没有留下文字内容。</span>
                  </template>
                  <span v-else class="llm-empty">左边选一条记录</span>
                </div>
              </div>
            </n-tab-pane>
          </n-tabs>
        </div>
<!-- ================= 模块 4: 个体角色、策略影响与物理波形深度审查抽屉 ================= -->
        <n-drawer
          v-model:show="showWaveformModal"
          :width="780"
          placement="right"
          :class="['cyber-drawer', isDarkMode ? 'dark-mode' : 'light-mode']"
        >
          <n-drawer-content closable>
            <template #header>
              <div class="drawer-header-title">
                <n-icon size="22" color="var(--accent-success)"><Activity /></n-icon>
                <span v-if="isDataset">CST 数据集 · Run ID {{ currentViewingInd?.metrics_json?._bo?.run_id ?? '—' }}</span>
                <span v-else>
                  第 {{ currentViewingInd?.gen_index ?? "--" }} 步 · 个体 #{{ currentViewingInd?.ind_index ?? "--" }} 深度档案
                </span>
              </div>
            </template>

            <!-- 1. 点角色与定位总览 -->
            <n-card
              v-if="currentPointAnalysis"
              size="small"
              :title="isDataset ? '导入时的测量结果' : '点角色与优化定位'"
              class="drawer-section-card"
            >
              <div v-if="!isDataset" class="point-role-tags">
                <n-tag type="info" :bordered="false" round>
                  {{ currentPointAnalysis.phaseLabel }}
                </n-tag>
                <n-tag type="primary" :bordered="false" round>
                  {{ currentPointAnalysis.roleBadge }}
                </n-tag>
                <n-tag :type="currentPointAnalysis.statusType" :bordered="false" round>
                  {{ currentPointAnalysis.statusLabel }}
                </n-tag>
                <n-tag v-if="currentPointAnalysis.rankText !== '--'" type="default" :bordered="false" round>
                  排名 {{ currentPointAnalysis.rankText }}
                </n-tag>
                <n-tag v-if="currentPointAnalysis.seconds" type="default" :bordered="false" round>
                  耗时 {{ currentPointAnalysis.seconds }}
                </n-tag>
                <n-tag v-if="currentPointAnalysis.isTopChampion" type="success" :bordered="false" round>
                  本轮全局冠军
                </n-tag>
                <n-tag v-else-if="currentPointAnalysis.isNewBest" type="success" :bordered="false" round>
                  刷新历史最优
                </n-tag>
              </div>

              <div v-if="!isDataset" class="point-role-note">
                {{ currentPointAnalysis.roleNote }}
              </div>
              <div v-for="[label, value] in currentPointAnalysis.stepRows" :key="label" class="point-role-note">
                {{ label }} · {{ value }}
              </div>
              <div v-for="item in currentPointAnalysis.signals" :key="item.name" class="point-role-note">
                信号诊断 · {{ item.name }}：{{ item.head }}{{ item.note ? `（${item.note}）` : "" }}
              </div>
              <div v-for="item in currentPointAnalysis.models" :key="item.key ?? item.label" class="point-role-note">
                逐模型准入 · {{ item.label }}：{{ item.head }}{{ item.prediction ? ` · 预测 ${item.prediction.text}` : "" }}
              </div>

              <div v-if="currentPointAnalysis.errorText" class="point-error-box">
                异常记录：{{ currentPointAnalysis.errorText }}
              </div>

              <div v-if="currentPointAnalysis.measuredMetrics.length" class="point-metrics-tray">
                <div
                  v-for="item in currentPointAnalysis.measuredMetrics"
                  :key="item.name"
                  class="point-metric-pill"
                >
                  <span class="point-metric-name">{{ item.name }}</span>
                  <strong class="point-metric-val">{{ item.value }}</strong>
                </div>
                <div v-if="!isDataset && !isSweepTask && currentViewingInd?.score != null" class="point-metric-pill">
                  <span class="point-metric-name">{{ scoreTitle }}</span>
                  <strong class="point-metric-val is-score">{{ formatScore(trueScore(currentViewingInd.score, selectedTask?.config_json)) }}</strong>
                </div>
              </div>
            </n-card>

            <!-- 2. 本轮启用策略对本点的影响 -->
            <n-card
              v-if="!isDataset && currentPointAnalysis && currentPointAnalysis.strategyImpacts.length"
              size="small"
              title="本轮启用策略对该点的影响"
              class="drawer-section-card"
            >
              <div class="strategy-impact-tray">
                <div
                  v-for="item in currentPointAnalysis.strategyImpacts"
                  :key="item.key"
                  class="strategy-impact-card"
                  :class="`is-${item.level}`"
                >
                  <div class="strategy-impact-head">
                    <span class="strategy-impact-name">{{ item.name }}</span>
                    <n-tag
                      size="small"
                      round
                      :bordered="false"
                      :type="getImpactTagType(item.level)"
                    >
                      {{ item.tag }}
                    </n-tag>
                  </div>
                  <div class="strategy-impact-detail">{{ item.detail }}</div>
                </div>
              </div>
            </n-card>

            <!-- 3. 大模型本步建议 & GP 事后裁判（名额点时展示） -->
            <n-card
              v-if="currentPointAnalysis && (currentPointAnalysis.llmProposalRows.length || currentPointAnalysis.gpJudgeRows.length)"
              size="small"
              title="模型记录与选点依据"
              class="drawer-section-card"
            >
              <div v-if="currentPointAnalysis.llmProposalRows.length" class="detail-kv-tray">
                <div class="detail-kv-heading">大模型这一步给出的分析</div>
                <div
                  v-for="(row, idx) in currentPointAnalysis.llmProposalRows"
                  :key="`llm-${idx}`"
                  class="detail-kv-row"
                >
                  <span class="detail-kv-key">{{ row.label }}</span>
                  <span class="detail-kv-val">{{ row.value }}</span>
                </div>
              </div>

              <div
                v-if="currentPointAnalysis.gpJudgeRows.length"
                class="detail-kv-tray"
                :style="{ marginTop: currentPointAnalysis.llmProposalRows.length ? '12px' : '0' }"
              >
                <div class="detail-kv-heading">GP 训练样本与候选评估</div>
                <div
                  v-for="(row, idx) in currentPointAnalysis.gpJudgeRows"
                  :key="`gp-${idx}`"
                  class="detail-kv-row"
                >
                  <span class="detail-kv-key">{{ row.label }}</span>
                  <span class="detail-kv-val">{{ row.value }}</span>
                </div>
              </div>
            </n-card>

            <!-- 4. 各项约束实测值 -->
            <n-card
              v-if="currentPointAnalysis && currentPointAnalysis.constraintRows.length"
              size="small"
              title="各项约束实测值"
              class="drawer-section-card"
            >
              <div class="detail-kv-tray">
                <div
                  v-for="(row, idx) in currentPointAnalysis.constraintRows"
                  :key="`cons-${idx}`"
                  class="detail-kv-row"
                >
                  <span class="detail-kv-key">{{ row.label }}</span>
                  <span class="detail-kv-val tabular-nums">{{ row.value }}</span>
                </div>
              </div>
            </n-card>

            <!-- 5. 优化案例结构参数 -->
            <n-card
              size="small"
              :title="isDataset ? 'CST 运行参数' : '优化案例结构参数 (Params)'"
              class="drawer-section-card"
            >
              <div class="params-tray">
                <n-tag
                  v-for="(v, k) in currentViewingInd?.params_json"
                  :key="k"
                  type="info"
                  :bordered="false"
                  class="drawer-param-tag"
                >
                  {{ k }}:
                  <span class="drawer-param-val">{{ v }}</span>
                </n-tag>
              </div>
            </n-card>

            <!-- 6. 时频域联合分析波形 -->
            <n-card size="small" title="时频域联合分析" class="drawer-section-card">
              <n-tabs
                v-if="Object.keys(fetchedWaves).length > 0"
                v-model:value="activeWaveTab"
                type="segment"
                animated
                class="wave-tabs"
                @update:value="renderSelectedWave"
              >
                <n-tab-pane
                  v-for="key in Object.keys(fetchedWaves)"
                  :key="key"
                  :name="key"
                  :tab="key"
                ></n-tab-pane>
              </n-tabs>

              <div v-else class="wave-empty-tray">
                {{ waveformLoading ? "正在读取物理波形序列…" : waveformError || "该样本没有已保存的波形。" }}
              </div>

              <div
                ref="waveformChartRef"
                class="waveform-chart-box"
                v-show="Object.keys(fetchedWaves).length > 0"
              ></div>
            </n-card>

            <template #footer>
              <n-text depth="3" style="font-size: 13px">
                数据库 ID: {{ currentViewingInd?.id }}
                <template v-if="!isDataset"> | 策略元数据来自 individuals / tasks 表，波形来自 waveforms 表</template>
              </n-text>
            </template>
          </n-drawer-content>
        </n-drawer>
      </div>
<!-- ================= 模块 5: 空状态占位提示 (Empty Placeholder) ================= -->
      <div v-else class="empty-placeholder">
        <n-empty description="请在左侧选择一个任务以查阅历史数据">
          <template #icon
            ><n-icon><Database /></n-icon
          ></template>
        </n-empty>
        <MagicRunStrip :revision="reviewRevision" @open="id => openMagic('', 'view', id)" />
      </div>
    </div>
    <BoBaselineDialog ref="baselineDialog" :busy="!!resumingTaskId" @submit="resumeBaseline" />
    <MagicWorkbench v-if="workbench.show" v-model:show="workbench.show" :task-id="workbench.task"
      :run-id="workbench.run" :initial-page="workbench.page" :initial-drop="workbench.drop" @changed="reviewRevision++" />
    <AIPanel
      v-if="!isDataset"
      :visible="aiPanelVisible"
      :task-id="selectedTask?.id || ''"
      :context-label="selectedTask?.name || selectedTask?.id || ''"
      :show-floating-trigger="false"
      @open="aiPanelVisible = true"
      @close="aiPanelVisible = false"
    />
  </div>
</template>

<script setup>
import { NIcon, useMessage, NButton, NTag } from "naive-ui";
import { defineAsyncComponent, ref, onMounted, reactive, h, nextTick, onUnmounted, computed, inject, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  Database,
  RefreshCw,
  Download,
  Trash2,
  Activity,
  RotateCcw,
  PlusCircle,
  Sparkles,
  ChevronRight,
} from "lucide-vue-next";
import AIPanel from "../components/AIPanel.vue";
import BoBaselineDialog from "../components/BoBaselineDialog.vue";
import MagicRunStrip from "../components/magic/MagicRunStrip.vue";
import { onCstFileDropped } from "../utils/desktopBridge";
import { FileOutput } from "lucide-vue-next";
import MagicReviewPanel from "../components/MagicReviewPanel.vue";
import SegmentedToggle from "../components/SegmentedToggle.vue";
import LlmDocument from "../components/LlmDocument.vue";
import LlmJsonCards from "../components/LlmJsonCards.vue";
import axios from "axios";
import * as echarts from "echarts";
import { CHART_THEME } from "../chartTheme";
import { formatScore } from "../format";
import { analyzePoint, bestRankedPoint, BO_STATUS_META, boLabelDisplay } from "../utils/boPointAnalysis";
import { coldBoObjective, isColdBoConfig, missingObjective, scoreColumnTitle, trueScore } from "../utils/boScore";
import { waveformSeries } from "../utils/waveformSeries";
import { buildDocument, factsCheck, toolTrace } from "../utils/llmDocument";

const TASK_FILTER_OPTIONS = [
  { value: "all", label: "全部" },
  { value: "opt", label: "优化" },
  { value: "sweep", label: "扫参" },
  { value: "nn", label: "微调" },
  { value: "dataset", label: "数据集" },
];

const message = useMessage();
const reviewRevision = ref(0);
const MagicWorkbench = defineAsyncComponent(() => import("../components/magic/MagicWorkbench.vue"));
const workbench = reactive({ show: false, task: "", run: "", page: "view", drop: null });
watch(() => workbench.show, show => { if (!show) workbench.drop = null; });
function openMagic(task = "", page = "view", run = "", drop = null) {
  Object.assign(workbench, { show: true, task, page, run, drop });
}
function acceptTranslationDrop(event) {
  if (workbench.show) return;
  const files = event.dataTransfer?.files;
  if (!files?.length) return;
  if (files.length !== 1 || !/\.cst$/i.test(files[0].name)) {
    message.warning("请一次拖入一个 CST 工程文件");
    return;
  }
  openMagic("", "translate", "", files[0]);
}
let releaseCstDrop;
const route = useRoute();
const router = useRouter();
const isDarkMode = inject("globalTheme", ref(true));
const API_BASE = "/api";

const getChartTextColor = () => (isDarkMode.value ? "#a7adba" : "#4b5568");
const getChartGridColor = () =>
  isDarkMode.value ? "rgba(236, 238, 242, 0.08)" : "rgba(31, 36, 58, 0.08)";
const getTooltipStyle = () => ({
  backgroundColor: isDarkMode.value
    ? "rgba(25, 27, 32, 0.94)"
    : "rgba(255, 255, 255, 0.96)",
  borderColor: isDarkMode.value
    ? "rgba(236, 238, 242, 0.14)"
    : "rgba(31, 36, 58, 0.12)",
  borderWidth: 1,
  textStyle: { color: isDarkMode.value ? "#eceef2" : "#1a1c22", fontSize: 13 },
  extraCssText:
    "box-shadow: 0 12px 28px rgba(0, 0, 0, 0.22); border-radius: 10px;",
});

const pagination = ref({ pageSize: 15 });
const tasks = ref([]);
const taskListLoading = ref(true);
const taskListError = ref("");
const exportingTaskId = ref(null);
const taskFilter = ref("all");
const taskFilterSliderStyle = computed(() => {
  const idx = Math.max(
    0,
    TASK_FILTER_OPTIONS.findIndex((opt) => opt.value === taskFilter.value),
  );
  return {
    transform: `translate3d(${idx * 100}%, 0, 0)`,
  };
});
const selectedTaskId = ref(null);
const selectedTask = ref(null);
const showDeleteDialog = ref(false);
const deleting = ref(false);
const canDeleteTask = computed(() => selectedTask.value && !deleting.value &&
  !["running", "stopping"].includes(selectedTask.value.status));
// 已打开的确认框只对当时选中的归档有效。
watch(selectedTask, () => { showDeleteDialog.value = false; }, { flush: "sync" });
const aiPanelVisible = ref(false);
let consumedRouteTaskId = "";
let taskRequest;
let waveformRequest;
let taskListRequest;
let workspaceRequests = new AbortController();
const individualData = ref([]);
const selectedTaskStats = reactive({
  totalGens: null,
  topScore: null,
  bestMetrics: {},
  totalInds: null,
  storage: null,
  error: "",
});

const showWaveformModal = ref(false);
const waveformLoading = ref(false);
const waveformError = ref("");
const waveformChartRef = ref(null);
const currentViewingInd = ref(null);
let waveformChart = null;

const currentPointAnalysis = computed(() =>
  analyzePoint(currentViewingInd.value, selectedTask.value, individualData.value),
);

const getImpactTagType = (level) => {
  if (level === "primary") return "primary";
  if (level === "modified") return "warning";
  if (level === "active") return "info";
  return "default";
};

const fetchedWaves = ref({});
const activeWaveTab = ref("");
const activeMainTab = ref("data");
const mainTabsRef = ref(null);
// 页签个数变了，选中滑块要重新量一次：组件库只在切换页签、页签栏自身尺寸变化时量。“大模型调用”那个页签是
// 记录取回来之后才出现的（两个页签变三个、每个变窄，页签栏宽度没变），换任务时“神经网络微调监控”也会出现或消失。
// 对外的 syncBarPosition 管的是下划线式的指示条，分段页签的滑块要调它窗口变化时用的那个方法
const syncMainTabsCapsule = async () => {
  await nextTick();
  const tabs = mainTabsRef.value;
  if (typeof tabs?.handleSegmentResize === "function") tabs.handleSegmentResize();
  else window.dispatchEvent(new Event("resize"));
};
const handleMainTabChange = (val) => {
  activeMainTab.value = val;
  if (val === "monitor") {
    nextTick(() => {
      setTimeout(() => {
        if (nnLogChart) nnLogChart.resize();
      }, 350);
    });
  }
};
const isSweepTask = computed(() => selectedTask.value?.id?.startsWith("sweep_") || false);
const isNnTask = computed(() => selectedTask.value?.id?.startsWith("nn_") || false);
const isLogArchive = computed(() => selectedTask.value?.status === "archived_logs");
const isDataset = computed(() => selectedTask.value?.status === "imported");
const deleteTitle = computed(() => isDataset.value ? "彻底删除此数据集？" : "彻底删除此任务？");
// “得分”是什么按算法叫（utils/boScore.js）：混合 BO 没有综合分，可行点记的是主目标的值（最小化目标是相反数），
// 单点详情和冠军卡里写主目标的名字、显示真实值；别的算法是综合得分
const scoreTitle = computed(() => scoreColumnTitle(selectedTask.value?.config_json));
const championTitle = computed(() => {
  const config = selectedTask.value?.config_json;
  const objective = isColdBoConfig(config) ? coldBoObjective(config) : null;
  return objective
    ? `历史冠军（${objective.name} ${objective.mode === "minimize" ? "最低" : "最高"}）`
    : "历史冠军 (Top Score)";
});
const columns = ref([]);

const tableRowProps = (row) => ({
  style: "cursor: pointer;",
  onClick: () => fetchAndShowWaveform(row),
});

const filteredTasks = computed(() => {
  if (taskFilter.value === "all") return tasks.value;
  if (taskFilter.value === "sweep") return tasks.value.filter((t) => t.id.startsWith("sweep_"));
  if (taskFilter.value === "opt") return tasks.value.filter((t) => t.id.startsWith("sim_"));
  if (taskFilter.value === "nn") return tasks.value.filter((t) => t.id.startsWith("nn_"));
  if (taskFilter.value === "dataset") return tasks.value.filter((t) => t.status === "imported");
  return tasks.value;
});
const nnLogChartRef = ref(null);
const nnLogNotice = ref("");
let nnLogChart = null;
const fetchAndRenderNnLogs = async (taskId, signal) => {
  nnLogNotice.value = "正在读取微调日志…";
  try {
    const res = await axios.get(`${API_BASE}/tasks/${taskId}/nn_logs`, { signal });
    if (signal.aborted) return;
    if (!res.data || res.data.length === 0) {
      nnLogNotice.value = "这个任务没有保存微调日志。";
      if (nnLogChart) {
        nnLogChart.dispose();
        nnLogChart = null;
      }
      return;
    }
    if (res.data && res.data.length > 0) {
      nnLogNotice.value = "";
      nextTick(() => {
        if (signal.aborted || !nnLogChartRef.value) return;
        if (nnLogChart) nnLogChart.dispose();
        nnLogChart = echarts.init(nnLogChartRef.value, CHART_THEME);

        const gens = res.data.map((d) => `G${d.gen_index}`);
        const losses = res.data.map((d) => d.loss);
        const errors = res.data.map((d) => d.error);
        const tc = getChartTextColor();
        const gc = getChartGridColor();

        nnLogChart.setOption({
          tooltip: { trigger: "axis", ...getTooltipStyle() },
          legend: { data: ["反向传播 Loss", "预测误差 (vs CST)"], textStyle: { color: tc } },
          grid: { left: "5%", right: "5%", bottom: "10%", top: "15%", containLabel: true },
          xAxis: { type: "category", data: gens, axisLabel: { color: tc } },
          yAxis: [
            {
              type: "value",
              name: "Loss",
              position: "left",
              splitLine: { lineStyle: { color: gc } },
              axisLabel: { color: "#f59e0b" },
              nameTextStyle: { color: "#f59e0b" },
            },
            {
              type: "value",
              name: "Error",
              position: "right",
              splitLine: { show: false },
              axisLabel: { color: "#ef4444" },
              nameTextStyle: { color: "#ef4444" },
            },
          ],
          series: [
            {
              name: "反向传播 Loss",
              type: "line",
              smooth: true,
              itemStyle: { color: "#f59e0b" },
              lineStyle: { width: 3 },
              areaStyle: { color: "rgba(245, 158, 11, 0.1)" },
              data: losses,
            },
            {
              name: "预测误差 (vs CST)",
              type: "line",
              smooth: true,
              yAxisIndex: 1,
              itemStyle: { color: "#ef4444" },
              lineStyle: { width: 3 },
              data: errors,
            },
          ],
        });
      });
    }
  } catch (e) {
    if (!signal.aborted) nnLogNotice.value = e.response?.status === 404
      ? "这个任务没有保存微调日志。"
      : "读取微调日志失败，请重新选择任务后重试。";
  }
};

const fetchAndShowWaveform = async (row) => {
  waveformRequest?.abort();
  waveformRequest = new AbortController();
  const { signal } = waveformRequest;
  currentViewingInd.value = row;
  waveformError.value = "";
  fetchedWaves.value = {};
  activeWaveTab.value = "";
  showWaveformModal.value = true;

  if (waveformChart != null) {
    waveformChart.dispose();
    waveformChart = null;
  }

  if (row.has_waveform === false) {
    waveformLoading.value = false;
    return;
  }

  waveformLoading.value = true;
  try {
    const res = await axios.get(`${API_BASE}/individuals/${row.id}/waveform`, { signal });

    if (!signal.aborted && res.data.status !== "success") throw new Error("读取波形失败");
    if (!signal.aborted) {
      fetchedWaves.value = res.data.waveforms || {};
      const availableKeys = Object.keys(fetchedWaves.value);
      if (availableKeys.length > 0) activeWaveTab.value = availableKeys[0];

      nextTick(() => {
        if (!signal.aborted && waveformChartRef.value && availableKeys.length > 0) {
          if (waveformChart != null) waveformChart.dispose();
          waveformChart = echarts.init(waveformChartRef.value, CHART_THEME);
          renderSelectedWave(activeWaveTab.value);
        }
      });
    }
  } catch (e) {
    if (!signal.aborted) {
      if (e.response?.status !== 404) waveformError.value = "读取波形失败，请关闭窗口后重试。";
      fetchedWaves.value = {};
    }
  } finally {
    if (!signal.aborted) waveformLoading.value = false;
  }
};

const renderSelectedWave = (type) => {
  if (!waveformChart || !fetchedWaves.value[type]) return;

  const data = fetchedWaves.value[type];

  // 扫参的键为原名，优化任务通常附加 _curve。优先使用归档时保存的提取方式。
  const cfg = selectedTask.value?.config_json;
  const targets = cfg?.online?.targetsList ?? cfg?.targetsList ?? [];
  const name = type.replace(/_curve$/i, "");
  const target = targets.find(t => t.name === type) ?? targets.find(t => t.name === name);
  const { x, y, xName, yName } = waveformSeries(data, target, type);
  const tc = getChartTextColor();
  const gc = getChartGridColor();

  waveformChart.clear();
  waveformChart.setOption(
    {
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        ...getTooltipStyle(),
      },
      grid: {
        left: "8%",
        right: "5%",
        bottom: "12%",
        top: "15%",
        containLabel: true,
      },
      dataZoom: [{ type: "inside" }],
      xAxis: {
        type: "value",
        scale: true,
        name: xName,
        nameLocation: "middle",
        nameGap: 25,
        nameTextStyle: { color: tc },
        axisLabel: { color: tc },
      },
      yAxis: {
        type: "value",
        name: yName,
        nameTextStyle: { color: tc },
        axisLabel: { color: tc },
        splitLine: { lineStyle: { type: "dashed", color: gc } },
        scale: true,
      },
      series: [
        {
          type: "line",
          data: x.map((v, i) => [v, y[i]]),
          smooth: false,
          showSymbol: false,
          lineStyle: { width: 2.5, color: "#22a87a" },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: "rgba(34, 168, 122, 0.32)" },
              { offset: 1, color: "rgba(34, 168, 122, 0.0)" },
            ]),
          },
        },
      ],
    },
    true,
  );
};

watch(isDarkMode, () => {
  const tc = getChartTextColor();
  const gc = getChartGridColor();
  const tooltip = getTooltipStyle();
  if (waveformChart) {
    waveformChart.setOption({
      tooltip,
      xAxis: { nameTextStyle: { color: tc }, axisLabel: { color: tc } },
      yAxis: {
        nameTextStyle: { color: tc },
        axisLabel: { color: tc },
        splitLine: { lineStyle: { type: "dashed", color: gc } },
      },
    });
  }
  if (nnLogChart) {
    nnLogChart.setOption({
      tooltip,
      legend: { textStyle: { color: tc } },
      xAxis: { axisLabel: { color: tc } },
      yAxis: [{ splitLine: { lineStyle: { color: gc } } }, { splitLine: { show: false } }],
    });
  }
});

const isResumable = (task) => !!task.has_checkpoint && !["running", "stopping", "completed", "imported"].includes(task.status);
// 跑完的任务留的是完成快照（has_checkpoint 仍然只指可续跑的断点），能不能追加看后端给的 can_extend
const isExtendable = (task) => !!task.can_extend && task.status === "completed";
const extendUnit = (task) => (task?.extend_unit === "代" ? "代" : "点");
const resumingTaskId = ref(null);
const extendingTaskId = ref(null);
// 归档页只加一档（1 个单位）；要指定数量到检查台左栏选任务后加
const extendTask = async (task) => {
  if (!isExtendable(task) || extendingTaskId.value) return;
  const { signal } = workspaceRequests;
  extendingTaskId.value = task.id;
  try {
    const res = await axios.post(`${API_BASE}/extend_optimization/${encodeURIComponent(task.id)}`,
      { extra: 1 }, { signal });
    if (signal.aborted) return;
    if (res.data?.status !== "success") throw new Error(res.data?.message || "后台未确认追加");
    message.success(res.data.message || `已追加 1 ${extendUnit(task)}`);
    await fetchTasks();
  } catch (e) {
    if (signal.aborted) return;
    const body = e.response?.data;
    message.error(`追加失败：${(typeof body === "string" ? body : body?.message || body?.detail) || e.message}`);
  } finally {
    if (!signal.aborted) extendingTaskId.value = null;
  }
};

const baselineDialog = ref(null);
const resumeBaseline = (id, paths) => {
  const task = tasks.value.find(item => item.id === id);
  if (!task || !isResumable(task)) {
    baselineDialog.value?.fail("任务状态已变化，请刷新列表后重试。");
    return;
  }
  return resumeTask(task, paths);
};
const resumeTask = async (task, paths = null) => {
  if (!isResumable(task) || resumingTaskId.value) return;
  const { signal } = workspaceRequests;
  resumingTaskId.value = task.id;
  try {
    const id = encodeURIComponent(task.id);
    if (paths === null && task.id.startsWith("sim_")) {
      const { data } = await axios.get(`${API_BASE}/bo/baseline_review/${id}`, { signal });
      if (signal.aborted) return;
      if (data?.baseline_review) {
        baselineDialog.value?.open(task.id, data.baseline_review);
        return;
      }
    }
    const res = await axios.post(`${API_BASE}/resume_optimization/${id}`, paths === null ? null : { paths }, { signal });
    if (signal.aborted) return;
    if (res.data?.status !== "success") throw new Error(res.data?.message || "后台未确认恢复");
    if (paths !== null) baselineDialog.value?.close();
    message.success(res.data.message || `[${task.name}] 已恢复运行`);
    await fetchTasks();
  } catch (e) {
    if (signal.aborted) return;
    const body = e.response?.data;
    const reason = (typeof body === "string" ? body : body?.message || body?.detail) || e.message;
    if (paths !== null) baselineDialog.value?.fail(reason);
    else message.error(`恢复失败：${reason}`);
  } finally {
    if (!signal.aborted) resumingTaskId.value = null;
  }
};

const fetchTasks = async () => {
  taskListRequest?.abort();
  taskListRequest = new AbortController();
  const { signal } = taskListRequest;
  taskListLoading.value = true;
  taskListError.value = "";
  try {
    const res = await axios.get(`${API_BASE}/tasks`, { signal });
    if (signal.aborted) return;
    const rows = Array.isArray(res.data) ? res.data : res.data?.tasks;
    if (!Array.isArray(rows)) throw new Error("任务列表格式异常");
    tasks.value = rows;
    const requestedId = String(route.query.taskId || "").trim();
    if (requestedId && requestedId !== consumedRouteTaskId) {
      const target = tasks.value.find((task) => String(task.id) === requestedId);
      if (target) {
        consumedRouteTaskId = requestedId;
        if (taskFilter.value !== "all") {
          taskFilter.value = "all";
        }
        await selectTask(target);
        nextTick(() => {
          document
            .querySelector(".task-card-item.active-task")
            ?.scrollIntoView({ block: "nearest" });
        });
        return;
      }
    }
    if (selectedTaskId.value) {
      const latest = tasks.value.find((task) => task.id === selectedTaskId.value);
      if (latest) await selectTask(latest, true);
      else selectTask(null);
    }
  } catch (e) {
    if (!signal.aborted) taskListError.value = tasks.value.length
      ? "任务列表更新失败，当前显示上次读取的归档。"
      : "读取任务列表失败，请点击刷新重试。";
  } finally {
    if (!signal.aborted) taskListLoading.value = false;
  }
};

// ====== 大模型调用：这个任务里大模型每次调用的输入和输出 ======
// 后端 12-09 起每次调用入库（/api/llm_calls），更早的从任务归档导入。目录不带正文，选中哪条取哪条。
// 环节的名字同联合优化页“任务记录”的叫法；review_agent 是带工具的收尾复盘
const LLM_STAGE_LABELS = {
  warm_start: "开局设计",
  precheck: "开跑前体检",
  quota: "搜索中的名额建议",
  review: "收尾复盘",
  review_agent: "收尾复盘",
  law_binding: "规律绑定",
  candidates: "搜索建议（旧版）",
  candidates_kb: "搜索建议（带知识库，旧版）",
};
const llmCalls = ref([]);
const activeLlmCallId = ref(null);
const activeLlmCall = ref(null);
const llmCallCache = new Map();
const llmStageLabel = (call) => LLM_STAGE_LABELS[call.tag] || call.tag || "调用";
const llmTime = (ts) => {
  const ms = typeof ts === "number" ? (ts < 1e12 ? ts * 1000 : ts) : Date.parse(ts);
  return Number.isFinite(ms) ? new Date(ms).toLocaleString("zh-CN", { hour12: false }) : "";
};
const llmMetaText = (call) => [
  llmTime(call.ts),
  call.point_index != null ? `落在第 ${call.point_index} 点` : "",
  call.model,
  Number.isFinite(call.latency_s) ? `${call.latency_s.toFixed(0)} 秒` : "",
  call.tokens ? `${call.tokens} token` : "",
].filter(Boolean).join(" · ");
// 回复是 JSON 的（开局设计、名额建议）排一下版再给人看，别的照原样
const readableText = (text) => {
  if (text == null || text === "") return "";
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch (e) {
    return String(text);
  }
};
const llmParts = computed(() => {
  const call = activeLlmCall.value;
  if (!call) return [];
  // 回复是 JSON 的排成卡片；其余正文切块（markdown、剖面图、点表）
  return [
    { title: "回复", text: readableText(call.response), structured: true },
    { title: "推理过程", text: call.reasoning || "" },
    { title: "给它的提示词", text: call.prompt || "" },
    { title: "给它的系统提示词", text: call.system || "" },
  ]
    .filter((part) => part.text)
    .map((part) => ({ ...part, ...buildDocument(part.structured ? call.response : part.text, { structured: part.structured }) }));
});
// 排版（markdown、图、表、卡片）/ 原文（照存下来的文字）
const llmView = ref("rich");
const llmViewOptions = [
  { label: "排版", value: "rich" },
  { label: "原文", value: "plain" },
];
// 推理过程动辄几万字，默认收起；收起状态在换记录之后保留
const collapsedLlmParts = ref(new Set(["推理过程"]));
const isLlmPartOpen = (part) => !collapsedLlmParts.value.has(part.title);
const toggleLlmPart = (title) => {
  const next = new Set(collapsedLlmParts.value);
  if (next.has(title)) next.delete(title);
  else next.add(title);
  collapsedLlmParts.value = next;
};
const llmSizeText = (text) => `${String(text ?? "").length.toLocaleString("en-US")} 字`;
// 带工具的复盘查过什么、查到了什么（报告里的数字和公式能对着看）
const llmToolSteps = computed(() => toolTrace(activeLlmCall.value?.meta));
// 复盘对着事实清单核出来的条目（engine/review_facts.check）：对不上的和不带证据的说法
const llmFactsCheck = computed(() => factsCheck(activeLlmCall.value?.meta));
const openLlmTool = ref(null);
// “怎么被采用”有的有五六百字，默认只露三行，不把正文顶到下面去
const llmNoteOpen = ref(false);
watch(activeLlmCallId, () => {
  openLlmTool.value = null;
  llmNoteOpen.value = false;
});
const copyLlmText = async (text) => {
  try {
    await navigator.clipboard.writeText(text);
    message.success("已复制");
  } catch (e) {
    message.error("复制没有成功");
  }
};
const fetchLlmCalls = async (taskId, signal) => {
  try {
    const res = await axios.get(`${API_BASE}/llm_calls/${encodeURIComponent(taskId)}`, { signal });
    if (signal.aborted) return;
    llmCalls.value = res.data?.calls || [];
    syncMainTabsCapsule();
    // 默认停在最新的一条（目录新的在前）
    activeLlmCallId.value = llmCalls.value[0]?.id ?? null;
  } catch (e) {
    if (signal.aborted || e?.code === "ERR_CANCELED") return;
    message.error("大模型调用记录读取失败");
  }
};
// 选中的那条：正文单独取一次，取过的不再取。换了任务就换一份缓存
watch(activeLlmCallId, async (id) => {
  activeLlmCall.value = llmCallCache.get(id) || null;
  if (!id) return;
  const taskId = selectedTaskId.value;
  const { signal } = taskRequest;
  try {
    const res = await axios.get(`${API_BASE}/llm_calls/${encodeURIComponent(taskId)}/${id}`, { signal });
    if (signal.aborted || selectedTaskId.value !== taskId || activeLlmCallId.value !== id) return;
    llmCallCache.set(id, res.data);
    activeLlmCall.value = res.data;
  } catch (e) {
    if (!signal.aborted) message.error("这一条记录的正文没有读到");
  }
});

// 样本表里“得分”那一列：混合 BO 写主目标的名字和真实值（最小化目标在库里是相反数），排序也按显示出来的数；
// 别的算法是综合得分
const scoreColumn = (config) => {
  const shown = (row) => trueScore(row.score, config);
  return {
    title: scoreColumnTitle(config),
    key: "score",
    width: 100,
    render: (row) => (row.score == null ? "--" : formatScore(shown(row))),
    sorter: (row1, row2) => (shown(row1) ?? -1e12) - (shown(row2) ?? -1e12),
  };
};

const selectTask = async (task, refresh = false) => {
  taskRequest?.abort();
  waveformRequest?.abort();
  selectedTaskId.value = task?.id ?? null;
  selectedTask.value = task;
  if (!refresh) activeMainTab.value = isLogArchive.value ? "monitor" : "data";
  individualData.value = [];
  columns.value = [];
  llmCalls.value = [];
  activeLlmCallId.value = null;
  activeLlmCall.value = null;
  llmCallCache.clear();
  Object.assign(selectedTaskStats, {
    magicReview: null,
    totalGens: null,
    topScore: null,
    bestMetrics: {},
    totalInds: null,
    storage: null,
    error: "",
  });
  currentViewingInd.value = null;
  fetchedWaves.value = {};
  showWaveformModal.value = false;
  waveformChart?.dispose();
  waveformChart = null;
  nnLogChart?.dispose();
  nnLogChart = null;
  syncMainTabsCapsule();
  if (!task) return;
  taskRequest = new AbortController();
  const { signal } = taskRequest;
  if (isNnTask.value) fetchAndRenderNnLogs(task.id, signal);
  if (isLogArchive.value) return;
  const imported = task.status === "imported";
  if (imported) aiPanelVisible.value = false;
  else fetchLlmCalls(task.id, signal);
  try {
    const res = await axios.get(`${API_BASE}/tasks/${task.id}/individuals`, { signal });
    if (signal.aborted) return;
    const inds = Array.isArray(res.data) ? res.data : res.data?.individuals;
    if (!Array.isArray(inds)) throw new Error("样本列表格式异常");
    individualData.value = inds;
    selectedTaskStats.magicReview = res.data?.magic_review ?? null;

    if (res.data.stats) {
      selectedTaskStats.totalGens = res.data.stats.totalGens;
      selectedTaskStats.totalInds = res.data.stats.totalInds;
      selectedTaskStats.storage = res.data.stats.storage;
    } else {
      selectedTaskStats.totalInds = inds.length;
    }

    const baseCols = [
      imported
        ? { title: "Run ID", key: "run_id", width: 82,
          render: row => row.metrics_json?._bo?.run_id ?? "—",
          sorter: (a, b) => (a.metrics_json?._bo?.run_id ?? -1) - (b.metrics_json?._bo?.run_id ?? -1) }
        : { title: "代数", key: "gen_index", width: 72, sorter: "default" },
      {
        title: "追踪标识",
        key: "id",
        width: 96,
        render: (row) => {
          const safeId = String(row.id || "--");
          const displayId = safeId.length > 8 ? safeId.substring(0, 8) : safeId;
          return h(
            NTag,
            { size: "small", type: "default", bordered: false, class: "archive-id-tag" },
            { default: () => displayId },
          );
        },
      },
      {
        title: "优化参数 (Params)",
        key: "params_json",
        width: 220,
        render(row) {
          if (!row.params_json)
            return h("span", { style: "color: var(--text-muted)" }, "--");
          const cfgParams = selectedTask.value?.config_json?.paramsList;
          const optNames = cfgParams
            ? new Set(cfgParams.filter((p) => (isSweepTask.value ? p.isSweep : p.opt)).map((p) => p.name))
            : null;
          const entries = optNames
            ? Object.entries(row.params_json).filter(([k]) => optNames.has(k))
            : Object.entries(row.params_json);
          if (entries.length === 0)
            return h("span", { style: "color: var(--text-muted)" }, "--");
          return h(
            "div",
            { style: "display: flex; gap: 4px; flex-wrap: wrap;" },
            entries.map(([k, v]) =>
              h(
                NTag,
                { size: "small", type: "info", bordered: false, class: "archive-param-tag" },
                { default: () => `${k}: ${v}` },
              ),
            ),
          );
        },
      },
    ];
    if (task.id.startsWith("sweep_")) {
      baseCols[0] = { title: "组号", key: "ind_index", width: 72, sorter: "default" };
      baseCols.push({ title: "所需读数完整", key: "is_valid", width: 112,
        render: row => row.is_valid === true ? "是" : "否" });
    } else if (!imported) baseCols.push(scoreColumn(task?.config_json));

    let dynamicCols = [];
    if (inds.length > 0) {
      const metricKeys = new Set(inds.flatMap((i) => Object.keys(i.metrics_json || {})));
      const targets = new Set((task.config_json?.targetsList || []).map(t => t.name));
      const visibleMetric = k => k !== "_bo" && !k.endsWith("_signal")
        && (targets.has(k) || !/_(fluc_abs|fluc_rel|side_ratio)$/.test(k))
        && !inds.some(i => i.metrics_json?.[k] != null && typeof i.metrics_json[k] === "object");
      const displayKeys = [...metricKeys].filter(visibleMetric);
      if (metricKeys.has("_bo")) {
        baseCols.push({
          title: imported ? "导入时状态" : "点角色 / 状态",
          key: "bo_status",
          width: 170,
          render: (row) => {
            const bo = row.metrics_json?._bo;
            if (!bo) return "--";
            const st = BO_STATUS_META[bo.status] || { label: bo.status || "未知", type: "default" };
            return h(
              "div",
              { style: "display: flex; align-items: center; gap: 6px; flex-wrap: wrap;" },
              [
                imported ? null : h("span", { style: "font-weight: 500;" }, boLabelDisplay(bo.label) || bo.phase || "--"),
                h(
                  NTag,
                  { size: "tiny", type: st.type, bordered: false, round: true },
                  { default: () => st.label },
                ),
              ],
            );
          },
        });
      }
      dynamicCols = displayKeys.map((k) => ({
        title: k,
        key: `metrics_json.${k}`,
        className: "archive-metric",
        width: 88,
        render: (row) => {
          const val = row.metrics_json?.[k];
          return val != null && Number.isFinite(Number(val))
            ? String(Number(Number(val).toPrecision(8)))
            : "--";
        },
        sorter: (a, b) => (Number(a.metrics_json?.[k]) || 0) - (Number(b.metrics_json?.[k]) || 0),
      }));

      const bestInd = task.id.startsWith("sweep_") || missingObjective(task.config_json) ? null : bestRankedPoint(inds);
      selectedTaskStats.topScore = bestInd?.score ?? null;
      selectedTaskStats.bestMetrics = Object.fromEntries(
        Object.entries(bestInd?.metrics_json || {}).filter(
          ([key]) => visibleMetric(key),
        ),
      );
    } else {
      selectedTaskStats.topScore = null;
      selectedTaskStats.bestMetrics = {};
    }

    const actionCol = {
      title: "操作",
      key: "actions",
      width: 102,
      fixed: "right",
      render(row) {
        return h(
          NButton,
          {
            size: "small",
            type: "primary",
            secondary: true,
            onClick: (e) => {
              e.stopPropagation();
              fetchAndShowWaveform(row);
            },
          },
          { default: () => "详情 / 波形" },
        );
      },
    };

    columns.value = [...baseCols, ...dynamicCols, actionCol];
  } catch (e) {
    if (!signal.aborted) selectedTaskStats.error = "读取任务样本失败，请重新选择任务后重试。";
  }
};

onUnmounted(() => {
  releaseCstDrop?.();
  window.removeEventListener("hpm-workspace-changed", onWorkspaceChanged);
  workspaceRequests.abort();
  taskListRequest?.abort();
  taskRequest?.abort();
  waveformRequest?.abort();
  if (waveformChart) {
    waveformChart.dispose();
    waveformChart = null;
  }
  if (nnLogChart) {
    nnLogChart.dispose();
    nnLogChart = null;
  }
});

const deleteTask = async (id) => {
  if (!showDeleteDialog.value || !canDeleteTask.value || id !== selectedTaskId.value) return false;
  deleting.value = true;
  const { signal } = workspaceRequests;
  try {
    const { data } = await axios.delete(`${API_BASE}/tasks/${encodeURIComponent(id)}`, { signal });
    if (signal.aborted) return;
    if (data?.status !== "success") throw new Error(data?.message || "后台未确认删除");
    if (data.compacted === false) message.warning(data.message || "归档记录已删除，数据库文件暂未压缩。");
    else message.success(data.message || "任务已永久删除");
    if (selectedTaskId.value === id) selectTask(null);
    fetchTasks();
  } catch (e) {
    if (signal.aborted) return;
    const detail =
      e.response?.data?.detail ||
      e.response?.data?.message ||
      e.message;
    message.error(`删除失败: ${detail}`);
    return false;
  } finally {
    deleting.value = false;
  }
};

const exportTaskFile = async (id, format = "excel") => {
  if (exportingTaskId.value) return;
  const { signal } = workspaceRequests;
  const magic = format === "magic";
  exportingTaskId.value = magic ? "magic/" + id : id;
  try {
    const endpoint = magic ? "magic-input" : "export";
    const response = await fetch(`${API_BASE}/tasks/${encodeURIComponent(id)}/${endpoint}`, { signal });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `服务器返回 HTTP ${response.status}`);
    }
    if (magic && !response.headers.get("content-type")?.includes("application/zip")) {
      throw new Error("未收到 MAGIC 输入包，请确认后端版本");
    }
    const blob = await response.blob();
    if (signal.aborted) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = magic ? `MAGIC_${id}.zip` : `SAEA_Task_${id}.xlsx`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    if (magic) message.success("已生成 MAGIC 输入包。请先查看核对单和截面图，未启动仿真。");
  } catch (error) {
    if (!signal.aborted) message.error(`导出失败：${error.message}`);
  } finally {
    if (!signal.aborted) exportingTaskId.value = null;
  }
};

const getStatusType = (s) =>
  s === "completed" ? "success" : s === "error" ? "error" : "info";
const taskStatusLabels = {
  imported: "CST 数据集",
  running: "运行中", stopping: "正在停止", completed: "已完成", stopped: "已停止", error: "异常中断", archived_logs: "仅存日志",
};
const formatDate = (d) => (d ? new Date(d).toLocaleString() : "—");

watch(
  () => route.query.taskId,
  async (nextId) => {
    const requestedId = String(nextId || "").trim();
    if (!requestedId) {
      consumedRouteTaskId = "";
      return;
    }
    if (requestedId === consumedRouteTaskId) return;
    const target = tasks.value.find((task) => String(task.id) === requestedId);
    if (!target) return;
    consumedRouteTaskId = requestedId;
    if (taskFilter.value !== "all") {
      taskFilter.value = "all";
    }
    await selectTask(target);
    nextTick(() => {
      document
        .querySelector(".task-card-item.active-task")
        ?.scrollIntoView({ block: "nearest" });
    });
  },
);

const onWorkspaceChanged = () => {
  workspaceRequests.abort();
  baselineDialog.value?.close();
  workspaceRequests = new AbortController();
  exportingTaskId.value = resumingTaskId.value = null;
  aiPanelVisible.value = false;
  tasks.value = [];
  selectTask(null);
  // 路由更新是异步的，刷新列表时也不能拿旧 URL 里的编号选中新库任务。
  consumedRouteTaskId = String(route.query.taskId || "").trim();
  if (consumedRouteTaskId) router.replace({ query: { ...route.query, taskId: undefined }, hash: route.hash });
  return fetchTasks();
};

onMounted(() => {
  releaseCstDrop = onCstFileDropped(path => {
    if (!workbench.show) openMagic("", "translate", "", path);
  });
  if (route.query.magic) openMagic(String(route.query.source || ""),
    ["new","import","translate"].includes(route.query.magic) ? route.query.magic : "view",
    /^[a-f0-9]{32}$/.test(route.query.magic) ? route.query.magic : "");
  window.addEventListener("hpm-workspace-changed", onWorkspaceChanged);
  fetchTasks();
});
</script>

<style scoped>
.magic-library-link { display:grid; grid-template-columns: minmax(0,1.4fr) minmax(0,1fr); gap:8px; margin:12px 0; }
.magic-library-link > :first-child { grid-column:1/-1; }
/* ==========================================================================
   DataCenter — Aligned with CstOpt Three-Layer Neumorphic System
   (Card -> Recessed Tray -> Raised Control)
   ========================================================================== */
.data-center-container {
  display: flex;
  gap: var(--gap-card);
  height: calc(100vh - var(--app-header-height));
  padding: var(--pad-page-y) 24px;
  box-sizing: border-box;
  overflow: hidden;
  background-color: var(--bg-page);
  color: var(--text-primary);
}

.sidebar {
  flex: 0 0 344px;
  min-width: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-sizing: border-box;
  border: none;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  background-image: var(--card-sheen);
  box-shadow: var(--shadow-card);
}

.sider-header {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 20px 20px 16px;
  border-bottom: 1px solid var(--table-divider);
}

.archive-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
}

.archive-title {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
  margin: 0;
  font-size: var(--fs-page);
  font-weight: 600;
  line-height: 1.2;
  color: var(--text-primary);
}

/* 滑块与筛选项共用列数。 */
.task-filter-rail {
  position: relative;
  display: grid;
  grid-template-columns: repeat(var(--filters), minmax(0, 1fr));
  padding: 4px;
  border: 1px solid transparent;
  border-radius: 12px;
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.task-filter-slider {
  position: absolute;
  top: 4px;
  bottom: 4px;
  left: 4px;
  width: calc((100% - 8px) / var(--filters));
  border-radius: 8px;
  background-color: var(--pill-active-bg);
  box-shadow: var(--ctl-lift);
  pointer-events: none;
  z-index: 0;
  transition: transform 240ms var(--ease-out);
}

.task-filter-pill {
  position: relative;
  z-index: 1;
  appearance: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 32px;
  padding: 0 4px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 13px;
  font-weight: 500;
  line-height: 1;
  text-align: center;
  white-space: nowrap;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition:
    color var(--dur-fast) var(--ease-out),
    transform 140ms var(--ease-out);
}

.task-filter-pill:active {
  transform: scale(0.96);
}

@media (hover: hover) {
  .task-filter-pill:hover:not(.is-active) {
    color: var(--text-primary);
  }
}

.task-filter-pill.is-active {
  color: var(--pill-active-text);
  font-weight: 600;
}

.task-filter-pill:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

/* 左侧任务列表：外凹槽 + 内凸起卡片，对齐 CstOpt 任务记录抽屉 */
.task-list-tray {
  flex: 1;
  min-height: 0;
  margin: 12px 14px 14px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.task-scrollbar {
  flex: 1;
  min-height: 0;
}

.task-card-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
}

.task-card-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 12px 14px;
  border-radius: var(--radius-control);
  background-color: var(--ctl-bg);
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--ctl-ring);
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    box-shadow var(--dur-fast) var(--ease-out),
    transform var(--dur-fast) var(--ease-out);
}

@media (hover: hover) {
  .task-card-item:hover {
    box-shadow: var(--ctl-lift);
    transform: translateY(-1px);
  }
}

.task-card-item:active {
  transform: scale(0.985);
  box-shadow: var(--ctl-pressed);
}

.task-card-item.active-task {
  background-color: var(--accent-primary-soft);
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--accent-primary);
}

.task-card-title {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-card-id {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-meta {
  margin-top: 2px;
}

.task-time {
  font-size: 12px;
  color: var(--text-secondary);
}

.task-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
}

.task-list-empty {
  padding: 32px 12px;
  text-align: center;
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

/* Main content */
.main-content {
  flex: 1;
  min-width: 0;
  height: 100%;
  padding: 0 4px 18px 0;
  overflow-x: hidden;
  overflow-y: auto;
  background: transparent;
}

.detail-container {
  min-width: 0;
}

.detail-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 20px;
  margin-bottom: 18px;
}

.detail-header > div:first-child {
  min-width: 0;
}

.detail-header :deep(.n-h1) {
  overflow: hidden;
  font-size: clamp(24px, 2.2vw, 32px);
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--text-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.detail-path {
  display: block;
  max-width: min(62vw, 820px);
  margin-top: 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}

.stats-grid {
  margin: var(--gap-card) 0;
}

.stats-grid > :deep(div) {
  display: flex;
  min-width: 0;
}

.stat-card {
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 136px;
  overflow: hidden;
  border: none !important;
  border-radius: var(--radius-card) !important;
  background-color: var(--surface-card) !important;
  background-image: var(--card-sheen);
  box-shadow: var(--shadow-card) !important;
  text-align: center;
}

.stat-card :deep(.n-card-header) {
  padding: 16px 16px 6px;
  border-bottom: 0;
  background: transparent !important;
}

.stat-card :deep(.n-card-header__main) {
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
}

.stat-card :deep(.n-card__content) {
  display: flex;
  flex: 1;
  align-items: center;
  justify-content: center;
  min-width: 0;
  padding: 6px 16px 16px;
}

.stat-value {
  font-size: clamp(24px, 2.2vw, 32px);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
  color: var(--text-primary);
}

.text-neon-white {
  color: var(--text-primary);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.text-neon-green {
  color: var(--accent-success);
  font-variant-numeric: tabular-nums;
}

.champion-content {
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-width: 0;
  line-height: 1.3;
}

.best-metrics {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 4px 10px;
  width: 100%;
  max-height: 52px;
  margin-top: 8px;
  padding: 5px 10px;
  border-radius: var(--radius-chip);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  overflow-y: auto;
  font-family: var(--font-mono);
}

.metric-chip {
  max-width: 100%;
  overflow: hidden;
  font-size: 12px;
  line-height: 1.35;
  text-align: center;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 数据标签页卡片：对齐联合优化的新拟态轨道与圆角 */
.data-tabs-card {
  overflow: hidden;
  border: none;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  background-image: var(--card-sheen);
  box-shadow: var(--shadow-card);
}

.data-tabs :deep(.n-tabs-nav) {
  padding: 16px 20px 10px;
  background: transparent;
}

.data-tabs :deep(.n-tabs-rail) {
  max-width: 460px;
  padding: 4px !important;
  border-radius: 12px !important;
  background-color: var(--tray-bg) !important;
  box-shadow: var(--tray-shadow);
}

.data-tabs :deep(.n-tabs-tab) {
  justify-content: center;
  height: 36px;
  font-weight: 500;
  border-radius: 8px !important;
  border: none !important;
}

/* 选中的页签：浅色下用全局的镜片滑块（带切边，文字深色），这里只补字重和投影；
   深色下保持原样，页签自己画倒置胶囊 */
.data-tabs :deep(.n-tabs-tab.n-tabs-tab--active) {
  font-weight: 600;
  box-shadow: var(--ctl-lift) !important;
}

.dark-mode .data-tabs :deep(.n-tabs-tab.n-tabs-tab--active) {
  background-color: var(--pill-active-bg) !important;
  color: var(--pill-active-text) !important;
}

.detail-container :deep(.n-tabs-pane-wrapper) {
  overflow: visible !important;
}

.detail-container :deep(.n-tab-pane) {
  padding-bottom: 12px;
}

.table-hint-bar {
  margin: 0 20px 12px;
  padding: 8px 14px;
  border-radius: var(--radius-chip);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  font-size: 13px;
  color: var(--text-secondary);
}

.archive-delete {
  display: grid;
  gap: 12px;
  max-height: max(100px, calc(100vh - 180px));
  overflow-y: auto;
  overflow-wrap: anywhere;
  line-height: 1.65;
}
.archive-delete-target {
  padding: 10px 14px;
  background: var(--tray-bg);
  border-radius: var(--radius-chip);
}
.archive-delete p { margin: 0; }
.archive-delete small { display: block; color: var(--text-secondary); font-size: 13px; }
.archive-delete-target small { font-family: var(--font-mono); }

.archive-table {
  padding: 0 16px 12px;
  box-sizing: border-box;
}

.data-tabs :deep(.n-data-table),
.data-tabs :deep(.n-data-table-base-table),
.data-tabs :deep(.n-data-table-table) {
  background: transparent !important;
}

/* 固定列与普通列共用不透明底色，横向滚动时遮住经过其下方的文字。 */
.data-tabs :deep(.n-data-table-th) {
  border-bottom: 1px solid var(--table-divider) !important;
  background: linear-gradient(var(--tray-bg), var(--tray-bg)), var(--surface-card) !important;
  color: var(--text-secondary) !important;
}

.data-tabs :deep(.n-data-table-td) {
  border-bottom: 1px solid var(--table-divider) !important;
  background: var(--surface-card) !important;
  transition: background-color var(--dur-fast) var(--ease-out);
}

.data-tabs :deep(.n-data-table-tr:hover .n-data-table-td) {
  background-color: var(--surface-subtle) !important;
}

.data-tabs :deep(.n-data-table-tr:last-child .n-data-table-td) {
  border-bottom-color: transparent !important;
}
.data-tabs :deep(.n-data-table-td.archive-metric) {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.data-tabs :deep(.archive-id-tag) {
  font-family: var(--font-mono);
  font-weight: 600;
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.data-tabs :deep(.archive-param-tag) {
  max-width: 100%;
  color: var(--accent-primary);
  background-color: var(--accent-primary-soft);
}

.data-tabs :deep(.archive-param-tag .n-tag__content) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.json-code-wrap {
  padding: 4px 20px 16px;
}

.json-code {
  padding: 16px 20px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  font-family: var(--font-mono);
  font-size: 13px;
  color: var(--text-primary);
  overflow-x: auto;
}

.json-code pre {
  margin: 0;
}

.nn-log-chart {
  height: 400px;
  width: 100%;
  padding: 16px;
  box-sizing: border-box;
}

/* 大模型调用：左边目录、右边正文，各滚各的（同联合优化页的任务记录）；正文按排版显示，右上角能切回原文
   （原文照“原始配置快照”的代码块显示） */
.llm-layout {
  display: grid;
  grid-template-columns: minmax(220px, 320px) minmax(0, 1fr);
  gap: 4px 12px;
  height: clamp(440px, 72vh, 820px);
  padding: 0 12px 12px 4px;
}

.llm-list {
  overflow: auto;
  padding-right: 8px;
  border-right: 1px solid var(--table-divider);
}

.llm-item {
  display: block;
  width: 100%;
  padding: 8px 10px;
  border: 0;
  border-radius: var(--radius-chip);
  background: transparent;
  text-align: left;
  cursor: pointer;
  color: var(--text-primary);
  font: inherit;
}

.llm-item:hover,
.llm-item.is-active {
  background-color: var(--surface-subtle);
}

.llm-item b {
  display: block;
  font-size: var(--fs-label);
  font-weight: 600;
}

.llm-item span {
  display: block;
  font-size: var(--fs-caption);
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.llm-body {
  overflow: auto;
  min-width: 0;
  padding-right: 4px;
}

.llm-tags {
  display: flex;
  gap: 8px;
  margin-bottom: 8px;
}

.llm-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-height: 28px;
  margin-bottom: 8px;
}

.llm-toolbar .llm-tags {
  margin-bottom: 0;
}

.llm-note {
  margin-bottom: 8px;
  font-size: var(--fs-label);
  color: var(--text-secondary);
}

.llm-note.is-error {
  color: var(--accent-danger);
}

.llm-note.is-clamped > span {
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.llm-note-toggle {
  margin-left: 6px;
  padding: 0 4px;
  border: 0;
  background: transparent;
  color: var(--accent-primary);
  font: inherit;
  cursor: pointer;
}

.llm-part {
  margin-bottom: 4px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--table-divider);
}

.llm-part:last-child {
  border-bottom: 0;
}

.llm-part-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 8px 0 6px;
}

.llm-part-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  padding: 3px 8px 3px 2px;
  border: 0;
  border-radius: var(--radius-chip);
  background: transparent;
  color: var(--text-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.llm-part-toggle:hover {
  background: var(--surface-subtle);
}

.llm-part-toggle.is-static,
.llm-part-toggle.is-static:hover {
  cursor: default;
  background: transparent;
}

.llm-caret {
  flex: none;
  color: var(--text-muted);
  transition: transform var(--dur-fast) var(--ease-out);
}

.llm-caret.is-open {
  transform: rotate(90deg);
}

.llm-part-title {
  font-weight: 600;
}

.llm-part-size {
  font-size: var(--fs-caption);
  color: var(--text-muted);
  white-space: nowrap;
}

.llm-copy {
  margin-left: auto;
  padding: 1px 8px;
  border: 0;
  border-radius: var(--radius-chip);
  background: transparent;
  color: var(--text-secondary);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}

.llm-copy:hover {
  color: var(--text-primary);
  background: var(--surface-subtle-hover);
}

/* 复盘时查过的资料：一条一次查询，点开看查到的内容 */
.llm-facts {
  margin: 0;
  padding: 0 0 0 2px;
  list-style: none;
}

.llm-facts li {
  padding: 4px 0;
  border-top: 1px solid var(--surface-subtle-hover);
  font-size: 13px;
  line-height: 1.6;
}

.llm-facts li:first-child {
  border-top: 0;
}

.llm-fact-kind {
  display: inline-block;
  margin-right: 6px;
  padding: 0 6px;
  border-radius: var(--radius-chip);
  background: var(--surface-subtle-hover);
  font-size: 12px;
  white-space: nowrap;
}

.llm-tools {
  margin: 0;
  padding: 0;
  list-style: none;
}

.llm-tool-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 5px 8px 5px 2px;
  border: 0;
  border-radius: var(--radius-chip);
  background: transparent;
  color: var(--text-primary);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.llm-tool-row:hover {
  background: var(--surface-subtle);
}

.llm-tool-row b {
  flex: none;
  font-weight: 600;
}

.llm-tool-query {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-secondary);
}

.llm-tool-size {
  flex: none;
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.llm-tool-said {
  margin: 6px 0 6px 23px;
  font-size: 13px;
  color: var(--text-secondary);
}

.llm-tool-result {
  margin: 2px 0 10px 8px;
  padding: 10px 14px;
  border-left: 2px solid var(--table-divider);
}

.llm-body .json-code-wrap {
  padding: 0 0 8px;
}

.llm-empty {
  display: block;
  padding: 16px 20px;
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.empty-placeholder {
  height: 100%;
  overflow: auto;
  flex-direction: column;
  gap: 30px;
  min-height: 320px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  background-image: var(--card-sheen);
  box-shadow: var(--shadow-card);
}

/* Drawer interior styling */
.drawer-header-title {
  display: flex;
  align-items: center;
  gap: 10px;
  font-weight: 600;
}

.drawer-section-card {
  margin-bottom: 16px;
}

.drawer-section-card:last-child {
  margin-bottom: 0;
}

.point-role-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.point-role-note {
  font-size: var(--fs-body);
  line-height: 1.6;
  color: var(--text-secondary);
}

.point-error-box {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: var(--radius-chip);
  background-color: var(--accent-danger-soft);
  color: var(--accent-danger);
  font-size: 13px;
  line-height: 1.5;
}

.point-metrics-tray {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 12px;
  padding: 12px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.point-metric-pill {
  flex: 1 1 120px;
  min-width: 110px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 12px;
  border-radius: var(--radius-chip);
  background-color: var(--ctl-bg);
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--ctl-ring);
}

.point-metric-name {
  font-size: 12px;
  color: var(--text-secondary);
}

.point-metric-val {
  font-family: var(--font-mono);
  font-size: 16px;
  font-weight: 700;
  color: var(--text-primary);
}

.point-metric-val.is-score {
  color: var(--accent-primary);
}

/* 策略影响矩阵：外凹槽 + 内凸起卡片 */
.strategy-impact-tray {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.strategy-impact-card {
  padding: 11px 14px;
  border-radius: var(--radius-chip);
  background-color: var(--ctl-bg);
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--ctl-ring);
  border-left: 3px solid transparent;
}

.strategy-impact-card.is-primary {
  border-left-color: var(--accent-primary);
}

.strategy-impact-card.is-modified {
  border-left-color: var(--accent-amber);
}

.strategy-impact-card.is-active {
  border-left-color: var(--accent-cyan);
}

.strategy-impact-card.is-idle {
  opacity: 0.78;
}

.strategy-impact-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 6px;
}

.strategy-impact-name {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-primary);
}

.strategy-impact-detail {
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.detail-kv-tray {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.detail-kv-heading {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  margin-bottom: 2px;
}

.detail-kv-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
  padding-top: 6px;
  border-top: 1px solid var(--table-divider);
  font-size: 13px;
}

.detail-kv-row:first-of-type {
  padding-top: 0;
  border-top: 0;
}

.detail-kv-key {
  flex: 0 0 auto;
  color: var(--text-secondary);
}

.detail-kv-val {
  flex: 1 1 auto;
  min-width: 0;
  text-align: right;
  color: var(--text-primary);
  word-break: break-word;
  white-space: pre-wrap;
}

.params-tray {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 12px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.drawer-param-tag {
  font-family: var(--font-mono);
}

.drawer-param-val {
  font-weight: 700;
  margin-left: 4px;
}

.wave-tabs :deep(.n-tabs-rail) {
  padding: 4px !important;
  border-radius: 10px !important;
  background-color: var(--tray-bg) !important;
  box-shadow: var(--tray-shadow);
}

.wave-tabs :deep(.n-tabs-tab.n-tabs-tab--active) {
  box-shadow: var(--ctl-lift) !important;
  font-weight: 600;
}

.wave-empty-tray {
  padding: 36px 16px;
  text-align: center;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  color: var(--text-muted);
  font-size: 13px;
}

.waveform-chart-box {
  height: 360px;
  width: 100%;
  margin-top: 14px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  padding: 8px;
  box-sizing: border-box;
}

@media (max-width: 1100px) {
  .data-center-container {
    gap: 14px;
    padding: 16px;
  }

  .sidebar {
    flex-basis: 300px;
  }

  .detail-header {
    flex-direction: column;
    gap: 12px;
  }
}
</style>
<style>
.cyber-drawer.n-drawer {
  background-color: var(--bg-base) !important;
  background-image: var(--bg-canvas) !important;
  box-shadow: var(--shadow-overlay) !important;
}

.cyber-drawer .n-drawer-content {
  background: transparent !important;
}

.cyber-drawer .n-drawer-header {
  border-bottom: 1px solid var(--table-divider) !important;
  background-color: var(--surface-card) !important;
}

.cyber-drawer .n-card {
  background-color: var(--surface-card) !important;
  background-image: var(--card-sheen);
  border: none !important;
  border-radius: var(--radius-card) !important;
  box-shadow: var(--shadow-card) !important;
}
</style>
