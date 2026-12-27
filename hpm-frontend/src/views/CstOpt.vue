<template>
  <div class="cst-container" :class="isDarkMode ? 'dark-mode' : 'light-mode'">
    <div class="sidebar">
      <div class="sidebar-header">
        <n-space align="center">
          <h2 style="margin: 0">
            联合仿真配置
          </h2>
        </n-space>
        <n-space align="center">
          <n-tag
            :type="isRunning ? (pauseState === 'none' ? 'primary' : 'warning') : 'default'"
            round
            :bordered="false"
            size="large"
          >
            {{ !isRunning ? "系统空闲" : pauseState === "paused" ? "引擎已暂停" : controlLabels[pauseState] || "引擎运转中" }}
          </n-tag>
        </n-space>
      </div>

      <n-scrollbar style="max-height: calc(100vh - 180px); padding-right: 16px">
        <n-form label-placement="top" :show-feedback="false">
<!-- ================= 模块 1: 项目与任务配置 (历史记录/路径解析) ================= -->
          <n-card class="modern-card project-task-card" size="small">
            <template #header>
              <span class="card-title card-title-inline">
                <n-icon size="16"><FolderOpen /></n-icon>
                <span>项目与任务</span>
              </span>
            </template>
            <!-- 字段组：字段名在上、输入框在下。字段组之间隔开，字段名只跟着自己下面的框 -->
            <div class="field-group">
              <div class="field-head">
                <span class="field-label">快速回顾历史优化</span>
                <!-- 选中一个停在半路的任务后出现：按那个任务当时的配置从断点接着算 -->
                <n-button
                  v-if="resumableTask"
                  size="tiny"
                  type="primary"
                  secondary
                  class="resume-btn"
                  :loading="isResuming"
                  :disabled="isRunning || isLoadingHistory || displayedTaskId !== config.selectedHistoryTask"
                  @click="requestResume"
                >从断点续跑</n-button>
                <!-- 选中一个跑完的任务后出现：按它当时的配置再加几个点（几代），只在原来那条线上续算 -->
                <div v-if="extendableTask" class="extend-row">
                  <n-input-number
                    v-model:value="extendCount"
                    size="tiny"
                    :min="1"
                    :max="1000"
                    :step="1"
                    class="extend-count"
                    :disabled="isRunning || isResuming || isExtending"
                  />
                  <n-button
                    size="tiny"
                    type="info"
                    secondary
                    class="resume-btn"
                    :loading="isExtending"
                    :disabled="isRunning || isResuming || isExtending"
                    @click="extendOptimization"
                  >{{ extendActionLabel }}</n-button>
                </div>
              </div>
              <n-select
                v-model:value="config.selectedHistoryTask"
                :disabled="isRunning || isResuming || isExtending || prechecking"
                :options="historyTaskOptions"
                placeholder="选择一个历史任务..."
                clearable
                @update:value="loadHistoricalTask"
              />
              <span v-if="resumableTask" class="field-hint">
                这个任务没有跑完，续跑按它当时的配置从断点接着算。
              </span>
              <span v-else-if="extendableTask" class="field-hint">
                {{ extendHint }}
              </span>
              <span class="field-hint" v-if="(resumableTask || extendableTask) && savedTaskSummary && displayedTaskId === config.selectedHistoryTask">
                续跑与追加沿用归档配置，当前编辑不参与。{{ savedTaskSummary }}
              </span>
            </div>

            <!-- 路径和任务名各带一个“从历史记录带入”的入口，放在字段名那一行的右端，不单独占一个输入框 -->
            <div class="field-group">
              <div class="field-head">
                <span class="field-label">CST 项目路径</span>
                <n-select
                  v-model:value="config.selectedHistoryPath"
                  :disabled="isRunning || isResuming || isExtending || prechecking"
                  :options="historyPathOptions"
                  placeholder="从历史记录选择"
                  size="small"
                  class="field-shortcut"
                  @update:value="syncPath"
                />
              </div>
              <n-input-group>
                <n-input
                  v-model:value="config.cstPath"
                  :disabled="isRunning || isResuming || isExtending || prechecking"
                  placeholder="请输入完整 .cst 路径"
                  clearable
                  @blur="syncPath(config.cstPath)"
                />
                <n-button type="primary" secondary :disabled="isRunning || isResuming || isExtending || prechecking" @click="triggerFileInput">
                  <template #icon><n-icon><FolderOpen /></n-icon></template>
                  本地浏览
                </n-button>
              </n-input-group>
              <span class="field-hint" v-if="projectLoading">正在读取该工程的配置…</span>
              <span class="field-hint" v-else-if="!config.paramsList.length">请从本工程导入变量，并核对基准值、目标路径和单位。</span>
              <span class="field-hint" v-else-if="!isRunning">切换工程会载入对应配置，请先保存本次修改。</span>
            </div>

            <div class="field-group">
              <span class="field-label">当前优化任务名称</span>
              <n-input
                v-model:value="config.taskName"
                :disabled="draftBusy"
                placeholder="例如: Run_001"
                clearable
              />
            </div>
          </n-card>
<!-- ================= 模块 2: 变量空间管理 (参数提取/极值设定/固定调节) ================= -->
          <div class="bo-shortcuts" v-if="!isRunning">
            <n-button type="primary" secondary :disabled="draftBusy" @click="openBo">
              {{ isColdBo ? '配置混合 BO' : '切换到混合 BO' }}
            </n-button>
            <n-button :disabled="draftBusy" @click="openDraft">导入 BO 配置</n-button>
          </div>
          <span v-if="isRunning" class="field-hint">运行中仅可查看本次已受理的配置。</span>
          <div class="config-launch-stack">
            <template v-if="!isColdBo || boMode !== 'simple' || isRunning">
            <button
              type="button"
              class="config-launch-card"
              @click="openConfigWorkspace('variables')"
            >
              <span class="config-launch-index">01</span>
              <span class="config-launch-copy">
                <b>变量管理</b>
                <span>
                  {{ config.paramsList.length }} 个变量 ·
                  {{ config.paramsList.filter((item) => item.opt).length }} 个参与优化
                </span>
              </span>
              <span class="config-launch-action">配置 →</span>
            </button>

            <button
              type="button"
              class="config-launch-card algorithm-launch-card"
              @click="openConfigWorkspace('algorithm')"
            >
              <span class="config-launch-index">02</span>
              <span class="config-launch-copy">
                <b>算法与超参数</b>
                <span>{{ config.algo.type }} · {{ isColdBo ? `${config.algo.nGen} 次逐点选点` : `${config.algo.nPop} × ${config.algo.nGen}` }}</span>
              </span>
              <span class="config-launch-action">配置 →</span>
            </button>

            <button
              type="button"
              class="config-launch-card target-launch-card"
              @click="openConfigWorkspace('targets')"
            >
              <span class="config-launch-index">03</span>
              <span class="config-launch-copy">
                <b>演化寻优目标</b>
                <span>{{ config.targetsList.length }} 个目标 · {{ config.env.stableTime == null ? "待填写起振时间" : "统计起点 " + config.env.stableTime }}</span>
              </span>
              <span class="config-launch-action">配置 →</span>
            </button>
            </template>
            <button v-else type="button" class="config-launch-card" @click="openBo">
              <span class="config-launch-index"><n-icon :size="17"><FileText /></n-icon></span>
              <span class="config-launch-copy"><b>简易模式 · {{ config.paramsList.filter(p=>p.opt).length }} 个可调参数</b>
                <span>{{ plan.needed || (plan.maxCalls == null ? '请确认总仿真次数上限' : '总仿真次数上限 ' + plan.maxCalls + ' 次 · ' + config.targetsList.length + ' 项指标') }}</span>
              </span>
              <span class="config-launch-action">编辑 →</span>
            </button>
            <template v-if="isColdBo || config.algo.type === 'BO'">
              <button type="button" class="config-launch-card"
                :disabled="isRunning || configBusy || prechecking"
                @click="datasetImport.open()">
                <span class="config-launch-index"><n-icon :size="18"><Database /></n-icon></span>
                <span class="config-launch-copy">
                  <b>导入 CST 数据集</b>
                  <span>读取配套结果目录 · {{ config.algo.bo.reuse.enabled ? '已开启历史复用' : '历史复用已关闭' }}</span>
                </span>
                <span class="config-launch-action">预览 →</span>
              </button>
              <CstDatasetImport ref="datasetImport" :config="config" :build-payload="buildConfigPayload"
                :disabled="isRunning || configBusy || prechecking" :error-text="errorText"
                @configure="openConfigWorkspace" @imported="onDatasetImported" />
            </template>
          </div>

          <n-drawer
            :show="configWorkspaceVisible"
            @update:show="setWorkspaceVisible"
            width="min(1040px, 100vw)"
            placement="right"
            class="config-workspace-drawer"
            :class="isDarkMode ? 'workspace-drawer-dark' : 'workspace-drawer-light'"
          >
            <n-drawer-content
              closable
              body-content-style="padding: 20px 24px 32px;"
            >
              <template #header>
                <div class="workspace-drawer-header">
                  <span>{{ isColdBo ? '混合 BO 配置' : '联合优化配置工作台' }}</span>
                  <div class="bo-work-actions">
                  <template v-if="isColdBo">
                    <n-button size="small" :disabled="draftBusy" @click="openDraft">导入 JSON</n-button>
                    <n-button size="small" :disabled="draftBusy" @click="exportDraft">导出 JSON</n-button>
                  </template>
                  <n-button
                    type="primary"
                    secondary
                    size="small"
                    :disabled="draftBusy"
                    @click="saveConfig"
                  >保存配置</n-button>
                  </div>
                </div>
              </template>
              <div
                class="config-workspace-surface"
                :inert="isRunning || isResuming || isExtending || prechecking || validating"
                :class="isDarkMode ? 'workspace-dark' : 'workspace-light'"
              >
                <template v-if="isColdBo">
                  <div class="bo-project-panel">
                    <div class="bo-tools">
                      <SegmentedToggle :model-value="boMode" :options="modes" aria-label="BO 配置模式" @update:model-value="setBoMode" />
                      <n-select :value="config.algo.type" :disabled="draftBusy" size="small" style="width:155px" :options="engines"
                        @update:value="changeEngine" aria-label="驱动算法" />
                    </div>
                    <div class="bo-path">
                      <n-input-group>
                        <n-input v-model:value="config.cstPath" placeholder="选择或粘贴 .cst 工程路径" :disabled="draftBusy"
                          @blur="projectPathKey(config.cstPath) !== boundProject && syncPath(config.cstPath)" />
                        <n-button secondary :disabled="draftBusy" @click="triggerFileInput">浏览工程</n-button>
                      </n-input-group>
                      <n-input v-model:value="config.taskName" placeholder="任务名称" :disabled="draftBusy" />
                    </div>
                    <div class="bo-file-note" v-if="importBackup">已填入外部草稿，尚未保存。
                      <n-button size="tiny" text type="primary" :disabled="draftBusy" @click="undoDraft">撤销导入</n-button>
                    </div>
                    <div v-if="plan.pathsNote && boMode==='simple'" class="bo-file-note">{{ plan.pathsNote }}</div>
                  </div>
                  <BoPlanSummary :plan="plan" :busy="draftBusy" :notes="extraNotes" :mode="boMode" @advanced="setBoMode('full')" />
                </template>
                <div v-else class="workspace-intro">
                  <div>
                    <b>联合优化配置工作区</b>
                    <span class="workspace-intro-sub">在此完成变量边界、目标函数与优化算法超参数设定</span>
                  </div>
                  <n-tag round :bordered="false" type="info" class="workspace-task-tag">{{ config.taskName }}</n-tag>
                </div>

                <BoSimpleSetup v-if="isColdBo && boMode === 'simple'" ref="simpleForm"
                  :config="config" :busy="draftBusy" :api-base="API_BASE" :paths="plan.paths"
                  :max-calls="plan.maxCalls" :budget="plan.budget" :llm-unavailable="llmOptions.loaded && !llmOptions.available"
                  @update:max-calls="plan.setCap" @import-params="readFromCST" @mode="setBoMode" />
                <n-tabs v-else v-model:value="configWorkspaceTab" type="segment" animated class="workspace-tabs">
                  <n-tab-pane
                    name="variables"
                    tab="变量管理"
                    class="variables-workspace-pane"
                  >
          <n-card class="modern-card editor-section-card variable-editor-card" size="small">
            <template #header>
              <div
                style="
                  display: flex;
                  justify-content: space-between;
                  align-items: center;
                "
              >
                <span class="card-title">变量管理</span>
                <n-button
                  type="info"
                  secondary
                  size="small"
                  :disabled="configBusy || isRunning"
                  @click="readFromCST"
                  >从CST导入</n-button
                >
              </div>
            </template>
            <n-button
              type="default"
              dashed
              block
              style="margin-bottom: 16px"
              @click="addVariable"
              >+ 新增优化变量</n-button
            >

            <transition-group
              name="list-anim"
              tag="div"
              class="params-list-container"
            >
              <div
                v-for="item in config.paramsList"
                :key="item.id"
                class="var-item"
                :class="{ 'is-reordering': movingVarId === item.id }"
              >
                <n-grid
                  :x-gap="12"
                  :y-gap="12"
                  :cols="24"
                  style="align-items: center"
                >
                  <n-gi :span="7">
                    <n-input
                      v-model:value="item.name"
                      placeholder="变量名"
                      clearable
                    />
                  </n-gi>
                  <template v-if="item.opt">
                    <n-gi :span="5">
                      <n-input-number
                        v-model:value="item.min"
                        :show-button="false"
                      >
                        <template #prefix
                          ><span class="inner-label">Min</span></template
                        >
                      </n-input-number>
                    </n-gi>
                    <n-gi :span="5">
                      <n-input-number
                        v-model:value="item.max"
                        :show-button="false"
                      >
                        <template #prefix
                          ><span class="inner-label">Max</span></template
                        >
                      </n-input-number>
                    </n-gi>
                  </template>
                  <n-gi v-else :span="10">
                    <n-input-number
                      v-model:value="item.val"
                      :show-button="false"
                      placeholder="输入固定数值"
                    >
                      <template #prefix
                        ><span class="inner-label">固定值</span></template
                      >
                    </n-input-number>
                  </n-gi>
                  <n-gi
                    :span="5"
                    style="display: flex; justify-content: center"
                  >
                    <SegmentedToggle
                      v-model="item.opt"
                      :options="OPT_MODE_OPTIONS"
                      aria-label="变量优化或固定模式"
                      @change="handleVarModeChange(item)"
                    />
                  </n-gi>
                  <n-gi :span="2" style="text-align: right">
                    <n-button
                      type="error"
                      quaternary
                      circle
                      size="small"
                      @click="removeVariable(item.id)"
                      title="删除变量"
                    >
                      <template #icon><n-icon><Trash2 /></n-icon></template>
                    </n-button>
                  </n-gi>
                </n-grid>
                <n-input-number v-if="isColdBo && item.opt" v-model:value="item.val" size="small"
                  :show-button="false" placeholder="当前工程中的基准值">
                  <template #prefix>BO 基准值</template>
                </n-input-number>
              </div>
            </transition-group>
          </n-card>
                  </n-tab-pane>
                  <n-tab-pane
                    name="algorithm"
                    :tab="isColdBo && boMode==='standard' ? '策略与预算' : '算法与超参数'"
                    class="algorithm-workspace-pane"
                  >
          <BoStandardSetup v-if="isColdBo && boMode==='standard'" :algo="config.algo" :plan="plan"
            :objectives="boObjectiveOptions" :auto-label="boAutoObjectiveLabel" :frequencies="boFrequencyOptions" />
          <n-collapse v-else :default-expanded-names="['algo']">
<!-- ================= 模块 4: 算法引擎超参数与控制中枢 (GA/PSO/BO) ================= -->
            <n-collapse-item title="核心优化引擎设置" name="algo">
              <div class="inner-panel">
                <n-form-item v-if="!isColdBo" label="驱动算法 (Optimizer)">
                  <n-select
                    :value="config.algo.type"
                    @update:value="chooseOptimizer"
                    :options="[
                      {
                        label: '遗传算法 (SAEA-GA) - 全局推演',
                        value: 'SAEA-GA',
                      },
                      { label: '粒子群优化 (PSO) - 极速微调', value: 'PSO' },
                      {
                        label: '贝叶斯优化 (BO) · 原批次引擎',
                        value: 'BO',
                      },
                      { label: '混合 BO · GP 代理 · 开局设计、信赖域与约束 EI', value: 'BO-COLD' },
                    ]"
                  />
                </n-form-item>

                <n-grid :x-gap="24" :cols="2">
                  <n-gi v-if="isColdBo">
                    <n-form-item label="总仿真次数上限">
                      <n-input-number :value="plan.maxCalls" :min="1" :precision="0" clearable
                        style="width:100%" :input-props="{ 'aria-label': '总仿真次数上限' }"
                        :placeholder="'按各阶段合计 · ' + plan.expected + ' 次'" @update:value="plan.setCap" />
                    </n-form-item>
                  </n-gi>
                  <n-gi v-if="!isColdBo">
                    <n-form-item>
                      <template #label>
                        {{
                          config.algo.type === "BO"
                            ? "单次评估批次 (Batch)"
                            : "种群/粒子规模 (Pop)"
                        }}
                        <n-tooltip trigger="hover">
                          <template #trigger>
                            <n-icon size="14" class="help-tip-icon"><HelpCircle /></n-icon>
                          </template>
                          每一代/批包含的仿真个体数
                        </n-tooltip>
                      </template>
                      <n-input-number
                        v-model:value="config.algo.nPop"
                        :min="config.algo.type === 'SAEA-GA' ? 2 : 1"
                        :max="200"
                        style="width: 100%"
                      />
                    </n-form-item>
                  </n-gi>
                  <n-gi>
                    <n-form-item>
                      <template #label>
                        {{
                          isColdBo ? "逐点选点次数" :
                            config.algo.type === "BO" ? "优化总轮次 (Rounds)" : "迭代代数 (Gen)"
                        }}
                        <n-tooltip trigger="hover">
                          <template #trigger>
                            <n-icon size="14" class="help-tip-icon"><HelpCircle /></n-icon>
                          </template>
                          {{ isColdBo ? "开局设计之后，按采集函数和各模块逐步选点的次数（进带、名额、挑战者的步都算在里面）" : "总共进行的代数/轮次" }}
                        </n-tooltip>
                        <button v-if="isColdBo" type="button" class="switch-guide" @click="openGuide('trust')">图解</button>
                      </template>
                      <n-input-number
                        v-model:value="config.algo.nGen"
                        :disabled="isColdBo && plan.maxCalls != null"
                        :min="1"
                        :max="isColdBo ? undefined : 100"
                        style="width: 100%"
                      />
                    </n-form-item>
                  </n-gi>
                </n-grid>

                <!-- 仿真次数跟着排版的正常流向走，不再往上顶住输入框 -->
                <div v-if="!isColdBo" class="budget-hint">
                  <span>预计总共将调用 CST 仿真</span>
                  <b class="tabular-nums">{{ config.algo.nPop * config.algo.nGen }}</b>
                  <span>次</span>
                </div>

                <div class="switch-row" v-if="config.algo.type === 'BO'">
                  <span class="switch-copy">
                    <b>复用同一工程的 CST 导入数据</b>
                    <span>在左侧导入已有结果。启动时自动筛选兼容样本，不额外占用仿真次数。</span>
                  </span>
                  <n-switch v-model:value="config.algo.bo.reuse.enabled" />
                </div>
                <template v-if="isColdBo">
                  <n-alert type="info" :bordered="false">
                    <div>总仿真次数包括开局、搜索和历史复验。填上限后自动分配搜索次数，留空可手动调整。</div>
                    常规搜索先找可行点，有可行点后按约束 EI 优化主目标。名额、进带和换片区的点有各自的选点规则。
                    <div v-if="boParameterDecimals != null">优化参数按 {{ boParameterDecimals }} 位小数取值。若需要更细的步长，可在高级设置中关闭取整。</div>
                    <div v-if="boGridIssue(config)" class="text-rose-500">{{ boGridIssue(config) }}</div>
                    <div v-if="boFrequencyTarget">进带、锁频与锚定使用「{{ boFrequencyTarget.name }}」。目标值、容差和频率阈值均按倍率换算后的单位填写。</div>
                    <div v-if="config.algo.bo.centeredSlot">此配置启用了耦合缝居中。缝起点由终点和工程尺寸联动计算。</div>
                    <div v-if="boOverrides.length">
                      存档还指定了以下高级参数，请核对本管是否适用。{{ boOverrides.map(v => v.label).join("、") }}
                      <n-button size="tiny" @click="clearBoOverrides">清除这些覆盖值</n-button>
                    </div>
                  </n-alert>

                  <n-grid :x-gap="24" :cols="2">
                    <n-gi>
                      <n-form-item label="BO 主目标">
                        <n-select v-model:value="config.algo.bo.objective" :options="boObjectiveOptions"
                          clearable :placeholder="boAutoObjectiveLabel" />
                      </n-form-item>
                    </n-gi>
                    <n-gi v-if="boFrequencyOptions.length > 1 || config.algo.bo.frequencyMetric">
                      <n-form-item label="进带与锁频使用的频率目标">
                        <n-select v-model:value="config.algo.bo.frequencyMetric" :options="boFrequencyOptions"
                          clearable :placeholder="boFrequencyOptions[0]?.label || '请指定频率目标'" />
                      </n-form-item>
                    </n-gi>
                  </n-grid>

                  <!-- 模块开关：左边是名字和一句话说明，右边是开关 -->
                  <div class="switch-list">
                    <div class="switch-row">
                      <span class="switch-copy">
                      <b>LLM 助手<button type="button" class="switch-guide" @click="openGuide('llm')">图解</button></b>
                      <span>请大模型给开局设计、在搜索中留名额提建议，开跑前体检、收尾写复盘</span>
                      <span v-if="llmOptions.loaded && !llmOptions.available" class="switch-note">
                        后端没有配置大模型：开着也不会调用，名额和复盘会跳过，体检只剩脚本核查那部分
                      </span>
                    </span>
                    <n-switch v-model:value="config.algo.bo.llmAssist.enabled" />
                  </div>
                  <template v-if="config.algo.bo.llmAssist.enabled">
                    <div class="switch-row is-sub">
                      <span class="switch-copy">
                        <b>开跑前体检<button type="button" class="switch-guide" @click="openGuide('llm.precheck')">图解</button></b>
                        <span>点“启动”之后先体检再建任务，不多花仿真：大模型读管型描述，认出按名字认不出的那几个物理角色；脚本算上下界次序、电压范围够不够得着工作比窗口、基准值贴不贴边。已识别的角色会回填到“物理角色”。有发现时可以跳过，或选择“回去修改”并留在配置页。</span>
                      </span>
                        <n-switch v-model:value="config.algo.bo.llmAssist.precheck" />
                      </div>
                      <div class="switch-row is-sub">
                        <span class="switch-copy">
                          <b>收尾复盘报告<button type="button" class="switch-guide" @click="openGuide('llm.report')">图解</button></b>
                          <span>任务结束后大模型写一份复盘，在“任务记录”里看</span>
                        </span>
                        <n-switch v-model:value="config.algo.bo.llmAssist.report" />
                      </div>
                      <div class="switch-row is-sub">
                        <span class="switch-copy">
                          <b>搜索阶段留名额<button type="button" class="switch-guide" @click="openGuide('llm.quota')">图解</button></b>
                          <span>每隔几个搜索步有一步不听采集函数，直接仿真大模型的建议</span>
                        </span>
                        <n-switch v-model:value="config.algo.bo.physics.quota.enabled" />
                      </div>
                      <div v-if="config.algo.bo.physics.quota.enabled" class="switch-row is-sub is-fields">
                        <span class="switch-copy"><b>名额设置</b></span>
                        <n-input-group>
                          <n-input-group-label size="small">共</n-input-group-label>
                          <n-input-number v-model:value="config.algo.bo.physics.quota.count" :min="1" :max="50"
                            size="small" class="quota-input" :show-button="false" />
                          <n-input-group-label size="small">个，每</n-input-group-label>
                          <n-input-number v-model:value="config.algo.bo.physics.quota.every" :min="1" :max="50"
                            size="small" class="quota-input" :show-button="false" />
                          <n-input-group-label size="small">个搜索步留 1 个</n-input-group-label>
                        </n-input-group>
                      </div>
                      <template v-if="config.algo.bo.physics.quota.enabled">
                        <div class="switch-row is-sub">
                          <span class="switch-copy">
                            <b>名额的思考强度</b>
                            <span>大模型给名额建议时想多久。默认高；别的档位这个项目里没验证过</span>
                          </span>
                          <n-select :value="config.algo.bo.llmAssist.quota.effort || 'high'" :options="quotaEffortOptions"
                            size="small" class="quota-select"
                            @update:value="(v) => (config.algo.bo.llmAssist.quota.effort = v === 'high' ? null : v)" />
                        </div>
                        <div class="switch-row is-sub">
                          <span class="switch-copy">
                            <b>名额用哪个模型</b>
                            <span>只管名额这一次调用；开局设计、体检、复盘仍用默认模型</span>
                          </span>
                          <n-select :value="config.algo.bo.llmAssist.quota.model || ''" :options="quotaModelOptions"
                            size="small" class="quota-select"
                            @update:value="(v) => (config.algo.bo.llmAssist.quota.model = v || null)" />
                        </div>
                      </template>
                    </template>
                    <div class="switch-row">
                      <span class="switch-copy">
                        <b>模块 1 · 尽快进带<button type="button" class="switch-guide" @click="openGuide('band')">图解</button></b>
                        <span>还没有可行点时，按下面启用的方式尝试进带</span>
                        <span v-if="boIdleReasons.band" class="switch-note">{{ boIdleReasons.band }}</span>
                      </span>
                      <n-switch v-model:value="config.algo.bo.band.enabled" />
                    </div>
                    <template v-if="config.algo.bo.band.enabled">
                      <div class="switch-row is-sub">
                        <span class="switch-copy">
                          <b>拉进带</b>
                          <span>优先从仅频率超限的近带点出发，可单独或联合调整变量。</span>
                        </span>
                        <n-switch v-model:value="config.algo.bo.band.pullIn" />
                      </div>
                      <div class="switch-row is-sub">
                        <span class="switch-copy">
                          <b>起振修复</b>
                          <span>仅适用于满足 π 模门槛假设的磁控管。请核对腔数、频谱单位和参数单位（mm、V、T）。</span>
                          <span v-if="boRescueHint" class="switch-note">{{ boRescueHint }}</span>
                        </span>
                        <n-switch v-model:value="config.algo.bo.band.rescue" />
                      </div>
                    </template>
                    <div class="switch-row">
                      <span class="switch-copy">
                        <b>模块 2 · 进带后锁频<button type="button" class="switch-guide" @click="openGuide('lock')">图解</button></b>
                        <span>有了可行点之后，预测会出带的候选不选，换成挪回带内的点</span>
                        <span v-if="boIdleReasons.lock" class="switch-note">{{ boIdleReasons.lock }}</span>
                      </span>
                      <n-switch v-model:value="config.algo.bo.lock.enabled" />
                    </div>
                    <template v-if="config.algo.bo.lock.enabled">
                      <div class="switch-row is-sub">
                        <span class="switch-copy">
                          <b>软限制</b>
                          <span>预测只出带一点点的候选不砍、照常打分。离线回放里不如硬砍，默认关</span>
                        </span>
                        <n-switch v-model:value="config.algo.bo.lock.softOn" />
                      </div>
                      <div v-if="config.algo.bo.lock.softOn" class="switch-row is-sub is-fields">
                        <span class="switch-copy">
                          <b>出带多远以内不砍（同频率目标单位）</b>
                          <span>{{ boSoftHint }}</span>
                        </span>
                        <n-input-number v-model:value="config.algo.bo.lock.soft" clearable :min="0" :step="0.01"
                          size="small" class="quota-input" :show-button="false" :placeholder="boSoftText" />
                      </div>
                      <div class="switch-row is-sub">
                        <span class="switch-copy">
                          <b>重启步不锁频</b>
                          <span>半径缩到底、重新铺开全域的那一步不砍也不投影。归档 8 个重启步 0 可行，默认关；现在半径不收缩，默认没有重启步</span>
                        </span>
                        <n-switch v-model:value="config.algo.bo.lock.restartFree" />
                      </div>
                    </template>
                    <div class="switch-row">
                      <span class="switch-copy">
                        <b>挑战者<button type="button" class="switch-guide" @click="openGuide('challenger')">图解</button></b>
                        <span>连续 4 个常规步未取得进展时尝试换中心。首次达标前，进一步接近可行也算进展。测量不完整的步不计入停滞。</span>
                      </span>
                      <n-switch v-model:value="config.algo.bo.trust.challengers" />
                    </div>
                    <div v-if="config.algo.bo.trust.challengers" class="switch-row is-sub is-fields">
                      <span class="switch-copy">
                        <b>当挑战者的门槛</b>
                        <span>留空按 20%、3 步</span>
                      </span>
                      <n-input-group>
                        <n-input-group-label size="small">读数高</n-input-group-label>
                        <n-input-number v-model:value="config.algo.bo.trust.margin" clearable :min="0" :max="1000"
                          size="small" class="quota-input" :show-button="false" placeholder="20" />
                        <n-input-group-label size="small">% 以上，连搜</n-input-group-label>
                        <n-input-number v-model:value="config.algo.bo.trust.steps" clearable :min="1" :max="50" :precision="0"
                          size="small" class="quota-input" :show-button="false" placeholder="3" />
                        <n-input-group-label size="small">步</n-input-group-label>
                      </n-input-group>
                    </div>
                    <div class="switch-row">
                      <span class="switch-copy">
                        <b>工作比约束<button type="button" class="switch-guide" @click="openGuide('workingRatio')">图解</button></b>
                        <span>仅适用于满足 π 模门槛假设的磁控管。工作比超出窗口的候选降分。请核对频谱单位和参数单位（mm、V、T）。</span>
                        <span v-if="boIdleReasons.workingRatio" class="switch-note">{{ boIdleReasons.workingRatio }}</span>
                      </span>
                      <n-switch v-model:value="config.algo.bo.physics.workingRatio.enabled" />
                    </div>
                  </div>

                  <!-- 物理角色：进带、起振修复、工作比约束和开局设计都按角色认变量。
                       腔数和自定义角色（12-21）：工程结构读不出来时，角色表加腔数就是管子参数的全部来源；
                       自定义角色是用户写给大模型看的参数说明，只进提示词 -->
                  <div class="role-block">
                    <div class="block-head">
                      <b>物理角色<button type="button" class="switch-guide" @click="openGuide('opening')">图解</button></b>
                      <span v-if="config.algo.bo.roleMode === 'project'">读取 CST 变量后，可在下拉列表中核对本工程的候选项。选中后才绑定，固定参数取当前值，优化变量取基准值。未声明单位时请先核对工程。</span>
                      <span v-else>旧配置会按旧版默认名称匹配角色。换管或改名后请核对实际参数及单位。</span>
                    </div>
                    <n-grid :x-gap="16" :cols="2">
                      <n-gi v-for="role in PHYS_ROLES" :key="role.key">
                        <n-form-item :label="role.label" label-placement="left" :label-width="92" :show-feedback="false">
                          <n-select :value="boRoleValue(role.key)" :options="roleOptionsFor(role.key)" clearable placeholder="未指定"
                            @update:value="(v) => setBoRole(role.key, v)" />
                        </n-form-item>
                        <div v-if="roleAdvice(role.key)" class="role-advice">{{ roleAdvice(role.key) }}</div>
                        <div v-if="role.key === 'voltage'" class="role-advice">
                          工作比和起振修复要求电压幅值（V）始终大于 0。固定值或优化下限不大于 0 时跳过这两项，保留通用 BO 选点。
                        </div>
                      </n-gi>
                      <n-gi>
                        <n-form-item label="腔数" label-placement="left" :label-width="92" :show-feedback="false" class="role-cavities">
                          <n-input-number :value="config.algo.bo.cavities" :min="2" :step="2" :precision="0" clearable
                            placeholder="自动从工程结构里读" @update:value="setBoCavities" />
                        </n-form-item>
                      </n-gi>
                    </n-grid>
                    <div class="block-head role-custom-head">
                      <b>自定义角色</b>
                      <span>你自己写的参数说明，只给大模型看（开局设计、名额、体检里的规律绑定），选点逻辑不读它。</span>
                    </div>
                    <div v-for="item in config.algo.bo.customRoles" :key="item.key" class="role-custom-row">
                      <n-input :value="item.name" maxlength="24" show-count placeholder="角色名" class="role-custom-name"
                        @update:value="(v) => (item.name = v)" />
                      <n-select :value="item.param" :options="roleOptions" clearable placeholder="对应哪个参数"
                        class="role-custom-param" @update:value="(v) => (item.param = v)" />
                      <n-input :value="item.note" maxlength="200" show-count
                        placeholder="这个参数是什么（写给大模型看的一句话）" class="role-custom-note"
                        @update:value="(v) => (item.note = v)" />
                      <n-button quaternary size="small" @click="removeBoCustomRole(item.key)">删</n-button>
                    </div>
                    <n-button quaternary size="small" class="role-custom-add" :disabled="config.algo.bo.customRoles.length >= 12"
                      @click="addBoCustomRole">添加角色</n-button>
                  </div>
                </template>

                <n-collapse v-if="isColdBo" class="algo-sub-collapse">
                  <n-collapse-item title="高级设置" name="bo-advanced">
                    <n-grid :x-gap="24" :cols="2">
                      <n-gi>
                        <n-form-item>
                          <template #label>铺开点数（开局设计）<button type="button" class="switch-guide" @click="openGuide('opening')">图解</button></template>
                          <n-input-number v-model:value="config.algo.bo.hybridRandom" :min="1" :max="60" />
                        </n-form-item>
                      </n-gi>
                      <n-gi>
                        <n-form-item label="随机种子">
                          <n-input-number v-model:value="config.algo.bo.seed" :min="0" :max="99999999" :precision="0" />
                        </n-form-item>
                      </n-gi>
                      <n-gi :span="2">
                        <n-form-item label="GP 标准化噪声方差比 α">
                          <n-input-number v-model:value="config.algo.bo.gpAlpha" clearable :show-button="false"
                            placeholder="自动 · 每个指标用自己的样本估计" />
                        </n-form-item>
                        <div class="switch-note">留空时优先使用同点复测，样本不足时仅做数值稳定处理。填写后，所有目标、约束与调频模型采用同一固定方差比。α 不代表预测误差百分比。</div>
                      </n-gi>
                      <n-gi>
                        <n-form-item label="开局加联合扰动点">
                          <n-switch v-model:value="config.algo.bo.jointPerturbation" />
                        </n-form-item>
                      </n-gi>
                      <n-gi>
                        <n-form-item label="开局扰动比例（留空为 0.10）">
                          <n-input-number v-model:value="config.algo.bo.perturbation" clearable
                            :min="0" :max="0.5" :step="0.01" placeholder="0.10" />
                        </n-form-item>
                      </n-gi>
                      <n-gi>
                        <n-form-item label="复用同一工程的历史设计">
                          <n-switch v-model:value="config.algo.bo.reuse.enabled" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.reuse.enabled">
                        <n-form-item label="其中重测几个设计（0 = 只重判）">
                          <n-input-number v-model:value="config.algo.bo.reuse.verify" clearable
                            :step="1" placeholder="0 到 12 的整数" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.reuse.enabled" :span="2">
                        <div class="switch-note">改了目标、容差或取值范围之后，同一份工程的历史任务和导入数据集按当前口径重新判定（不重算分数、不改旧任务），
                          可用的点交给模型；“重测”才是新增的真实仿真，排在开局设计之前，占上面那个仿真上限。找不到可用的历史数据时按原样开跑。</div>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.llmAssist.enabled">
                        <n-form-item label="LLM 开局设计数（0 = 关闭）">
                          <n-input-number v-model:value="config.algo.bo.llmAssist.warmStart.count" :min="0"
                            :max="config.algo.bo.hybridRandom" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.llmAssist.enabled">
                        <n-form-item label="LLM 开局设计排到铺开点之后">
                          <n-switch v-model:value="config.algo.bo.llmAssist.warmStart.afterSpread" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.llmAssist.enabled">
                        <n-form-item label="敏感度来源（先前的敏感度分析任务）">
                          <n-select v-model:value="config.algo.bo.llmAssist.warmStart.sensitivitiesFrom" clearable filterable
                            :options="sensitivitySourceOptions" placeholder="不带；从历史任务里选" />
                        </n-form-item>
                      </n-gi>
                      <n-gi>
                        <n-form-item label="参数按 2 位小数取值">
                          <n-switch :value="config.algo.bo.parameterDecimals === 2"
                            @update:value="(v) => (config.algo.bo.parameterDecimals = v ? 2 : null)" />
                        </n-form-item>
                      </n-gi>
                      <n-gi>
                        <n-form-item label="对频率的最小可辨影响（同频率目标单位）">
                          <n-input-number v-model:value="config.algo.bo.discernible" clearable :min="0" :step="0.01"
                            :placeholder="boDiscernibleText" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.band.enabled">
                        <n-form-item label="离带多远还算近（同频率目标单位）">
                          <n-input-number v-model:value="config.algo.bo.band.reach" clearable :min="0" :step="0.01"
                            :placeholder="boBandText" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.lock.enabled">
                        <n-form-item label="锁频余量（同频率目标单位）">
                          <n-input-number v-model:value="config.algo.bo.lock.margin" clearable :min="0" :step="0.01"
                            :placeholder="boLockText" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.band.enabled && config.algo.bo.band.rescue">
                        <n-form-item label="起振修复：门槛电压的倍数">
                          <n-input-number v-model:value="config.algo.bo.band.ratio" :min="1" :max="2" :step="0.05" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.band.enabled && config.algo.bo.band.rescue">
                        <n-form-item label="起振修复用的 σ：σ = a − b / 腔数">
                          <div class="inline-fields">
                            <n-input-number v-model:value="config.algo.bo.band.sigma[0]" :min="0" :step="0.01" :show-button="false" />
                            <span>−</span>
                            <n-input-number v-model:value="config.algo.bo.band.sigma[1]" :min="0" :step="0.01" :show-button="false" />
                            <span>/ N</span>
                          </div>
                        </n-form-item>
                      </n-gi>
                      <n-gi>
                        <n-form-item :feedback="boIdleReasons.anchor" validation-status="warning">
                          <template #label>锚定预测：锚定半径（归一化）<button type="button" class="switch-guide" @click="openGuide('anchor')">图解</button></template>
                          <n-input-number v-model:value="config.algo.bo.anchor.radius" clearable :min="0.05" :max="1" :step="0.05"
                            placeholder="留空为不锚定（常用 0.2）" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.physics.workingRatio.enabled">
                        <n-form-item label="工作比窗口">
                          <div class="inline-fields">
                            <n-input-number v-model:value="config.algo.bo.physics.workingRatio.low" :min="0.1" :max="3" :step="0.05" :show-button="false" />
                            <span>至</span>
                            <n-input-number v-model:value="config.algo.bo.physics.workingRatio.high" :min="0.1" :max="3" :step="0.05" :show-button="false" />
                          </div>
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.llmAssist.enabled">
                        <n-form-item label="对照试验（不读本管归档）">
                          <n-switch v-model:value="config.algo.bo.llmAssist.warmStart.control" />
                        </n-form-item>
                      </n-gi>
                      <!-- 紧跟在对照试验开关的右边或正下方 -->
                      <n-gi v-if="config.algo.bo.llmAssist.enabled && (config.algo.bo.llmAssist.warmStart.control || config.algo.bo.llmAssist.warmStart.windowTubes.length)">
                        <n-form-item label="引用其他管的工作比窗口（可留空）"
                          :feedback="windowTubeWarning" :validation-status="windowTubeWarning ? 'warning' : undefined">
                          <n-select v-model:value="config.algo.bo.llmAssist.warmStart.windowTubes" multiple filterable clearable
                            :options="llmOptions.windowTubes" :consistent-menu-width="false" :virtual-scroll="false"
                            placeholder="选择跨管对照来源" />
                        </n-form-item>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.llmAssist.enabled && (config.algo.bo.llmAssist.warmStart.control || config.algo.bo.llmAssist.warmStart.laws)">
                        开局提示使用 {{ config.algo.bo.llmAssist.warmStart.laws?.length ?? 0 }} 条指定规律，不自动引用规律库。
                        <n-button v-if="config.algo.bo.llmAssist.warmStart.laws" size="small"
                          @click="config.algo.bo.llmAssist.warmStart.laws = undefined">移除存档规律清单</n-button>
                      </n-gi>
                      <n-gi v-if="config.algo.bo.physics.workingRatio.enabled">
                        <n-form-item label="工作比约束生效范围">
                          <SegmentedToggle
                            v-model="config.algo.bo.physics.workingRatio.throughout"
                            :options="WR_SCOPE_OPTIONS"
                            aria-label="工作比约束生效范围"
                          />
                        </n-form-item>
                      </n-gi>
                    </n-grid>
                  </n-collapse-item>
                </n-collapse>

                <n-collapse v-else class="algo-sub-collapse">
                  <n-collapse-item title="算法超参数微调" name="algo-advanced">
                    <div v-if="config.algo.type === 'SAEA-GA'">
                      <n-grid :x-gap="24" :cols="2">
                        <n-gi>
                          <n-form-item label="交叉率 (Pc)">
                            <n-slider
                              v-model:value="config.algo.ga.pc"
                              :min="0"
                              :max="1"
                              :step="0.01"
                              style="flex: 1; margin-right: 12px"
                            />
                            <n-input-number
                              v-model:value="config.algo.ga.pc"
                              size="small"
                              style="width: 70px"
                              :show-button="false"
                            />
                          </n-form-item>
                          <n-form-item label="变异率 (Pm)">
                            <n-slider
                              v-model:value="config.algo.ga.pm"
                              :min="0"
                              :max="1"
                              :step="0.01"
                              style="flex: 1; margin-right: 12px"
                            />
                            <n-input-number
                              v-model:value="config.algo.ga.pm"
                              size="small"
                              style="width: 70px"
                              :show-button="false"
                            />
                          </n-form-item>
                        </n-gi>
                        <n-gi>
                          <n-form-item label="交叉算子">
                            <n-tabs
                              type="segment"
                              v-model:value="config.algo.ga.recCode"
                              size="small"
                            >
                              <n-tab-pane name="xovdp" tab="两点"></n-tab-pane>
                              <n-tab-pane name="xovud" tab="均匀"></n-tab-pane>
                              <n-tab-pane name="xovsp" tab="单点"></n-tab-pane>
                            </n-tabs>
                          </n-form-item>
                          <n-form-item label="变异策略">
                            <div
                              style="
                                display: flex;
                                flex-direction: column;
                                width: 100%;
                                gap: 12px;
                              "
                            >
                              <SegmentedToggle
                                v-model="config.algo.ga.useAutoMut"
                                :options="GA_MUT_OPTIONS"
                                size="small"
                                aria-label="变异策略"
                              />
                              <div v-if="config.algo.ga.useAutoMut" class="mut-box">
                                <div
                                  style="
                                    display: flex;
                                    justify-content: space-between;
                                    font-size: 13px;
                                    margin-bottom: 8px;
                                  "
                                >
                                  <div
                                    style="color: #3b82f6; font-weight: bold"
                                  >
                                    均匀变异 (探索
                                    {{ config.algo.ga.autoMutRange[0] }}%)
                                  </div>
                                  <div
                                    style="color: #22a87a; font-weight: bold"
                                  >
                                    高斯变异 (收敛)
                                  </div>
                                  <div
                                    style="color: #f59e0b; font-weight: bold"
                                  >
                                    布列德 (微调
                                    {{ 100 - config.algo.ga.autoMutRange[1] }}%)
                                  </div>
                                </div>

                                <n-slider
                                  v-model:value="config.algo.ga.autoMutRange"
                                  range
                                  :step="1"
                                  :min="0"
                                  :max="100"
                                />
                              </div>
                            </div>
                          </n-form-item>
                        </n-gi>
                      </n-grid>
                    </div>

                    <div v-if="config.algo.type === 'PSO'">
                      <n-grid :x-gap="24" :cols="1">
                        <n-gi>
                          <n-form-item label="惯性权重 (Inertia Weight, w)">
                            <n-slider
                              v-model:value="config.algo.pso.w"
                              :min="0.1"
                              :max="1.5"
                              :step="0.05"
                              style="flex: 1; margin-right: 12px"
                            />
                            <n-input-number
                              v-model:value="config.algo.pso.w"
                              size="small"
                              style="width: 70px"
                              :show-button="false"
                            />
                          </n-form-item>
                          <n-form-item label="自我认知因子 (Cognitive, c1)">
                            <n-slider
                              v-model:value="config.algo.pso.c1"
                              :min="0.1"
                              :max="3.0"
                              :step="0.1"
                              style="flex: 1; margin-right: 12px"
                            />
                            <n-input-number
                              v-model:value="config.algo.pso.c1"
                              size="small"
                              style="width: 70px"
                              :show-button="false"
                            />
                          </n-form-item>
                          <n-form-item label="社会认知因子 (Social, c2)">
                            <n-slider
                              v-model:value="config.algo.pso.c2"
                              :min="0.1"
                              :max="3.0"
                              :step="0.1"
                              style="flex: 1; margin-right: 12px"
                            />
                            <n-input-number
                              v-model:value="config.algo.pso.c2"
                              size="small"
                              style="width: 70px"
                              :show-button="false"
                            />
                          </n-form-item>
                        </n-gi>
                      </n-grid>
                    </div>

                    <div v-if="config.algo.type === 'BO'">
                      <n-grid :x-gap="24" :cols="2">
                        <n-gi>
                          <n-form-item>
                            <template #label>
                              采集函数策略 (Acq Function)
                              <n-tooltip trigger="hover">
                                <template #trigger>
                                  <n-icon size="14" class="help-tip-icon"><HelpCircle /></n-icon>
                                </template>
                                决定探索与开发的侧重
                              </n-tooltip>
                            </template>
                            <div
                              style="
                                display: flex;
                                flex-direction: column;
                                width: 100%;
                                gap: 12px;
                              "
                            >
                              <SegmentedToggle
                                v-model="config.algo.bo.useAutoAcq"
                                :options="BO_ACQ_OPTIONS"
                                size="small"
                                aria-label="采集函数策略"
                              />

                              <div v-if="config.algo.bo.useAutoAcq" class="acq-hint">
                                <b>自动选择采集函数</b> 无历史时先随机初始化，之后按剩余代数先用 LCB 探索、再用 EI 优化。
                                仅一代时只做随机采样。有效读数不足时会继续初始化。
                              </div>

                              <n-tabs
                                v-else
                                type="segment"
                                v-model:value="config.algo.bo.acqFunc"
                                size="small"
                              >
                                <n-tab-pane
                                  name="EI"
                                  tab="EI (精准榨取)"
                                ></n-tab-pane>
                                <n-tab-pane
                                  name="LCB"
                                  tab="LCB (全图探索)"
                                ></n-tab-pane>
                              </n-tabs>
                            </div>
                          </n-form-item>
                        </n-gi>
                        <n-gi>
                          <n-form-item label="探索系数 (LCB Kappa)">
                            <n-slider
                              v-model:value="config.algo.bo.kappa"
                              :min="0.1"
                              :max="5.0"
                              :step="0.1"
                              style="flex: 1; margin-right: 12px"
                            />
                            <n-input-number
                              v-model:value="config.algo.bo.kappa"
                              size="small"
                              style="width: 70px"
                              :show-button="false"
                            />
                          </n-form-item>
                          <n-form-item label="提升门槛 (EI Xi)">
                            <n-slider
                              v-model:value="config.algo.bo.xi"
                              :min="0.0"
                              :max="0.5"
                              :step="0.01"
                              style="flex: 1; margin-right: 12px"
                            />
                            <n-input-number
                              v-model:value="config.algo.bo.xi"
                              size="small"
                              style="width: 70px"
                              :show-button="false"
                            />
                          </n-form-item>
                        </n-gi>
                      </n-grid>
                    </div>
                  </n-collapse-item>

                  <n-collapse-item
                    v-if="config.algo.type !== 'BO'"
                    title="初始优良基因注入 (先验知识)"
                    name="algo-inject"
                  >
                    <div class="inject-hint">
                      可粘贴一组初始值作为第一代的一个个体。JSON 只填已勾选的变量，数值需在范围内。省略的变量取区间中点，留空则不注入。
                    </div>
                    <n-button
                      secondary
                      type="default"
                      size="small"
                      style="margin-bottom: 16px"
                      @click="generateInjectTemplate"
                    >
                      <template #icon><n-icon><FileText /></n-icon></template>
                      生成当前变量模板
                    </n-button>
                    <n-form-item label="粘贴参数 JSON">
                      <n-input
                        v-model:value="config.algo.injectJson"
                        type="textarea"
                        placeholder='例如: {"radius_a": 50.0}'
                        :autosize="{ minRows: 4, maxRows: 8 }"
                        style="font-family: var(--font-mono)"
                      />
                    </n-form-item>
                  </n-collapse-item>
                </n-collapse>
              </div>
            </n-collapse-item>
          </n-collapse>
                  </n-tab-pane>
                  <n-tab-pane
                    name="targets"
                    tab="目标与环境"
                    class="targets-workspace-pane"
                  >
<!-- ================= 模块 3: 全局环境配置与多目标函数设定 ================= -->
          <n-collapse :default-expanded-names="['env', 'targets']">
            <n-collapse-item title="全局变量设置" name="env">
              <div class="inner-panel env-panel">
                <n-form-item
                  label-placement="left"
                  label-align="left"
                  :label-width="236"
                  class="env-item"
                  required
                >
                  <template #label>
                    起振时间（统计起点）
                    <n-tooltip trigger="hover">
                      <template #trigger>
                        <n-icon size="14" class="help-tip-icon"><HelpCircle /></n-icon>
                      </template>
                      单位与 CST 原始时间轴相同。若以 ns 计，填 20 就只统计 20 ns 之后的时域样本。
                    </n-tooltip>
                  </template>
                  <div class="env-control">
                    <n-input-number
                      v-model:value="config.env.stableTime"
                      :min="0"
                      :step="1"
                      :placeholder="isColdBo ? '填写正整数' : '必填，按 CST 原时间轴单位填写'"
                      :input-props="{ 'aria-label': '起振时间（统计起点）', 'aria-required': 'true' }"
                    />
                    <p class="window-hint">必填，可填 0 或非负小数。仅统计所填时刻之后的时域样本，系统不会自动移窗或给起振快慢打分。请留意慢起振的设计，起点过早可能拉低平均功率、放大波动，过晚则会缩短有效统计时段。</p>
                  </div>
                </n-form-item>
                <n-form-item v-if="!isColdBo" label-placement="left" label-align="left" :label-width="236" class="env-item">
                  <template #label>
                    单次求解超时（秒）
                    <n-tooltip trigger="hover">
                      <template #trigger>
                        <n-icon size="14" class="help-tip-icon"><HelpCircle /></n-icon>
                      </template>
                      默认 1800 秒。超过上限仍在计算时会中止本次求解。长耗时工程请按实际需要调高。
                    </n-tooltip>
                  </template>
                  <n-input-number v-model:value="config.env.solverTimeout" :min="1" :step="300" class="env-control" />
                </n-form-item>
                <n-form-item label="求解状态轮询间隔（秒）" label-placement="left"
                  label-align="left" :label-width="236" class="env-item">
                  <n-input-number v-model:value="config.env.pollInterval" :min="0.1" :step="1" class="env-control" />
                </n-form-item>
              </div>
            </n-collapse-item>

            <n-collapse-item title="演化寻优目标" name="targets">
              <template #header-extra>
                <n-button
                  type="primary"
                  size="small"
                  dashed
                  @click.stop="addTarget()"
                >
                  + 自定义目标
                </n-button>
              </template>

              <CstTargetBuilder
                :key="JSON.stringify([config.cstPath, config.projectRevision])"
                :targets="config.targetsList" :scored="!isColdBo"
                :disabled="isRunning || configBusy || prechecking"
                @add="addTarget"
              >
                <template #path-picker="{ draft }">
                  <CstResultPicker v-if="isColdBo || config.algo.type === 'BO'" :key="draft.quantity"
                    :path="config.cstPath" :disabled="isRunning || configBusy || prechecking"
                    :error-text="errorText" @select="draft.path = $event" />
                </template>
              </CstTargetBuilder>
              <transition-group
                name="list-anim"
                tag="div"
                class="params-list-container"
              >
                <div
                  v-for="(target, index) in config.targetsList"
                  :key="target.id"
                  class="var-item target-card"
                >
                  <template v-if="isCompanion(target)">
                    <div class="target-head">
                      <strong class="target-name">{{ target.name }} · 只检查波动</strong>
                      <n-button quaternary type="error" @click="removeTarget(target.id)">取消联动</n-button>
                    </div>
                    <p class="text-sub">与主目标共用相对波动上限 {{ target.constraints.max_fluc }}%，单独判断，不参与优化排名。</p>
                    <n-input-group>
                      <n-input-group-label>路径</n-input-group-label>
                      <n-input v-model:value="target.path" placeholder="请选择对应的时域结果路径" />
                      <CstResultPicker :path="config.cstPath" :disabled="isRunning || configBusy || prechecking"
                        :error-text="errorText" @select="target.path = $event" />
                    </n-input-group>
                  </template>
                  <template v-else>
                  <div class="target-head">
                    <n-input
                      :value="target.name"
                      @update:value="value => renameTarget(target, value)"
                      placeholder="目标名称 (如 VSWR, 效率)"
                      class="target-name"
                    >
                      <template #prefix>
                        <span class="target-index">目标 {{ index + 1 }}</span>
                      </template>
                    </n-input>
                    <n-button
                      type="error"
                      quaternary
                      circle
                      @click="removeTarget(target.id)"
                      title="删除目标"
                    >
                      <template #icon><n-icon><Trash2 /></n-icon></template>
                    </n-button>
                  </div>

                  <n-grid
                    :x-gap="16"
                    :y-gap="14"
                    :cols="2"
                    class="target-fields"
                  >
                    <n-gi :span="2">
                      <n-input-group>
                        <n-input-group-label>路径</n-input-group-label>
                        <n-input
                          v-model:value="target.path"
                          placeholder="CST 结果树路径 (例如: Tables\1D Results\EFF)"
                        />
                        <CstResultPicker v-if="isColdBo || config.algo.type === 'BO'"
                          :path="config.cstPath" :disabled="isRunning || configBusy || prechecking"
                          :error-text="errorText" @select="target.path = $event" />
                      </n-input-group>
                    </n-gi>

                    <n-gi>
                      <n-input-group>
                        <n-input-group-label>优化模式</n-input-group-label>
                        <n-select
                          :value="target.mode"
                          @update:value="(val) => handleTargetModeChange(target, val)"
                          :options="[
                            { label: '最大化 (Maximize)', value: 'maximize' },
                            { label: '最小化 (Minimize)', value: 'minimize' },
                            { label: '逼近定值 (Target)', value: 'target' },
                            {
                              label: '仅波形展示 (Display Only)',
                              value: 'display_only',
                            },
                          ]"
                        />
                      </n-input-group>
                    </n-gi>
                    <n-gi>
                      <n-input-group>
                        <n-input-group-label>提取规则</n-input-group-label>
                        <n-select
                          :value="target.extractMethod"
                          @update:value="method => setExtraction(target, method)"
                          :options="getTargetExtractOptions(target.mode)"
                        />
                      </n-input-group>
                    </n-gi>

                    <n-gi>
                      <n-input-group>
                        <n-input-group-label>量纲预处理</n-input-group-label>
                        <n-select
                          :value="target.multiplier"
                          @update:value="value => editMeasurement(target, 'multiplier', value)"
                          filterable
                          tag
                          :options="['freq_peak', 'time_fft', 'bandwidth'].includes(target.extractMethod)
                            ? [
                              { label: '保持原值 (× 1)', value: 1 },
                              { label: '× 1000', value: 1000 },
                              { label: '× 0.001', value: 0.001 },
                              { label: '× 1e-6', value: 1e-6 },
                              { label: '× 1e-9', value: 1e-9 },
                            ] : [
                              { label: '保持原值 (× 1.0)', value: 1.0 },
                              { label: 'W → MW (× 1e-6)', value: 1e-6 },
                              { label: 'W → GW (× 1e-9)', value: 1e-9 },
                              { label: '小数 → % (× 100)', value: 100.0 },
                            ]"
                          placeholder="仅限纯数字 (如: 0.5 或 1e-3)"
                        />
                      </n-input-group>
                    </n-gi>
                    <n-gi v-if="isColdBo && ['freq_peak', 'time_fft'].includes(target.extractMethod)">
                      <n-input-group>
                        <n-input-group-label>{{ target.extractMethod === 'time_fft' ? '原始 FFT 频率' : '频谱原横轴' }}</n-input-group-label>
                        <n-select :value="target.sourceFrequencyUnit"
                          @update:value="value => editMeasurement(target, 'sourceFrequencyUnit', value)"
                          :options="target.extractMethod === 'time_fft' ? fftFrequencyUnits : spectrumFrequencyUnits" />
                      </n-input-group>
                    </n-gi>
                  </n-grid>

                  <div v-if="isColdBo && ['freq_peak', 'time_fft'].includes(target.extractMethod)" class="field-hint">
                    原始频率单位用于物理计算换算为 GHz。目标值和容差仍按原值乘倍率填写。
                  </div>
                  <div class="field-hint">
                    <span v-if="target.quantity">{{ quantities[target.quantity]?.label }} · {{ target.sourceUnit }} → {{ target.outputUnit }}。</span>
                    倍率用于{{ ['freq_peak', 'time_fft', 'bandwidth'].includes(target.extractMethod) ? '频率横轴' : '结果值' }}。
                    更改倍率后请核对名称中的单位、目标值和约束阈值，已填的数值不会自动换算。
                  </div>

                  <!-- 基准尺和权重只有遗传算法、粒子群的打分读；混合 BO 不读，选它时不显示这一格 -->
                  <div
                    v-if="target.mode !== 'display_only' && (!isColdBo || target.mode === 'target')"
                    class="target-box target-box-soft"
                  >
                    <div class="target-box-title">
                      {{ isColdBo ? "目标值与容差" : "柔性归一化与加权" }}
                    </div>
                    <n-grid v-if="!isColdBo" :x-gap="20" :cols="2">
                      <n-gi>
                        <n-input-number
                          v-model:value="target.reference_scale"
                          :step="1"
                        >
                          <template #prefix
                            ><span class="text-sub" style="font-size: 14px"
                              >基准尺 (Scale)</span
                            ></template
                          >
                        </n-input-number>
                      </n-gi>
                      <n-gi>
                        <n-input-number
                          v-model:value="target.weight"
                          :step="0.5"
                        >
                          <template #prefix
                            ><span class="text-sub" style="font-size: 14px"
                              >权重 (Weight)</span
                            ></template
                          >
                        </n-input-number>
                      </n-gi>
                    </n-grid>

                    <n-grid
                      v-if="target.mode === 'target'"
                      :x-gap="20"
                      :cols="2"
                      :class="{ 'target-box-row': !isColdBo }"
                    >
                      <n-gi>
                        <n-input-number v-model:value="target.target_val">
                          <template #prefix
                            ><span class="text-sub" style="font-size: 14px"
                              >靶心值 (Target)</span
                            ></template
                          >
                        </n-input-number>
                      </n-gi>
                      <n-gi>
                        <n-input-number
                          v-model:value="target.tolerance"
                          :step="0.01"
                        >
                          <template #prefix
                            ><span class="text-sub" style="font-size: 14px"
                              >完美容差 ±</span
                            ></template
                          >
                        </n-input-number>
                      </n-gi>
                    </n-grid>
                  </div>

                  <!-- 带宽计算参数面板 -->
                  <div v-if="target.extractMethod === 'bandwidth'" class="target-box target-box-info">
                    <div class="target-box-title">带宽计算参数</div>
                    <n-grid :x-gap="20" :cols="2">
                      <n-gi>
                        <n-input-number v-model:value="target.bw_threshold" :step="1">
                          <template #prefix
                            ><span class="text-sub" style="font-size: 14px"
                              >阈值 (dB)</span
                            ></template
                          >
                        </n-input-number>
                      </n-gi>
                      <n-gi>
                        <n-input-group>
                          <n-input-group-label>比较方向</n-input-group-label>
                          <n-select
                            v-model:value="target.bw_compare"
                            :options="[
                              { label: '小于阈值 (如S11 < -10dB)', value: 'less' },
                              { label: '大于阈值 (如S21 > -3dB)', value: 'greater' },
                            ]"
                          />
                        </n-input-group>
                      </n-gi>
                    </n-grid>
                  </div>

                  <!-- 指定频率读取参数面板 -->
                  <div v-if="target.extractMethod === 'freq_point'" class="target-box target-box-warn">
                    <div class="target-box-title">指定频率读取参数</div>
                    <n-grid :x-gap="20" :cols="2">
                      <n-gi>
                        <n-input-number v-model:value="target.target_freq" :step="0.01">
                          <template #prefix
                            ><span class="text-sub" style="font-size: 14px"
                              >目标频率（CST 横轴原单位）</span
                            ></template
                          >
                        </n-input-number>
                      </n-gi>
                      <n-gi>
                        <div style="display: flex; align-items: center; gap: 8px">
                          <n-switch v-model:value="target.freq_interp" size="small" />
                          <span class="text-sub" style="font-size: 14px">启用插值</span>
                        </div>
                      </n-gi>
                    </n-grid>

                    <!-- 极值约束选项 -->
                    <n-grid :x-gap="20" :cols="2" class="target-box-row">
                      <n-gi>
                        <div style="display: flex; align-items: center; gap: 8px">
                          <n-switch v-model:value="target.require_extremum" size="small" />
                          <span class="text-sub" style="font-size: 14px">要求最近采样点达到全频段极值（允许并列）</span>
                        </div>
                      </n-gi>
                      <n-gi v-if="target.require_extremum">
                        <n-input-group>
                          <n-input-group-label>极值类型</n-input-group-label>
                          <n-select
                            v-model:value="target.extremum_type"
                            :options="[
                              { label: '最小值 (如S11谐振点)', value: 'min' },
                              { label: '最大值', value: 'max' },
                            ]"
                          />
                        </n-input-group>
                      </n-gi>
                    </n-grid>
                  </div>

                  <div v-if="target.mode !== 'display_only' || target.constraints.enable" class="target-box target-box-hard" :class="{ 'is-off': !target.constraints.enable }">
                    <div class="target-box-head">
                      <span class="target-box-title">刚性拦截</span>
                      <n-switch v-model:value="target.constraints.enable" />
                    </div>

                    <div v-if="target.constraints.enable" class="hard-constraint-grid">
                      <template v-if="target.mode !== 'target' || target.constraints.min != null || target.constraints.max != null">
                        <div class="hard-constraint-cell">
                          <n-input-number
                            v-model:value="target.constraints.min"
                            placeholder="无"
                            style="width: 100%"
                          >
                            <template #prefix
                              ><span class="text-sub" style="font-size: 14px"
                                >下限 (Min)</span
                              ></template
                            >
                          </n-input-number>
                        </div>
                        <div class="hard-constraint-cell">
                          <n-input-number
                            v-model:value="target.constraints.max"
                            placeholder="无"
                            style="width: 100%"
                          >
                            <template #prefix
                              ><span class="text-sub" style="font-size: 14px"
                                >上限 (Max)</span
                              ></template
                            >
                          </n-input-number>
                        </div>
                      </template>
                      <div v-if="target.mode === 'target'" class="hard-constraint-cell">
                        <n-input-number
                          v-model:value="target.constraints.max_diff"
                          placeholder="无"
                          style="width: 100%"
                        >
                          <template #prefix
                            ><span class="text-sub" style="font-size: 14px"
                              >最大偏离容差 (Max Diff ±)</span
                            ></template
                          >
                        </n-input-number>
                      </div>

                      <div
                        v-if="target.extractMethod === 'time_mean'"
                        class="hard-constraint-cell hard-constraint-cell--fluc"
                      >
                        <div class="target-inline">
                          <span class="text-sub" style="font-size: 14px">波动容差模式</span>
                          <SegmentedToggle
                            v-model="target.constraints.fluc_type"
                            :options="FLUC_TYPE_OPTIONS"
                            size="small"
                            aria-label="波动容差模式"
                          />
                        </div>
                        <n-input-number
                          v-model:value="target.constraints.max_fluc"
                          placeholder="无(默认不限)"
                          style="width: 100%"
                        >
                          <template #prefix>
                            <span class="text-sub" style="font-size: 14px">
                              {{
                                target.constraints.fluc_type === "absolute"
                                  ? "最大波动 (绝对值)"
                                  : "最大波动 (±%)"
                              }}
                            </span>
                          </template>
                        </n-input-number>
                      </div>
                      <div
                        v-if="target.mode === 'target' && ['freq_peak', 'time_fft'].includes(target.extractMethod)"
                        class="hard-constraint-cell"
                      >
                        <n-input-number
                          v-model:value="target.constraints.max_side_ratio"
                          :placeholder="isColdBo ? '无(不限)' : '无(默认10%)'"
                          style="width: 100%"
                        >
                          <template #prefix
                            ><span class="text-sub" style="font-size: 14px"
                              >带外峰值幅度比 (%)</span
                            ></template
                          >
                        </n-input-number>
                      </div>
                    </div>
                  </div>
                  </template>
                </div>
              </transition-group>
            </n-collapse-item>
          </n-collapse>
                  </n-tab-pane>
                </n-tabs>
              </div>
            </n-drawer-content>
          </n-drawer>
          <BoDraftDialog ref="draftDialog" :config="config" :busy="draftBusy"
            :decode="decodeDraft" :error-text="errorText" @apply="applyDraft" />
          <BoBaselineDialog ref="baselineDialog" :busy="isResuming" @submit="resumeTask" />
        </n-form>
        <div style="height: 24px"></div>
      </n-scrollbar>
<!-- ================= 模块 5: 核心引擎动作触发区 (启动/急停) ================= -->
      <div class="action-area" style="display: flex; gap: 16px">
        <n-button
          v-if="!isRunning"
          type="primary"
          size="large"
          class="start-btn"
          style="flex: 1"
          :loading="prechecking || validating"
          :disabled="configBusy || validating"
          @click="startOptimization"
        >
          {{ validating ? "核验配置中" : prechecking ? "开跑前体检中" : "启动联合优化" }}
        </n-button>
        <template v-else>
          <!-- 软暂停：当前这个点算完后停下，CST 保持打开，点“继续运行”接着算 -->
          <n-button
            v-if="isColdBo && !magicActive"
            size="large"
            class="start-btn pause-btn"
            :type="pauseState === 'paused' ? 'primary' : 'default'"
            :aria-busy="pauseState === 'pending'"
            :disabled="!currentTaskId || pauseState === 'stopping' || pauseState === 'resuming'"
            @click="togglePause"
          >
            {{ pauseState === 'paused' ? '继续运行' : pauseState === 'pending' ? '撤销暂停' : pauseState === 'resuming' ? '正在继续' : '暂停' }}
          </n-button>
          <n-button
            type="error"
            size="large"
            class="start-btn"
            style="flex: 1"
            @click="stopOptimization"
            :disabled="!currentTaskId || pauseState === 'stopping'"
          >
            {{ pauseState === "stopping" ? "正在停止" : "强制终止" }}
          </n-button>
        </template>
        <n-button
          quaternary
          size="large"
          data-focus-id="opt-ai-toggle"
          style="flex-shrink: 0; margin-left: 8px"
          @click="aiPanelVisible = !aiPanelVisible"
          :title="aiPanelVisible ? '收起 AI 助手' : '打开 AI 助手'"
        >
          <template #icon><n-icon size="18"><MessageSquare /></n-icon></template>
        </n-button>
      </div>
    </div>

    <div class="main-content">
<!-- ================= 模块 6: 顶部状态指示 (演化进度/全局最优解) ================= -->
      <!-- 状态条：跑到哪了、现在最好多少 -->
      <n-card class="metric-card status-card" size="small">
        <div class="status-strip">
          <div class="status-item status-progress">
            <div class="status-label">
              <span>{{ isColdBo ? 'CST 进度' : '优化进度 (Gen)' }}</span>
              <span v-if="(isRunning && pauseState !== 'none') || (isColdBo && (boPhaseLabel || magicActive))" class="status-phase">
                <n-tag v-if="isRunning && pauseState !== 'none'" size="small" :bordered="false"
                  :type="pauseState === 'paused' ? 'warning' : 'info'">
                  {{ controlLabels[pauseState] }}
                </n-tag>
                <n-tag v-else-if="magicActive" size="small" :bordered="false" type="info">MAGIC 复核中</n-tag>
                <n-tag v-else size="small" :bordered="false" type="info">{{ boPhaseLabel }}</n-tag>
                <span v-if="!magicActive">{{ boPhaseDetail }}</span>
              </span>
            </div>
            <div class="status-value-row">
              <span class="status-value tabular-nums">{{ doneSteps }}</span>
              <span class="status-total tabular-nums">/ {{ totalGen }}</span>
            </div>
            <n-progress
              type="line"
              :percentage="totalGen ? Math.min(100, Math.round((doneSteps / totalGen) * 100)) : 0"
              :height="8"
              :show-indicator="false"
              status="info"
              class="status-bar"
            />
          </div>
          <div
            v-for="(target, index) in config.targetsList"
            :key="target.id"
            class="status-item"
          >
            <div class="status-label">
              {{ isColdBo ? '最优达标点' : '最优个体' }} {{ target.name }}
            </div>
            <span
              class="status-value tabular-nums"
              :class="['status-accent-green', 'status-accent-orange', 'status-accent-blue', 'status-accent-white'][index % 4]"
            >
              {{ bestMetrics[target.name] != null ? formatParameter(bestMetrics[target.name]) : "--" }}
            </span>
          </div>
          <!-- 这个任务里大模型的每次调用（开局设计、体检、名额建议、复盘） -->
          <div class="status-actions">
            <n-button v-if="canReviewMagic" size="small" secondary type="primary"
              @click="openReview()">MAGIC 复核</n-button>
            <n-button v-if="magicReview" size="small" secondary
              :type="magicActive || magicReview.status === 'completed' ? 'primary' : 'warning'"
              @click="magicVisible = true">{{ magicActive ? '复核进度' : 'MAGIC 报告' }}</n-button>
            <n-button
              quaternary
              size="small"
              class="records-btn"
              :disabled="!displayedTaskId"
              @click="openTaskRecords"
            >任务记录</n-button>
          </div>
        </div>
      </n-card>

      <!-- 左栏是整轮（在变好吗、搜索落在哪），右栏是单点（这个点长什么样） -->
      <div class="work-area">
        <div class="col-run">
          <!-- ================= 模块 10: 演化收敛趋势图 (多 Y 轴折线) ================= -->
          <n-card
            class="chart-card trend-card"
            data-focus-id="opt-trend"
            content-style="padding: 0; display: flex; flex-direction: column;"
          >
            <div class="card-header">
              <span class="card-title">
                <span class="title-long">迭代最优收敛趋势</span>
                <span class="title-short">收敛趋势</span>
              </span>
              <n-space align="center" :size="12">
                <n-checkbox-group
                  v-model:value="selectedTrendLines"
                  @update:value="updateTrendVisibility"
                >
                  <n-space :size="8">
                    <n-checkbox
                      v-for="t in config.targetsList"
                      :key="t.name"
                      :value="t.name"
                      :label="t.name"
                    />
                  </n-space>
                </n-checkbox-group>
                <n-button
                  quaternary
                  circle
                  size="small"
                  @click="toggleFullscreen"
                  title="全屏查看"
                  ><n-icon><Maximize /></n-icon
                ></n-button>
              </n-space>
            </div>
            <div class="chart-body">
              <div ref="trendChartRef" class="chart-canvas"></div>
            </div>
          </n-card>

          <!-- ================= 模块 11: 帕累托高维散点云图 (过滤/降维) ================= -->
          <n-card
            class="chart-card scatter-card"
            data-focus-id="opt-scatter"
            content-style="padding: 0; display: flex; flex-direction: column;"
          >
            <div class="card-header scatter-header">
              <div class="scatter-header-main">
                <span class="card-title">多维结果分布 (散点映射)</span>
                <n-button
                  quaternary
                  circle
                  size="small"
                  @click="toggleFullscreen"
                  title="全屏查看"
                >
                  <n-icon><Maximize /></n-icon>
                </n-button>
                <div class="scatter-filter">
                  <span class="text-sub">过滤底线</span>
                  <n-slider
                    v-model:value="scatterFilterScore"
                    :min="scatterSliderMin"
                    :max="scatterSliderMax"
                    :step="1"
                    style="width: 76px"
                    :title="`粗调：${scoreWord}范围很大时滑块不好对准，可以直接在右边填数`"
                    @update:value="refreshScatterFilter"
                  />
                  <n-input-number
                    v-model:value="scatterFilterScore"
                    class="scatter-filter-input"
                    size="small"
                    :show-button="false"
                    update-value-on-input
                    clearable
                    placeholder="不过滤"
                    :input-props="{ 'aria-label': `${scoreWord}过滤底线` }"
                    @update:value="refreshScatterFilter"
                  />
                </div>
              </div>
              <div class="scatter-axes">
                <n-input-group style="display: flex; width: 100%">
                  <n-input-group-label size="small" style="width: 48px; justify-content: center">X轴</n-input-group-label>
                  <n-select
                    v-model:value="scatterConfig.xAxis"
                    :options="axisOptions"
                    size="small"
                    style="flex: 1"
                    @update:value="refreshScatterFilter"
                  />
                </n-input-group>
                <n-input-group style="display: flex; width: 100%">
                  <n-input-group-label size="small" style="width: 48px; justify-content: center">Y轴</n-input-group-label>
                  <n-select
                    v-model:value="scatterConfig.yAxis"
                    :options="axisOptions"
                    size="small"
                    style="flex: 1"
                    @update:value="refreshScatterFilter"
                  />
                </n-input-group>
                <n-input-group style="display: flex; width: 100%">
                  <n-input-group-label size="small" style="width: 48px; justify-content: center">颜色</n-input-group-label>
                  <n-select
                    v-model:value="scatterConfig.color"
                    :options="colorOptions"
                    size="small"
                    style="flex: 1"
                    @update:value="refreshScatterFilter"
                  />
                </n-input-group>
              </div>
            </div>
            <div class="chart-body">
              <div ref="scatterChartRef" class="chart-canvas"></div>
            </div>
          </n-card>
        </div>

      <!-- 个体检查台：这个点长什么样（上面波形，下面参数或结构；整列在图表旁边） -->
      <n-card
        class="chart-card inspector-card"
        data-focus-id="opt-inspector"
        style="display: flex; flex-direction: column"
        content-style="padding: 0; display: flex; flex-direction: column; flex: 1; min-height: 0;"
      >
        <div class="card-header inspector-header">
          <span class="card-title">
            个体检查台
            <span class="card-subtitle">
              {{ isColdBo ? '第 ' + inspectGen + ' 点' : 'Gen ' + inspectGen + ' - No.' + inspectInd }}
              <!-- 这个点是哪一步给的：铺开、LLM 开局设计、锁频投影、名额…… -->
              <template v-if="isColdBo && inspectedSource"> · {{ inspectedSource }}</template>
            </span>
          </span>
          <n-button
            quaternary
            circle
            size="small"
            @click="toggleFullscreen"
            title="全屏查看"
            ><n-icon><Maximize /></n-icon
          ></n-button>
        </div>
        <MagicRunStrip v-if="canReviewMagic" compact :task-id="displayedTaskId"
          :revision="reviewRevision" @open="id => openReview(id, 'view')" />

          <!-- 波形自己的控件：右栏只有四成宽，控件单独占一行 -->
          <div class="inspector-toolbar">
            <SegmentedToggle
              v-model="activeWaveTab"
              :options="waveTabOptions"
              size="small"
              aria-label="波形目标切换"
              @change="updateInspectorChart"
            />
            <SegmentedToggle
              v-model="autoTrackLatest"
              :options="AUTO_TRACK_OPTIONS"
              size="small"
              aria-label="波形追踪模式"
              @change="handleAutoTrackChange"
            />
            <n-input-group style="width: auto">
              <n-input-group-label size="small" style="padding: 0 8px">{{ isColdBo ? '点' : 'Gen' }}</n-input-group-label>
              <n-select
                v-model:value="inspectGen"
                :options="genOptions"
                size="small"
                :style="{ width: isColdBo ? '156px' : '100px' }"
                @update:value="manualSelectWave"
                :disabled="autoTrackLatest"
              />
            </n-input-group>
            <!-- 这一个点存下来的全部信息（来历、选点时的预测、约束实测、大模型的预期）：检查台上只留来历和状态，其余进详情 -->
            <n-button
              v-if="isColdBo"
              quaternary
              size="small"
              :disabled="!inspectedBO"
              @click="pointDetailVisible = true"
            >详情</n-button>
            <n-input-group v-if="!isColdBo" style="width: auto">
              <n-input-group-label size="small" style="padding: 0 8px">No.</n-input-group-label>
              <n-select
                v-model:value="inspectInd"
                :options="indOptions"
                size="small"
                style="width: 100px"
                @update:value="manualSelectWave"
                :disabled="autoTrackLatest"
              />
            </n-input-group>
          </div>

        <div class="inspector-body">
          <!-- 波形：常驻 -->
          <div class="inspector-pane inspector-wave">
            <div class="chart-body">
              <div ref="inspectorChartRef" class="chart-canvas"></div>
            </div>
          </div>

          <!-- 下面一条：这个点的参数或结构 -->
          <div class="inspector-side">
            <div class="inspector-side-head">
              <!-- 右侧一栏显示参数还是结构 -->
              <SegmentedToggle
                v-model="inspectorSide"
                :options="INSPECTOR_SIDE_OPTIONS"
                size="small"
                aria-label="检查台详情面板"
              />
            </div>
            <!-- 参数 -->
            <div v-show="inspectorSide === 'params'" class="inspector-pane inspector-params">
              <div class="param-tags-container">
                <n-tag
                  v-if="inspectedBO"
                  size="small"
                  :type="['feasible', 'sampled'].includes(boDisplayStatus(inspectedBO)) ? 'success' : 'warning'"
                >
                  {{ boLabelDisplay(inspectedBO.label) }} · {{ boStatusLabels[boDisplayStatus(inspectedBO)] }}
                </n-tag>
                <!-- 这个点的来历里值得单独标出来的两种 -->
                <n-tag v-if="inspectedBO?.restart" size="small" type="warning" :bordered="false">重启步</n-tag>
                <n-tag v-if="inspectedBO?.challenger" size="small" type="warning" :bordered="false">
                  {{ inspectedBO.challenger.source === "llm"
                    ? `挑战者 · 以大模型换片区的落点（第 ${inspectedBO.challenger.index} 点）为中心`
                    : `挑战者 · 以第 ${inspectedBO.challenger.index} 点为中心` }}
                </n-tag>
                <n-tag
                  v-for="(v, k) in inspectedParams"
                  :key="k"
                  size="small"
                  type="info"
                  :bordered="false"
                  class="param-tag"
                >
                  {{ k }}: {{ formatParameter(v) }}
                </n-tag>
                <span v-if="!inspectedParams" class="text-sub">等待数据传入...</span>
              </div>
            </div>

            <!-- 结构 -->
            <div v-show="inspectorSide === 'model'" class="inspector-pane">
              <div class="model-preview-container">
                <div class="hologram-scanner" v-if="!modelImageUrl && !isFetchingImage">
                  <span class="placeholder-text">等待模型预览 (.dib)</span>
                </div>
                <div class="hologram-scanner" v-else-if="isFetchingImage">
                  <span class="placeholder-text" style="color: var(--accent-primary)">正在加载预览...</span>
                </div>
                <img v-else :src="modelImageUrl" class="model-image" alt="CST 模型预览" />
              </div>
            <n-button
              class="model-refresh-btn"
              size="small"
              secondary
              type="info"
              @click="fetchModelPreview"
              :loading="isFetchingImage"
              >刷新</n-button
            >
            </div>
          </div>
        </div>
      </n-card>
      </div>

      <!-- 日志条：有没有报错（只露最新一行，点开才展开，展开时盖在上方不挤图表） -->
      <n-card
        class="chart-card log-card"
        data-focus-id="opt-log"
        :class="{ 'is-open': logOpen }"
        content-style="padding: 0;"
      >
        <div
          class="log-head"
          role="button"
          tabindex="0"
          :aria-expanded="logOpen"
          @click="logOpen = !logOpen"
          @keydown.enter.prevent="logOpen = !logOpen"
          @keydown.space.prevent="logOpen = !logOpen"
        >
          <span class="log-title">Engine Log</span>
          <span v-if="!logOpen" class="log-latest">{{ latestLogText }}</span>
          <transition name="fade">
            <n-space
              v-if="(isRunning || isColdBo) && Object.keys(telemetryData).length > 0"
              size="small"
              align="center"
              :wrap-item="false"
              class="log-telemetry"
            >
              <span class="text-sub" style="font-size: 13px; font-family: var(--font-mono)">[动态遥测]</span>
              <n-tag
                v-for="(val, key) in telemetryData"
                :key="key"
                type="info"
                size="small"
                :bordered="false"
                style="font-family: var(--font-mono); font-weight: bold"
              >
                {{ key }}: {{ val }}
              </n-tag>
            </n-space>
          </transition>
          <n-icon class="log-chevron" size="16"><ChevronUp /></n-icon>
        </div>
        <div v-show="logOpen" class="log-window" ref="logWindowRef">
          <div v-for="(log, index) in logs" :key="index" class="log-item">
            <span class="log-prefix">root@saea:~$</span>
            <span>{{ log }}</span>
          </div>
        </div>
      </n-card>
    </div>
    <!-- AI 优化助手（右侧可拖宽悬浮抽屉 ↔ 居中专注宽屏） -->
    <AIPanel
      :visible="aiPanelVisible"
      :task-id="displayedTaskId"
      :context-label="config.taskName || displayedTaskId"
      @open="aiPanelVisible = true"
      @close="aiPanelVisible = false"
    />
    <!-- 图解：各开关旁的「图解」在这里打开首页那份图解（同一个组件，落到对应的页签），不离开当前页 -->
    <n-drawer
      v-model:show="guideVisible"
      width="min(1180px, 100vw)"
      placement="right"
      class="switch-guide-drawer"
    >
      <n-drawer-content title="混合 BO 策略图解" closable body-content-style="padding: 16px 18px 24px;">
        <BoStrategyGuide v-if="guideVisible" embedded :guide="guideKey" />
      </n-drawer-content>
    </n-drawer>
    <MagicWorkbench v-if="reviewOpen" v-model:show="reviewOpen" :task-id="displayedTaskId"
      :initial-page="reviewPage" :run-id="reviewRun" @changed="reviewRevision++" />
    <n-drawer v-model:show="magicVisible" width="min(94vw, 860px)" placement="right"
      class="config-workspace-drawer" :class="isDarkMode ? 'workspace-drawer-dark' : 'workspace-drawer-light'">
      <n-drawer-content title="CST 与 MAGIC" closable>
        <MagicReviewPanel v-if="magicReview" :key="magicReview.run_id" :report="magicReview" />
      </n-drawer-content>
    </n-drawer>

    <!-- 任务记录：这个任务里大模型每次调用的输入和输出（开局设计、体检、名额建议、复盘）。
         内容全部按纯文本显示，不把大模型的回复当网页渲染 -->
    <n-drawer
      v-model:show="recordsVisible"
      :width="1040"
      placement="right"
      class="config-workspace-drawer"
      :class="isDarkMode ? 'workspace-drawer-dark' : 'workspace-drawer-light'"
    >
      <n-drawer-content title="任务记录" closable body-content-style="padding: 0; overflow: hidden;">
        <div
          class="config-workspace-surface records-surface"
          :class="isDarkMode ? 'workspace-dark' : 'workspace-light'"
        >
          <div class="records-layout">
            <div class="records-list" ref="recordsListRef">
              <div class="records-list-head">
                <span class="records-task-id">{{ displayedTaskId }}</span>
                <n-button quaternary size="tiny" :loading="recordsLoading" @click="loadTaskRecords">刷新</n-button>
              </div>
              <button
                v-for="rec in taskRecords"
                :key="rec.id"
                type="button"
                class="record-item"
                :class="{ 'is-active': rec.id === activeRecordId }"
                @click="activeRecordId = rec.id"
              >
                <b>{{ recordStageLabel(rec) }}</b>
                <span>{{ recordMetaText(rec) }}</span>
                <span class="record-preview">{{ rec.preview || "（没有文字内容）" }}</span>
              </button>
              <span v-if="!recordsLoading && taskRecords.length === 0" class="text-sub records-empty">
                这个任务没有大模型调用记录。
              </span>
            </div>
            <div class="records-body">
              <template v-if="activeRecord">
                <div class="record-toolbar">
                  <SegmentedToggle
                    v-model="recordPart"
                    :options="recordPartOptions"
                    size="small"
                    aria-label="调用记录视图切换"
                  />
                  <n-tag v-if="activeRecord.fell_back" size="small" type="warning" :bordered="false">自动切换到备用模型</n-tag>
                </div>
                <div class="record-scroll">
                  <div v-if="recordPart === 'response' && activeRecordBlocks" class="record-body">
                    <template v-for="(row, i) in activeRecordBlocks" :key="i">
                      <div v-if="row.heading" class="record-heading" :style="{ paddingLeft: row.depth * 16 + 'px' }">
                        {{ row.heading }}
                      </div>
                      <div v-else class="record-row" :style="{ paddingLeft: row.depth * 16 + 'px' }">
                        <span class="record-key">{{ row.label }}</span>
                        <span class="record-text">{{ row.text }}</span>
                      </div>
                    </template>
                  </div>
                  <pre v-else class="record-plain">{{ recordPartText }}</pre>
                </div>
              </template>
              <span v-else class="text-sub records-empty">{{ recordsLoading ? "正在读取..." : "左边选一条记录" }}</span>
            </div>
          </div>
        </div>
      </n-drawer-content>
    </n-drawer>
    <!-- 点详情：检查台当前选中的那一个点存下来的全部信息。渲染方式和任务记录一样：小标题加“字段名 内容” -->
    <n-drawer
      v-model:show="pointDetailVisible"
      :width="640"
      placement="right"
      class="config-workspace-drawer"
      :class="isDarkMode ? 'workspace-drawer-dark' : 'workspace-drawer-light'"
    >
      <n-drawer-content :title="pointDetailTitle" closable body-content-style="padding: 0; overflow: hidden;">
        <div
          class="config-workspace-surface records-surface"
          :class="isDarkMode ? 'workspace-dark' : 'workspace-light'"
        >
          <div class="point-detail-body">
            <div v-if="inspectedBO" class="point-detail-tags">
              <n-tag size="small" :bordered="false" type="info">{{ boLabelDisplay(inspectedBO.label) }} · {{ boStatusLabels[boDisplayStatus(inspectedBO)] }}</n-tag>
              <n-tag v-if="inspectedBO.restart" size="small" type="warning" :bordered="false">重启步</n-tag>
              <n-tag v-if="inspectedBO.challenger" size="small" type="warning" :bordered="false">
                {{ inspectedBO.challenger.source === "llm"
                  ? `挑战者 · 以大模型换片区的落点（第 ${inspectedBO.challenger.index} 点）为中心`
                  : `挑战者 · 以第 ${inspectedBO.challenger.index} 点为中心` }}
              </n-tag>
            </div>
            <div v-if="pointDetailRows.length" class="record-body">
              <template v-for="(row, i) in pointDetailRows" :key="i">
                <div v-if="row.heading" class="record-heading" :style="{ paddingLeft: row.depth * 16 + 'px' }">
                  {{ row.heading }}
                </div>
                <div v-else class="record-row" :style="{ paddingLeft: row.depth * 16 + 'px' }">
                  <span class="record-key">{{ row.label }}</span>
                  <span class="record-text">{{ row.text }}</span>
                </div>
              </template>
            </div>
            <span v-else class="text-sub records-empty">这个点没有存下细节。</span>
          </div>
        </div>
      </n-drawer-content>
    </n-drawer>
  </div>
</template>

<script setup>
import {
  NIcon,
  useMessage,
  useDialog,
} from "naive-ui";
import {
  ref,
  reactive,
  onMounted,
  onUnmounted,
  nextTick,
  computed,
  watch,
  inject,
  h,
  defineAsyncComponent,
} from "vue";
import {
  FileText,
  Database,
  FolderOpen,
  HelpCircle,
  Maximize,
  MessageSquare,
  Trash2,
  ChevronUp,
} from "lucide-vue-next";
import { useRoute } from "vue-router";
import MagicRunStrip from "../components/magic/MagicRunStrip.vue";
import MagicReviewPanel from "../components/MagicReviewPanel.vue";
import * as echarts from "echarts";
import { CHART_THEME } from "../chartTheme";
import { formatScore } from "../format";
import { mergeMonitorPoints, mergeMonitorTrends } from "../utils/monitorSnapshot";
import { coldBoObjective, rawScoreLabel } from "../utils/boScore";
import { isCompanion, syncCompanion, forgetCompanion } from "../utils/boSimpleSetup.js";
import { waveformSeries } from "../utils/waveformSeries";
import { controlFromSnapshot, controlLabels, setIslandControl } from "../utils/taskControl";
import axios from "axios";
import AIPanel from "@/components/AIPanel.vue";
import { bandDetail, boLabelDisplay, boStepRows, gpTrainingRows, pointModels, signalRows } from "@/utils/boPointAnalysis";
import SegmentedToggle from "../components/SegmentedToggle.vue";
import CstTargetBuilder from "../components/CstTargetBuilder.vue";
import CstDatasetImport from "../components/CstDatasetImport.vue";
import CstResultPicker from "../components/CstResultPicker.vue";
import BoSimpleSetup from "../components/BoSimpleSetup.vue";
import BoStandardSetup from "../components/BoStandardSetup.vue";
import BoPlanSummary from "../components/BoPlanSummary.vue";
import BoDraftDialog from "../components/BoDraftDialog.vue";
import BoLaunchReview from "../components/BoLaunchReview.vue";
import BoBaselineDialog from "../components/BoBaselineDialog.vue";
import { modes, loadMode, saveMode, advancedNotes, parseBoDraft, batchConfigIssue } from "../utils/boDraft";
import { useBoPlan } from "../utils/useBoPlan";
import { editMeasurement, quantities, unitOptions } from "../utils/cstTargets";

const OPT_MODE_OPTIONS = [
  { label: "优化", value: true },
  { label: "固定", value: false },
];
const FLUC_TYPE_OPTIONS = [
  { label: "绝对值", value: "absolute" },
  { label: "相对 %", value: "relative" },
];
const AUTO_TRACK_OPTIONS = [
  { label: "自动追踪", value: true },
  { label: "停留当前", value: false },
];
const WR_SCOPE_OPTIONS = [
  { label: "全程", value: true },
  { label: "只在有可行点之前", value: false },
];
const GA_MUT_OPTIONS = [
  { label: "自适应", value: true },
  { label: "固定", value: false },
];
const BO_ACQ_OPTIONS = [
  { label: "自适应切换 (推荐)", value: true },
  { label: "固定策略", value: false },
];
const INSPECTOR_SIDE_OPTIONS = [
  { label: "参数", value: "params" },
  { label: "结构", value: "model" },
];
import {
  browseFile,
  isTauriDesktop,
  onCstFileDropped,
} from "../utils/desktopBridge";

const aiPanelVisible = ref(false);
// 图解组件四千多行，点了「图解」才加载
const BoStrategyGuide = defineAsyncComponent(() => import("@/components/BoStrategyGuide.vue"));
const displayedTaskId = ref("");
const savedTaskSummary = ref("");
// 个体检查台右侧一栏显示参数还是结构（波形常驻左侧）
const inspectorSide = ref("params");

const getThemeColor = () =>
  isDarkMode.value ? "#a7adba" : "#4b5568";
const getGridColor = () =>
  isDarkMode.value ? "rgba(236, 238, 242, 0.08)" : "rgba(31, 36, 58, 0.08)";

const getTooltipStyle = () => ({
  backgroundColor: isDarkMode.value
    ? "rgba(27, 30, 40, 0.94)"
    : "rgba(255, 255, 255, 0.96)",
  borderColor: isDarkMode.value
    ? "rgba(236, 238, 242, 0.14)"
    : "rgba(31, 36, 58, 0.12)",
  borderWidth: 1,
  padding: 12,
  textStyle: { color: isDarkMode.value ? "#eceef2" : "#1a1c22", fontSize: 13 },
  extraCssText:
    "box-shadow: 0 12px 28px rgba(15, 23, 42, 0.16); border-radius: 10px;",
});

// 散点图悬浮框放哪：默认在鼠标右下；按浏览器窗口算，右边或下面放不下就翻到另一侧，最后夹进窗口里，
// 不受图表容器限制。坐标都相对图表的左上角，所以窗口的左沿、上沿在这里是负数
const scatterTooltipPosition = (point, params, dom, rect, size) => {
  const [tipWidth, tipHeight] = size.contentSize;
  const box = scatterChartRef.value?.getBoundingClientRect();
  const edge = 8;
  const gap = 14;
  const minX = edge - (box?.left ?? 0);
  const minY = edge - (box?.top ?? 0);
  const maxX = window.innerWidth - edge - (box?.left ?? 0) - tipWidth;
  const maxY = window.innerHeight - edge - (box?.top ?? 0) - tipHeight;
  let x = point[0] + gap;
  if (x > maxX) x = point[0] - tipWidth - gap;
  let y = point[1] + gap;
  if (y > maxY) y = point[1] - tipHeight - gap;
  return [
    Math.min(Math.max(x, minX), Math.max(minX, maxX)),
    Math.min(Math.max(y, minY), Math.max(minY, maxY)),
  ];
};

// 散点图的悬浮框挂在哪。平时挂在页面上：卡片有裁切，挂在里面靠边的点会被裁掉。
// 卡片全屏时反过来：全屏的卡片在浏览器最上层，挂在页面上的会被它盖住，所以要挂回卡片里（这时卡片就是整个窗口）。
// ECharts 只在建图表的时候定这件事，所以卡片进出全屏要重建一次（见 handleFullscreenChange）
const scatterTooltipHost = () => {
  const card = scatterChartRef.value?.closest(".chart-card");
  return card && document.fullscreenElement === card ? card : "body";
};

const API_BASE = "/api"; // HTTP 走 Vite 代理
const WS_PROTOCOL = window.location.protocol === "https:" ? "wss" : "ws";
const WS_BASE = `${WS_PROTOCOL}://${window.location.host}/ws`;
const message = useMessage();
const dialog = useDialog();
const route = useRoute();

// 开关和字段旁的「图解」：在当前页的抽屉里打开首页那份图解，落到对应的页签。不开新标签页（桌面壳里
// 新开窗口会被拦掉，点了没反应），也不离开这一页，填着的配置不会丢
const guideVisible = ref(false);
const guideKey = ref("");
const openGuide = (guide) => {
  guideKey.value = guide;
  guideVisible.value = true;
};
const currentTaskId = ref(null);
const generateId = () => Math.random().toString(36).substr(2, 9);
const stopOptimization = async () => {
  const targetTaskId = currentTaskId.value;
  if (!targetTaskId) {
    message.warning("当前没有运行中的任务可停止");
    return;
  }
  try {
    logs.value.push(
      "[INFO] 正在发送强制终止指令...",
    );
    scrollToBottom();

    const res = await axios.post(
      `${API_BASE}/stop_optimization/${targetTaskId}`,
    );

    if (res.data.status === "success") {
      if (currentTaskId.value === targetTaskId && res.data.task_status === "stopping") {
        setPageControl("stopping");
      }
      message.success(res.data.message || "终止指令已下发");
    } else {
      message.error(res.data.message);
    }
  } catch (e) {
    console.error(e);
    message.error("发送终止指令失败，请检查后端是否连接正常");
  }
};
const isDarkMode = inject("globalTheme", ref(true));
const islandState = inject("islandState");
const configWorkspaceVisible = ref(false);
const simpleForm = ref(null);
const draftDialog = ref(null);
const importBackup = ref(null);
const boMode = ref(loadMode());
const engines = [
  {label:"混合 BO",value:"BO-COLD"},{label:"原批次 BO",value:"BO"},
  {label:"遗传算法",value:"SAEA-GA"},{label:"粒子群",value:"PSO"},
];
const datasetImport = ref(null);
const configWorkspaceTab = ref("variables");
const openConfigWorkspace = (tab) => {
  if (isRunning.value) return;
  configWorkspaceTab.value = tab;
  configWorkspaceVisible.value = true;
};
// ====== BO 的默认配置 ======
// 新建任务只在搜索结束后独立复核一次，恢复旧任务由后端按原计划执行。
// 挑战者的门槛和步数、名额的思考强度和模型、可辨影响门槛、锁频软限制和重启步豁免原来也写死在后端，12-07 起做成可选项：
// 留空或不打开就是原来的数（见 defaultBo），只有改了才发给后端。
// 清单里归“前端·基本”“前端·高级”的项都在 defaultBo 里；发往后端时只带后端读的键（见 buildConfigPayload）。
const BO_CONFIRM_COUNT = 0;
// 兼容未保存 roleMode 的老任务。新工程按当前角色表解释变量。
const DEFAULT_ROLES = {
  cathode_radius: "cathode_r",
  voltage: "Va",
  anode_inner_radius: "anode_inner_r",
  magnetic_field: "Bz",
  cavity_radius: "anode_cavity_r",
  slot_angle: "slot_angle",
};
const PHYS_ROLES = [
  { key: "cathode_radius", label: "阴极半径" },
  { key: "voltage", label: "电压幅值 (V)" },
  { key: "anode_inner_radius", label: "阳极内半径" },
  { key: "magnetic_field", label: "轴向磁场" },
  { key: "cavity_radius", label: "阳极腔半径" },
  { key: "slot_angle", label: "缝隙张角" },
];
// 新建逐点 BO 共用五种子实验策略。存档省略的字段沿用保存时的引擎语义。
const defaultBo = (legacy = false) => ({
  roleMode: "project",
  acqFunc: "EI", // 采集函数
  useAutoAcq: true,
  kappa: 2.5, // 探索系数 (LCB)
  xi: 0.01, // 期望提升阈值 (EI)
  objective: null,
  frequencyMetric: null,
  centeredSlot: false,
  // 前端·高级
  hybridRandom: legacy ? 10 : 12,
  confirmationMode: "off", confirmationCount: 0,
  seed: 7,
  gpAlpha: null,
  parameterDecimals: legacy ? null : 2,
  discernible: null, // 留空 = 带宽的 1/3
  jointPerturbation: true, // 开局带不带基准点附近的联合扰动点；关了是纯铺开（基准 + 铺开点）
  // 同一工程改了目标之后复用历史观测：只读重判不占预算，复验点数才是新增的真实仿真（0 = 不新增）
  reuse: { enabled: true, verify: 0 },
  // 前端·基本：模块开关
  band: { enabled: true, pullIn: true, rescue: true, reach: null, ratio: 1.05, sigma: [0.85, 3.83] }, // reach 留空 = 按带宽
  // margin 留空 = 带宽的 1/8；softOn 关 = 硬砍，开着时 soft 留空 = 半个带宽；restartFree 关 = 重启步照常锁频
  lock: { enabled: true, margin: null, softOn: false, soft: null, restartFree: false },
  // margin 在界面上是百分数（20 = 高 20%），留空 = 20%；steps 留空 = 3 步
  trust: { challengers: true, margin: legacy ? null : 15, steps: null },
  anchor: { radius: null }, // 留空 = 不做锚定预测
  roles: {},
  cavities: null, // 腔数：留空 = 从工程结构里读；填了以它为准（起振修复、工作比约束都用）
  customRoles: [], // 自定义角色 [{ key, name, param, note }]：用户写给大模型看的参数说明，只进提示词
  physics: {
    workingRatio: { enabled: true, low: 0.9, high: 1.3, throughout: true },
    quota: { enabled: !legacy, count: 5, every: 5 }, // 名额跟着 LLM 总开关显示
  },
  llmAssist: {
    enabled: !legacy,
    precheck: true,
    report: true,
    quota: { effort: null, model: null }, // 名额那一次调用的思考强度和模型；留空 = 高、后端配置的默认模型
    warmStart: { count: 4, structure: "geometry", control: false, afterSpread: !legacy, windowTubes: [], sensitivitiesFrom: null },
  },
 });

// 存档里的 bo 合并到默认值上：新加的几节逐项合并，旧存档没有的用默认值。
// 旧存档里这些开关可能写成 true / false / 对象三种样子，这里统一成界面用的形状。
const normalizeBo = (saved, legacy = saved != null) => {
  // 遗传算法、粒子群这类任务的存档里 bo 一节是空的（null）
  const stored = saved ?? {};
  const bo = defaultBo(legacy);
  if (stored.maxCalls != null) bo.maxCalls = stored.maxCalls;
  if (legacy && stored.roleMode !== "project") delete bo.roleMode;
  for (const key of ["acqFunc", "useAutoAcq", "kappa", "xi", "objective", "frequencyMetric", "centeredSlot", "slotParameters", "hybridRandom", "seed"]) {
    if (stored[key] !== undefined && stored[key] !== null) bo[key] = stored[key];
  }
  if (stored.perturbation != null && stored.perturbation !== 0.10) bo.perturbation = stored.perturbation;
  bo.confirmationMode = "off";
  bo.confirmationCount = 0;
  // 旧档只有明确指定为 2 时才取整。
  if (stored.parameterDecimals === 2) bo.parameterDecimals = 2;
  if (Number.isFinite(stored.discernible)) bo.discernible = stored.discernible;
  if (Number.isFinite(stored.gpAlpha)) bo.gpAlpha = stored.gpAlpha;
  // 旧存档里没有这一项 = 带联合扰动点（引擎的默认值）
  if (typeof stored.jointPerturbation === "boolean") bo.jointPerturbation = stored.jointPerturbation;
  // 历史复用：旧存档里没有这一节（引擎默认开、复验 0 点），合并不出问题时按界面形状留着
  const reuse = typeof stored.reuse === "object" && stored.reuse !== null ? stored.reuse : null;
  if (reuse) {
    bo.reuse.enabled = reuse.enabled ?? true;
    if (bo.reuse.enabled && reuse.verify != null && (!Number.isInteger(reuse.verify) || reuse.verify < 0 || reuse.verify > 12))
      throw new RangeError("历史复验点数必须为 0 到 12 的整数，请检查导入配置");
    bo.reuse.verify = bo.reuse.enabled ? (reuse.verify ?? 0) : 0;
  }
  const asObject = (value) => (typeof value === "object" && value !== null ? value : null);
  const band = asObject(stored.band);
  if (band) Object.assign(bo.band, band, { enabled: band.enabled ?? true });
  else if (stored.band === false) bo.band.enabled = false;
  const lock = asObject(stored.lock);
  if (lock) {
    // 后端的 soft 写法是 true（半个带宽）或一个数（频率目标输出单位）；界面上拆成开关和数
    const { soft, ...rest } = lock;
    Object.assign(bo.lock, rest, { enabled: lock.enabled ?? true, softOn: soft === true || Number.isFinite(soft) });
    bo.lock.soft = Number.isFinite(soft) ? soft : null;
  } else if (stored.lock === false) bo.lock.enabled = false;
  const trust = asObject(stored.trust);
  if (trust) {
    Object.assign(bo.trust, trust, { challengers: trust.challengers ?? true });
    // 引擎存的是小数（0.2），界面上是百分数
    bo.trust.margin = Number.isFinite(trust.margin) ? trust.margin * 100 : null;
  }
  bo.anchor.radius = asObject(stored.anchor)?.radius ?? null;
  Object.assign(bo.roles, asObject(stored.roles) || {});
  bo.cavities = stored.cavities;                                 // 腔数、自定义角色的形状在 sanitizeBo 里统一
  bo.customRoles = stored.customRoles;
  const physics = asObject(stored.physics) || {};
  const workingRatio = asObject(physics.workingRatio);
  if (workingRatio) Object.assign(bo.physics.workingRatio, workingRatio, { enabled: workingRatio.enabled ?? true });
  else if (physics.workingRatio === false) bo.physics.workingRatio.enabled = false;
  const quota = asObject(physics.quota);
  if (quota && quota.count != null) bo.physics.quota = { enabled: true, count: quota.count, every: quota.every ?? 5 };
  const llm = asObject(stored.llmAssist);
  if (llm) {
    bo.llmAssist.enabled = !!llm.enabled;
    bo.llmAssist.precheck = llm.precheck ?? true;
    bo.llmAssist.report = llm.report ?? true;
    const warm = asObject(llm.warmStart) || {};
    Object.assign(bo.llmAssist.warmStart, {
      count: Object.keys(warm).length ? (warm.count ?? 4) : 0,
      structure: warm.structure ?? null,
      options: Object.fromEntries(["thinking","effort","maxTokens","timeout","archive","model"].filter(k => warm[k] != null).map(k => [k,warm[k]])),
      // 旧档显式提供的资料按原样回填，不再向其他工程注入固定的规律或管型。
      control: warm.archive === false,
      ...(Array.isArray(warm.laws) ? { laws: warm.laws } : {}),
      // 开局设计排在铺开点和联合扰动点之后：存档里写了 true 才是开
      afterSpread: warm.afterSpread === true,
      windowTubes: Array.isArray(warm.windowTubes) ? [...warm.windowTubes] : [],
      sensitivitiesFrom: warm.sensitivitiesFrom ?? null,
    });
    const call = asObject(llm.quota);
    bo.llmAssist.importedQuota = !!call;
    bo.llmAssist.importedEffort = call?.effort ?? null;
    bo.llmAssist.quota = { effort: call?.effort ?? null, model: call?.model ?? null,
      ...Object.fromEntries(["thinking","maxTokens","timeout"].filter(k => call?.[k] != null).map(k => [k,call[k]])) };
  }
  return sanitizeBo(bo, legacy);
};

// 数字框被清空、或存档里的数不成样子时退回默认值：后端遇到空值或不合法的数会直接报错
const sanitizeBo = (bo, legacy = false) => {
  const base = defaultBo(legacy);
  const num = (value, fallback) => (Number.isFinite(value) ? value : fallback);
  const positive = (value, fallback) => (Number.isInteger(value) && value >= 1 ? value : fallback);
  const optionalNumber = (value) => (num(value, null) > 0 ? num(value, null) : null); // 留空 = 后端的默认值
  bo.hybridRandom = positive(bo.hybridRandom, base.hybridRandom);
  bo.seed = Number.isInteger(bo.seed) && bo.seed >= 0 ? bo.seed : base.seed;
  bo.band.ratio = num(bo.band.ratio, base.band.ratio);
  bo.band.sigma = [num(bo.band.sigma?.[0], base.band.sigma[0]), num(bo.band.sigma?.[1], base.band.sigma[1])];
  bo.band.reach = optionalNumber(bo.band.reach);
  // 0 表示不留余量，空值才会按带宽或默认百分比计算。
  bo.lock.margin = num(bo.lock.margin, null);
  bo.lock.soft = num(bo.lock.soft, null);
  bo.trust.margin = num(bo.trust.margin, null);
  bo.trust.steps = positive(bo.trust.steps, null);
  bo.discernible = optionalNumber(bo.discernible);
  // 与后端共用 0 到 12 的整数范围。
  bo.reuse.enabled = bo.reuse.enabled !== false;
  bo.reuse.verify = bo.reuse.enabled ? (bo.reuse.verify ?? 0) : 0;
  if (!Number.isInteger(bo.reuse.verify) || bo.reuse.verify < 0 || bo.reuse.verify > 12)
    throw new RangeError("历史复验点数必须为 0 到 12 的整数");
  bo.anchor.radius = optionalNumber(bo.anchor.radius);
  // 腔数：只收不小于 2 的偶数（引擎的要求），别的按留空（从工程结构里读）
  bo.cavities = Number.isInteger(bo.cavities) && bo.cavities >= 2 && bo.cavities % 2 === 0 ? bo.cavities : null;
  // 自定义角色：只收写得像一行的，最多 12 条；key 只给界面列表用，不发给后端
  bo.customRoles = (Array.isArray(bo.customRoles) ? bo.customRoles : [])
    .filter((item) => item && typeof item === "object").slice(0, 12)
    .map((item) => ({ key: item.key ?? Math.random(), name: String(item.name ?? ""),
      param: typeof item.param === "string" ? item.param : null, note: String(item.note ?? "") }));
  Object.assign(bo.physics.workingRatio, {
    low: num(bo.physics.workingRatio.low, base.physics.workingRatio.low),
    high: num(bo.physics.workingRatio.high, base.physics.workingRatio.high),
  });
  Object.assign(bo.physics.quota, {
    count: positive(bo.physics.quota.count, base.physics.quota.count),
    every: positive(bo.physics.quota.every, base.physics.quota.every),
  });
  // LLM 的开局设计顶替的是前几个铺开点，所以不能比铺开点还多
  if (bo.llmAssist.warmStart.count !== 0) bo.llmAssist.warmStart.count = Math.min(
    positive(bo.llmAssist.warmStart.count, base.llmAssist.warmStart.count), bo.hybridRandom);
  return bo;
};

// 把存档里的 algo 合到当前配置上（读 CST 的专属配置、接管运行中的任务、回顾历史任务三处共用）
const applySavedAlgo = (saved, destination = config) => {
  if (!saved || typeof saved !== "object") return;
  const { bo: savedBo, ga, pso, type, ...rest } = saved;
  Object.assign(destination.algo, rest);
  // BO-ONLINE 是清洗前的名字，现在和 BO-COLD 是同一套引擎
  if (type) destination.algo.type = type === "BO-ONLINE" ? "BO-COLD" : type;
  if (ga) Object.assign(destination.algo.ga, ga);
  if (pso) Object.assign(destination.algo.pso, pso);
  destination.algo.bo = normalizeBo(savedBo, type === "BO-COLD" || type === "BO-ONLINE" || (!type && savedBo != null));
};

// 发给后端（启动、保存配置）用的配置：去掉界面自己用的键和后端已经不读的键；
// BO 只带后端读的键，空值不带（后端遇到空值会报 422）
const buildConfigPayload = (source = config, cold = isColdBo.value) => {
  const payload = JSON.parse(JSON.stringify(source));
  if (cold) sanitizeBo(payload.algo.bo);
  for (const target of payload.targetsList || []) {
    if (target.extractMethod !== "freq_point") delete target.require_extremum;
  }
  delete payload.roleHints;
  delete payload.selectedHistoryTask;
  delete payload.selectedHistoryPath;
  const bo = payload.algo.bo;
  if (!cold || bo.maxCalls == null) delete bo.maxCalls;
  if (!cold || bo.gpAlpha == null) delete bo.gpAlpha;
  delete bo.pauseAfterSensitivity;
  if (!cold || !bo.frequencyMetric) delete bo.frequencyMetric;
  if (!cold || !bo.centeredSlot) delete bo.slotParameters;
  if (!cold || bo.perturbation == null || bo.perturbation === 0.10) delete bo.perturbation;
  if (cold) Object.assign(bo, { confirmationMode: "off", confirmationCount: 0 });
  else {
    delete bo.confirmationMode;
    delete bo.confirmationCount;
  }
  if (!cold) {
    delete bo.roleMode;
    for (const key of ["band", "lock", "trust", "anchor", "roles", "cavities", "customRoles", "physics", "llmAssist", "hybridRandom", "seed", "parameterDecimals", "discernible", "jointPerturbation", "reuse"]) {
      delete bo[key];
    }
    if (payload.algo.type === "BO" && source.algo.bo.reuse?.enabled === false)
      bo.reuse = { enabled: false, verify: 0 };
    return payload;
  }
  // 物理：工作比约束关了就是 false；名额靠“有没有 quota”判断，LLM 总开关关了就不带
  const { workingRatio, quota } = bo.physics;
  bo.physics = {};
  if (workingRatio.enabled) {
    bo.physics.workingRatio = { enabled: true, low: workingRatio.low, high: workingRatio.high, throughout: workingRatio.throughout };
    for (const key of ["rA", "b", "n", "rC", "multiplier", "f0"]) {
      if (workingRatio[key] != null) bo.physics.workingRatio[key] = workingRatio[key];
    }
  } else {
    bo.physics.workingRatio = false;
  }
  const src = JSON.parse(JSON.stringify(bo));
  const optional = (key, value) => (value == null ? {} : { [key]: value });
  const llm = bo.llmAssist;
  if (llm.enabled) {
    const warm = llm.warmStart;
    const warmPayload = { ...warm.options, count: warm.count, ...optional("structure", warm.structure) };
    if (warmPayload.archive === false && !warm.control) delete warmPayload.archive;
    if (warm.sensitivitiesFrom) warmPayload.sensitivitiesFrom = warm.sensitivitiesFrom;
    if (warm.afterSpread) warmPayload.afterSpread = true;   // 开局设计排到铺开点之后：开了才带，不带就是老顺序
    if (warm.control) warmPayload.archive = false;
    if (warm.control || warm.laws) warmPayload.laws = warm.laws ?? [];
    if (warm.control || warm.windowTubes.length) warmPayload.windowTubes = [...warm.windowTubes];
    bo.llmAssist = { enabled: true, precheck: llm.precheck, report: llm.report, ...(warm.count ? {warmStart: warmPayload} : {}) };
    if (quota.enabled) {
      bo.physics.quota = { count: quota.count, every: quota.every };
      // 名额那一次调用的思考强度和模型：和默认值（高、后端默认模型）一样就不带；接口不认的档位也不带
    }
    const call = Object.fromEntries(Object.entries(llm.quota).filter(([, value]) => value != null && value !== ""));
    if (call.effort && call.effort !== llm.importedEffort && !warm.options?.effort &&
        (call.effort === "high" || !llmOptions.value.efforts.includes(call.effort))) delete call.effort;
    if ((quota.enabled || llm.importedQuota) && Object.keys(call).length) bo.llmAssist.quota = call;
  } else {
    bo.llmAssist = { enabled: false };
  }
  // 模块：关了只带 enabled:false；开着的留空项（按带宽给的那种）不带
  bo.band = src.band.enabled
    ? { enabled: true, ratio: src.band.ratio, sigma: [...src.band.sigma], ...optional("reach", src.band.reach),
        ...optional("pullIn", src.band.pullIn), ...optional("rescue", src.band.rescue), ...optional("cavities", src.band.cavities) }
    : { enabled: false, ...optional("pullIn", src.band.pullIn), ...optional("rescue", src.band.rescue) };
  // 软限制：开着时留空就是 true（后端按半个带宽给），写了数就发数
  bo.lock = src.lock.enabled
    ? { enabled: true, ...optional("margin", src.lock.margin),
        ...(src.lock.softOn ? { soft: src.lock.soft ?? true } : {}),
        ...(src.lock.restartFree ? { restartFree: true } : {}) }
    : { enabled: false };
  bo.trust = { challengers: src.trust.challengers, ...optional("shrink", src.trust.shrink) };
  if (src.trust.challengers) {
    // 界面上的百分数换成小数发给引擎
    Object.assign(bo.trust, optional("margin", src.trust.margin == null ? null : src.trust.margin / 100),
      optional("steps", src.trust.steps));
  }
  if (src.discernible == null) delete bo.discernible;
  // 联合扰动：开着（引擎的默认值）不带，关了才带 false
  if (src.jointPerturbation === false) bo.jointPerturbation = false;
  else delete bo.jointPerturbation;
  // 历史复用：开着且不复验（引擎的默认值）不带，关了或要新增复验才带
  if (!src.reuse.enabled || src.reuse.verify > 0) bo.reuse = { enabled: src.reuse.enabled, verify: src.reuse.enabled ? src.reuse.verify : 0 };
  else delete bo.reuse;
  if (src.anchor.radius == null) delete bo.anchor;
  else bo.anchor = { radius: src.anchor.radius };
  // 手动选回默认名也要发给后端，否则该工程上次确认的映射会重新生效。
  const roles = {};
  for (const [role, name] of Object.entries(src.roles)) {
    if (name) roles[role] = name;
  }
  if (Object.keys(roles).length) bo.roles = roles;
  else delete bo.roles;
  // 腔数：留空不带（后端从工程结构里读）
  if (src.cavities == null) delete bo.cavities;
  else bo.cavities = src.cavities;
  // 自定义角色：只发写全的行（有名字、参数还在参数表里；换了工程后对不上的行不发）；界面用的 key 不发
  const paramNames = new Set((source.paramsList || []).map((p) => p.name));
  const customRoles = (src.customRoles || [])
    .filter((item) => item.name.trim() && paramNames.has(item.param))
    .map((item) => ({ name: item.name.trim(), param: item.param, note: item.note.trim() }));
  if (customRoles.length) bo.customRoles = customRoles;
  else delete bo.customRoles;
  // 缺省关闭，显式 2 位网格沿用。
  bo.parameterDecimals = src.parameterDecimals === 2 ? 2 : null;
  return payload;
};

const historyPathOptions = ref([]);
const historyTasks = ref([]);
const historyTaskOptions = ref([]);
const blankOptimization = () => ({
  configType: "optimization",
  projectRevision: null,
  projectParameterStamp: null,
  selectedHistoryPath: null,
  cstPath: "",
  selectedHistoryTask: null,
  taskName: "Run_001",
  // 新工程没有任何预设的 CST 变量、结果树路径或目标频段。
  paramsList: [],
  targetsList: [],
  env: {
    useStableTime: true,
    stableTime: null,
    solverTimeout: 1800,
    pollInterval: 15,
  },
  algo: {
    type: "SAEA-GA", 
    nPop: 10, 
    nGen: 50,
    injectJson: "",

    // GA 专属参数
    ga: {
      recCode: "xovdp",
      pc: 0.7,
      mutCode: "mutuni",
      pm: 0.25,
      useAutoMut: false,
      autoMutRange: [30, 70],
    },

    // PSO 专属参数
    pso: {
      w: 0.8, // 惯性权重
      c1: 1.5, // 自我认知
      c2: 1.5, // 社会认知
    },

    // BO 专属参数（见 defaultBo）
    bo: defaultBo(),
  },
});
const config = reactive(blankOptimization());
const activeWaveTab = ref("");
const coldBoTypes = ["BO-COLD", "BO-ONLINE"];
const isColdBo = computed(() => coldBoTypes.includes(config.algo.type));
const boOverrides = computed(() => {
  const { physics, band, trust } = config.algo.bo;
  const rows = [];
  const add = (source, labels) => {
    for (const [key, label] of Object.entries(labels)) {
      if (source[key] != null) rows.push({ source, key, label: label + "=" + source[key] });
    }
  };
  add(physics.workingRatio, { rA: "阳极内半径", b: "磁场", n: "工作比腔数", rC: "阴极半径",
    multiplier: "工作比降分系数", f0: "工作比频率 (GHz)" });
  add(band, { cavities: "修复腔数" });
  add(trust, { shrink: "信赖域收缩" });
  return rows;
});
const clearBoOverrides = () => {
  for (const { source, key } of boOverrides.value) delete source[key];
};
const boParameterDecimals = computed(() => isColdBo.value ? config.algo.bo?.parameterDecimals : null);
const formatParameter = (value) => {
  if (!Number.isFinite(value) || Number.isInteger(value)) return value;
  return Number(value.toPrecision(12));
};
const runtimeTotal = ref(0);
// 某个角色现在对应的变量：用户改过就用改的，不然用默认名（默认名不在变量表里就算没指定）
const boRoleValue = (role) => {
  const chosen = config.algo.bo.roles[role];
  if (chosen) return config.paramsList.some(p => p.name === chosen) ? chosen : null;
  if (config.algo.bo.roleMode === "project") return null;
  const fallback = DEFAULT_ROLES[role];
  if (Object.values(config.algo.bo.roles).includes(fallback)) return null;
  return config.paramsList.some((p) => p.name === fallback) ? fallback : null;
};
const setBoRole = (role, name) => {
  if (name) config.algo.bo.roles[role] = name;
  else delete config.algo.bo.roles[role];
};
// 腔数框：敲进奇数取最近的偶数，敲了 0 或 1 就是 2，清空就是留空（引擎只收不小于 2 的偶数）
const setBoCavities = (value) => {
  const even = value == null ? null : Math.max(2, 2 * Math.round(value / 2));
  config.algo.bo.cavities = Number.isInteger(even) && even >= 2 ? even : null;
};
const addBoCustomRole = () => {
  if (config.algo.bo.customRoles.length < 12) {
    config.algo.bo.customRoles.push({ key: Math.random(), name: "", param: null, note: "" });
  }
};
const removeBoCustomRole = (key) => {
  const list = config.algo.bo.customRoles;
  const index = list.findIndex((item) => item.key === key);
  if (index >= 0) list.splice(index, 1);
};
const roleOptions = computed(() => config.paramsList.map((p) => ({
  label: p.opt ? p.name : `${p.name}（未参与优化）`,
  value: p.name,
})));
const currentRoleHint = (role) => (config.roleHints || []).find(h => h.role === role);
const roleOptionsFor = (role) => {
  const hint = currentRoleHint(role);
  if (!hint) return roleOptions.value;
  const suggested = new Map(hint.candidates.map(c => [c.name, c]));
  return roleOptions.value.map(option => {
    const item = suggested.get(option.value);
    if (!item) return option;
    const suffix = item.compatible === false ? " · 单位冲突" : "";
    return { ...option, disabled: item.compatible === false,
      label: `${option.label} · ${item.source} · ${item.unit || "单位待核对"}${suffix}` };
  }).sort((a, b) => Number(suggested.has(b.value)) - Number(suggested.has(a.value)));
};
const roleAdvice = (role) => {
  const hint = currentRoleHint(role);
  const chosen = boRoleValue(role);
  if (!hint) return "";
  const available = hint.candidates.filter(c => config.paramsList.some(p => p.name === c.name));
  const items = chosen ? available.filter(c => c.name === chosen) : available;
  if (!items.length) return "";
  const details = items.map(c => c.name + (c.compatible === false
    ? `（${c.unit} 与 ${hint.unit} 冲突）` : c.unit ? `（${c.unit}）` : `（请核对 ${hint.unit}）`));
  if (chosen) return items[0].compatible === true ? "" : details[0];
  return (hint.ambiguous ? "请辨别候选 " : "候选 ") + details.join("、");
};
// 选择用于进带、锁频和工作比的频率。未指定时与引擎一致，使用第一条有路径的频谱定值目标。
const isBoFrequencyTarget = (t) => (t.path ?? "").trim()
  && t.mode === "target" && ["freq_peak", "time_fft"].includes(t.extractMethod);
const boFrequencyOptions = computed(() => config.targetsList.filter(isBoFrequencyTarget)
  .map((t) => ({ label: t.name, value: t.name })));
const boFrequencyTarget = computed(() => config.targetsList.find((t) =>
  isBoFrequencyTarget(t) && (!config.algo.bo.frequencyMetric || t.name === config.algo.bo.frequencyMetric)));
const boBandWidth = computed(() => {
  const target = boFrequencyTarget.value;
  if (target?.tolerance == null || !Number.isFinite(Number(target.tolerance))) return null;
  let tolerance = Number(target.tolerance);
  if (target.constraints?.enable && target.constraints.max_diff != null) {
    tolerance = Math.min(tolerance, Number(target.constraints.max_diff));
  }
  if (!(tolerance > 0)) return null;
  const bounds = target.constraints;
  if (!bounds?.enable || (bounds.min == null && bounds.max == null)) return 2 * tolerance;
  const width = Math.min(target.target_val + tolerance, bounds.max ?? Infinity)
    - Math.max(target.target_val - tolerance, bounds.min ?? -Infinity);
  return width > 0 ? width : null;
});
const frequencyText = (value) => (value == null ? "" : Number(value.toPrecision(6)).toString());
// 开关开着、引擎这次却用不上的原因（空串 = 没有问题）。
// 进带、锁频、锚定都要有频率带，工作比约束的目标频率也从它取：没有“定值模式、频谱提取、带结果路径”的目标时都不生效
// （同 engine/bo_cold.py 的 frequency、band_width、f0）；工作比约束还要认得出哪个变量是电压。
// 开关照常能开：想先把配置填好、目标以后再补
// 预检可从已确认的工程记录恢复角色。只用返回值解释本次开关，不改写用户的显式映射。
const effectiveBoRole = role => {
  const resolved = plan.preview?.project?.roles;
  return resolved ? (resolved[role] || null) : boRoleValue(role);
};
const boVoltageWarning = computed(() => {
  const voltage = config.paramsList.find((p) => p.name === effectiveBoRole("voltage"));
  const lower = voltage?.opt ? voltage.min : voltage?.val;
  return lower != null && lower !== "" && Number(lower) <= 0
    ? "电压幅值（V）的固定值或优化下限须大于 0，本次不生效" : "";
});
const boIdleReasons = computed(() => {
  const bo = config.algo.bo;
  const noBand = boFrequencyTarget.value ? "" : bo.frequencyMetric
    ? "所选频率目标已失效，请重新选择" : "没有定值模式的频率目标，本次不生效";
  return {
    band: bo.band.enabled ? (noBand || (!bo.band.pullIn && !bo.band.rescue ? "未选择进带方式，本次不生效" : "")) : "",
    lock: bo.lock.enabled ? noBand : "",
    anchor: bo.anchor.radius == null ? "" : noBand,
    workingRatio: !bo.physics.workingRatio.enabled ? "" : (
      (bo.physics.workingRatio.f0 > 0 ? "" : noBand) || (effectiveBoRole("voltage") ? boVoltageWarning.value : "电压角色没有对应到参数，本次不生效")),
  };
});
const boRescueHint = computed(() => {
  if (!config.algo.bo.band.rescue) return "";
  if (boVoltageWarning.value) return boVoltageWarning.value;
  const optimized = role => config.paramsList.some(p => p.opt && p.name === effectiveBoRole(role));
  return optimized("cathode_radius") && optimized("voltage")
    ? "还需要阳极内半径、磁场和腔数。请核对角色映射与工程参数。"
    : "阴极半径、电压都必须是优化变量，本次不生效。";
});
const boBandText = computed(() => (boBandWidth.value == null
  ? "先配置频率目标" : `按带宽 ${frequencyText(boBandWidth.value)}`));
const boLockText = computed(() => (boBandWidth.value == null
  ? "先配置频率目标" : `带宽的 1/8，即 ${frequencyText(boBandWidth.value / 8)}`));
const boSoftText = "半个带宽";   // 框只有 110 像素宽，带宽数字写在下面那行说明里
const boSoftHint = computed(() => (boBandWidth.value == null
  ? "留空按半个带宽（先配置频率目标）" : `留空按半个带宽（${frequencyText(boBandWidth.value / 2)}）`));
const boDiscernibleText = computed(() => (boBandWidth.value == null
  ? "先配置频率目标" : `带宽的 1/3，即 ${frequencyText(boBandWidth.value / 3)}`));
// 名额的思考强度和模型下拉框的选项：后端配置的模型名字、接口认的档位（/api/llm/options，不带密钥）。
// 没取到时档位按 z.ai 文档的三档（GLM-5.4、GLM-5.3 系列只支持 low / high / max），模型只剩“默认”。
// loaded：后端答过一次。没答过（后端没开）时分不清“没配置大模型”和“连不上”，不提示
const QUOTA_EFFORT_LABELS = { low: "低", medium: "中", high: "高", max: "最大" };
const llmOptions = ref({ available: false, loaded: false, model: null, fallback: [], efforts: ["low", "high", "max"], windowTubes: [] });
const windowTubeWarning = computed(() => {
  const options = llmOptions.value.windowTubes;
  if (!options.length) return "未取得跨管对照列表，已有选择会保留，请检查后端连接或版本。";
  const selected = config.algo.bo.llmAssist.warmStart.windowTubes;
  const unknown = selected.filter((key) => !options.some((option) => option.value === key));
  return unknown.length ? `当前版本无法引用 ${unknown.join("、")}，请移除或重新选择。` : "";
});
const fetchLlmOptions = async () => {
  try {
    const { data } = await axios.get(`${API_BASE}/llm/options`);
    if (data && Array.isArray(data.efforts) && data.efforts.length) {
      llmOptions.value = {
        available: !!data.available,
        loaded: true,
        model: typeof data.model === "string" ? data.model : null,
        fallback: Array.isArray(data.fallback) ? data.fallback.filter((m) => typeof m === "string") : [],
        efforts: data.efforts,
        windowTubes: Array.isArray(data.windowTubes) ? data.windowTubes.filter(
          (o) => typeof o?.value === "string" && typeof o.label === "string") : [],
      };
    }
  } catch (err) {
    console.warn("读取大模型选项失败，按默认的三档显示:", err?.message || err);
  }
};
const quotaEffortOptions = computed(() => llmOptions.value.efforts.map((value) => ({
  value,
  label: `${QUOTA_EFFORT_LABELS[value] || value}${value === "high" ? "（默认）" : ""}`,
})));
// 模型下拉的第一项是“默认模型”（值用空串：后端不认 null，界面上也不和“没选”混在一起）
const quotaModelOptions = computed(() => [
  { value: "", label: llmOptions.value.model ? `默认模型（${llmOptions.value.model}）` : "默认模型" },
  ...llmOptions.value.fallback.map((value) => ({ value, label: value })),
]);
// 同名 CST 文件可能是另一根管。同路径才标为本工程，副本可按完整路径自行选择。
const sensitivitySourceOptions = computed(() => {
  const projectOf = projectPathKey;
  const rank = (t) => [Number(Boolean(projectOf(t.cst_path)) && projectOf(t.cst_path) === projectOf(config.cstPath)),
    Number((t.name || "").includes("敏感度"))];
  return [...historyTasks.value]
    .filter((t) => t.status !== "running")
    .sort((a, b) => rank(b)[0] - rank(a)[0] || rank(b)[1] - rank(a)[1])
    .map((t) => ({ value: t.id, label: `${rank(t)[0] ? "本工程 · " : "别的工程 · "}${t.name || t.id}（${t.id}）${rank(t)[0] || !t.cst_path ? "" : " " + t.cst_path}` }));
});
// 联合扰动的一个点引擎留不留：往 step 的方向挪，哪个变量挪不动（基准值就贴着那一侧的上下限）这个点就跳过
// （同 engine/bo_cold.py 的 _initial_points）。按 2 位小数取值时，引擎先把上下限和基准值收到网格上再比
// （下限向上取、上限向下取、基准值取最近的，同 _parameter_grid）
const boJointKept = (first, second, direction) => [first, second].every((p) => {
  if (![p.min, p.max, p.val].every(Number.isFinite)) return true;
  if (config.algo.bo?.parameterDecimals !== 2) {
    return direction > 0 ? p.val < p.max : p.val > p.min;
  }
  const scaled = (value) => Math.round(value * 100 * 1e6) / 1e6;   // 去掉二进制小数的尾数（0.07 × 100 = 7.000000000000001）
  const low = Math.ceil(scaled(p.min)) / 100;
  const high = Math.floor(scaled(p.max)) / 100;
  const val = Math.sign(p.val) * Math.round(Math.abs(scaled(p.val))) / 100;
  return direction > 0 ? val < high : val > low;
});
// 开局要仿真的点数，和引擎一致：基准 1 个 + 铺开点 + 联合扰动（每对 2 个）。
// 联合扰动按物理角色配对：腔尺寸配缝角、阴极配电压；一对都配不上而优化变量多于 1 个时，引擎取前两个变量配一对。
// 重复的铺开点引擎会跳过，所以铺开点那部分是上限。
const coldBoInitialBudget = computed(() => {
  const names = config.paramsList.filter((p) => p.opt).map((p) => p.name);
  const param = (name) => config.paramsList.find((p) => p.name === name);
  const optimized = (role) => names.includes(boRoleValue(role));
  const pairs = [["cavity_radius", "slot_angle"], ["cathode_radius", "voltage"]]
    .filter(([a, b]) => optimized(a) && optimized(b))
    .map(([a, b]) => [param(boRoleValue(a)), param(boRoleValue(b))]);
  const joint = config.algo.bo?.jointPerturbation === false ? 0
    : (pairs.length ? pairs : (names.length > 1 ? [[param(names[0]), param(names[1])]] : []))
      .reduce((sum, [a, b]) => sum + [-1, 1].filter((direction) => boJointKept(a, b, direction)).length, 0);
  return 1 + (config.algo.bo?.hybridRandom ?? 12) + joint;
});
// 历史复验：同一工程改目标之后重测的点数（bo.reuse.verify）。默认 0 = 只重判不新增仿真。
// 界面上的预算和引擎的 max_calls 同口径：复验点排在开局之前，也是真实仿真
const coldBoReuseBudget = computed(() => (config.algo.bo?.reuse?.enabled === false ? 0
  : (config.algo.bo?.reuse?.verify ?? 0)));
const coldBoBudget = computed(() => coldBoReuseBudget.value + coldBoInitialBudget.value +
  (config.algo.nGen || 0) + (config.algo.bo?.confirmationCount ?? BO_CONFIRM_COUNT));
const totalGen = computed(() => runtimeTotal.value || (isColdBo.value ? coldBoBudget.value : config.algo.nGen));
// 状态条上显示的步数。接力任务的点号接着上一次往下编（例如 31 到 43），而总预算是本次的步数，
// 直接拿点号去除会显示成 43 / 13，所以按“本次走了几步”算；普通任务等于点号本身。
const doneSteps = computed(() => {
  if (!isColdBo.value || trendAxisData.length === 0) return currentGen.value;
  return Math.max(1, currentGen.value - trendAxisData[0] + 1);
});
const boMetricOptions = computed(() => config.targetsList.filter((t) => t.path?.trim())
  .map((t) => ({ label: t.name, value: t.name })));
const boObjectiveOptions = computed(() => boMetricOptions.value.filter((option) => config.targetsList.some(
  (t) => t.name === option.value && ["maximize", "minimize"].includes(t.mode),
)));
const boAutoObjectiveLabel = computed(() => {
  const target = coldBoObjective({ targetsList: config.targetsList.filter((t) => t.path?.trim()) });
  return target ? "自动选择 " + target.name : "请先配置最大化或最小化目标";
});
const chooseOptimizer = (type) => {
  if (isRunning.value) return;
  // BO-ONLINE 是清洗前的名字，现在和 BO-COLD 是同一套引擎
  if (type === "BO-ONLINE") type = "BO-COLD";
  if (type === "BO-COLD" && !isColdBo.value) config.algo.nGen = 30;
  if (config.algo.type !== type) runtimeTotal.value = 0;
  config.algo.type = type;
};

const spectrumFrequencyUnits = unitOptions("frequency");
const fftFrequencyUnits = unitOptions("frequency", true);
const EXTRACT_OPTIONS_MAX_MIN = [
  { label: "稳态后求均值", value: "time_mean" },
  { label: "读取单值标量", value: "0d_scalar" },
];
const EXTRACT_OPTIONS_DISPLAY = [
  { label: "稳态后求均值", value: "time_mean" },
  { label: "寻找最大主峰", value: "freq_peak" },
  { label: "稳态端口 FFT", value: "time_fft" },
  { label: "读取单值标量", value: "0d_scalar" },
  { label: "带宽计算", value: "bandwidth" },
  { label: "指定频率读取", value: "freq_point" },
];
const getTargetExtractOptions = (mode) => {
  if (isColdBo.value) return EXTRACT_OPTIONS_DISPLAY;
  if (mode === "maximize" || mode === "minimize") return EXTRACT_OPTIONS_MAX_MIN;
  if (mode === "target") return EXTRACT_OPTIONS_DISPLAY.filter(t => ["freq_peak", "time_fft"].includes(t.value));
  return EXTRACT_OPTIONS_DISPLAY;
};
const setExtraction = (target, method) => {
  editMeasurement(target, "extractMethod", method);
  if (method !== "freq_point") target.require_extremum = false;
  if (["freq_peak", "time_fft"].includes(method)) target.sourceFrequencyUnit ??= "GHz";
  else delete target.sourceFrequencyUnit;
  const c = target.constraints;
  if (method !== "time_mean") c.max_fluc = null;
  if (target.mode !== "target" || !["freq_peak", "time_fft"].includes(method)) {
    c.max_side_ratio = null;
    if (config.algo.bo.frequencyMetric === target.name) config.algo.bo.frequencyMetric = null;
  }
};
const handleTargetModeChange = (target, mode) => {
  target.mode = mode;
  const options = getTargetExtractOptions(mode);
  const defaultFrequency = mode === "target" && !["freq_peak", "time_fft"].includes(target.extractMethod);
  setExtraction(target, defaultFrequency ? "freq_peak"
    : options.some(o => o.value === target.extractMethod) ? target.extractMethod : options[0].value);
  if (mode === "display_only") target.constraints.enable = false;
  if (mode === "target") target.constraints.min = target.constraints.max = null;
  else target.constraints.max_diff = null;
  const bo = config.algo.bo;
  if (bo.objective === target.name && !["maximize", "minimize"].includes(mode)) bo.objective = null;
  if (bo.frequencyMetric === target.name && mode !== "target") bo.frequencyMetric = null;
};
const renameTarget = (target, value) => {
  const bo = config.algo.bo;
  if (bo.objective != null && bo.objective === target.name) bo.objective = value;
  if (bo.frequencyMetric != null && bo.frequencyMetric === target.name) bo.frequencyMetric = value;
  target.name = value;
};

const addTarget = (fields = {}) => {
  config.targetsList.push({
    id: generateId(),
    name: "新目标",
    path: "",
    mode: "maximize",
    extractMethod: "time_mean",
    multiplier: 1.0,
    reference_scale: 1.0,
    weight: 1.0,
    target_val: 0.0,
    tolerance: 0.0,
    // 带宽计算参数
    bw_threshold: -10.0,
    bw_compare: "less",
    bw_freq_range: null,
    // 指定频率读取参数
    target_freq: null,
    freq_interp: true,
    require_extremum: false,
    extremum_type: "min",
    constraints: {
      enable: false,
      fluc_type: "relative",
      min: null,
      max: null,
      max_diff: null,
      max_fluc: null,
      max_side_ratio: null,
    },
    ...fields,
  });
};

const removeTarget = (id) => {
  const idx = config.targetsList.findIndex((t) => t.id === id);
  if (idx !== -1) {
    const [removed] = config.targetsList.splice(idx, 1);
    if (isCompanion(removed) || config.algo.bo.objective === removed.name) forgetCompanion(config.targetsList);
    if (config.algo.bo.objective === removed.name) config.algo.bo.objective = null;
    if (config.algo.bo.frequencyMetric === removed.name) config.algo.bo.frequencyMetric = null;
  }
};

const generateInjectTemplate = () => {
  const template = {};
  config.paramsList.forEach((p) => {
    if (p.opt) {
      template[p.name] = p.val;
    }
  });
  // 格式化为 JSON 字符串并写入输入框
  config.algo.injectJson = JSON.stringify(template, null, 2);
  message.success("变量模板已生成，请在此基础上修改数值");
};

// 只有当前工程的最后一次请求可以回填。历史任务与运行中接管也走同一套映射。
let configRequest = 0;
let variableRequest = 0;
let boundProject = "";
const projectLoading = ref(false);
const variablesLoading = ref(false);
const configBusy = computed(() => projectLoading.value || variablesLoading.value || isLoadingHistory.value || isResuming.value);
const projectPathKey = (path) => {
  const value = String(path || "").trim().replace(/\\/g, "/");
  return /^(?:[a-z]:|\/\/)/i.test(value) ? value.toLowerCase() : value;
};

const invalidateProjectRequests = () => {
  ++configRequest;
  ++variableRequest;
  projectLoading.value = variablesLoading.value = false;
};
const editorFor = (saved, path) => {
  const blank = blankOptimization();
  blank.cstPath = path || "";
  blank.projectRevision = saved.projectRevision || null;
  blank.projectParameterStamp = saved.projectParameterStamp || null;
  blank.roleHints = [];
  blank.selectedHistoryPath = path || null;
  blank.taskName = saved.taskName || blank.taskName;
  // 旧任务关闭截取时输入框中的数字从未生效，不能替用户把它当成新任务的统计起点。
  const start = saved.env?.stableTime;
  blank.env = {
    ...blank.env, ...saved.env, useStableTime: true,
    stableTime: saved.env?.useStableTime !== false && Number.isFinite(start) && start >= 0 ? start : null,
  };
  applySavedAlgo(saved.algo, blank);
  // 条目 ID 只用作界面键。旧记录可能没有 ID 或 ID 重复，不能按缺失的 ID 删除别的目标。
  blank.paramsList = (Array.isArray(saved.paramsList) ? saved.paramsList : [])
    .map((p) => ({ ...p, id: generateId() }));
  blank.targetsList = (Array.isArray(saved.targetsList) ? saved.targetsList : [])
    .map((t) => ({
      ...t, id: generateId(), multiplier: t.multiplier ?? 1,
      ...(["freq_peak", "time_fft"].includes(t.extractMethod) ? { sourceFrequencyUnit: t.sourceFrequencyUnit ?? "GHz" } : {}),
      bw_threshold: t.bw_threshold ?? -10, bw_compare: t.bw_compare || "less",
      bw_freq_range: t.bw_freq_range ?? null, target_freq: t.target_freq ?? null,
      freq_interp: t.freq_interp ?? true, require_extremum: t.require_extremum ?? false,
      extremum_type: t.extremum_type || "min",
      constraints: { enable: false, fluc_type: "relative", min: null, max: null,
        max_diff: null, max_fluc: null, max_side_ratio: null, ...t.constraints },
    }));
  return blank;
};
const applyProjectConfig = (saved, path, keepBo = false) => {
  const editor = editorFor(saved, path);
  importBackup.value = null;
  boundProject = projectPathKey(path);
  Object.assign(config, editor, { selectedHistoryTask: config.selectedHistoryTask });
  if (keepBo) chooseOptimizer("BO-COLD");
  activeWaveTab.value = config.targetsList[0]?.name || "";
};

const clearProjectResults = () => {
  displayedTaskId.value = "";
  logs.value = [];
  currentGen.value = runtimeTotal.value = 0;
  ++inspectorRequestToken;
  for (const obj of [bestMetrics, trendSeriesData, allDataPool, telemetryData]) {
    for (const key of Object.keys(obj)) delete obj[key];
  }
  trendAxisData.length = scatterDataArrayRaw.length = 0;
  scatterFilterScore.value = null;
  Object.assign(scatterConfig, { xAxis: "", yAxis: "", color: "score" });
  for (const chart of [inspectorChart, scatterChart, trendChart]) {
    chart?.hideLoading();
    chart?.clear();
  }
};

const tryLoadConfig = async (path) => {
  const request = ++configRequest;
  if (!path) return;
  projectLoading.value = true;
  const stale = () => request !== configRequest || config.cstPath !== path || isPageUnmounting || isRunning.value;
  try {
    const { data } = await axios.post(`${API_BASE}/load_config`, {
      cstPath: path, configType: "optimization",
    });
    if (stale()) return;
    const revisionChanged = config.projectRevision && data.projectRevision && config.projectRevision !== data.projectRevision;
    if (data.status === "project_changed" || (revisionChanged && data.status === "not_found")) {
      const previousType = config.algo.type;
      applyProjectConfig({}, path);
      chooseOptimizer(previousType);
      clearProjectResults();
      config.projectRevision = data.projectRevision || null;
      message.warning(data.status === "project_changed" ? data.message : "工程内容已更换，请重新读取变量并核对目标。");
      return;
    }
    if (data.status === "not_found") {
      config.projectRevision = data.projectRevision || null;
      message.info("该工程没有已保存的优化配置，请核对变量和目标。");
      return;
    }
    if (data.status !== "success" || !data.config) {
      message.error(data.message || "读取工程配置失败");
      return;
    }
    const saved = data.config;
    if ((saved.configType && saved.configType !== "optimization") ||
        (saved.cstPath && projectPathKey(saved.cstPath) !== projectPathKey(path))) {
      message.warning("存档的用途或工程路径与当前选择不同，已跳过自动载入。");
      return;
    }
    applyProjectConfig(saved, path, route.query.bo === "online" && isColdBo.value);
    config.projectRevision = data.projectRevision || saved.projectRevision || null;
    sortVariables();
    if (data.legacyConfig) message.warning("旧配置只记录了工程路径，请核对是否仍为同一份工程。");
    else message.success("已自动加载专属配置");
  } catch (err) {
    if (!stale()) message.error("读取工程配置失败，请确认路径后重试。");
  } finally {
    if (request === configRequest) projectLoading.value = false;
  }
};

const syncPath = (value) => {
  if (isRunning.value || isResuming.value || prechecking.value) return;
  const path = String(value || "").trim();
  const key = projectPathKey(path);
  config.cstPath = path;
  if (boundProject === key && !projectLoading.value && !isLoadingHistory.value) return;
  ++historyRequest;
  isLoadingHistory.value = false;
  invalidateProjectRequests();
  if (boundProject && boundProject !== key) {
    // 同名变量也不能沿用另一根管子的基准值、范围、角色与腔数。
    const previousType = config.algo.type;
    applyProjectConfig({}, path);
    chooseOptimizer(previousType);
    clearProjectResults();
  }
  boundProject = key;
  config.selectedHistoryTask = null;
  tryLoadConfig(path);
  fetchModelPreview();
};
const addVariable = () => {
  config.paramsList.push({
    id: generateId(),
    name: "new_var",
    min: 0.0,
    max: 10.0,
    val: 5.0,
    opt: false,
  });
};
const removeVariable = (id) => {
  const idx = config.paramsList.findIndex((p) => p.id === id);
  if (idx !== -1) config.paramsList.splice(idx, 1);
};
const movingVarId = ref(null);
let varSettleTimer = null;

const sortVariables = () => {
  config.paramsList.sort((a, b) => {
    if (a.opt === b.opt) return 0;
    return a.opt ? -1 : 1;
  });
};

const handleVarModeChange = (item) => {
  if (varSettleTimer) {
    window.clearTimeout(varSettleTimer);
    varSettleTimer = null;
  }

  const currentIdx = config.paramsList.findIndex((p) => p.id === item.id);
  const nextOrder = [...config.paramsList].sort((a, b) => {
    if (a.opt === b.opt) return 0;
    return a.opt ? -1 : 1;
  });
  const targetIdx = nextOrder.findIndex((p) => p.id === item.id);

  if (currentIdx === targetIdx) {
    movingVarId.value = null;
    return;
  }

  movingVarId.value = item.id;
  sortVariables();
  varSettleTimer = window.setTimeout(() => {
    movingVarId.value = null;
    varSettleTimer = null;
  }, 500);
};

// 从 CST 导入变量：原有的变量（按名字认）保留填好的范围、基准值和是否参与优化；
// CST 里新出现的按 ±50% 猜一个范围加在后面；CST 里已经没有的去掉，并在提示里说明
const guessRange = (value) => {
  if (value === 0) return [-10.0, 10.0];
  return value > 0 ? [value * 0.5, value * 1.5] : [value * 1.5, value * 0.5];
};
const readFromCST = async () => {
  const path = config.cstPath;
  if (!path) return message.warning("请先填写 CST 项目路径！");
  if (configBusy.value || isRunning.value) return;
  const request = ++variableRequest;
  variablesLoading.value = true;
  message.loading("正在扫描 CST 变量...");
  try {
    const res = await axios.post(`${API_BASE}/parse_cst_params`, { cstPath: path });
    if (variableRequest !== request || isPageUnmounting || config.cstPath !== path || isRunning.value) return;
    if (res.data.status === "success") {
      const params = Object.entries(res.data.params);
      if (!params.length || params.some(([, value]) => !Number.isFinite(value))) {
        message.warning("没有读到可用的完整数值变量表，保留当前配置。");
        return;
      }
      if (config.projectRevision && res.data.projectRevision && config.projectRevision !== res.data.projectRevision) {
        const previousType = config.algo.type;
        applyProjectConfig({}, path);
        chooseOptimizer(previousType);
        clearProjectResults();
        message.warning("工程文件已变化，已清除旧配置。请核对新变量的范围和结果路径。");
      }
      config.projectRevision = res.data.projectRevision || null;
      config.projectParameterStamp = res.data.projectParameterStamp || null;
      config.roleHints = Array.isArray(res.data.roleHints) ? res.data.roleHints : [];
      const names = new Set(params.map(([name]) => name));
      // 原有的按原顺序排在前面，新导入的在后面
      const kept = config.paramsList.filter((p) => names.has(p.name));
      const dropped = config.paramsList.filter((p) => !names.has(p.name)).map((p) => p.name);
      const keptNames = new Set(kept.map((p) => p.name));
      const added = [];
      for (const [name, value] of params) {
        if (keptNames.has(name)) continue;
        const [min, max] = guessRange(value);
        added.push({
          id: generateId(),
          name,
          min, max,
          val: value,
          opt: false, // 默认不优化，由用户手动勾选
        });
      }
      config.paramsList.splice(0, config.paramsList.length, ...kept, ...added);
      const note = dropped.length
        ? `；CST 里已经没有的 ${dropped.length} 个去掉了（${dropped.join("、")}）`
        : "";
      message.success(`CST 里共 ${params.length} 个变量：保留 ${kept.length} 个原有设置，新增 ${added.length} 个${note}`);
    } else {
      message.warning(res.data.message);
    }
  } catch (err) {
    if (variableRequest === request && !isPageUnmounting && config.cstPath === path) {
      message.error(err.response?.data?.message || "变量读取失败，请检查后端连接");
    }
  } finally {
    if (variableRequest === request) variablesLoading.value = false;
  }
};

const checkStableTime = () => {
  const start = config.env?.stableTime;
  if (Number.isFinite(start) && start >= 0) return true;
  openConfigWorkspace("targets");
  message.warning("请在“目标与环境”中填写起振时间，按 CST 原时间轴单位输入非负数。");
  return false;
};

const saveConfig = async () => {
  if (isColdBo.value && !await canUseDraft("save")) return;
  if (!config.cstPath) {
    message.warning("请先填写 CST 路径再保存！");
    return;
  }
  if (!checkStableTime()) return;
  try {
    const path = config.cstPath;
    const res = await axios.post(`${API_BASE}/save_config`, buildConfigPayload());
    if (config.cstPath !== path) return;
    if (res.data.status === "success") {
      importBackup.value = null;
      if (res.data.projectRevision) config.projectRevision = res.data.projectRevision;
      message.success("该配置已保存！");
    }
  } catch (err) {
    message.error(`保存失败：${errorText(err, err.message)}`);
  }
};

const triggerFileInput = async () => {
  message.loading("正在唤起系统资源管理器，请在弹窗中选择...");
  try {
    const payload = isTauriDesktop()
      ? await browseFile({
          title: "选择 CST 工程文件",
          extensions: [".cst"],
        })
      : (await axios.get(`${API_BASE}/browse_cst`)).data;

    if (payload.status === "success") {
      syncPath(payload.path);
      message.success("已成功获取路径！");
    } else if (payload.status === "cancelled") {
      message.info("已取消选择");
    } else {
      message.error("提取路径失败: " + payload.message);
    }
  } catch (err) {
    console.error(err);
    message.error("无法唤起资源管理器，请检查后台 Python 是否报错！");
  }
};

const isRunning = ref(false);
const reviewRevision = ref(0);
const MagicWorkbench = defineAsyncComponent(() => import("../components/magic/MagicWorkbench.vue"));
const reviewOpen = ref(false);
const reviewPage = ref("new"), reviewRun = ref("");
function openReview(run = "", page = "new") {
  reviewPage.value = page;
  reviewRun.value = run;
  reviewOpen.value = true;
}
const canReviewMagic = computed(() => !isRunning.value && !!displayedTaskId.value &&
  historyTasks.value.some(t => t.id === displayedTaskId.value && t.status === "completed"
    && coldBoTypes.includes(t.config_json?.algo?.type)));
watch(displayedTaskId, () => { reviewOpen.value = false; });
const magicReview = ref(null);
const magicVisible = ref(false);
const magicActive = computed(() => isRunning.value && ["running", "preparing"].includes(magicReview.value?.status));
watch([displayedTaskId, isRunning], ([id,running], [oldId,wasRunning]) => {
  if (id !== oldId || (running && !wasRunning)) {
    magicReview.value = null;
    magicVisible.value = false;
  }
}, { flush:"sync" });
const currentGen = ref(0);

// BO 阶段指示器：按当前这个点记录的阶段（基准、开局设计、选点、复核）。
// 点号在接力任务里是接着上一次往下编的，所以“第几个”按记录里数，不用点号减。
const BO_PHASE_LABELS = { reuse: "历史复验", baseline: "基准点", sensitivity: "开局设计", search: "逐点选点", confirmation: "复核验证" };
const pointBo = (gen) => scatterDataArrayRaw.find(
  (item) => Number(item.gen) === Number(gen),
)?.metrics?._bo;
const countPhaseUpTo = (phase, gen) => {
  const seen = new Set();
  let count = 0;
  for (const item of scatterDataArrayRaw) {
    const g = Number(item.gen);
    if (g <= gen && item.metrics?._bo?.phase === phase && !seen.has(g)) {
      seen.add(g);
      count++;
    }
  }
  return count;
};
const boPhaseLabel = computed(() => {
  if (!isColdBo.value || !currentGen.value) return "";
  return BO_PHASE_LABELS[pointBo(currentGen.value)?.phase] || "";
});
const boPhaseDetail = computed(() => {
  const phase = pointBo(currentGen.value)?.phase;
  if (!boPhaseLabel.value || !phase) return "";
  const initial = coldBoInitialBudget.value;
  if (phase === "sensitivity") return `第 ${countPhaseUpTo("sensitivity", currentGen.value)}/${Math.max(0, initial - 1)} 个`;
  if (phase === "search") {
    // 选点步一共有几个：跑完的任务直接数记录（接力任务的配置里写的是原任务的步数，对不上）；
    // 还在跑的按配置算，已经跑过的步数比它多时以记录为准
    const done = countPhaseUpTo("search", Infinity);
    const recorded = countPhaseUpTo("reuse", Infinity) + countPhaseUpTo("confirmation", Infinity);
    const planned = config.algo.nGen || Math.max(0, runtimeTotal.value - initial - recorded
      - (config.algo.bo?.confirmationCount ?? BO_CONFIRM_COUNT));
    const total = historyTasks.value.find((t) => t.id === displayedTaskId.value)?.status === "completed"
      ? done
      : Math.max(done, planned);
    return `第 ${countPhaseUpTo("search", currentGen.value)}/${total} 步`;
  }
  return "";
});
const bestMetrics = reactive({});
const logs = ref(["[SYSTEM] WAITING FOR SAEA TASKS."]);
const logWindowRef = ref(null);
const logOpen = ref(false);
// 日志条收起时只露最新一行；日志内容带颜色标签，这里去掉标签只留文字
const latestLogText = computed(() =>
  (logs.value[logs.value.length - 1] || "").replace(/<[^>]+>/g, "").trim(),
);
const telemetryData = reactive({});
const boStatusLabels = { sampled: "已采样", feasible: "达标", infeasible: "未达标", unavailable: "指标缺失",
  solve_error: "求解失败", interrupted: "中断" };
const boDisplayStatus = ({ phase, status }) => {
  if (["baseline", "sensitivity"].includes(phase) && ["feasible", "infeasible"].includes(status)) {
    return "sampled";
  }
  return status;
};
const modelImageUrl = ref("");
const isFetchingImage = ref(false);
const allDataPool = reactive({});
let scatterDataArrayRaw = reactive([]);
const autoTrackLatest = ref(true);
const inspectGen = ref(1);
const inspectInd = ref(1);
const waveformRequests = new Map();
let inspectorRequestToken = 0;

// 点的来历缩成几个字：联合扰动带着两个变量名，名额带着提议者和角色，都太长
const BO_SOURCE_SHORT = { "基准结构 / 候选电压": "复算·换结构", "候选结构 / 基准电压": "复算·换电压" };
const boSourceShort = (label) => {
  if (!label) return "";
  label = boLabelDisplay(label);
  if (BO_SOURCE_SHORT[label]) return BO_SOURCE_SHORT[label];
  if (label.startsWith("联合扰动")) return "联合扰动";
  if (label.startsWith("名额·")) return label.slice(3) || "名额";
  return label;
};
// 点号下拉里带上每个点的来历（只对逐点选点的 BO）
const genOptions = computed(() =>
  Object.keys(allDataPool).map((g) => {
    const source = boSourceShort(pointBo(g)?.label);
    return {
      label: isColdBo.value ? `${g}${source ? ` · ${source}` : ""}` : `Gen ${g}`,
      value: parseInt(g),
    };
  }),
);
const indOptions = computed(() => {
  if (!allDataPool[inspectGen.value]) return [];
  return Object.keys(allDataPool[inspectGen.value]).map((i) => ({
    label: `No.${i}`,
    value: parseInt(i),
  }));
});

// 提取当前正在查看的参数组
const indexColdBoPoints = (points) => {
  if (!isColdBo.value) return;
  for (const { gen, ind, params } of points) {
    allDataPool[gen] ??= {};
    allDataPool[gen][ind] ??= { params, has_waveform: false };
  }
};
const latestByAttempt = (points) => points.reduce((last, point) => (
  !last || point.gen > last.gen ? point : last
), null);
const selectLatestColdBoPoint = () => {
  if (!isColdBo.value) return;
  const latest = latestByAttempt(scatterDataArrayRaw);
  if (latest) {
    inspectGen.value = latest.gen;
    inspectInd.value = latest.ind;
  }
};

const inspectedMetrics = computed(() => scatterDataArrayRaw.find(
  (item) => Number(item.gen) === Number(inspectGen.value) && Number(item.ind) === Number(inspectInd.value),
)?.metrics);
const inspectedBO = computed(() => inspectedMetrics.value?._bo);
const inspectedSource = computed(() => boSourceShort(inspectedBO.value?.label));
const inspectedParams = computed(() => {
  if (
    allDataPool[inspectGen.value] &&
    allDataPool[inspectGen.value][inspectInd.value]
  ) {
    return allDataPool[inspectGen.value][inspectInd.value].params;
  }
  return null;
});

// ========================================================
// ECharts 初始化与渲染
// ========================================================
const inspectorChartRef = ref(null);
const scatterChartRef = ref(null);
const trendChartRef = ref(null);

let inspectorChart = null;
let scatterChart = null;
let scatterCardFullscreen = false; // 散点卡是不是在全屏里；变了就要重建图表，给悬浮框换挂载位置
let trendChart = null;
let inspectorResizeObserver = null;
let scatterResizeObserver = null;
let trendResizeObserver = null;
// 色标的 “Max / Min” 和顶部两枚图标高度是固定的，色条太长就会叠上去，所以色条长度按画布高度算
const scatterBarHeight = () => {
  const h = scatterChart ? scatterChart.getHeight() : 0;
  return Math.max(16, Math.min(84, h - 124));
};
// 散点图改完尺寸后，色条长度要跟着重算
const resizeScatter = () => {
  if (!scatterChart) return;
  scatterChart.resize();
  scatterChart.setOption({ visualMap: { itemHeight: scatterBarHeight() } });
};

// 散点图本体：建图表、放默认配置、挂点击事件。进页面和卡片进出全屏时都调它（悬浮框挂在哪里见 scatterTooltipHost）
const createScatterChart = () => {
  const textColor = getThemeColor();
  const axisLineStyle = { lineStyle: { color: getGridColor(), type: "dashed" } };
  const axisLabelStyle = { color: textColor, fontFamily: "monospace" };

  if (scatterChart) {
    echarts.dispose(scatterChartRef.value);
  } 
  scatterChart = echarts.init(scatterChartRef.value, CHART_THEME);
  if (!scatterResizeObserver) {
    scatterResizeObserver = new ResizeObserver(() => {
      resizeScatter();
    });
    scatterResizeObserver.observe(scatterChartRef.value);
  }

  // 先放两个轴名占位，有数据后 refreshScatterFilter 会换成实际选的轴
  const xName = isColdBo.value ? "仿真点序号" : "代数";
  const yName = config.targetsList[0]?.name || "指标";

  scatterChart.setOption(
    {
      backgroundColor: "transparent",
      toolbox: {
        feature: {
          restore: {
            title: "恢复默认视图",
          },
          saveAsImage: {
            title: "导出图片",
            pixelRatio: 2,
            backgroundColor: "transparent",
          },
        },
        right: 15,
        top: 10,
        iconStyle: { borderColor: textColor },
      },
      tooltip: {
        trigger: "item",
        ...getTooltipStyle(),
        // 悬浮框不放在图表容器里：点靠上、靠右时不会被卡片裁掉。挂在哪由 scatterTooltipHost 定，放在哪由 scatterTooltipPosition 定
        appendTo: scatterTooltipHost(),
        position: scatterTooltipPosition,
        formatter: function (params) {
          const d = params.data; // [xVal, yVal, score, gen, ind, metricsDict, paramDict]

          let metricsHtml = "";
          for (let k in d[5]) {
            if (k === "_bo") continue;
            metricsHtml += `${k}: <span style="color:#22a87a; font-weight:bold">${valueNumber(d[5][k])}</span><br/>`;
          }

          let paramHtml = "";
          if (d[6]) {
            for (let k in d[6]) {
              const val = d[6][k];
              const pConfig = config.paramsList.find((p) => p.name === k);
              const isOptInUI = pConfig && pConfig.opt;
              if (isOptInUI) {
                const displayVal = formatParameter(val);
                paramHtml += `${k}: <span style="color:#3b82f6">${displayVal}</span><br/>`;
              }
            }
          }

          return `<div style="font-family: var(--font-mono);">
                  <b>${isColdBo.value ? `第 ${d[3]} 点${boSourceShort(d[5]?._bo?.label) ? " · " + boSourceShort(d[5]._bo.label) : ""}` : `Gen ${d[3]} - No.${d[4]}`}</b><br/>
                  ${d[5]._bo ? `CST · ${boStatusLabels[boDisplayStatus(d[5]._bo)] || "—"}<br/>` : ""}
                  ${rawScoreLabel(config)}: <span style="color:#ef4444">${d[7] == null ? "—" : formatScore(d[7])}</span><br/>
                  <hr style="margin:4px 0; border:0; border-top:1px dashed rgba(255,255,255,0.2)" />
                  ${metricsHtml}
                  <hr style="margin:4px 0; border:0; border-top:1px dashed rgba(255,255,255,0.2)" />
                  <span style="font-size:13px; color:var(--n-text-color-3);">[Opt Params]</span><br/>
                  ${paramHtml || "<span style='color: gray; font-size: 13px;'>暂无参数</span>"}
                </div>`;
        },
      },
      grid: { top: 36, right: 88, bottom: 44, left: 76 },
      xAxis: {
        type: "value",
        name: xName,
        nameLocation: "middle",
        nameGap: 26,
        splitLine: axisLineStyle,
        axisLabel: axisLabelStyle,
        scale: true,
      },
      yAxis: {
        type: "value",
        name: yName,
        splitLine: axisLineStyle,
        axisLabel: axisLabelStyle,
        scale: true,
      },
      visualMap: {
        seriesIndex: 0,
        dimension: 2, 
        orient: "vertical",
        itemHeight: scatterBarHeight(),
        right: 12,
        top: "middle",
        text: ["Max", "Min"],
        textStyle: { color: textColor },
        calculable: true,
        // 还没有数据时按数据算极值会得到 NaN，先给一对占位数字；有数据后 updateScatterChart 会换成真实极值
        min: 0,
        max: 1,
        inRange: {
          color: [
            "#313695",
            "#74add1",
            "#e0f3f8",
            "#fdae61",
            "#f46d43",
            "#a50026",
          ],
        },
      },
      series: [
        {
          name: "Individuals",
          type: "scatter",
          symbolSize: 10,
          itemStyle: {
            opacity: 0.8,
            borderColor: "var(--n-card-color)",
            borderWidth: 1,
          },
          data: [],
        },
        { name: "无有效得分", type: "scatter", symbolSize: 9,
          itemStyle: { color: "#8c95a5", opacity: 0.75 }, data: [] },
      ],
    },
    true,
  );

  scatterChart.on("click", function (params) {
    autoTrackLatest.value = false;
    inspectGen.value = params.data[3];
    inspectInd.value = params.data[4];
    updateInspectorChart();
  });
};

const initCharts = () => {
  if (isPageUnmounting) return;
  const textColor = getThemeColor();
  const gridLineColor = getGridColor();
  const echartsGridConfig = { top: 40, right: 40, bottom: 40, left: 60 };
  const axisLineStyle = { lineStyle: { color: gridLineColor, type: "dashed" } };
  const axisLabelStyle = { color: textColor, fontFamily: "monospace" };

  // 1. 波形审查台
  if (inspectorChartRef.value) {
    if (inspectorChart) {
      echarts.dispose(inspectorChartRef.value);
    } 
    inspectorChart = echarts.init(inspectorChartRef.value, CHART_THEME);
    if (!inspectorResizeObserver) {
      inspectorResizeObserver = new ResizeObserver(() => {
        if (inspectorChart) inspectorChart.resize();
      });
      inspectorResizeObserver.observe(inspectorChartRef.value);
    }
  }
  // 2. 帕累托散点云图
  if (scatterChartRef.value) createScatterChart();

  // ==========================================
  // 3. 代数最优收敛趋势图 (动态多Y轴)
  // ==========================================
  if (trendChartRef.value) {
    if (trendChart) {
      echarts.dispose(trendChartRef.value);
    } 
    trendChart = echarts.init(trendChartRef.value, CHART_THEME);
    if (!trendResizeObserver) {
      trendResizeObserver = new ResizeObserver(() => {
        if (trendChart) trendChart.resize();
      });
      trendResizeObserver.observe(trendChartRef.value);
    }

    // 动态生成 Y 轴和折线 Series
    const yAxisArr = [];
    const seriesArr = [];
    const colors = ["#22a87a", "#f59e0b", "#3b82f6", "#8b5cf6", "#ef4444"];

    config.targetsList.forEach((t, idx) => {
      const c = colors[idx % colors.length];
      const isLeft = idx % 2 === 0;
      // 同一侧的第几根轴：第二根起向外错开 50px，轴名也上下错开，免得叠在一起
      const level = Math.floor(idx / 2);
      const offset = level * 50;

      yAxisArr.push({
        type: "value",
        name: t.name,
        position: isLeft ? "left" : "right",
        offset: offset,
        splitLine: idx === 0 ? axisLineStyle : { show: false },
        axisLabel: axisLabelStyle,
        nameTextStyle: { color: c },
        nameGap: 10 + level * 18,
        axisLine: { show: true, lineStyle: { color: c } },
      });

      seriesArr.push({
        name: t.name,
        type: "line",
        yAxisIndex: idx,
        data: [],
        smooth: true,
        itemStyle: { color: c },
        lineStyle: { color: c, width: 3 },
      });
    });

    // 动态计算 Grid 的左右边距防止坐标轴越界
    const maxLeftOffset = Math.floor((config.targetsList.length - 1) / 2) * 50;
    const maxRightOffset = Math.floor((config.targetsList.length - 2) / 2) * 50;
    // 每多一层轴名，顶部多留 18px
    const nameLevels = Math.max(
      Math.floor((config.targetsList.length - 1) / 2),
      Math.floor((config.targetsList.length - 2) / 2),
      0,
    );

    trendChart.setOption(
      {
        backgroundColor: "transparent",
        tooltip: { trigger: "axis", ...getTooltipStyle() },
        legend: { show: false }, // 由 UI Checkbox 控制
        grid: {
          top: 36 + nameLevels * 18,
          right: 60 + Math.max(0, maxRightOffset),
          bottom: 48,
          left: 60 + Math.max(0, maxLeftOffset),
        },
        xAxis: {
          type: "category",
          data: [],
          splitLine: axisLineStyle,
          axisLabel: axisLabelStyle,
          name: isColdBo.value ? "点" : "Gen",
          nameGap: 28,
        },
        yAxis: yAxisArr.length ? yAxisArr : [{ type: "value", show: false }],
        series: seriesArr,
      },
      true,
    );
  }
  selectedTrendLines.value = config.targetsList.map((t) => t.name);
};
const refreshScatterFilter = () => {
  if (!scatterChart) return;
  // 还没定过轴（刚进页面）：先按当前算法定默认轴。定过之后不再在这里改，用户选的轴要留着
  if (!scatterConfig.xAxis || !scatterConfig.yAxis) setDefaultScatterAxes();

  // 批次算法跳过明确标为无效的样本；旧记录可能没有此字段。逐点 BO 仍可查看未达标点。
  const floor = scatterFilterScore.value;

  // 2. 核心适配逻辑：从个体对象中根据 Key 提取数值 (兼容参数/指标/得分)
  const getVal = (d, key) => {
    if (key === "score") return d.score;
    if (key === BO_ATTEMPT_AXIS || key === GEN_AXIS) return d.gen;
    // 工程参数名可能恰好与目标、得分或图表保留键同名。
    if (key.startsWith("metric:")) return d.metrics?.[key.slice(7)];
    if (key.startsWith("param:")) return d.params?.[key.slice(6)];
    return null;
  };
  const coordinate = (d, key) => {
    const value = getVal(d, key);
    return value != null && value !== "" && Number.isFinite(Number(value)) ? Number(value) : null;
  };
  const eligible = scatterDataArrayRaw.filter((d) =>
    (isColdBo.value || d.is_valid !== false) &&
    coordinate(d, scatterConfig.xAxis) != null && coordinate(d, scatterConfig.yAxis) != null &&
    (scatterConfig.color === "score" || coordinate(d, scatterConfig.color) != null),
  );
  const filteredData = eligible.filter(
    (d) => floor == null || (coordinate(d, "score") != null && d.score >= floor),
  );

  // 辅助函数：根据选项值获取中文 Label
  const getLabel = (val) =>
    colorOptions.value.find((o) => o.value === val)?.label || val;

  let colorMin = Infinity,
    colorMax = -Infinity;

  // 3. 映射为 ECharts 坐标数据并实时扫描颜色极值
  const plotData = filteredData.map((d) => {
    const cVal = coordinate(d, scatterConfig.color);
    if (cVal != null && cVal < colorMin) colorMin = cVal;
    if (cVal != null && cVal > colorMax) colorMax = cVal;

    return [
      coordinate(d, scatterConfig.xAxis),
      coordinate(d, scatterConfig.yAxis),
      cVal, // d[2]: 颜色映射值 (交由 visualMap 处理)
      d.gen, // d[3]
      d.ind, // d[4]
      d.metrics, // d[5]
      d.params, // d[6]
      d.score, //  d[7]: 原始得分始终保留，专供 Tooltip 悬浮框使用
    ];
  });

  // 4. 颜色轴极值自适应及防 NaN 崩溃机制
  if (colorMin === Infinity || colorMin === colorMax) {
    colorMin = colorMin === Infinity ? 0 : Math.floor(colorMin) - 1;
    colorMax = Math.ceil(colorMax) + 1;
  }
  if (isNaN(colorMin) || !isFinite(colorMin)) colorMin = 0;
  if (isNaN(colorMax) || !isFinite(colorMax)) colorMax = 200;

  // 5. 坐标轴极值自适应：从全量数据计算，确保极端值点不被裁切
  const xVals = eligible.map(d => coordinate(d, scatterConfig.xAxis));
  const yVals = eligible.map(d => coordinate(d, scatterConfig.yAxis));
  let xMin = Math.min(...xVals), xMax = Math.max(...xVals);
  let yMin = Math.min(...yVals), yMax = Math.max(...yVals);
  const xPad = (xMax - xMin) * 0.05 || 1;
  const yPad = (yMax - yMin) * 0.05 || 1;
  // 轴的范围按全量数据留白算出来（极端值不被裁切），两头再取整到好刻度
  const isIndexAxis = (key) => key === BO_ATTEMPT_AXIS || key === GEN_AXIS;
  const xRange = niceAxis(xMin - xPad, xMax + xPad, isIndexAxis(scatterConfig.xAxis), xMin >= 0);
  const yRange = niceAxis(yMin - yPad, yMax + yPad, isIndexAxis(scatterConfig.yAxis), yMin >= 0);

  // 刻度文字按大小取整
  const axisLabel = {
    color: getThemeColor(),
    fontFamily: "monospace",
    formatter: (value) => axisNumber(value),
  };

  scatterChart.setOption({
    xAxis: { name: getLabel(scatterConfig.xAxis), ...xRange, axisLabel },
    yAxis: { name: getLabel(scatterConfig.yAxis), ...yRange, axisLabel },
    visualMap: { show: plotData.some(row => row[2] != null), seriesIndex: 0, min: colorMin, max: colorMax, formatter: (value) => axisNumber(value) },
    series: [{ data: plotData.filter(row => row[2] != null) }, { data: plotData.filter(row => row[2] == null) }],
  });
};
const updateTrendVisibility = (valArray) => {
  if (!trendChart) return;
  const selectedDict = {};
  const yAxisOpts = [];

  config.targetsList.forEach((t) => {
    const isVisible = valArray.includes(t.name);
    selectedDict[t.name] = isVisible;
    yAxisOpts.push({
      show: isVisible, // 动态控制这根 Y 轴的显示与隐藏
    });
  });

  trendChart.setOption({
    legend: { selected: selectedDict },
    yAxis: yAxisOpts,
  });
};


const updateInspectorChart = async () => {
  if (!inspectorChart) return;
  const g = inspectGen.value;
  const i = inspectInd.value;
  const data = allDataPool[g]?.[i];
  const requestToken = ++inspectorRequestToken;
  inspectorChart.hideLoading();

  if (
    data?.db_id &&
    data.has_waveform !== false &&
    !data.waveform_loaded
  ) {
    inspectorChart.showLoading("default", {
      text: "正在加载波形...",
      color: "#d6a76c",
      textColor: getThemeColor(),
      maskColor: "rgba(0, 0, 0, 0.28)",
    });

    let request = waveformRequests.get(data.db_id);
    try {
      if (!request) {
        request = axios
          .get(`${API_BASE}/individuals/${data.db_id}/waveform`)
          .then((res) => res.data.waveforms || {});
        waveformRequests.set(data.db_id, request);
      }

      const waveforms = await request;
      Object.assign(data, waveforms);
      data.waveform_loaded = true;
    } catch (error) {
      console.warn(
        `[Opt] 按需加载波形失败 (Individual: ${data.db_id})`,
        error,
      );
      if (requestToken === inspectorRequestToken) {
        message.warning("该个体的波形数据加载失败");
      }
    } finally {
      if (waveformRequests.get(data.db_id) === request) waveformRequests.delete(data.db_id);
    }

    if (requestToken !== inspectorRequestToken) return;
    inspectorChart.hideLoading();
  }

  const textColor = getThemeColor();
  const gridLineColor = getGridColor();
  const axisLineStyle = { lineStyle: { color: gridLineColor, type: "dashed" } };
  const axisLabelStyle = { color: textColor, fontFamily: "monospace" };

  let option = {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "cross" },
      ...getTooltipStyle(),
    },
    grid: { top: 44, right: 84, bottom: 44, left: 64 },
    xAxis: {
      type: "value",
      splitLine: axisLineStyle,
      axisLabel: axisLabelStyle,
      scale: true,
    },
    yAxis: {
      type: "value",
      splitLine: axisLineStyle,
      axisLabel: axisLabelStyle,
      scale: true,
    },
    series: [],
  };

  if (data) {
    if (!config.targetsList.some((target) => target.name === activeWaveTab.value)) {
      activeWaveTab.value = config.targetsList[0]?.name || "";
    }
    const currentTab = activeWaveTab.value;

    // ==========================================
    // 处理固有波形 (主模)
    // ==========================================
    const targetCfg = config.targetsList.find((t) => t.name === currentTab);

    const isDisplayOnly = targetCfg && targetCfg.mode === "display_only";
    const curveKey = `${currentTab}_curve`;
    const curveData = data[curveKey];

    if (curveData && curveData.x && curveData.y) {
      const isFft = targetCfg && ["freq_peak", "time_fft"].includes(targetCfg.extractMethod);
      const wave = waveformSeries(curveData, targetCfg, currentTab);
      const plotData = wave.x.map((xVal, idx) => [xVal, wave.y[idx]]);
      // 自动分配颜色：主模/仅展示用紫色，频域红色，其余绿色
      const themeColor = isDisplayOnly
        ? "#8b5cf6"
        : isFft
          ? "#ef4444"
          : "#22a87a";

      option.xAxis.name = wave.xName;
      option.yAxis.name = wave.yName;
      option.yAxis.nameTextStyle = { color: themeColor };

      option.series = [
        {
          name: currentTab,
          type: "line",
          smooth: false,
          showSymbol: false,
          itemStyle: { color: themeColor },
          lineStyle: { color: themeColor, width: 3 },
          ...(isFft
            ? {
                areaStyle: {
                  color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                    { offset: 0, color: "rgba(239,68,68,0.8)" },
                    { offset: 1, color: "rgba(239,68,68,0.1)" },
                  ]),
                },
              }
            : {}),
          data: plotData,
        },
      ];
    } else {
      // 容错处理，防止 Unknown series 报错
      option.series = [{ name: "等待数据...", type: "line", data: [] }];
    }
  }

  // 渲染
  inspectorChart.setOption(option, true);
};

const manualSelectWave = () => {
  autoTrackLatest.value = false;
  updateInspectorChart();
};
const handleAutoTrackChange = (val) => {
  if (val) {
    selectLatestColdBoPoint();
    updateInspectorChart();
  }
};

const handleResize = () => {
  if (inspectorChart) inspectorChart.resize();
  resizeScatter();
  if (trendChart) trendChart.resize();
};
const scrollToBottom = async () => {
  await nextTick();
  if (logWindowRef.value)
    logWindowRef.value.scrollTop = logWindowRef.value.scrollHeight;
};
let previewRequest = 0;
const clearModelPreview = () => {
  if (modelImageUrl.value) URL.revokeObjectURL(modelImageUrl.value);
  modelImageUrl.value = "";
};
const fetchModelPreview = async () => {
  const request = ++previewRequest;
  const path = config.cstPath;
  clearModelPreview();
  isFetchingImage.value = Boolean(path);
  if (!path) return;
  try {
    const response = await axios.get(`${API_BASE}/get_model_image`, {
      params: { cst_path: path }, responseType: "blob",
    });
    if (request === previewRequest && config.cstPath === path && !isPageUnmounting) {
      modelImageUrl.value = URL.createObjectURL(response.data);
    }
  } catch (error) {
    if (request === previewRequest && error.response?.status !== 404 && !isPageUnmounting) {
      message.error("读取工程预览图失败");
    }
  } finally {
    if (request === previewRequest) isFetchingImage.value = false;
  }
};

// 进页面时后台跑着别的页面的任务（联合扫参、神经网络）：这一页接管不了，点启动也会被后端拒绝，先说清楚
const foreignTaskKind = (taskId) => (taskId.startsWith("sweep_") ? "联合扫参"
  : taskId.startsWith("nn_") ? "神经网络" : "其他页面");
const noticeForeignTask = (taskId) => {
  dialog.info({
    title: "其他页面有任务在运行",
    content: `后台正在运行${foreignTaskKind(taskId)}任务 [${taskId}]。这一页现在不能启动新任务，要先到对应页面停止它。`,
    positiveText: "知道了",
  });
};

let unsubscribeCstDrop = null;

onMounted(async () => {
  // 从“BO”入口进来：直接切到混合 BO
  if (route.query.bo === "online") chooseOptimizer("BO-COLD");
  if (route.query.editor === "bo" && isColdBo.value) openConfigWorkspace("algorithm");
  const history = fetchHistoryTasks();
  if (route.query.dataset) loadDatasetConfig(route.query.dataset, history);
  fetchLlmOptions();
  sortVariables();
  initCharts();
  document.addEventListener("fullscreenchange", handleFullscreenChange);
  window.addEventListener("resize", handleResize);
  unsubscribeCstDrop = onCstFileDropped((droppedPath) => {
    if (isRunning.value || isResuming.value || prechecking.value) return;
    syncPath(droppedPath);
    message.success("已载入拖入的 CST 工程路径");
  });

  //数据抢救逻辑：尝试找回后台运行的任务
  try {
    const resTask = await axios.get(`${API_BASE}/get_running_task`);
    if (isPageUnmounting) return;
    if (resTask.data.status === "success") {
      const activeTaskId = resTask.data.task_id; // 先保存查到的活跃任务 ID

      // 核心改变：不再强行接管，而是弹窗询问用户
      if (activeTaskId.startsWith("sim_")) {
        const stopping = resTask.data.task_status === "stopping";
        dialog.warning({
          title: stopping ? "后台任务正在停止" : "发现运行中的后台任务",
          content: stopping ? `任务 [${activeTaskId}] 正在收尾，可接管监控台查看进度。`
            : `任务 [${activeTaskId}] 正在运行。可以接管监控台，也可以向后台提交停止请求。`,
          positiveText: "接管监控台",
          negativeText: stopping ? "关闭" : "请求停止",
          // 用户点击接管：执行原有的恢复图表逻辑
          onPositiveClick: async () => {
            if (isPageUnmounting) return;
            let live;
            try {
              live = (await axios.get(`${API_BASE}/get_running_task`)).data;
            } catch {
              message.error("未能确认当前任务状态，请重新进入监控台");
              return;
            }
            if (isPageUnmounting) return;
            if (live.status !== "success" || live.task_id !== activeTaskId) {
              message.info("该任务已退出，可在历史记录中查看");
              return;
            }
            currentTaskId.value = activeTaskId;
            displayedTaskId.value = activeTaskId;
            isRunning.value = true;
            // 接手时任务可能正停在软暂停上
            const globalTask = islandState?.CstOpt;
            const snapshotControl = controlFromSnapshot(live);
            pauseState.value = globalTask?.taskId === activeTaskId && globalTask.controlState === "stopping"
              ? "stopping" : snapshotControl;
            connectWebSocket(activeTaskId, true);

            // 接管任务时，同步通知外层 App.vue 唤醒灵动岛；任务名和工程路径用当前任务接口报的，拿不到才临时显示任务编号
            if (islandState) {
              islandState.CstOpt.isRunning = true;
              islandState.CstOpt.taskId = activeTaskId;
              setIslandControl(islandState.CstOpt, pauseState.value);
              islandState.CstOpt.taskName = resTask.data.task_name || activeTaskId;
              islandState.CstOpt.filePath = resTask.data.cst_path || config.cstPath || "恢复中...";
              islandState.CstOpt.progress = 0;
            }


          },
          // 用户点击终止：发送终止指令，后台中止当前这次求解后退出；退出之前任务仍占着 CST，这时启动新任务会被挡回
          onNegativeClick: async () => {
            if (isPageUnmounting || stopping) return;
            message.loading("正在提交停止请求...");
            try {
              const { data } = await axios.post(`${API_BASE}/stop_optimization/${activeTaskId}`);
              if (data.status !== "success") throw new Error(data.message);
              if (islandState?.CstOpt.taskId === activeTaskId && data.task_status === "stopping") {
                setIslandControl(islandState.CstOpt, "stopping");
              }
              message.success(data.message || "终止指令已发送");
            } catch (e) {
              message.error("发送终止指令失败，请检查后端状态。");
            }
          },
        });
      } else {
        noticeForeignTask(activeTaskId);
      }
    }
  } catch (err) {
    if (!isPageUnmounting) message.warning("未能查询后台任务状态");
  }
});
onUnmounted(() => {
  isPageUnmounting = true;
  previewRequest++;
  clearModelPreview();
  if (reconnectTimer) window.clearTimeout(reconnectTimer);
  if (recordsTimer) window.clearInterval(recordsTimer);
  if (varSettleTimer) window.clearTimeout(varSettleTimer);
  // 关闭 WebSocket 连接，防止组件销毁后 onmessage 继续执行
  if (ws) {
    ws.close();
    ws = null;
  }

  window.removeEventListener("resize", handleResize);
  document.removeEventListener("fullscreenchange", handleFullscreenChange);
  if (unsubscribeCstDrop) {
    unsubscribeCstDrop();
    unsubscribeCstDrop = null;
  }

  if (inspectorResizeObserver) inspectorResizeObserver.disconnect();
  if (scatterResizeObserver) scatterResizeObserver.disconnect();
  if (trendResizeObserver) trendResizeObserver.disconnect();

  if (inspectorChart) inspectorChart.dispose();
  if (scatterChart) scatterChart.dispose();
  if (trendChart) trendChart.dispose();
});

const trendAxisData = reactive([]);
const trendSeriesData = reactive({}); // 字典池，格式如: { "效率": [], "频率": [] }
const selectedTrendLines = ref([]);
// 得分过滤的底线：滑块粗调，数字框可以自己填；清空就是不过滤
const scatterFilterScore = ref(null);
// 过滤的是“得分”。混合 BO 没有综合分，可行点记的是主目标，界面上就叫主目标（utils/boScore.js）
const scoreWord = computed(() => (isColdBo.value ? "主目标" : "得分"));
const scatterSliderMin = ref(-50000);
const scatterSliderMax = ref(500);

const BO_ATTEMPT_AXIS = "__bo_attempt__";
// 遗传算法、粒子群按代走，没有“仿真点序号”，横轴默认用代数
const GEN_AXIS = "__gen__";
const scatterConfig = reactive({
  xAxis: "",
  yAxis: "",
  color: "score",
});

// 图上各轴默认选什么：跟着这一页当前的算法走；用户把横轴改成别的之后就不再跟着变。
// 横轴默认是步数（混合 BO 是仿真点序号，遗传算法和粒子群是代数），纵轴默认是主目标
const setDefaultScatterAxes = () => {
  const unset = !scatterConfig.xAxis || !scatterConfig.yAxis;
  const follows = scatterConfig.xAxis === BO_ATTEMPT_AXIS || scatterConfig.xAxis === GEN_AXIS;
  if (!unset && !follows) return;
  const objective = (isColdBo.value && coldBoObjective(config))
    || config.targetsList.find((target) => ["maximize", "minimize"].includes(target.mode))
    || config.targetsList[0];
  scatterConfig.xAxis = isColdBo.value ? BO_ATTEMPT_AXIS : GEN_AXIS;
  const param = config.paramsList.find((p) => p.opt);
  scatterConfig.yAxis = objective ? `metric:${objective.name}` : (param ? `param:${param.name}` : "");
};

// 横轴、纵轴能选的：步数、优化变量、目标指标。得分只做颜色，不当轴：遗传算法的得分里有负一千万的
// 死点惩罚，放在轴上会把其余的点压成一条线。得分按算法叫（utils/boScore.js）：混合 BO 是可行点的主目标，别的算法是综合得分
const axisOptions = computed(() => {
  const options = [];
  if (isColdBo.value) options.push({ label: "仿真点序号", value: BO_ATTEMPT_AXIS });
  else options.push({ label: "代数", value: GEN_AXIS });
  // 仅提取勾选了 opt 的优化变量，过滤掉无关紧要的固定参数
  config.paramsList.forEach((p) => {
    if (p.opt) options.push({ label: `[参数] ${p.name}`, value: `param:${p.name}` });
  });
  // 提取所有的目标指标
  config.targetsList.forEach((t) => {
    options.push({ label: `[指标] ${t.name}`, value: `metric:${t.name}` });
  });
  return options;
});

const colorOptions = computed(() => [{ label: rawScoreLabel(config), value: "score" }, ...axisOptions.value]);

// 图上的数字写法。刻度和色条两端按数值大小取整：上千的加千分位，上百万的写成 1.0e+7；
// 悬浮框里的指标保留 4 位有效数字
const axisNumber = (value) => {
  const num = Number(value);
  const abs = Math.abs(num);
  if (!Number.isFinite(num)) return String(value);
  if (abs >= 1e6 || (abs > 0 && abs < 1e-3)) return num.toExponential(1);
  if (abs >= 1000) return num.toLocaleString("en-US", { maximumFractionDigits: 0 });
  if (abs >= 100) return num.toLocaleString("en-US", { maximumFractionDigits: 1 });
  if (abs >= 10) return String(Number(num.toFixed(1)));
  if (Number.isInteger(num)) return String(num);
  return String(Number(num.toFixed(3)));
};

const valueNumber = (value) => {
  const num = Number(value);
  if (!Number.isFinite(num)) return String(value);
  if (Math.abs(num) >= 1e6) return num.toExponential(1);
  if (Math.abs(num) >= 1000) return num.toLocaleString("en-US", { maximumFractionDigits: 0 });
  return String(Number(num.toPrecision(4)));
};

// 轴的两头取整到好刻度：步长在 1、2、5、10… 里挑一个，让刻度大约八个，两头都落在步长的整数倍上，
// 两端不再出现 0.55、10.4 这种留白算出来的数。序号轴（代数、仿真点序号）的步长至少是 1；
// 序号轴和数据都不小于 0 的轴不从负数起（效率是 0 到 80 时，轴是 0 到 100，不是 -20 到 100）。
// 没有数据时返回空对象，轴的范围交给 ECharts
const niceAxis = (low, high, isIndex, noNegative = isIndex) => {
  if (!Number.isFinite(low) || !Number.isFinite(high) || high <= low) return {};
  const target = (high - low) / 8;
  const scale = 10 ** Math.floor(Math.log10(target));
  let step = [1, 2, 5, 10].find((multiple) => multiple * scale >= target) * scale;
  if (isIndex) step = Math.max(1, step);
  let min = Math.floor(low / step) * step;
  const max = Math.ceil(high / step) * step;
  if (noNegative && low < 0) min = 0;
  // 浮点乘法会带出 0.30000000000000004 这种尾数
  return { min: Number(min.toPrecision(12)), max: Number(max.toPrecision(12)), interval: step };
};

// 动态计算并更新滑块边界的函数
const updateScatterBounds = () => {
  if (scatterDataArrayRaw.length === 0) return;
  const scores = scatterDataArrayRaw
    .filter((d) => d.score != null && (isColdBo.value || d.is_valid !== false))
    .map((d) => Number(d.score))
    .filter(Number.isFinite);
  if (scores.length > 0) {
    const minS = Math.min(...scores);
    const maxS = Math.max(...scores);
    // 稍微向外扩展一点范围，防止滑块卡死在边缘
    scatterSliderMin.value = Math.floor(minS) - 100;
    scatterSliderMax.value = Math.ceil(maxS) + 100;

    // 填的底线已经超出新数据的范围时自动拉到底线，保证至少能看到点；清空着的（不过滤）不管
    if (
      scatterFilterScore.value != null &&
      (scatterFilterScore.value < scatterSliderMin.value ||
      scatterFilterScore.value > scatterSliderMax.value)
    ) {
      scatterFilterScore.value = scatterSliderMin.value;
    }
  }
};

const TASK_STATUS_LABELS = { running: "运行中", stopping: "正在停止", completed: "已完成", stopped: "已停止", error: "出错", archived_logs: "已归档" };
const fetchHistoryTasks = async () => {
  try {
    // 全部任务都取：下拉里要标出哪些停在半路可以续跑，路径小入口也要用到它们的项目路径
    const res = await axios.get(`${API_BASE}/tasks`);
    const list = Array.isArray(res.data) ? res.data : res.data.tasks || [];
    historyTasks.value = list.filter(
      (t) => t && typeof t.id === "string" && t.id.startsWith("sim_") && t.status !== "archived_logs",
    );
    historyTaskOptions.value = historyTasks.value.map((t) => {
      // 状态放在最前面：任务名常常比下拉框长，放在后面会被省略号吃掉
      const parts = [TASK_STATUS_LABELS[t.status] || t.status || "", t.name || t.id];
      if (isResumable(t)) parts[0] = "可续跑";
      return { value: t.id, label: parts.filter(Boolean).join(" · ") };
    });
    const datasets = list.filter(t => t?.status === "imported");
    historyPathOptions.value = [...new Set([...historyTasks.value, ...datasets].map((t) => t.cst_path).filter(Boolean))]
      .map((p) => ({ value: p, label: p }));
    return datasets;
  } catch (err) {
    console.error("获取历史任务失败", err);
  }
};

// 数据集没有任务断点。从数据库带回配置时沿用原始工程摘要，校验通过才允许载入。
const loadDatasetConfig = async (id, history) => {
  const request = ++configRequest;
  const before = JSON.stringify(config);
  const stale = () => request !== configRequest || isPageUnmounting || isRunning.value ||
    JSON.stringify(config) !== before;
  projectLoading.value = true;
  try {
    const datasets = await history;
    if (stale()) return;
    const source = datasets?.find(t => t.id === id);
    const saved = source?.config_json;
    if (!saved?.cstDataset || !saved.projectRevision || !saved.cstPath ||
        projectPathKey(saved.cstPath) !== projectPathKey(source.cst_path) ||
        !["BO", "BO-COLD", "BO-ONLINE"].includes(saved.algo?.type)) {
      message.warning("找不到这份数据集或缺少 BO 工程信息，请在数据库核对。");
      return;
    }
    const { data } = await axios.post(`${API_BASE}/load_config`, {
      cstPath: saved.cstPath, configType: "optimization",
    });
    if (stale()) return;
    if (!data.projectRevision || data.projectRevision !== saved.projectRevision) {
      message.warning("当前 CST 工程缺失或已变化，未载入数据集配置。请核对源工程。");
      return;
    }
    applyProjectConfig(saved, saved.cstPath);
    config.algo.bo.reuse.enabled = true;
    sortVariables();
    fetchModelPreview();
    message.success("已带入「" + source.name + "」的 BO 配置并开启历史复用，请核对后启动。");
  } catch (err) {
    if (!stale()) message.error(errorText(err, "无法读取数据集配置，请核对源工程。"));
  } finally {
    if (request === configRequest) projectLoading.value = false;
  }
};

let historyRequest = 0;
const historyInspectionPoint = (rows) => {
  const waves = rows.filter((item) => item.has_waveform !== false && (isColdBo.value || item.is_valid !== false));
  const best = waves.filter((item) => item.score != null && Number.isFinite(Number(item.score))
    && item.is_valid !== false && item.metrics?._bo?.phase !== "confirmation")
    .reduce((top, item) => !top || Number(item.score) > Number(top.score) ? item : top, null);
  return best || (isColdBo.value ? latestByAttempt(waves) : waves[0]);
};

const loadHistoricalTask = async (taskId) => {
  const request = ++historyRequest;
  if (taskId) invalidateProjectRequests();
  if (!taskId) {
    isLoadingHistory.value = false;
    return;
  }
  displayedTaskId.value = "";
  isLoadingHistory.value = true;
  message.loading(`正在还原任务 [${taskId}] 的完整视图...`);
  try {
    const resData = await axios.get(`${API_BASE}/get_task_data/${taskId}`, {
      params: { include_waveforms: false },
    });
    if (request !== historyRequest || isRunning.value || config.selectedHistoryTask !== taskId || isPageUnmounting) return;
    if (resData.data.status === "success") {
      const d = resData.data;
      const saved = d.config_json || {};
      clearProjectResults();
      displayedTaskId.value = taskId;
      if (d.magic_review) magicReview.value = d.magic_review;
      savedTaskSummary.value = [saved.algo?.type, saved.algo?.bo?.objective || saved.targetsList?.map(t=>t.name).join("、")].filter(Boolean).join(" · ");
      runtimeTotal.value = d.total_gen || 0;
      const historyPath = historyTasks.value.find((t) => t.id === taskId)?.cst_path;
      applyProjectConfig(saved, saved.cstPath || historyPath || "");
      if (!saved.algo) config.algo.nGen = d.total_gen || 50;

      initCharts();

      // 2. 只建立个体索引；波形在审查台选中时按需加载。
      indexArchivedIndividuals(d.scatter_data);
      scatterDataArrayRaw.splice(
        0,
        scatterDataArrayRaw.length,
        ...d.scatter_data,
      );
      setDefaultScatterAxes();
      updateScatterBounds();
      refreshScatterFilter();

      // 3. 恢复收敛趋势图
      trendAxisData.splice(0, trendAxisData.length, ...d.trend_data.axis);
      config.targetsList.forEach((t) => {
        if (!trendSeriesData[t.name]) trendSeriesData[t.name] = [];
        trendSeriesData[t.name].splice(
          0,
          trendSeriesData[t.name].length,
          ...(d.trend_data[t.name] || Array(d.trend_data.axis.length).fill(null)),
        );
      });

      if (trendChart) {
        const dynamicSeries = config.targetsList.map((t) => ({
          name: t.name,
          data: trendSeriesData[t.name],
        }));
        trendChart.setOption({
          xAxis: { data: trendAxisData, name: isColdBo.value ? "点" : "Gen" },
          series: dynamicSeries,
        });
      }

      // 4. 更新顶部发光指标卡片为该任务的最终记录
      Object.keys(bestMetrics).forEach((key) => delete bestMetrics[key]);
      if (trendAxisData.length > 0) {
        currentGen.value = trendAxisData[trendAxisData.length - 1];
        config.targetsList.forEach((t) => {
          if (trendSeriesData[t.name] && trendSeriesData[t.name].length > 0) {
            bestMetrics[t.name] =
              trendSeriesData[t.name][trendSeriesData[t.name].length - 1];
          }
        });
      }

      // 5. 历史审查默认定位全局最高分个体，并只加载这一份波形。
      const defaultIndividual = historyInspectionPoint(d.scatter_data || []);

      autoTrackLatest.value = false;
      if (defaultIndividual) {
        inspectGen.value = Number(defaultIndividual.gen);
        inspectInd.value = Number(defaultIndividual.ind);
      } else if (!isColdBo.value) {
        inspectGen.value = inspectInd.value = null;
      }
      await updateInspectorChart();
      // 回顾任务时，右侧一栏也能看到这个任务的结构
      fetchModelPreview();

      if (request === historyRequest && !isPageUnmounting) message.success("已载入历史任务");
    } else {
      throw new Error(resData.data.message || "历史任务读取失败");
    }
  } catch (err) {
    if (request === historyRequest && !isPageUnmounting) message.error(errorText(err, err.message));
  } finally {
    if (request === historyRequest) isLoadingHistory.value = false;
  }
};

// ====== 从断点续跑：左栏选中的任务停在半路、还留着断点时出现 ======
// 跑完的任务留的是完成快照（不是可续跑的断点），谈不上续跑；正在跑的或在别处跑的也一样
const isResumable = (task) => !!task.has_checkpoint && !["running", "stopping", "completed"].includes(task.status);
const isResuming = ref(false);
const isLoadingHistory = ref(false);
const resumableTask = computed(() => historyTasks.value.find(
  (t) => t.id === config.selectedHistoryTask && isResumable(t),
) || null);
// ====== 追加：跑完的任务再加几个点 / 几代 ======
// 跑完的任务留下的是完成快照（has_checkpoint 仍然只指可续跑的断点），能不能追加、原预算是多少由后端说
const isExtendable = (task) => !!task.can_extend && task.status === "completed";
const isExtending = ref(false);
const extendCount = ref(1);
const extendPlan = ref(null);
const extendableTask = computed(() => historyTasks.value.find(
  (t) => t.id === config.selectedHistoryTask && isExtendable(t),
) || null);
// 单位跟着任务的算法走：逐点任务是点，按批任务是代
const extendUnit = computed(() => {
  const unit = extendPlan.value?.unit || extendableTask.value?.extend_unit;
  return unit === "代" ? "代" : "点";
});
const extendActionLabel = computed(() => {
  const count = Number.isInteger(extendCount.value) && extendCount.value > 0 ? extendCount.value : 1;
  return `追加 ${count} ${extendUnit.value}`;
});
// 「预算」在两种任务里不是同一个东西：逐点任务的 nGen 是逐点选点次数（总调用还要加复验、开局与复算），
// 按批任务的 nGen 就是代数（总调用还要乘种群数）。照页面自己的叫法写，免得「已完成 42 点、原预算 24 点」看着矛盾。
const extendBudgetWord = computed(() => (extendUnit.value === "点" ? "逐点选点预算" : "迭代代数预算"));
const extendHint = computed(() => {
  const plan = extendPlan.value;
  const task = extendableTask.value;
  if (!task) return "";
  const unit = extendUnit.value;
  const budget = Number(plan?.budget ?? 0);
  const word = extendBudgetWord.value;
  const added = Number.isInteger(extendCount.value) && extendCount.value > 0 ? extendCount.value : 0;
  const resume = plan?.resume === "precise" ? "按完成时的状态精确续算"
    : plan?.resume === "inherited" ? `按任务库里的记录继承（${plan.resume_note || "搜索状态回到默认"}）`
      : "从零重新算";
  if (!plan || plan.reason) {
    return `这个任务已经跑完：${plan?.reason || "正在核对能不能追加"}`;
  }
  const confirms = Number(plan.new_confirmation_limit ?? 0);
  const extra = confirms ? `，另有最多 ${confirms} 次复核，原有 ${plan.confirmations ?? 0} 次复核保留` : "";
  const total = Number(plan.completed ?? 0) + added + confirms;
  return `已完成 ${plan.completed ?? 0} ${unit}，${word} ${budget} ${unit}，追加 ${added} ${unit} 后${word} ${budget + added} ${unit}${extra}，`
    + `${unit === "代" ? "总计" : "总调用最多"} ${total} ${unit}，${resume}。`;
});
// 可用条件与预算：选中一个跑完的任务后读一次，读不到就只说「正在核对」
const loadExtendPlan = async (task) => {
  extendPlan.value = null;
  if (!task || !isExtendable(task)) return;
  try {
    const res = await axios.get(`${API_BASE}/extend_optimization/${encodeURIComponent(task.id)}`);
    if (extendableTask.value?.id === task.id) extendPlan.value = res.data || null;
  } catch {
    extendPlan.value = null;        // 读不到就不编预算，只留「正在核对」
  }
};
watch(extendableTask, (task) => {
  extendCount.value = 1;
  loadExtendPlan(task);
}, { immediate: true });

const extendOptimization = async () => {
  const task = extendableTask.value;
  if (!task || displayedTaskId.value !== task.id || isRunning.value || isExtending.value) return;
  const count = Number.isInteger(extendCount.value) ? extendCount.value : 0;
  if (count < 1) {
    message.error(`至少追加 1 ${extendUnit.value}`);
    return;
  }
  isExtending.value = true;
  try {
    const res = await axios.post(`${API_BASE}/extend_optimization/${task.id}`, { extra: count });
    if (res.data.status !== "success") throw new Error(res.data.message || "追加没有启动");
    if (res.data.config_json) applyProjectConfig(res.data.config_json, res.data.config_json.cstPath);
    runtimeTotal.value = (extendUnit.value === "代" ? res.data.new_budget : res.data.new_total) || 0;
    autoTrackLatest.value = true;
    isRunning.value = true;
    pauseState.value = "none";
    currentTaskId.value = task.id;
    displayedTaskId.value = task.id;
    if (isColdBo.value) {
      selectLatestColdBoPoint();
      updateInspectorChart();
    }
    if (islandState) {
      Object.assign(islandState.CstOpt, {
        isRunning: true, taskId: task.id,
        progress: Math.round((doneSteps.value / (totalGen.value || 1)) * 100),
        taskName: config.taskName || task.name, filePath: config.cstPath,
      });
    }
    // 原结果原样留着，日志里写清这次加了多少、新预算是多少
    logs.value.push(`[SYSTEM] ${res.data.message || "已追加"}`);
    if (extendPlan.value) {
      const word = extendBudgetWord.value;
      logs.value.push(`[SYSTEM] ${word} ${extendPlan.value.budget} ${extendUnit.value}，`
        + `新${word} ${res.data.new_budget ?? 0} ${extendUnit.value}，`
        + `总调用 ${res.data.total ?? 0} → ${res.data.new_total ?? 0}`);
    }
    scrollToBottom();
    connectWebSocket(task.id, true);
    extendPlan.value = null;
    fetchHistoryTasks();
  } catch (e) {
    const detail = typeof e.response?.data === "string"
      ? e.response.data
      : e.response?.data?.message || e.message;
    message.error(`追加失败: ${detail}`);
  } finally {
    isExtending.value = false;
  }
};

const baselineDialog=ref(null);
const reviewBaseline = async (taskId, fallback=null) => {
  if(isRunning.value || isResuming.value || displayedTaskId.value!==taskId)return;
  isResuming.value=true;
  let review=fallback;
  try{
    const {data}=await axios.get(`${API_BASE}/bo/baseline_review/${taskId}`);
    review=data.baseline_review || fallback;
  } catch(e) {
    if (!review) return message.error(errorText(e,"无法读取基准核验状态，请稍后重试"));
  } finally {isResuming.value=false;}
  if(isPageUnmounting || displayedTaskId.value!==taskId || isRunning.value)return;
  if(review) baselineDialog.value?.open(taskId,review);
  else if(resumableTask.value?.id===taskId) await resumeTask();
};
const requestResume = () => {
  const task = resumableTask.value;
  if(!task) return;
  if(isColdBo.value) return reviewBaseline(task.id);
  return resumeTask();
};
const resumeTask = async (reviewId, paths) => {
  const task = reviewId ? {id:reviewId} : resumableTask.value;
  if (!task || displayedTaskId.value !== task.id || isRunning.value || isResuming.value) return;
  isResuming.value = true;
  try {
    const res = await axios.post(`${API_BASE}/resume_optimization/${task.id}`,reviewId ? {paths} : undefined);
    if (res.data.status !== "success") throw new Error(res.data.message || "续跑没有启动");
    if (res.data.config_json) applyProjectConfig(res.data.config_json, res.data.config_json.cstPath);
    if (reviewId) {
      baselineDialog.value?.close();
      ++inspectorRequestToken;
      // 基准重读会原位替换同 ID 的记录，让之前发出的请求只能写回已脱离页面的旧对象。
      waveformRequests.clear();
      for (const gen of Object.keys(allDataPool)) delete allDataPool[gen];
      for (const t of config.targetsList) if(Object.hasOwn(paths,t.name))t.path=paths[t.name];
      logs.value.push("[SYSTEM] 已重读并核验原基准，继续剩余预算。");
    }
    // 这个任务的数据在选中它时已经装进页面；接着往下跑，新点从数据通道进来
    autoTrackLatest.value = true;
    isRunning.value = true;
    pauseState.value = "none";
    currentTaskId.value = task.id;
    displayedTaskId.value = task.id;
    if (isColdBo.value) {
      selectLatestColdBoPoint();
      updateInspectorChart();
    }
    if (islandState) {
      Object.assign(islandState.CstOpt, {
        isRunning: true, taskId: task.id,
        progress: Math.round((doneSteps.value / (totalGen.value || 1)) * 100),
        taskName: config.taskName || task.name, filePath: config.cstPath,
      });
    }
    logs.value.push(`[SYSTEM] ${res.data.message || "已从断点续跑"}`);
    scrollToBottom();
    connectWebSocket(task.id, true);
    fetchHistoryTasks();
  } catch (e) {
    const detail = typeof e.response?.data === "string"
      ? e.response.data
      : e.response?.data?.message || e.message;
    if(reviewId)baselineDialog.value?.fail(e.response?.data?.detail || detail);
    else message.error(`续跑失败: ${detail}`);
  } finally {
    isResuming.value = false;
  }
};

// ====== 软暂停 / 继续 ======
// none：没在暂停；pending：暂停请求已经发出，等当前这个点算完；paused：引擎已经停在点间隙
const pauseState = ref("none");
const setPageControl = (control) => {
  if (pauseState.value === "stopping" && control !== "stopping") return;
  pauseState.value = control;
  if (islandState?.CstOpt.taskId === currentTaskId.value && currentTaskId.value) {
    setIslandControl(islandState.CstOpt, control);
  }
};
if (islandState) {
  watch(() => [islandState.CstOpt.taskId, islandState.CstOpt.controlState], ([taskId, control]) => {
    if (taskId && taskId === currentTaskId.value && isRunning.value) setPageControl(control || "none");
  });
}
const togglePause = async () => {
  const taskId = currentTaskId.value;
  if (!taskId || pauseState.value === "stopping" || pauseState.value === "resuming") return;
  const releasing = pauseState.value !== "none";
  try {
    const res = await axios.post(`${API_BASE}/${releasing ? "resume_pause" : "pause_optimization"}/${taskId}`);
    if (res.data.status === "success") {
      if (currentTaskId.value !== taskId || pauseState.value === "stopping") return;
      const reported = res.data.pause_state;
      if (res.data.task_status === "stopping") setPageControl("stopping");
      else if (releasing) setPageControl(reported || "none");
      else if (pauseState.value !== "paused") setPageControl(reported || "pending");
      logs.value.push(`[SYSTEM] ${res.data.message}`);
      scrollToBottom();
    } else {
      message.error(res.data.message);
    }
  } catch (e) {
    message.error("暂停指令没有发出去，请检查后端是否连接正常");
  }
};

// ====== 任务记录：这个任务里大模型的每次调用 ======
const RECORD_STAGES = {
  warm_start: "开局设计",
  precheck: "开跑前体检",
  quota: "搜索中的名额建议",
  review: "收尾复盘",
  review_file: "复盘报告（文件）",
  candidates: "搜索建议（旧版）",
  candidates_kb: "搜索建议（带知识库，旧版）",
  law_binding: "规律绑定",
};
const RECORD_KEY_LABELS = {
  diagnosis: "诊断", designs: "开局设计", findings: "体检发现", candidates: "候选建议",
  summary: "总结", mechanism: "机理分析", failure_modes: "失败模式", next_run_advice: "下一轮建议",
  citations: "引用出处", laws: "规律", tool_calls: "工具调用", tool: "工具", args: "参数", result: "结果",
  risk_level: "风险等级", reason: "理由", advice: "建议", issue: "问题",
  params: "参数", expected_freq: "预期频率 (GHz)", expected_eff: "预期效率 (%)", expected_power: "预期功率 (GW)",
  confidence: "把握", role: "角色", working_ratio: "工作比", oscillate: "预期起振", feasible: "预期可行",
  severity: "级别", directions: "方向（归一化）", magnitude: "幅度",
};
const recordsVisible = ref(false);
const recordsLoading = ref(false);
const recordsListRef = ref(null);
const taskRecords = ref([]);
const activeRecordId = ref(null);
const activeRecord = ref(null);
const waveTabOptions = computed(() =>
  (config.targetsList || []).map((target) => ({
    label: target.name,
    value: target.name,
  })),
);
const recordPartOptions = computed(() => {
  const opts = [{ label: "回复", value: "response" }];
  if (activeRecord.value?.reasoning) opts.push({ label: "推理过程", value: "reasoning" });
  if (activeRecord.value?.prompt) opts.push({ label: "提示词", value: "prompt" });
  return opts;
});
const recordPart = ref("response");
const recordCache = new Map();
let recordsTimer = null;
const recordStageLabel = (rec) => RECORD_STAGES[rec.tag] || rec.tag || "调用";
const recordTime = (ts) => {
  const ms = typeof ts === "number" ? (ts < 1e12 ? ts * 1000 : ts) : Date.parse(ts);
  return Number.isFinite(ms) ? new Date(ms).toLocaleString("zh-CN", { hour12: false }) : "";
};
const recordMetaText = (rec) => [
  recordTime(rec.ts),
  rec.model,
  Number.isFinite(rec.latency_s) ? `${rec.latency_s.toFixed(0)} 秒` : "",
  rec.tokens ? `${rec.tokens} token` : "",
].filter(Boolean).join(" · ");

let recordsRequest = 0;
const loadTaskRecords = async () => {
  const request = ++recordsRequest;
  const taskId = displayedTaskId.value;
  if (!taskId) return;
  recordsLoading.value = true;
  try {
    const res = await axios.get(`${API_BASE}/llm/records/${taskId}`);
    if (res.data.status !== "success") throw new Error(res.data.message);
    if (request !== recordsRequest || isPageUnmounting || displayedTaskId.value !== taskId) return;
    const rows = res.data.records || [];
    for (const rec of rows) {
      if (rec.id === "review" && rec.version !== taskRecords.value.find(old=>old.id===rec.id)?.version)
        recordCache.delete(rec.id);
    }
    taskRecords.value = rows;
    // 默认停在最新的一条（体检之后多半是想看复盘），目录跟着滚到底
    if (!taskRecords.value.some((rec) => rec.id === activeRecordId.value)) {
      activeRecordId.value = taskRecords.value.length
        ? taskRecords.value[taskRecords.value.length - 1].id
        : null;
      await nextTick();
      if (recordsListRef.value) recordsListRef.value.scrollTop = recordsListRef.value.scrollHeight;
    }
  } catch (e) {
    if (request === recordsRequest && !isPageUnmounting && displayedTaskId.value === taskId) {
      message.error(errorText(e, e.message || "任务记录读取失败"));
    }
  } finally {
    if (request === recordsRequest) recordsLoading.value = false;
  }
};
// 选中的那条：正文单独取一次，取过的不再取
watch(() => [activeRecordId.value, taskRecords.value.find(r=>r.id===activeRecordId.value)?.version], async ([id,version], previous) => {
  if (id === previous?.[0] && version === previous?.[1] && recordCache.has(id)) return;
  recordPart.value = "response";
  activeRecord.value = recordCache.get(id) || null;
  if (!id || recordCache.has(id)) return;
  const taskId = displayedTaskId.value;
  try {
    const res = await axios.get(`${API_BASE}/llm/records/${taskId}/${id}`);
    if (isPageUnmounting || displayedTaskId.value !== taskId || taskRecords.value.find(r=>r.id===id)?.version !== version) return;
    if (res.data.status !== "success") throw new Error(res.data.message);
    recordCache.set(id, res.data);
    if (activeRecordId.value === id) activeRecord.value = res.data;
  } catch (e) {
    if (!isPageUnmounting && displayedTaskId.value === taskId && activeRecordId.value === id) {
      message.error(errorText(e, e.message || "这一条记录的正文没有读到"));
    }
  }
});
// 换了任务就清掉上一个任务的记录
watch(displayedTaskId, () => {
  recordsRequest++;
  recordsLoading.value = false;
  recordCache.clear();
  taskRecords.value = [];
  activeRecordId.value = null;
  activeRecord.value = null;
});
watch(recordsVisible, (open) => {
  // 任务刚结束时复盘还在后台写：抽屉开着的时候隔一会儿刷新一次目录
  if (open) {
    recordsTimer = window.setInterval(loadTaskRecords, 8000);
  } else if (recordsTimer) {
    window.clearInterval(recordsTimer);
    recordsTimer = null;
  }
});
// ====== 点详情：检查台选中的那一个点存下来的全部信息 ======
// 检查台上只留来历和状态，其余进这里。字段同 engine/task_bo.py 的 _record_attempt、
// engine/bo_cold.py 的 _search / forced_point / _band_step。整理成“小标题 → 字段”的嵌套结构，渲染方式和任务记录一样
const boConstraintLabel = (metric) => metric
  .replace(/_fluc_rel$/, " 波动（相对，小数）")
  .replace(/_fluc_abs$/, " 波动（绝对）")
  .replace(/_side_ratio$/, " 杂模比（小数）")
  .replace(/_is_extremum$/, " 是不是极值点（1 是）");
const pointDetailModel = (bo, index, paramNames, metrics) => {
  if (!bo) return null;
  // 空值不列（后端没存这项）
  const section = (entries) => Object.fromEntries(
    entries.filter((entry) => entry && entry[1] !== undefined && entry[1] !== null));
  const percent = (value) => (Number.isFinite(value) ? `${Number((value * 100).toPrecision(4))}%` : value);
  const audit = bo.selection_audit || {};
  const chosen = audit.selected_choice || {};
  const byCoverage = audit.coverage_choice || {};
  const judge = audit.gp_judge;
  const quota = bo.quota || {};
  // 名额点的角色：引擎记的是英文原码（同 engine/bo_cold.py 的 ROLE_CN），这里写中文
  const quotaRoleLabels = { improve: "改进", repair: "修正", explore: "探索", jump: "换片区", settle: "扎根" };
  const band = bo.band;
  const model = {};
  model["来历与状态"] = section([
    ["阶段", BO_PHASE_LABELS[bo.phase] || bo.phase],
    ["来历", boLabelDisplay(bo.label)],
    ["状态", boStatusLabels[bo.status] || bo.status],
    ["耗时 (s)", bo.seconds],
    bo.restart && ["重启步", "是"],
    bo.challenger && ["挑战者", bo.challenger.source === "llm"
      ? `以第 ${bo.challenger.index} 点为中心（大模型换片区的落点，主目标读数 ${bo.challenger.objective}）`
      : `以第 ${bo.challenger.index} 点为中心（那个点的主目标读数 ${bo.challenger.objective}）`],
    band && ["进带", bandDetail(band)],
    ["调频时的预测频率", band?.predicted_frequency],
    bo.band_skipped?.length && ["本步未生成进带方案的起点", bo.band_skipped.map((i) => `第 ${i} 点`).join("、")],
    ...boStepRows(bo),
    quota.ordinal || quota.role === "jump" ? [quota.role === "jump" ? "换片区" : "名额", quota.role === "jump"
      ? `第 ${quota.attempt} 次 · 连续 ${quota.stuck} 个常规步未取得进展${quota.ordinal ? ` · 同时是第 ${quota.ordinal} 个名额` : ""}`
      : `第 ${quota.ordinal} 个 · ${quota.proposer === "llm" ? "大模型" : quota.proposer || "大模型"}${quota.role ? ` · ${quotaRoleLabels[quota.role] || quota.role}` : ""}`] : null,
    bo.pair && ["联合扰动的两个变量", bo.pair.map((i) => typeof i === "string" ? i : (paramNames?.[i] ?? i)).join(" / ")],
    bo.candidate_index != null && ["复算的是", `第 ${bo.candidate_index} 点`],
    bo.error && ["错误", bo.error],
  ]);
  if (["strategy", "model", "feasibility", "prediction", "uncertainty", "radius", "acquisition"].some((key) => bo[key] != null)) {
    model["选点时引擎算的"] = section([
      ["选点策略", bo.strategy],
      ["选点模型", bo.model],
      ["估计可行概率", percent(bo.feasibility)],
      bo.strategy === "cEI" && ["约束 EI", bo.acquisition],
      ["预测的主目标", bo.prediction],
      ["主目标的不确定度", bo.uncertainty],
      ["信赖域半径", bo.radius],
      audit.scoring_constraints?.length && ["计分用到的约束", audit.scoring_constraints.map(boConstraintLabel).join("、")],
      Object.keys(chosen).length && ["选中的候选：预测频率", chosen.predicted_frequency],
      Object.keys(chosen).length && ["选中的候选：预测的主目标", chosen.predicted_objective],
      Object.keys(chosen).length && ["选中的候选：对数得分", chosen.log_score],
      chosen.anchored != null && ["选中的候选：用了锚定预测", chosen.anchored ? "是" : "否"],
      Object.keys(byCoverage).length && ["只按覆盖会选的候选：预测频率", byCoverage.predicted_frequency],
      Object.keys(byCoverage).length && ["只按覆盖会选的候选：预测的主目标", byCoverage.predicted_objective],
      audit.changed_choice != null && ["最后选的不是只按覆盖的那一个", audit.changed_choice ? "是" : "否"],
      audit.max_normalized_parameter_difference != null && ["两者最大的参数差（归一化）", audit.max_normalized_parameter_difference],
      audit.anchored_candidates != null && ["候选池里有锚的候选数", audit.anchored_candidates],
    ]);
  }
  if (audit.gp) {
    model["GP 训练数据（选点时）"] = section(gpTrainingRows(audit.gp).map(({ label, value }) => [label, value]));
  }
  if (judge) {
    // 名额点：GP 当时对它的裁判记录（它不经 GP 裁决，这份记录留作事后对照）
    model["GP 对这个名额点的看法"] = judge.duplicate
      ? { "和已评估的点重复": "是" }
      : section([
        ["可行概率", percent(judge.feasible_prob)],
        ["名次 / 候选池", `${judge.rank} / ${judge.pool}`],
        ["预测频率", judge.predicted_frequency],
        ["频率的不确定度", judge.frequency_sd],
        ["预测的主目标", judge.predicted_objective],
        ["主目标的不确定度", judge.objective_sd],
        ["GP 本来会选", judge.selected_label],
        judge.llm_selected != null && ["大模型给的点就是 GP 的首选", judge.llm_selected ? "是" : "否"],
      ]);
  }
  if (bo.constraints && Object.keys(bo.constraints).length) {
    model["各项约束的实测值"] = Object.fromEntries(Object.entries(bo.constraints)
      .map(([metric, value]) => [boConstraintLabel(metric), value]));
  }
  if (quota.item) {
    model["大模型这一步给出的"] = Object.fromEntries(Object.entries(quota.item)
      .map(([key, value]) => [RECORD_KEY_LABELS[key] || key, value]));
  }
  // 逐点信号诊断：后端 engine/signal_diagnosis.py 随读数存成 <指标>_signal。旧记录没有这一项，不补默认值。
  const signals = signalRows(metrics);
  if (signals.length) {
    model["信号诊断（这一点的实测信号）"] = Object.fromEntries(signals.map((item) => [item.name, item.detail]));
  }
  // 逐模型准入与预测：每个模型自己筛训练样本，预测来自这个点被评估之前的模型。旧记录没有这一项。
  const models = pointModels(bo);
  if (models.length) {
    model["逐模型准入与预测（这一步的模型）"] = Object.fromEntries(models.map((item) => [item.label, item.detail]));
  }
  return model;
};
const pointDetailVisible = ref(false);
const pointDetailTitle = computed(() => (inspectedBO.value ? `第 ${inspectGen.value} 点的详情` : "点详情"));
const pointDetailRows = computed(() => {
  const rows = [];
  const model = pointDetailModel(inspectedBO.value, inspectGen.value, Object.keys(inspectedParams.value || {}),
    inspectedMetrics.value);
  if (model) flattenRecord(model, null, 0, rows);
  return rows;
});
const openTaskRecords = () => {
  recordsVisible.value = true;
  loadTaskRecords();
};

const recordValueText = (value) => {
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "number") return Number.isInteger(value) ? String(value) : String(Number(value.toPrecision(5)));
  if (typeof value === "string") return value;
  return JSON.stringify(value);
};
// 大模型的回复是一段 JSON：摊成一列“字段名：内容”，层级用缩进表示
const flattenRecord = (value, key, depth, out) => {
  if (value === null || value === undefined) return;
  const label = RECORD_KEY_LABELS[key] || key;
  if (typeof value !== "object") {
    out.push({ depth, label: key === null ? "" : label, text: recordValueText(value) });
    return;
  }
  if (Array.isArray(value)) {
    const plainList = value.every((v) => typeof v !== "object" || v === null);
    const pairedList = !plainList && value.every(
      (v) => Array.isArray(v) && v.length === 2 && typeof v[0] !== "object" && typeof v[1] === "string");
    if (plainList || pairedList) {
      // 一串文字（或 [编号, 内容] 的对照表）：先给个小标题，再一条一行
      if (key !== null) out.push({ depth, heading: label });
      if (!value.length) out.push({ depth: depth + 1, label: "", text: "（空）" });
      value.forEach((v) => out.push({
        depth: key !== null ? depth + 1 : depth,
        label: pairedList ? String(v[0]) : "",
        text: recordValueText(pairedList ? v[1] : v),
      }));
      return;
    }
    // 一串对象：每个算一张小卡片，里面的小标题比外面深一级
    value.forEach((item, i) => {
      if (key !== null) out.push({ depth, heading: `${label} ${i + 1}` });
      flattenRecord(item, null, depth + 1, out);
    });
    return;
  }
  if (key !== null) out.push({ depth, heading: label });
  Object.entries(value).forEach(([k, v]) => flattenRecord(v, k, key !== null ? depth + 1 : depth, out));
};
const parseLlmJson = (text) => {
  const stripped = String(text || "").trim().replace(/^```(?:json)?\s*/i, "").replace(/```\s*$/, "");
  try {
    return JSON.parse(stripped);
  } catch (e) {
    return null;
  }
};
const activeRecordBlocks = computed(() => {
  if (!activeRecord.value) return null;
  const parsed = parseLlmJson(activeRecord.value.response);
  if (!parsed || typeof parsed !== "object") return null;
  const out = [];
  flattenRecord(parsed, null, 0, out);
  return out;
});
const recordPartText = computed(() => {
  const rec = activeRecord.value;
  if (!rec) return "";
  if (recordPart.value === "reasoning") return rec.reasoning || "";
  if (recordPart.value === "prompt") return rec.prompt || "";
  // 回复是 JSON 对象时上面已经按字段摊开了；走到这里的是整段 JSON 或纯文字
  const parsed = parseLlmJson(rec.response);
  return parsed !== null && typeof parsed === "object" ? JSON.stringify(parsed, null, 2) : rec.response || "";
});

// 全屏与重绘管理函数
const toggleFullscreen = (e) => {
  const card = e.currentTarget.closest(".chart-card");
  if (!card) return;
  if (!document.fullscreenElement) {
    // 强行赋予当前主题 Class，打破全屏顶层的样式隔离
    card.classList.remove("light-mode", "dark-mode");
    card.classList.add(isDarkMode.value ? "dark-mode" : "light-mode");
    card
      .requestFullscreen()
      .catch((err) => message.error(`无法进入全屏: ${err.message}`));
  } else {
    document.exitFullscreen();
  }
};
const handleFullscreenChange = () => {
  // 检测当前是否处于全屏状态
  const isFullscreen = !!document.fullscreenElement;

  // 散点卡进出全屏：悬浮框要换地方挂（见 scatterTooltipHost），重建一次图表，数据随后由 refreshScatterFilter 放回去
  const scatterCard = scatterChartRef.value?.closest(".chart-card");
  const cardIsFullscreen = !!scatterCard && document.fullscreenElement === scatterCard;
  if (scatterChartRef.value && cardIsFullscreen !== scatterCardFullscreen) {
    scatterCardFullscreen = cardIsFullscreen;
    createScatterChart();
    if (scatterDataArrayRaw.length) refreshScatterFilter();
  }

  // 设定全屏和非全屏的字号大小
  const axisFontSize = isFullscreen ? 16 : 13; // 坐标轴字号
  const tooltipFontSize = isFullscreen ? 18 : 13; // 悬浮框字号

  // 提取主题颜色，防止覆盖掉原有的深色/浅色模式适配
  const tc = getThemeColor();
  const gc = getGridColor();
  const dashStyle = { lineStyle: { color: gc, type: "dashed" } };

  // 动态构建需要覆盖的 Option
  const fontUpdateOption = {
    tooltip: {
      textStyle: { fontSize: tooltipFontSize },
    },
    xAxis: {
      axisLabel: { fontSize: axisFontSize, color: tc },
      splitLine: dashStyle,
    },
    yAxis: {
      axisLabel: { fontSize: axisFontSize, color: tc },
      splitLine: dashStyle,
    },
  };

  // 1. 更新波形审查台
  if (inspectorChart) {
    inspectorChart.setOption(fontUpdateOption);
  }

  // 2. 更新散点图 (如果需要，还可以放大 symbolSize)
  if (scatterChart) {
    scatterChart.setOption({
      ...fontUpdateOption,
      series: [{ symbolSize: isFullscreen ? 16 : 10 }], // 全屏时把散点也变大
    });
  }

  // 3. 更新趋势图 (注意趋势图有多个 Y 轴)
  if (trendChart) {
    trendChart.setOption({
      tooltip: { textStyle: { fontSize: tooltipFontSize } },
      xAxis: {
        axisLabel: { fontSize: axisFontSize, color: tc },
        splitLine: dashStyle,
      },
      yAxis: (trendChart.getOption()?.yAxis || []).map((_, i) => ({
        axisLabel: { fontSize: axisFontSize, color: tc }, ...(i === 0 ? { splitLine: dashStyle } : {}),
      })),
    });
  }

  // 保留原有的重绘逻辑，确保尺寸铺满
  handleResize();
  setTimeout(handleResize, 100);
  setTimeout(handleResize, 300);
  setTimeout(handleResize, 600);
};

// ========================================================
// 新增：WebSocket 专属房间通信逻辑
// ========================================================
let ws = null;
let pendingSnapshot = null;
const indexArchivedIndividuals = (rows, keepLive = false) => {
  if (!keepLive) Object.keys(allDataPool).forEach((key) => delete allDataPool[key]);
  (rows || []).forEach((item) => {
    const genKey = String(item.gen);
    const indKey = String(item.ind);
    if (!allDataPool[genKey]) allDataPool[genKey] = {};
    const previous = allDataPool[genKey][indKey];
    // 实时帧可以比快照更新。按需读取的归档波形则随新快照重建，同号基准可能已修正路径。
    if (keepLive && previous && !Object.hasOwn(previous, "waveform_loaded")) {
      previous.db_id = item.id;
      previous.has_waveform = item.has_waveform;
      return;
    }
    if (previous?.db_id) waveformRequests.delete(previous.db_id);
    allDataPool[genKey][indKey] = {
      db_id: item.id,
      params: item.params || {},
      metrics: item.metrics || {},
      score: item.score,
      has_waveform: item.has_waveform,
      waveform_loaded: false,
    };
  });
};
let reconnectTimer = null;
let isPageUnmounting = false;

const resetOptimizationRuntime = () => {
  if (reconnectTimer) {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (ws) {
    const activeSocket = ws;
    ws = null;
    activeSocket.close();
  }
  const taskId = currentTaskId.value;
  isRunning.value = false;
  pauseState.value = "none";
  currentTaskId.value = null;
  if (islandState && islandState.CstOpt.taskId === taskId) {
    islandState.CstOpt.isRunning = false;
    islandState.CstOpt.taskId = null;
    setIslandControl(islandState.CstOpt, "none");
    islandState.CstOpt.progress = 0;
  }
};

const scheduleWebSocketReconnect = (taskId, attaching) => {
  if (
    isPageUnmounting ||
    !isRunning.value ||
    currentTaskId.value !== taskId
  ) {
    return;
  }
  if (reconnectTimer) window.clearTimeout(reconnectTimer);
  reconnectTimer = window.setTimeout(() => connectWebSocket(taskId, attaching), 1500);
};

if (islandState) {
  watch(
    () => islandState.CstOpt.isRunning,
    async (active) => {
      if (!active && isRunning.value && currentTaskId.value) {
        const taskId = currentTaskId.value;
        await restoreMonitorSnapshot(taskId, ws, false);
        if (currentTaskId.value === taskId && !isPageUnmounting && !islandState.CstOpt.isRunning) resetOptimizationRuntime();
      }
    },
  );
}

const restoreMonitorSnapshot = async (taskId, socket, attaching) => {
  if (attaching) message.loading("正在载入历史任务记录...");
  try {
    const resData = await axios.get(
      `${API_BASE}/get_task_data/${taskId}`, { params: { include_waveforms: false }, timeout: 10000 },
    );
    if (ws !== socket || isPageUnmounting || currentTaskId.value !== taskId) return;
    if (resData.data.status === "success") {
      const d = resData.data;
      runtimeTotal.value = d.total_gen || 0;
      if (d.magic_review) magicReview.value = d.magic_review;

      if (attaching) {
        invalidateProjectRequests();
        const saved = d.config_json || {};
        const historyPath = historyTasks.value.find((t) => t.id === taskId)?.cst_path;
        applyProjectConfig(saved, saved.cstPath || historyPath || "");
        if (!saved.algo) config.algo.nGen = d.total_gen || 50;
        for (const key of Object.keys(bestMetrics)) delete bestMetrics[key];
        currentGen.value = 0;
      }
      if (attaching) initCharts();
      indexArchivedIndividuals(d.scatter_data, !attaching);
      scatterDataArrayRaw.splice(
        0,
        scatterDataArrayRaw.length,
        ...(attaching ? d.scatter_data : mergeMonitorPoints(d.scatter_data, scatterDataArrayRaw)),
      );
      indexColdBoPoints(d.scatter_data);
      if (autoTrackLatest.value) selectLatestColdBoPoint();
      if (attaching) setDefaultScatterAxes();
      updateScatterBounds();
      refreshScatterFilter();
      const trends = attaching ? d.trend_data : mergeMonitorTrends(d.trend_data, trendAxisData, trendSeriesData);
      trendAxisData.splice(
        0,
        trendAxisData.length,
        ...trends.axis,
      );

      // 2. 动态恢复所有目标的趋势线数据
      config.targetsList.forEach((t) => {
        if (!trendSeriesData[t.name]) trendSeriesData[t.name] = [];
        trendSeriesData[t.name].splice(
          0,
          trendSeriesData[t.name].length,
          ...(trends[t.name] ||
            Array(trends.axis.length).fill(null)),
        );
      });

      // 3. 动态重绘趋势图
      if (trendChart) {
        const dynamicSeries = config.targetsList.map((t) => ({
          name: t.name,
          data: trendSeriesData[t.name],
        }));
        trendChart.setOption({
          xAxis: { data: trendAxisData },
          series: dynamicSeries,
        });
      }

      // 4. 动态恢复顶部发光指标卡片的最新值
      if (trendAxisData.length > 0) {
        currentGen.value = Math.max(attaching ? 0 : currentGen.value, trendAxisData[trendAxisData.length - 1]);
        config.targetsList.forEach((t) => {
          if (
            trendSeriesData[t.name] &&
            trendSeriesData[t.name].length > 0
          ) {
            bestMetrics[t.name] =
              trendSeriesData[t.name][
                trendSeriesData[t.name].length - 1
              ];
          }
        });

        // 接管任务时，同步唤醒灵动岛的进度，避免因全局状态落后而卡在 0%
        if (islandState && islandState.CstOpt.isRunning) {
          islandState.CstOpt.progress = Math.round(
            (currentGen.value / (totalGen.value || 1)) * 100,
          );
        }
      }
      if (attaching) message.success("已载入历史任务记录");
      if (attaching) fetchModelPreview();
      updateInspectorChart();
      return true;
    } else {
      if (attaching) message.error(`数据恢复失败: ${resData.data.message}`);
    }
  } catch (error) {
    if (ws === socket && !isPageUnmounting && currentTaskId.value === taskId) {
      message.error("历史记录读取失败，监控台继续接收实时消息");
    }
  }
};

const connectWebSocket = (taskId, attaching = false) => {
  if (isPageUnmounting) return;
  // 1. 如果之前有连接，先切断（防止重复点击产生多个监听）
  if (ws) {
    const previousSocket = ws;
    ws = null;
    previousSocket.close();
  }

  // 2. 拿着后端刚刚分配的 taskId，连入专属数据通道
  const socket = new WebSocket(`${WS_BASE}/progress/${taskId}`);
  ws = socket;
  // 3. 监听后端发来的消息
  socket.onmessage = async (event) => {
    if (pendingSnapshot) await pendingSnapshot;
    if (ws !== socket || currentTaskId.value !== taskId || isPageUnmounting) return;
    const data = JSON.parse(event.data);
    if (data.magic_review?.task_id === taskId) magicReview.value = data.magic_review;
    if (data.type === "individual_progress") {
      // 混合 BO 按实际主目标读，不把配置顺序中的第一项当作主目标。
      const firstName = (isColdBo.value && coldBoObjective(config)?.name) || config.targetsList[0]?.name || "Value";
      const firstVal = data.metrics?.[firstName];
      const valueLabel = firstVal != null && Number.isFinite(Number(firstVal)) ? Number(firstVal).toPrecision(6) : "—";
      logs.value.push(
        `[SYSTEM] 正在计算 Gen ${data.gen} ... [${data.ind}/${data.total_ind}] ${data.is_valid === false ? "样本无效" : "完成"} | ${firstName}: ${valueLabel}`,
      );
      scrollToBottom();

      // 2. 动态存入波形内存池
      if (!allDataPool[data.gen]) allDataPool[data.gen] = {};
      allDataPool[data.gen][data.ind] = data.wave_data;

      if (autoTrackLatest.value) {
        inspectGen.value = data.gen;
        inspectInd.value = data.ind;
        updateInspectorChart();
      }

      // 已经从快照载入的记录无需重复追加。
      if (scatterDataArrayRaw.some((point) => point.gen === data.gen && point.ind === data.ind)) return;
      scatterDataArrayRaw.push({
        gen: data.gen,
        ind: data.ind,
        score: data.score,
        is_valid: data.is_valid,
        metrics: data.metrics, // 全量字典入库
        params: data.wave_data.params,
      });
      refreshScatterFilter();
    } else if (data.type === "progress") {
      //1. 更新顶部发光卡片
      currentGen.value = Math.max(currentGen.value, data.gen);
      if (data.total_gen) runtimeTotal.value = data.total_gen;

      if (islandState && islandState.CstOpt.isRunning) {
        islandState.CstOpt.progress = Math.round(
          (currentGen.value / (totalGen.value || 1)) * 100,
        );
      }

      //1.5 接收并解析算法专属遥测数据 (如果后端发了的话)
      if (data.telemetry) {
        // 清空旧遥测数据，混入新数据
        for (const key in telemetryData) delete telemetryData[key];
        Object.assign(telemetryData, data.telemetry);
      }

      logs.value.push(
        `[SYSTEM] ${data.message}`,
      );
      scrollToBottom();

      // 不带点的进度消息（暂停、恢复、体检、复盘）：只进日志，不动图表里的点
      if (!Array.isArray(data.batch_logs) || data.batch_logs.length === 0) {
        if (data.telemetry?.["阶段"] === "已暂停" && pauseState.value !== "resuming") setPageControl("paused");
        else if (data.telemetry?.["阶段"] === "已恢复") setPageControl("none");
        return;
      }

      // 有样本的批次才替换卡片。整批无有效样本时清除上轮读数，暂停、日志等空包不影响卡片。
      if (data.gen === currentGen.value) {
        Object.keys(bestMetrics).forEach((key) => delete bestMetrics[key]);
        Object.assign(bestMetrics, data.best_metrics);
      }
      //2. 覆盖波形数据
      allDataPool[data.gen] = data.waves_dict;

      //3. 动态绘制趋势图折线
      let position = trendAxisData.indexOf(data.gen);
      if (position < 0) position = trendAxisData.push(data.gen) - 1;
      config.targetsList.forEach((t) => {
        if (!trendSeriesData[t.name]) trendSeriesData[t.name] = [];
        trendSeriesData[t.name][position] = data.best_metrics?.[t.name] ?? null;
      });

      if (trendChart) {
        const dynamicSeries = config.targetsList.map((t) => ({
          name: t.name,
          data: trendSeriesData[t.name],
        }));
        trendChart.setOption({
          xAxis: { data: trendAxisData, name: isColdBo.value ? "点" : "Gen" },
          series: dynamicSeries,
        });
      }

      //4. 补全详尽参数的散点（用 splice 保留响应式代理）
      const filtered = scatterDataArrayRaw.filter(
        (item) => item.gen !== data.gen,
      );
      scatterDataArrayRaw.splice(0, scatterDataArrayRaw.length, ...filtered);
      const points = data.batch_logs.map((ind) => ({
        gen: data.gen,
        ind: ind.No,
        score: ind.Score,
        is_valid: ind.is_valid,
        metrics: ind.metrics,
        params: ind.params,
      }));
      scatterDataArrayRaw.push(...points);
      indexColdBoPoints(points);
      if (isColdBo.value && autoTrackLatest.value) {
        selectLatestColdBoPoint();
        updateInspectorChart();
      }
      updateScatterBounds();
      refreshScatterFilter();
    } else if (data.type === "finish") {
      if (data.total_gen) runtimeTotal.value = data.total_gen;
      resetOptimizationRuntime();
      logs.value.push(
        `[SYSTEM] ${data.message}`,
      );
      if (boReviewExpected()) {
        logs.value.push(
          `[SYSTEM] 收尾复盘报告在后台生成，稍后在“任务记录”里看`,
        );
      }
      scrollToBottom();
      fetchHistoryTasks();
    } else if (data.type === "stopped") {
      resetOptimizationRuntime();
      logs.value.push(
        `[STOPPED] ${data.message || "任务已安全停止，可从断点继续"}`,
      );
      if (data.baseline_review) {
        config.selectedHistoryTask = taskId;
        void reviewBaseline(taskId, data.baseline_review);
      } else if (boReviewExpected()) {
        logs.value.push(
          `[SYSTEM] 收尾复盘报告在后台生成，稍后在“任务记录”里看`,
        );
      }
      scrollToBottom();
      fetchHistoryTasks();
    } else if (data.type === "error") {
      resetOptimizationRuntime();
      logs.value.push(
        `[ERROR] 引擎中断: ${data.message}`,
      );
      scrollToBottom();
      fetchHistoryTasks();
    }
  };

  socket.onopen = () => {
    if (ws !== socket || isPageUnmounting) return;
    const snapshot = restoreMonitorSnapshot(taskId, socket, attaching);
    pendingSnapshot = snapshot;
    snapshot.then(restored => { if (restored) attaching = false; }).finally(() => {
      if (pendingSnapshot === snapshot) pendingSnapshot = null;
    });
    logs.value.push(
      `[SYSTEM] 数据遥测通道已建立 (Room: ${taskId})`,
    );
    scrollToBottom();
  };

  socket.onclose = () => {
    if (ws !== socket || isPageUnmounting) return;
    ws = null;
    console.log(`通道 ${taskId} 已关闭`);
    if (isRunning.value) {
      message.warning("WebSocket 连接已断开，正在尝试恢复监控");
      scheduleWebSocketReconnect(taskId, attaching);
    }
  };

  socket.onerror = (event) => {
    console.error(`通道 ${taskId} WebSocket 异常`, event);
  };
};

selectedTrendLines.value = config.targetsList.map((t) => t.name);

// 这次运行结束后后台会不会写复盘报告（LLM 总开关和收尾复盘都开着才会）
const boReportExpected = computed(() => isColdBo.value
  && config.algo.bo.llmAssist.enabled && config.algo.bo.llmAssist.report);
// 后端写不写还有两个条件：跑完了开局，并且有达标点（同 engine/task_bo.py）。不写的时候这里就不提
const boReviewExpected = () => boReportExpected.value
  && scatterDataArrayRaw.length > coldBoInitialBudget.value
  && scatterDataArrayRaw.some((item) => item.metrics?._bo?.status === "feasible");

// 请求失败的原因。后端的报错有四种样子：{message}、{detail: 一段文字}、数据校验错误的数组、纯文本
const errorText = (error, fallback) => {
  const data = error?.response?.data;
  if (typeof data === "string" && data.trim()) return data;
  if (typeof data?.message === "string" && data.message) return data.message;
  const detail = data?.detail;
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] || {};
    const where = Array.isArray(first.loc) ? first.loc.filter((part) => part !== "body").join(".") : "";
    return [where, first.msg].filter(Boolean).join("：");
  }
  return fallback || "未知错误";
};

// ====== 开跑前体检 ======
// 只对混合 BO、大模型助手和体检开关都开着时做。点“启动”之后、清图表和锁界面之前跑在后端：不建任务、不仿真。
// 体检和用户确认期间若改动配置，不回填、不启动。通过后携带确认过的载荷和体检编号。
// decision 是 "passed"（没有发现）、"skipped"（有发现，用户选了跳过），
// 或者 null（这次没体检或没跑成，照常启动）；note 是写进日志的一句话。
// 用户选“回去修改”时 decision 是 "back"，启动流程就停在那里，保留已经回填的角色。
const prechecking = ref(false);

// 新工程需要保留所有经体检确认的映射，包括碰巧和历史默认名一致的项。
const applyPrecheckRoles = (roles) => {
  for (const { role, name } of roles || []) {
    if (name && (config.algo.bo.roleMode === "project" || name !== DEFAULT_ROLES[role])) {
      config.algo.bo.roles[role] = name;
    }
  }
};

// 体检有发现时的弹窗：上面是认出的角色对应表，下面是逐条发现（提醒排在前）。
// 用户选了“跳过，照常跑”给 true；选了“回去修改”或关掉弹窗给 false。
const askPrecheckDecision = (report) => new Promise((resolve) => {
  let settled = false;
  const settle = (skipped) => {
    if (settled) return;
    settled = true;
    resolve(skipped);
  };
  const missing = report.roles.filter((r) => !r.name).length;
  const tube = report.tube || {};
  const sources = tube.sources || {};
  const anode = report.roles.find((r) => r.role === "anode_inner_radius")?.name;
  const tubeUsed = [
    tube.cavities ? `腔数 ${tube.cavities}（${sources.cavities === "手填" ? "你手填的" : "从工程结构里读到的"}）` : "",
    tube.anode_inner_radius ? `阳极内半径 ${tube.anode_inner_radius} mm（${
      sources.rA === "管型描述" ? "从工程结构里读到的"
        : sources.rA === "角色表" && anode ? `按“阳极内半径”对应的 ${anode} 取的` : "配置里写的"}）` : "",
  ].filter(Boolean);
  dialog.warning({
    title: `开跑前体检：${report.findings.length} 项发现`,
    style: { width: "640px" },
    content: () => h("div", { class: "precheck-body" }, [
      h("div", { class: "precheck-heading" }, `认出的物理角色（${report.roles.length - missing} / ${report.roles.length}）`),
      h("div", { class: "precheck-roles" }, report.roles.flatMap((r) => [
        h("span", { class: "precheck-role-key" }, r.label),
        h("span", { class: r.name ? "" : "is-missing" }, r.name ? `${r.name}（${r.source}）` : "没认出"),
      ])),
      // 腔数和阳极内半径最终用的是多少、从哪来的（12-21）：角色对应上了却还提示“没读到”时，看这一行就知道数从哪来
      tubeUsed.length ? h("p", { class: "precheck-note" }, `管子参数用的是：${tubeUsed.join("；")}。`) : null,
      report.llm?.note ? h("p", { class: "precheck-note" }, `大模型的备注：${report.llm.note}`) : null,
      h("div", { class: "precheck-heading" }, "发现"),
      ...report.findings.map((f) => h("div", { class: ["precheck-finding", f.severity === "warn" ? "is-warn" : ""] }, [
        h("span", { class: "precheck-tag" }, f.severity === "warn" ? "提醒" : "提示"),
        f.text,
      ])),
      report.notes?.length ? h("p", { class: "precheck-note" }, `没跑成的步骤：${report.notes.join("；")}`) : null,
      h("p", { class: "precheck-foot" }, "关闭后会把识别结果回填到“物理角色”。选择“回去修改”时不会启动任务。"),
    ].filter(Boolean)),
    positiveText: "跳过，照常跑",
    negativeText: "回去修改",
    closable: false,
    maskClosable: false,
    onPositiveClick: () => settle(true),
    onNegativeClick: () => settle(false),
    onAfterLeave: () => settle(false),
  });
});

const precheckBeforeStart = async () => {
  const assist = config.algo.bo.llmAssist;
  if (!isColdBo.value || !assist.enabled || !assist.precheck) return { decision: null, note: "" };
  const submitted = buildConfigPayload();
  // 历史选择也要比对，避免正在加载另一任务时用上一个任务的参数启动。
  const snapshot = JSON.stringify(config);
  const changed = () => JSON.stringify(config) !== snapshot;
  const stale = { decision: "back", stale: true, note: "体检期间配置已变化，本次未启动。请确认配置后重新启动。" };
  try {
    const { data } = await axios.post(`${API_BASE}/precheck`, submitted);
    if (changed()) return stale;
    const report = data?.precheck || {};
    if (report.state === "findings") {
      const skip = await askPrecheckDecision(report);
      if (changed()) return stale;
      applyPrecheckRoles(report.roles);
      return skip
        ? { decision: "skipped", precheckId: report.precheckId, payload: buildConfigPayload(),
            note: `开跑前体检：${report.findings.length} 项发现，你选择了跳过，照常跑（明细在这个任务的任务记录里）` }
        : { decision: "back", note: "开跑前体检：你选择了回去修改。改完再点“启动联合优化”，会重新体检" };
    }
    const meta = report.llm?.model ? `（大模型 ${report.llm.model}，${report.llm.latency_s} 秒）` : "";
    if (report.state === "passed") {
      const known = report.roles.filter((r) => r.name).length;
      applyPrecheckRoles(report.roles);
      return { decision: "passed", precheckId: report.precheckId, payload: buildConfigPayload(),
        note: `开跑前体检：没有发现问题${meta}。认出 ${known} / ${report.roles.length} 个物理角色` };
    }
    // 没跑成（大模型没配、配置没过引擎的检查、后端出错）：不挡启动，原因写进日志
    return { decision: null, note: `开跑前体检没跑成（${report.reason || "后端没有给出结果"}），照常启动` };
  } catch (error) {
    if (changed()) return stale;
    return { decision: null, note: `开跑前体检没跑成（${errorText(error, error.message)}），照常启动` };
  }
};

const boGridIssue = ({ paramsList, algo }) => {
  if (algo.bo.parameterDecimals !== 2) return "";
  // 用十进制字符串平移小数点，避免 0.29 * 100 的二进制尾差吞掉一个网格点。
  const ticks = value => {
    const [digits, exponent] = String(value).split("e");
    return Number(digits + "e" + (Number(exponent ?? 0) + 2));
  };
  const narrow = paramsList.filter(p => p.opt && Number.isFinite(p.min) && Number.isFinite(p.max) &&
    Math.ceil(ticks(p.min)) >= Math.floor(ticks(p.max)));
  return narrow.length ? `「${narrow.map(p => p.name).join("、")}」按 2 位小数取值后不足两个网格点。请关闭两位小数取值或扩大范围。` : "";
};

// 在体检发起外部调用前检查输入。后端仍负责验证整个任务。
const boConfigurationIssue = ({ paramsList, targetsList, algo }) => {
  const bo = algo.bo;
  const verify = bo.reuse?.enabled === false ? 0 : (bo.reuse?.verify ?? 0);
  if (!Number.isInteger(verify) || verify < 0 || verify > 12) return "历史复验点数必须为 0 到 12 的整数";
  if (bo.gpAlpha != null && (!Number.isFinite(bo.gpAlpha) || bo.gpAlpha < Math.sqrt(Number.EPSILON))) {
    return "GP 噪声方差比须不小于数值稳定下限（约 1.49×10⁻⁸），留空为自动估计。";
  }
  const params = new Set(paramsList.map(p => p.name));
  const explicit = new Set();
  for (const [role, name] of Object.entries(bo.roles)) {
    if (!name) continue;
    if (!params.has(name)) return `物理角色 ${role} 对应的参数「${name}」已不存在，请重新选择或清空。`;
    if (explicit.has(name)) return `参数「${name}」对应多个物理角色，请核对。`;
    explicit.add(name);
  }
  const gridIssue = boGridIssue({ paramsList, algo });
  if (gridIssue) return gridIssue;
  if (bo.perturbation != null && !(bo.perturbation > 0 && bo.perturbation <= 0.5)) return "开局扰动比例应大于 0 且不超过 0.5。";
  const names = new Set();
  const reserved = new Set(["error", "_bo", "axis", "__proto__", "constructor", "prototype"]);
  const suffixes = {
    time_mean: ["_fluc_abs", "_fluc_rel"], freq_peak: ["_side_ratio"], time_fft: ["_side_ratio"],
    bandwidth: ["_start_freq", "_end_freq", "_center_freq"],
    freq_point: ["_actual_freq", "_extremum_val", "_extremum_freq", "_is_extremum"],
  };
  for (const t of targetsList) {
    const name = t.name?.trim();
    if (!name || names.has(name)) return "目标名称必须非空且各不相同，请核对。";
    names.add(name);
    for (const suffix of suffixes[t.extractMethod || "time_mean"] || []) reserved.add(name + suffix);
    const multiplier = Number(t.multiplier ?? 1);
    if (!Number.isFinite(multiplier) || !multiplier ||
      (["freq_peak", "time_fft"].includes(t.extractMethod) && multiplier < 0)) {
      return `请为「${name}」填写有效的非零倍率，频率倍率须大于 0。`;
    }
    if (t.extractMethod === "freq_point" && t.path?.trim() && !Number.isFinite(t.target_freq)) {
      return `请为「${name}」填写查询频率，使用 CST 横轴原单位。`;
    }
    if (t.mode === "target" && !(t.tolerance > 0)) return `请为「${name}」填写大于 0 的容差。`;
  }
  for (const name of names) {
    if (reserved.has(name) || name.endsWith("_curve")) return `「${name}」与系统或派生字段同名，请修改目标名称。`;
  }
  if (!targetsList.some(t => t.path?.trim() && ["maximize", "minimize"].includes(t.mode)
    && (!bo.objective || t.name === bo.objective))) return "请指定有结果路径的最大化或最小化目标作为 BO 主目标。";
  if (bo.frequencyMetric && !targetsList.some(t => t.name === bo.frequencyMetric && isBoFrequencyTarget(t))) {
    return "所选频率目标已失效，请重新选择带结果路径的频谱定值目标，或清空频率选择。";
  }
  return "";
};

const startOptimization = async () => {
  if (isRunning.value || prechecking.value || isResuming.value) return;
  // 1. 基础校验 (防呆设计)
  if (!config.cstPath) {
    message.error("请先选择或填写 CST 项目路径！");
    return;
  }
  if (configBusy.value) return;
  if (!checkStableTime()) return;
  const timing = config.env || {};
  if (["solverTimeout", "pollInterval"].some(key =>
    key in timing && (!Number.isFinite(timing[key]) || timing[key] <= 0))) {
    message.warning("单次求解超时和轮询间隔都必须大于零");
    return;
  }
  const optVars = config.paramsList.filter((p) => p.opt);
  if (optVars.length === 0) {
    message.warning("请至少勾选一个优化变量 (Opt)！");
    return;
  }
  if (!config.targetsList.length) {
    message.warning("请至少配置一个优化目标！");
    return;
  }

  if (isColdBo.value) {
    const issue = boConfigurationIssue(config);
    if (issue) return message.warning(issue);
    if (!await canUseDraft("start")) return;
  } else {
    const issue = batchConfigIssue(config);
    if (issue) return message.warning(issue);
  }

  // 开跑前体检：在清图表、锁界面之前做。有发现就弹窗等用户选；选“回去修改”就停在这里，并保留回填的角色
  prechecking.value = true;
  let precheck;
  try {
    precheck = await precheckBeforeStart();
  } catch (error) {
    message.error(errorText(error, "无法读取当前配置，请检查后重试"));
    return;
  } finally {
    prechecking.value = false;
  }
  if (isPageUnmounting) return;
  if (precheck.decision === "back") {
    if (precheck.stale) message.warning(precheck.note);
    logs.value.push(`[SYSTEM] ${precheck.note}`);
    scrollToBottom();
    return;
  }

  // 2. 界面状态锁定，开始请求
  isRunning.value = true;
  pauseState.value = "none";
  logs.value.push(
    "[INFO] 正在将配置发送至后台引擎...",
  );
  scrollToBottom();

  try {
    // 3. 发送 POST 请求，把配置表交给后端（只带后端读的键）
    const payload = precheck.payload ?? buildConfigPayload();
    // 体检跑过、用户确认过角色对应表：后端据此把角色表按工程存下来，并把这次体检记进任务记录
    if (precheck.decision) payload.algo.bo.precheckDecision = precheck.decision;
    if (precheck.precheckId) payload.algo.bo.precheckId = precheck.precheckId;
    const response = await axios.post(`${API_BASE}/start_optimization`, payload);

    if (response.data.status !== "success" || !response.data.task_id) {
      throw new Error(response.data.message || "后台未返回有效的任务编号");
    }
    // 4. 后端接收成功，下发 Task ID
    currentGen.value = 0;
    runtimeTotal.value = 0;
    Object.keys(bestMetrics).forEach((k) => delete bestMetrics[k]);
    trendAxisData.length = 0;
    Object.keys(trendSeriesData).forEach((k) => (trendSeriesData[k] = []));
    scatterDataArrayRaw.length = 0;
    for (const key in allDataPool) delete allDataPool[key]; // 清空波形池
    for (const key in telemetryData) delete telemetryData[key]; //清空旧遥测数据
    logs.value = []; // 清空日志
    if (precheck.note) logs.value.push(`[SYSTEM] ${precheck.note}`);

    if (isColdBo.value) {
      autoTrackLatest.value = true;
      inspectGen.value = inspectInd.value = 1;
    }
    setDefaultScatterAxes();
    // 强制重置 Echarts 画面
    initCharts();
    if (inspectorChart) inspectorChart.setOption({ series: [] });
    config.selectedHistoryTask = null;
    message.success("引擎指令下发成功！");
    importBackup.value = null;
    const newTaskId = response.data.task_id;
    currentTaskId.value = newTaskId;
    displayedTaskId.value = newTaskId;
    runtimeTotal.value = response.data.total_gen || 0;
    if (islandState) Object.assign(islandState.CstOpt, {
      isRunning: true, taskId: newTaskId, progress: 0,
      taskName: config.taskName || newTaskId, filePath: config.cstPath,
    });
    logs.value.push(
      `[SYSTEM] 任务 ID: ${newTaskId}`,
    );
    logs.value.push(
      `[SYSTEM] ${response.data.message}`,
    );
    scrollToBottom();

    // 5. 连接该任务的专属 WebSocket 数据流
    connectWebSocket(newTaskId);
  } catch (error) {
    // 如果连 POST 请求都发不过去（比如后端没开）
    console.error("请求失败:", error);
    const detail = errorText(error, error.message);
    message.error(`任务启动失败: ${detail}`);
    logs.value.push(
      `[ERROR] 任务启动失败: ${detail}`,
    );
    resetOptimizationRuntime();
    scrollToBottom();
  }
};

// 三种编辑深度只改变可见区域。计划与项目选择、保存、启动共用同一份载荷。
const validating = ref(false);
const draftBusy = computed(() => isRunning.value || isExtending.value || isResuming.value || configBusy.value || prechecking.value || validating.value);
const plan = reactive(useBoPlan({
  config, visible:configWorkspaceVisible, enabled:isColdBo, busy:computed(() => configBusy.value || isRunning.value),
  opening:coldBoInitialBudget, build:buildConfigPayload, errorText,
}));
// 其他模式沿用同一份配置。只在用户编辑现有联动时同步，切换显示模式或载入历史不添加条件。
watch(() => {
  const list = config.targetsList;
  const linked = list.find(isCompanion);
  const primary = list.find(t => t.name === config.algo.bo.objective && ["maximize", "minimize"].includes(t.mode));
  const c = primary?.constraints;
  return { list, linked, primary, path: config.cstPath, cold: isColdBo.value, method: primary?.extractMethod,
    enabled: c?.enable, type: c?.fluc_type, limit: c?.max_fluc };
}, (next, prev) => {
  if (!prev || next.list !== prev.list || isRunning.value) return;
  if (next.path !== prev.path || next.primary !== prev.primary) {
    forgetCompanion(next.list);
    if (next.linked !== prev.linked || next.path !== prev.path) return;
  }
  if (next.linked !== prev.linked) return;
  syncCompanion(next.list, next.primary, undefined, next.cold);
  if (next.primary !== prev.primary) forgetCompanion(next.list);
});
const extraNotes = computed(() => [
  ...advancedNotes(config.algo.bo),
  ...boOverrides.value.map(item=>item.label),
]);
function openBo(){
  if (draftBusy.value) return;
  chooseOptimizer("BO-COLD");
  openConfigWorkspace("algorithm");
}
function pendingEdit(){
  if (!simpleForm.value?.pending) return false;
  message.warning("请先应用或取消尚未提交的主目标。");
  return true;
}
function leaveSimple(next){
  if (!simpleForm.value?.pending) return next();
  dialog.warning({
    title:"有未应用的输入", content:"主目标草稿尚未应用，离开后会丢失这部分输入。已应用的配置会保留。",
    positiveText:"放弃未应用输入",negativeText:"继续编辑",
    onPositiveClick:()=>{simpleForm.value?.discardPending();next();},
  });
}
function setWorkspaceVisible(show) {
  if (show) configWorkspaceVisible.value = true;
  else leaveSimple(()=>{configWorkspaceVisible.value=false;});
}
function changeEngine(type) {
  leaveSimple(()=>{chooseOptimizer(type);configWorkspaceTab.value="algorithm";});
}
function setBoMode(mode, tab = "algorithm") {
  if (mode === boMode.value || !modes.some(m=>m.value===mode)) return;
  leaveSimple(()=>{
    boMode.value=mode;
    saveMode(mode);
    configWorkspaceTab.value=tab;
  });
}
function openDraft(){
  if (!draftBusy.value && !pendingEdit()) draftDialog.value.open();
}
function decodeDraft(source){
  const editor=editorFor(source,source.cstPath);
  const issue=boConfigurationIssue(editor);
  if (issue) throw new Error(issue);
  return {editor,payload:buildConfigPayload(editor,true)};
}
function installEditor(editor){
  ++historyRequest;
  invalidateProjectRequests();
  clearProjectResults();
  boundProject=projectPathKey(editor.cstPath);
  Object.assign(config,editor);
  activeWaveTab.value=config.targetsList[0]?.name || "";
  openConfigWorkspace("algorithm");
  if(config.cstPath) fetchModelPreview();
}
function applyDraft(editor){
  if (draftBusy.value) return;
  importBackup.value=JSON.parse(JSON.stringify(config));
  installEditor(editor);
  message.success("配置已填入，尚未保存或启动。");
}
function undoDraft(){
  if (!importBackup.value || draftBusy.value) return;
  leaveSimple(()=>{
    const previous=importBackup.value;
    importBackup.value=null;
    installEditor(previous);
    message.info("已恢复导入前的编辑内容。");
  });
}
function onDatasetImported(){
  fetchHistoryTasks();
  plan.queue();
}
const canUseDraft = async (action) => {
  if(draftBusy.value || pendingEdit()) return false;
  const localIssue=simpleForm.value?.validate?.();
  if(localIssue){message.warning(localIssue);return false;}
  if(boMode.value==="simple" && plan.maxCalls == null) {
    openConfigWorkspace("algorithm");
    message.warning("请在简易模式下填写或确认总仿真次数上限。");
    return false;
  }
  if(action==="save" && plan.maxCalls == null) return true;
  if(plan.needed){message.warning(plan.needed);return false;}
  if(!config.taskName.trim()){message.warning("请填写任务名。");return false;}
  validating.value=true;
  try{
    const checked=await plan.run(action==="start");
    if (!checked || checked.status==="blocked"){
      openConfigWorkspace("algorithm");
      message.warning(checked?.errors?.[0] || plan.issue || "配置已变更，请重新核验。");
      return false;
    }
    if(!config.projectRevision)config.projectRevision=checked.project.revision;
    if (action==="start"){
      const snapshot=JSON.stringify(config);
      const proceed=await new Promise(resolve=>dialog.warning({
        title:"确认仿真任务",showIcon:false,style:{width:"min(640px,94vw)"},maskClosable:false,
        content:()=>h(BoLaunchReview,{config,report:checked,idle:boIdleReasons.value,rescue:boRescueHint.value}),
        positiveText:checked.needs_baseline_check?"确认并核验基准":"确认并继续",negativeText:"回去修改",
        onPositiveClick:()=>resolve(true),onAfterLeave:()=>resolve(false),
      }));
      if (!proceed || snapshot!==JSON.stringify(config)) return false;
    }
    return !isPageUnmounting && !isRunning.value && !configBusy.value;
  }finally{validating.value=false;}
};
async function exportDraft(){
  if(!await canUseDraft("export")) return;
  try{
    const payload=buildConfigPayload();
    const raw=JSON.stringify(payload,null,2);
    parseBoDraft(raw);
    const url=URL.createObjectURL(new Blob([raw],{type:"application/json"}));
    const link=document.createElement("a");
    link.download=(config.taskName.trim().replace(/[^\p{L}\p{N}_.-]+/gu,"_") || "BO")+".bo.json";
    link.href=url;
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url),10000);
  }catch(e){message.error(e.message);}
}

watch(isDarkMode, () => {
  const tc = getThemeColor();
  const gc = getGridColor();
  const tooltip = getTooltipStyle();
  const dashStyle = { lineStyle: { color: gc, type: "dashed" } };

  if (inspectorChart) {
    inspectorChart.setOption({
      tooltip,
      xAxis: { axisLabel: { color: tc }, splitLine: dashStyle },
      yAxis: { axisLabel: { color: tc }, splitLine: dashStyle },
    });
  }
  if (scatterChart) {
    scatterChart.setOption({
      tooltip,
      xAxis: { axisLabel: { color: tc }, splitLine: dashStyle },
      yAxis: { axisLabel: { color: tc }, splitLine: dashStyle },
      visualMap: { textStyle: { color: tc } },
      toolbox: { iconStyle: { borderColor: tc } },
    });
  }
  if (trendChart) {
    trendChart.setOption({
      tooltip,
      xAxis: { axisLabel: { color: tc }, splitLine: dashStyle },
      yAxis: (trendChart.getOption()?.yAxis || []).map((_, i) => ({
        axisLabel: { color: tc }, ...(i === 0 ? { splitLine: dashStyle } : {}),
      })),
    });
  }
});
</script>

<style scoped>
/* ==========================================================================
   Unified CST Workbench View (Tokens-Driven, Borderless Elevated Cards)
   ========================================================================== */
.cst-container {
  display: flex;
  gap: var(--gap-card);
  box-sizing: border-box;
  height: calc(100vh - var(--app-header-height));
  /* 工作台页内容密集，打开 AI 面板后还要让出 360px，左右留白比首页窄 */
  padding: var(--pad-page-y) 24px;
  background-color: var(--bg-page);
  color: var(--text-primary);
  min-width: 0;
  overflow: hidden;
}

.sidebar {
  width: 372px;
  flex: 0 0 372px;
  display: flex;
  flex-direction: column;
  gap: 16px;
  background-color: transparent;
  overflow: hidden;
}

.sidebar :deep(.n-scrollbar) {
  flex: 1;
  min-height: 0;
  max-height: none !important;
}

.sidebar-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 0 2px;
}

.sidebar-header h2 {
  margin: 0;
  font-size: var(--fs-page);
  font-weight: 600;
  color: var(--text-primary);
}

/* Main workspace column */
.main-content {
  flex: 1;
  min-width: 0;
  position: relative;
  display: flex;
  flex-direction: column;
  background-color: transparent;
  overflow: hidden;
}

/* 主区从上到下：状态条 → 左右两栏（左栏整轮、右栏单点）→ 日志条 */
.work-area {
  display: flex;
  gap: var(--gap-card);
  margin-bottom: var(--gap-card);
  flex: 1;
  min-height: 0;
}

/* 左栏约六成：趋势和散点上下叠 */
.col-run {
  flex: 1.38 1 0;
  display: flex;
  flex-direction: column;
  gap: var(--gap-card);
  min-width: 0;
  min-height: 0;
}

.col-run > .chart-card {
  flex: 1 1 0;
  min-height: 0;
}

/* 趋势卡按自己的宽度决定用长标题还是短标题（写成容器，下面的规则按它的宽度生效） */
.trend-card {
  container-type: inline-size;
}

.chart-body {
  flex: 1;
  position: relative;
  min-width: 0;
  min-height: 0;
}

.chart-canvas {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  overflow: hidden;
}

/* 状态条 */
/* 状态条按自己的宽度决定排一行还是两行：主区变窄（打开 AI 面板、窗口不宽）时排成 2×2，
   所以把这张卡声明成容器，下面的规则按容器宽度生效 */
.status-card {
  flex: 0 0 auto;
  margin-bottom: var(--gap-card);
  container-type: inline-size;
}

.status-card :deep(.n-card-content) {
  padding: 16px var(--pad-card) !important;
}

.status-strip {
  display: flex;
  align-items: flex-start;
  gap: var(--gap-card);
}

.status-item {
  flex: 1 1 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.status-item + .status-item {
  padding-left: var(--gap-card);
  border-left: 1px solid var(--table-divider);
}

.status-item.status-progress {
  flex: 1.5 1 0;
}

@container (max-width: 860px) {
  .status-strip {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 16px var(--gap-card);
  }

  .status-item,
  .status-item.status-progress {
    flex: none;
  }

  .status-item + .status-item {
    padding-left: 0;
    border-left: 0;
  }

  /* 只给右列画分隔线 */
  .status-item:nth-child(even) {
    padding-left: var(--gap-card);
    border-left: 1px solid var(--table-divider);
  }
}

.status-label {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 20px;
  font-size: var(--fs-label);
  font-weight: 500;
  color: var(--text-secondary);
  white-space: nowrap;
}

.status-phase {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: var(--fs-caption);
  font-weight: 400;
}

.status-value-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.status-value {
  font-size: var(--fs-kpi);
  font-weight: 700;
  line-height: 1.1;
  letter-spacing: -0.02em;
  color: var(--text-primary);
}

.status-total {
  font-size: var(--fs-title);
  font-weight: 500;
  color: var(--text-secondary);
}

.status-bar {
  margin-top: 4px;
}

.status-accent-green {
  color: var(--accent-success);
}

.status-accent-orange {
  color: var(--accent-amber);
}

.status-accent-blue {
  color: var(--accent-primary);
}

.status-accent-white {
  color: var(--text-primary);
}

/* 散点图卡片头：标题一行，三个轴的选择放下面（够宽一行，不够宽一行两个）。
   选择器带上 .card-header，是为了盖过通用头部里的居中对齐，让里面两行撑满卡片宽度 */
.card-header.scatter-header {
  flex-direction: column;
  align-items: stretch;
  gap: 10px;
}

.scatter-header-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.scatter-filter {
  display: flex;
  align-items: center;
  flex: 0 0 auto;
  gap: 8px;
  margin-left: auto;
}

.scatter-filter .text-sub {
  font-size: var(--fs-caption);
  white-space: nowrap;
}

/* 得分底线可以直接填数：滑块当粗调，这个数字框是细调。不放步进按钮，宽度留给七位数字 */
.scatter-filter-input {
  width: 104px;
}

/* 散点卡也写成容器：轴选择的排法按卡片自身宽度定。最长的选项文字 108 像素，
   一组选择框至少要 200 宽，三个排一行要卡片 680 以上；不够宽就一行两个 */
.scatter-card {
  container-type: inline-size;
}

.scatter-axes {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.scatter-axes > .n-input-group {
  flex: 1 1 calc(50% - 6px);
  max-width: calc(50% - 6px);
}

@container (min-width: 680px) {
  .scatter-axes {
    flex-wrap: nowrap;
  }

  .scatter-axes > .n-input-group {
    flex: 1 1 0;
    min-width: 0;
    max-width: 220px;
  }
}

.title-short {
  display: none;
}

/* 卡片不到 560 宽时整行控件放不下，换短标题 */
@container (max-width: 560px) {
  .trend-card .title-long {
    display: none;
  }

  .trend-card .title-short {
    display: inline;
  }
}

/* 个体检查台：右栏整列高 */
.work-area > .inspector-card {
  flex: 1 1 0;
  min-width: 0;
  min-height: 0;
}

/* 正文写成尺寸容器：波形的封顶高度要用它的宽度和高度来算（cqw、cqh） */
.inspector-body {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  container-type: size;
}

/* 屏幕大时波形不要竖起来：高度不超过“宽度的 76%”和“正文高度的 66%”里较大的那个，
   这样 2K、4K 下最矮也在 1.15 比 1 左右。1920 和 1080p 下波形本来就更矮，这条不生效 */
.inspector-wave {
  max-height: max(76cqw, 66cqh);
}

/* 下面一条：这个点的参数或结构。高度不跟内容走，两个页签一样高，切换时波形不跳：
   占正文高度的 42.5%，最矮 160（1080p 以下把高度让给波形），最高 340（2K、4K 下不留大片空白），
   放不下的参数滚动。波形被封顶时多出来的高度留在它和波形之间 */
.inspector-side {
  flex: 0 0 clamp(160px, 42.5%, 340px);
  margin-top: auto;
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-top: 1px solid var(--table-divider);
}

.inspector-side-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px var(--pad-card) 0;
}

.card-subtitle {
  margin-left: 10px;
  font-size: var(--fs-label);
  font-weight: 400;
  color: var(--text-secondary);
}

.inspector-pane {
  flex: 1;
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

/* 标题一行（全屏按钮在右），波形控件单独一行：右栏只有四成宽，合在一行放不下 */
.card-header.inspector-header {
  border-bottom: none;
  padding-bottom: 0;
}

.inspector-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  padding: 0 var(--pad-card) 12px;
  border-bottom: 1px solid var(--table-divider);
}

.inspector-params {
  padding: 12px var(--pad-card) var(--pad-card);
  overflow-y: auto;
}

.param-tag {
  font-family: var(--font-mono);
  font-size: var(--fs-body);
}

.model-refresh-btn {
  position: absolute;
  top: 16px;
  right: 16px;
}

/* 日志条 */
.log-card {
  flex: 0 0 auto;
}

.log-card.is-open {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 6;
  box-shadow: var(--shadow-overlay) !important;
}

.log-head {
  display: flex;
  align-items: center;
  gap: 16px;
  min-height: 48px;
  padding: 0 var(--pad-card);
  cursor: pointer;
  user-select: none;
}

.log-head:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: -2px;
  border-radius: var(--radius-card);
}

.log-title {
  font-size: var(--fs-label);
  font-weight: 600;
  white-space: nowrap;
  color: var(--text-primary);
}

.log-latest {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-mono);
  font-size: var(--fs-caption);
  color: var(--text-secondary);
}

.log-telemetry {
  flex: 0 1 auto;
  min-width: 0;
  margin-left: auto;
  overflow: hidden;
  flex-wrap: nowrap;
}

.log-card.is-open .log-telemetry {
  margin-left: 0;
}

.log-chevron {
  flex-shrink: 0;
  color: var(--text-muted);
  transition: transform var(--dur-base) var(--ease-out);
}

.log-card.is-open .log-chevron {
  transform: rotate(180deg);
}

.log-card.is-open .log-window {
  height: 240px;
}

/* Borderless Elevated Cards */
.modern-card,
.metric-card,
.chart-card {
  border-radius: var(--radius-card) !important;
  background-color: var(--surface-card) !important;
  border: none !important;
  box-shadow: var(--shadow-card) !important;
  color: var(--text-primary);
}

.modern-card {
  margin-bottom: var(--gap-card);
}

.sidebar .modern-card :deep(.n-card-header) {
  padding: 14px 18px;
}

.sidebar .modern-card :deep(.n-card-content) {
  padding: 0 18px 14px;
}

.metric-card :deep(.n-card__content),
.metric-card :deep(.n-card-content) {
  padding: 18px var(--pad-card) !important;
}

.metric-card :deep(.n-statistic-label) {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-secondary);
}

.metric-card :deep(.n-statistic-value__content) {
  font-variant-numeric: tabular-nums;
}

.chart-card {
  overflow: hidden;
  min-width: 0;
  min-height: 0;
}

.card-header {
  padding: 14px var(--pad-card);
  border-bottom: 1px solid var(--table-divider);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  background-color: transparent;
}

.card-title {
  font-weight: 600;
  font-size: var(--fs-title);
  color: var(--text-primary);
  white-space: nowrap;
  flex-shrink: 0;
}

.card-title-inline {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.help-tip-icon {
  cursor: help;
  margin-left: 4px;
  vertical-align: -2px;
  color: var(--text-muted);
}

/* Metric typography — restrained semantic color, zero neon glow */
.text-sub {
  color: var(--text-secondary);
}

.metric-progress-value {
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}

.text-neon-green {
  font-size: 28px;
  font-weight: 700;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--accent-success);
}

.text-neon-orange {
  font-size: 28px;
  font-weight: 700;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--accent-amber);
}

.text-neon-blue {
  font-size: 28px;
  font-weight: 700;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--accent-primary);
}

.text-neon-white {
  font-size: 28px;
  font-weight: 700;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
  color: var(--text-primary);
}

/* Sidebar Config Launch Stack */
.config-launch-stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-bottom: var(--gap-card);
}

.config-launch-card {
  display: grid;
  grid-template-columns: 36px minmax(0, 1fr) auto;
  align-items: center;
  gap: 12px;
  width: 100%;
  padding: 14px 18px;
  text-align: left;
  color: var(--text-primary);
  /* 配置入口是分量轻的面：磨砂面加一道小阴影，悬停时变成实心白卡 */
  background-color: var(--surface-veil);
  background-image: var(--card-sheen);
  backdrop-filter: var(--veil-blur);
  -webkit-backdrop-filter: var(--veil-blur);
  border: none;
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-raised);
  cursor: pointer;
  font-family: inherit;
  -webkit-tap-highlight-color: transparent;
  transition:
    background-color var(--dur-base) var(--ease-out),
    box-shadow var(--dur-base) var(--ease-out),
    transform 140ms var(--ease-out);
}

@media (hover: hover) {
  .config-launch-card:hover {
    background-color: var(--surface-raised);
    box-shadow: var(--shadow-card);
    transform: translateY(-1px);
  }

  .config-launch-card:hover .config-launch-action {
    transform: translateX(2px);
  }
}

.config-launch-card:active {
  transform: scale(0.985);
  box-shadow: var(--ctl-pressed);
}

.config-launch-card:disabled {
  opacity: .55;
  cursor: not-allowed;
}

.config-launch-card:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.config-launch-index {
  display: grid;
  width: 34px;
  height: 34px;
  place-items: center;
  border-radius: var(--radius-chip);
  background-color: var(--ctl-bg, var(--surface-raised));
  box-shadow: var(--ctl-shadow, none), 0 0 0 1px var(--ctl-ring, transparent);
  color: var(--text-secondary);
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.config-launch-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.config-launch-copy b {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.config-launch-copy > span {
  font-size: 13px;
  color: var(--text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.config-launch-action {
  font-size: 13px;
  font-weight: 600;
  color: var(--accent-primary);
  white-space: nowrap;
  transition: transform var(--dur-fast) var(--ease-out);
}

/* Action Area */
.action-area {
  padding-top: 8px;
  flex-shrink: 0;
}

.start-btn {
  width: 100%;
  height: 44px;
  border-radius: var(--radius-control);
  font-weight: 600;
  font-size: 14px;
}

/* Model Preview */
.model-preview-container {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  min-height: 0;
  background-color: var(--surface-subtle);
  overflow: hidden;
}

.model-image {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  border-radius: var(--radius-chip);
}

.hologram-scanner {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  color: var(--text-muted);
  font-size: 13px;
  font-weight: 500;
}

.placeholder-text {
  font-size: 13px;
  color: var(--text-muted);
}

/* Parameter Tags */
.param-tags-container {
  display: flex;
  flex-wrap: wrap;
  width: 100%;
  gap: 8px;
}

/* 还没有数据时，提示文字放在右栏正中 */
.param-tags-container:has(> .text-sub:only-child) {
  flex: 1;
  align-items: center;
  justify-content: center;
}

.param-tags-wrapper {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

/* Log Window — crisp contrast in both Light and Dark */
.log-window {
  flex: 1;
  min-height: 0;
  height: 100%;
  overflow-y: auto;
  padding: 16px var(--pad-card);
  background-color: var(--surface-code);
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: 1.65;
  word-break: break-word;
}

.log-item {
  margin-bottom: 6px;
}

.log-prefix {
  color: var(--accent-primary);
  font-weight: 600;
  margin-right: 8px;
  user-select: none;
}

/* Form / Editor Elements inside Drawer */
.params-list-container {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.inner-label {
  font-size: 13px;
  color: var(--text-secondary);
  font-weight: 600;
}

.var-fix-row {
  display: flex;
  align-items: center;
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px dashed var(--input-border);
}

.fix-label {
  font-size: 13px;
  color: var(--text-secondary);
  white-space: nowrap;
}

.sweep-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.step-hint {
  font-size: 13px;
  color: var(--text-secondary);
  font-family: var(--font-mono);
  text-align: right;
}

.total-count-tag {
  margin-top: 14px;
  padding: 12px 16px;
  border-radius: var(--radius-control);
  background-color: var(--surface-subtle);
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.total-count-tag .text-neon-blue {
  font-size: 18px;
}

/* Configuration Workspace Drawer */
:global(.config-workspace-drawer) {
  background-color: var(--bg-base) !important;
  /* 抽屉和页面用同一块底面 */
  background-image: var(--bg-canvas) !important;
  box-shadow: var(--shadow-overlay) !important;
}

:global(.n-drawer.config-workspace-drawer .n-drawer-header) {
  height: 64px;
  min-height: 0;
  padding: 0 24px !important;
  box-sizing: border-box;
  border-bottom: 0;
  background-color: transparent;
}

:global(.n-drawer.config-workspace-drawer .n-drawer-header__main) {
  font-size: var(--fs-page);
  font-weight: 600;
  color: var(--text-primary);
}

/* 滚动条的位置一直留着：不然内容一超出高度，滚动条一出来，整栏内容会突然变窄 10 像素 */
:global(.n-drawer.config-workspace-drawer .n-drawer-body-content-wrapper) {
  scrollbar-gutter: stable;
}

.config-workspace-surface {
  min-height: calc(100vh - 64px - 52px);
  padding-bottom: 24px;
}

.workspace-drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding-right: 12px;
}

.workspace-intro {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
  padding: 14px 20px;
  border-radius: var(--radius-card);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-card);
}
.bo-shortcuts,.bo-work-actions,.bo-tools{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.bo-shortcuts{margin-bottom:12px}
.bo-shortcuts .n-button{flex:1}
.bo-tools{justify-content:space-between}
.bo-project-panel{display:grid;gap:12px;padding:16px 18px;background:var(--surface-card);border-radius:var(--radius-card);box-shadow:var(--shadow-card);margin-bottom:12px}
.bo-path{display:grid;grid-template-columns:minmax(0,2fr) minmax(140px,1fr);gap:12px}
.bo-path>*{min-width:0}
.bo-file-note{display:flex;gap:10px;align-items:center;font-size:13px;color:var(--text-secondary)}
@media(max-width:700px){
  .bo-path{grid-template-columns:1fr}
  .workspace-drawer-header>span{display:none}
  .bo-work-actions{gap:4px}
}

/* 任务名很长时省略，鼠标停上去由提示看全名 */
.workspace-task-tag {
  max-width: 400px;
}

.workspace-task-tag :deep(.n-tag__content) {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.workspace-intro b {
  display: block;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.workspace-intro-sub {
  display: block;
  margin-top: 4px;
  font-size: 13px;
  color: var(--text-secondary);
}

.config-workspace-surface .editor-section-card {
  margin-top: 14px;
}

/* Fullscreen support for chart cards */
.chart-card:fullscreen {
  background-color: var(--surface-card) !important;
  color: var(--text-primary);
  border-radius: 0 !important;
  width: 100vw;
  height: 100vh;
}

/* Restrained fade transition only */
.fade-enter-active,
.fade-leave-active {
  transition: opacity var(--dur-base) var(--ease-out);
}
.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}

/* 矮屏（视口高度 940 以下，例如 1440×900、1536×864）：页面留白和卡片间距收到 16，省下的高度让给图表 */
@media (max-height: 940px) {
  .cst-container {
    --gap-card: 16px;
    --pad-page-y: 16px;
  }
}

@media (max-width: 1180px) {
  .cst-container {
    flex-direction: column;
    height: auto;
    overflow: visible;
  }
  .sidebar {
    width: 100%;
    flex: none;
    overflow: visible;
  }
  .main-content {
    padding: 0 20px 24px;
    overflow: visible;
  }
  .work-area {
    flex-direction: column;
  }

  .col-run > .chart-card {
    min-height: 360px;
  }

  .work-area > .inspector-card {
    min-height: 480px;
  }
}

/* ==========================================================================
   配置抽屉里的青绿色：仿真次数条和“柔性归一化”块共用一个值。
   三层深度的变量和控件规则已经提成全站的（tokens.css 和组件库覆盖），这里不再重复。
   ========================================================================== */
.light-mode,
.workspace-light {
  --tint-soft: var(--accent-success-soft);
  --tint-soft-ink: var(--accent-success);
}

.dark-mode,
.workspace-dark {
  /* 条原来偏蓝、块偏黄绿，统一成条的色相并比条亮一档 */
  --tint-soft: rgba(45, 212, 191, 0.24);
  --tint-soft-ink: #5eead4;
}

/* 数字框里写在框内的字段名：做成和输入组字段名同款的左侧凹段，字段名和数值不再连成一句 */
.config-workspace-surface :deep(.n-input__prefix) {
  display: inline-flex;
  align-items: center;
  align-self: stretch;
  margin: 0 10px 0 -12px;
  padding: 0 10px 0 12px;
  background-color: var(--tray-bg);
  border-radius: calc(var(--radius-control) - 1px) 0 0 calc(var(--radius-control) - 1px);
  color: var(--text-secondary);
  white-space: nowrap;
}

.fixed-extract-rule {
  flex: 1 1 0;
  min-width: 0;
  display: flex;
  align-items: center;
  min-height: 34px;
  padding: 0 12px;
  background-color: var(--ctl-bg);
  color: var(--text-primary);
  font-size: var(--fs-body);
  font-weight: 500;
  border-radius: 0 var(--radius-control) var(--radius-control) 0;
}

/* 刚性拦截区采用原生双列 CSS Grid，避免动态切换优化模式/提取规则时出现列错位 */
.hard-constraint-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 16px;
  align-items: end;
}

.hard-constraint-cell {
  min-width: 0;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
}

.hard-constraint-cell :deep(.n-input-number) {
  width: 100%;
}

.hard-constraint-cell :deep(.n-input-number .n-input) {
  width: 100%;
}
/* ---------- 左侧栏：字段组 ---------- */
.field-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field-group + .field-group {
  margin-top: 20px;
}

.field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 28px;
}

.field-label {
  font-size: var(--fs-label);
  font-weight: 500;
  color: var(--text-secondary);
}

/* “从历史记录带入”的小入口：淡蓝的胶囊，一眼看出是快捷方式而不是正式输入框 */
.sidebar .field-shortcut {
  flex: 0 0 176px;
  display: inline-block;
  width: 176px;
}

.sidebar .field-shortcut :deep(.n-base-selection) {
  background-color: var(--accent-primary-soft) !important;
  box-shadow: none !important;
}

.sidebar .field-shortcut :deep(.n-base-selection-label),
.sidebar .field-shortcut :deep(.n-base-selection-input__content),
.sidebar .field-shortcut :deep(.n-base-selection-placeholder),
.sidebar .field-shortcut :deep(.n-base-selection-placeholder span),
.sidebar .field-shortcut :deep(.n-base-suffix__arrow) {
  color: var(--accent-primary);
  font-weight: 500;
}

.sidebar .field-shortcut :deep(.n-base-selection__border),
.sidebar .field-shortcut :deep(.n-base-selection__state-border) {
  border-color: transparent !important;
}

/* ---------- 抽屉：页签 ---------- */
.workspace-tabs {
  margin-bottom: 16px;
}

/* 页签轨道是凹槽，选中的那一块是凸起的深色胶囊 */
.workspace-tabs :deep(.n-tabs-rail) {
  display: flex;
  padding: 4px !important;
  border-radius: 12px !important;
  background-color: var(--tray-bg) !important;
  box-shadow: var(--tray-shadow);
}

.workspace-tabs :deep(.n-tabs-tab) {
  flex: 1 1 0;
  justify-content: center;
  box-sizing: border-box;
  height: 38px;
  font-weight: 500;
}

.workspace-tabs :deep(.n-tabs-tab.n-tabs-tab--active),
.workspace-tabs :deep(.n-tabs-tab.n-tabs-tab--active .n-tabs-tab__label) {
  font-weight: 600;
}

.workspace-tabs :deep(.n-tabs-tab.n-tabs-tab--active) {
  box-shadow: var(--ctl-lift) !important;
}

/* ---------- 抽屉：分段卡片 ---------- */
.targets-workspace-pane :deep(.n-collapse-item),
.algorithm-workspace-pane :deep(.n-collapse-item) {
  margin-bottom: 16px;
  padding: 0;
  border-radius: var(--radius-card);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-card);
  border: none !important;
}

/* 选择器写到“手风琴 > 分段 > 标题行”这一层，是为了盖过组件自带的“第一段的标题不加上内边距” */
.targets-workspace-pane :deep(.n-collapse > .n-collapse-item > .n-collapse-item__header),
.algorithm-workspace-pane :deep(.n-collapse > .n-collapse-item > .n-collapse-item__header) {
  padding: 16px 20px 6px;
}

.targets-workspace-pane :deep(.n-collapse-item__header-main),
.algorithm-workspace-pane :deep(.n-collapse-item__header-main) {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
}

.targets-workspace-pane :deep(.n-collapse-item__content-inner),
.algorithm-workspace-pane :deep(.n-collapse-item__content-inner) {
  padding: 12px 20px 20px;
}

/* 分段卡片里面再分的两段（超参数微调、基因注入）是凹槽，不再套一层卡片 */
.algorithm-workspace-pane .algo-sub-collapse :deep(.n-collapse-item) {
  margin-bottom: 12px;
  padding: 0;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.algorithm-workspace-pane .algo-sub-collapse :deep(.n-collapse-item:last-child) {
  margin-bottom: 0;
}

.algorithm-workspace-pane .algo-sub-collapse :deep(.n-collapse-item:first-child > .n-collapse-item__header),
.algorithm-workspace-pane .algo-sub-collapse :deep(.n-collapse-item__header) {
  padding: 12px 16px;
}

.algorithm-workspace-pane .algo-sub-collapse :deep(.n-collapse-item__header-main) {
  font-size: 14px;
  font-weight: 600;
}

.algorithm-workspace-pane .algo-sub-collapse :deep(.n-collapse-item__content-inner) {
  padding: 4px 16px 16px;
}

/* ---------- 抽屉：表单 ---------- */
/* 字段名：比正文浅一档、加重一点，和下面的数值分出层次 */
.config-workspace-surface :deep(.n-form-item-label) {
  padding-bottom: 8px;
  font-weight: 500;
  color: var(--text-secondary);
}

/* 内容面板是凹槽；里面的块与块之间等距，字段名不再贴着上一块的输入框 */
.inner-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 16px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

/* 组件库把行间距、列间距直接写在网格元素自己的行内样式里（没传 y-gap 就是 0），
   样式表里不加 !important 盖不过它：上一行的输入框会和下一行的字段名贴在一起 */
.algorithm-workspace-pane :deep(.n-grid) {
  row-gap: 16px !important;
}

/* 仿真次数：青绿色的凹槽条，数字最大；底色和数字色与“柔性归一化”那块是同一组 */
.budget-hint {
  align-self: flex-start;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 6px;
  padding: 8px 14px;
  border-radius: var(--radius-control);
  background-color: var(--tint-soft, var(--accent-success-soft));
  box-shadow: var(--tray-shadow);
  font-size: var(--fs-label);
  color: var(--text-secondary);
}

.budget-hint b {
  font-size: var(--fs-title);
  font-weight: 700;
  color: var(--tint-soft-ink, var(--accent-success));
  font-variant-numeric: tabular-nums;
}

.config-workspace-surface :deep(.n-alert) {
  border: 0;
  border-radius: var(--radius-control);
  box-shadow: var(--tray-shadow);
}

.mut-box,
.acq-hint {
  padding: 10px 12px;
  border-radius: var(--radius-chip);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.acq-hint {
  font-size: var(--fs-caption);
  color: var(--text-secondary);
}

.inject-hint {
  margin-bottom: 12px;
  font-size: var(--fs-body);
  line-height: 1.5;
  color: var(--text-secondary);
}

/* 目标页签里只有一项的全局设置：字段名在左、输入框在右，同一行 */
.env-item :deep(.n-form-item-label) {
  align-items: center;
  padding: 0 12px 0 0;
}

.env-control {
  max-width: 440px;
}

.window-hint {
  font-size: 13px;
  line-height: 1.6;
  margin: 6px 0 0;
  color: var(--text-secondary);
}

/* 同一格子里上下叠着的两个字段之间也要隔开 */
.config-workspace-surface :deep(.n-form-item + .n-form-item) {
  margin-top: 16px;
}

/* ---------- 抽屉：变量列表 ---------- */
/* 整个列表是一条凹槽，行与行之间用细线分隔（原来每行一个带边框的盒子） */
.variables-workspace-pane :deep(.n-button--dashed) {
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.variables-workspace-pane .params-list-container {
  position: relative;
  gap: 0;
  padding: 2px 0;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.variables-workspace-pane .var-item {
  position: relative;
  z-index: 1;
  padding: 10px 14px;
  border-bottom: 1px solid var(--table-divider);
  transition:
    background-color 220ms var(--ease-out),
    box-shadow 220ms var(--ease-out),
    border-radius 220ms var(--ease-out);
}

.variables-workspace-pane .var-item.is-reordering {
  z-index: 3;
  border-radius: var(--radius-control);
  background-color: var(--surface-card);
  box-shadow: var(--shadow-raised);
  border-bottom-color: transparent;
}

.list-anim-move,
.variables-workspace-pane .var-item.list-anim-move {
  transition:
    transform 480ms cubic-bezier(0.4, 0, 0.2, 1),
    background-color 240ms var(--ease-out),
    box-shadow 240ms var(--ease-out),
    border-radius 240ms var(--ease-out);
}

.variables-workspace-pane .var-fix-row {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--table-divider);
  animation: var-subrow-reveal 300ms cubic-bezier(0.4, 0, 0.2, 1);
}

@keyframes var-subrow-reveal {
  from {
    opacity: 0;
    transform: translateY(-4px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.list-anim-enter-active,
.list-anim-leave-active {
  transition:
    opacity 200ms var(--ease-out),
    transform 200ms var(--ease-out);
}

.list-anim-enter-from,
.list-anim-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}

.variables-workspace-pane .var-item:first-child {
  border-radius: var(--radius-control) var(--radius-control) 0 0;
}

.variables-workspace-pane .var-item:last-child {
  border-bottom: 0;
  border-radius: 0 0 var(--radius-control) var(--radius-control);
}

/* ---------- 抽屉：目标卡 ---------- */
.targets-workspace-pane .params-list-container {
  gap: 16px;
}

.targets-workspace-pane .var-item {
  padding: 16px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.target-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.target-name {
  width: 260px;
  flex: 0 1 auto;
}

.target-index {
  font-weight: 600;
}

/* 带颜色的内容框：淡色凹槽，标题前一个同色圆点，不再用虚线框。
   上面留 14 像素：它紧跟在最后几行表单后面，不留的话会贴在一起（相邻两块之间仍是 14，竖向外边距会合并） */
.target-box {
  padding: 12px 14px 14px;
  margin-top: 14px;
  margin-bottom: 14px;
  border-radius: var(--radius-chip);
  box-shadow: var(--tray-shadow);
}

.target-box:last-child {
  margin-bottom: 0;
}

.target-box-soft {
  background-color: var(--tint-soft, var(--accent-success-soft));
}

.target-box-info {
  background-color: var(--accent-primary-soft);
}

.target-box-warn,
.target-box-hard {
  background-color: var(--accent-amber-soft);
}

/* 刚性拦截关着时退成中性色 */
.target-box.is-off {
  background-color: var(--surface-subtle);
}

/* 深色：带色的框照样整块涂色，颜色比浅色主题用的更亮。
   “刚性拦截”这类框用玫红、不用黄：黄压在深蓝底上会闷成橄榄褐。
   面板亮了，框里的说明字也要跟着提亮才看得清：玫红块上说明字 6.4、标题 5.4 */
.dark-mode .target-box,
.workspace-dark .target-box {
  --text-secondary: #e8ecf2;
  --text-muted: #e3e8ef;
  --text-tertiary: #e3e8ef;
}

.dark-mode .target-box-info,
.workspace-dark .target-box-info {
  background-color: rgba(147, 197, 253, 0.3);
}

.dark-mode .target-box-warn,
.dark-mode .target-box-hard:not(.is-off),
.workspace-dark .target-box-warn,
.workspace-dark .target-box-hard:not(.is-off) {
  background-color: rgba(251, 113, 133, 0.46);
}

.dark-mode .target-box-info .target-box-title,
.workspace-dark .target-box-info .target-box-title {
  color: #bfdbfe;
}

.dark-mode .target-box-warn .target-box-title,
.dark-mode .target-box-hard:not(.is-off) .target-box-title,
.workspace-dark .target-box-warn .target-box-title,
.workspace-dark .target-box-hard:not(.is-off) .target-box-title {
  color: #fecdd3;
}

.target-box-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-primary);
}

.target-box-title::before {
  content: "";
  flex: 0 0 auto;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: currentColor;
}

.target-box-soft .target-box-title {
  color: var(--tint-soft-ink, var(--accent-success));
}

.target-box-info .target-box-title {
  color: var(--accent-primary);
}

.target-box-warn .target-box-title,
.target-box-hard .target-box-title {
  color: var(--accent-amber);
}

.target-box.is-off .target-box-title {
  color: var(--text-muted);
}

.target-box-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.target-box-head .target-box-title {
  margin-bottom: 0;
}

.target-box-row {
  margin-top: 12px;
}

.target-inline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}

/* ==========================================================================
   BO 的模块开关、物理角色、高级设置
   ========================================================================== */
/* 开关列表和物理角色：各是一块凸起的面板（面板在凹槽里，开关是面板上的控件） */
.switch-list,
.role-block {
  overflow: hidden;
  border-radius: var(--radius-control);
  background-color: var(--ctl-bg);
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--ctl-ring);
}

.switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 16px;
}

.switch-row:not(:first-child) {
  border-top: 1px solid var(--table-divider);
}

/* 上一行开关的下一层（LLM 开着才出现的几行）：底色沉一档，表示从属 */
.switch-row.is-sub {
  padding-left: 28px;
  background-color: rgba(31, 36, 58, 0.028);
}

.dark-mode .switch-row.is-sub,
.workspace-dark .switch-row.is-sub {
  background-color: rgba(0, 0, 0, 0.16);
}

/* 放着输入框的那一行：说明文字和输入框底对齐。
   输入框组默认占满整行，这里只要内容那么宽，靠右放 */
.switch-row.is-fields {
  padding-top: 4px;
  padding-bottom: 12px;
  align-items: flex-end;
}

.switch-row.is-fields :deep(.n-input-group) {
  flex: 0 0 auto;
  width: auto;
}

.switch-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.switch-copy b {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-primary);
}

.switch-copy span {
  font-size: var(--fs-caption);
  line-height: 1.5;
  color: var(--text-secondary);
}

/* 开关和字段旁的「图解」：一枚小胶囊按钮，点了在当前页的抽屉里打开图解 */
.switch-guide {
  display: inline-flex;
  align-items: center;
  height: 20px;
  margin-left: 8px;
  padding: 0 8px;
  border: 0;
  border-radius: var(--radius-pill);
  appearance: none;
  background-color: var(--accent-primary-soft);
  color: var(--accent-primary);
  font-family: inherit;
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
  text-decoration: none;
  vertical-align: middle;
  white-space: nowrap;
  cursor: pointer;
}

.switch-guide:hover {
  text-decoration: underline;
}

.switch-guide:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

/* 开关行里的一句提醒：开关开着、这次却不会生效 */
.switch-copy .switch-note {
  color: var(--accent-amber);
}

/* 开关行里的小数字框：不带步进按钮，留出清除按钮和三四位数字的位置 */
.quota-input {
  flex: 0 0 110px;
  width: 110px;
}

/* 开关行里放下拉框（名额的思考强度、模型）：固定宽度靠右，不跟着拉伸 */
.switch-row .quota-select {
  flex: 0 0 220px;
  width: 220px;
}

.role-block {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px 16px 14px;
}

.block-head {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 2px 10px;
}

.block-head b {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-primary);
}

.block-head span {
  font-size: var(--fs-caption);
  line-height: 1.5;
  color: var(--text-secondary);
}

.role-advice {
  margin: 4px 0 6px 92px;
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.role-block :deep(.n-grid) {
  row-gap: 10px !important;
}

.role-block :deep(.n-form-item + .n-form-item) {
  margin-top: 0;
}

.role-block :deep(.n-form-item-label) {
  padding: 0 10px 0 0;
  font-size: var(--fs-label);
}

/* 腔数的数字框和同一列的角色下拉一样宽；自定义角色（12-21）：角色名、参数、说明、删除排一行，窗口窄时说明独占一行 */
.role-cavities :deep(.n-input-number) {
  width: 100%;
}

.role-custom-head {
  margin-top: 2px;
}

.role-custom-row {
  display: grid;
  grid-template-columns: minmax(120px, 150px) minmax(150px, 220px) minmax(220px, 1fr) auto;
  gap: 8px;
  align-items: center;
}

.role-custom-add {
  align-self: flex-start;
}

@media (max-width: 1180px) {
  .role-custom-row {
    grid-template-columns: minmax(120px, 150px) minmax(150px, 220px) auto;
  }

  .role-custom-note {
    grid-column: 1 / -1;
  }
}

/* 高级设置里“两个数拼一行”的输入框 */
.inline-fields {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
}

.inline-fields :deep(.n-input-number) {
  flex: 1 1 0;
  min-width: 0;
}

.inline-fields > span {
  flex: 0 0 auto;
  font-size: var(--fs-label);
  color: var(--text-secondary);
}

.budget-breakdown {
  font-size: var(--fs-caption);
  color: var(--text-secondary);
}

/* 左侧栏：字段下面的一行说明、续跑按钮 */
.field-hint {
  font-size: var(--fs-caption);
  line-height: 1.5;
  color: var(--text-secondary);
}

.resume-btn {
  flex-shrink: 0;
}

/* 追加一行的数量框：和按钮同高，宽度按最少几位数字，不挤掉字段名 */
.extend-row {
  display: flex;
  gap: 6px;
  align-items: center;
  margin-top: 6px;
}

.extend-count {
  width: 92px;
  flex: 0 0 92px;
}

/* 暂停按钮：和“强制终止”同高同圆角，宽度固定不跟着拉伸 */
.pause-btn {
  flex: 0 0 124px;
  width: 124px;
}

.pause-btn.n-button--default-type {
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--ctl-ring) !important;
}

/* 状态条右端的“任务记录”：不参与均分宽度 */
.status-actions {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  padding-left: var(--gap-card);
  border-left: 1px solid var(--table-divider);
}

.records-btn {
  font-weight: 500;
}

@container (max-width: 860px) {
  .status-actions {
    grid-column: 1 / -1;
    justify-content: flex-end;
    padding-left: 0;
    border-left: 0;
  }
}

/* ==========================================================================
   任务记录抽屉：左边目录、右边正文，各滚各的
   ========================================================================== */
.records-surface {
  height: 100%;
  min-height: 0;
  padding-bottom: 0;
}

.records-layout {
  display: flex;
  height: 100%;
  min-height: 0;
}

.records-list {
  flex: 0 0 280px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 16px 12px;
  overflow-y: auto;
  background-color: var(--tray-bg);
  box-shadow: inset -1px 0 0 var(--table-divider);
}

.records-list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 0 4px 4px;
}

.records-task-id {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-mono);
  font-size: var(--fs-label);
  font-weight: 600;
  color: var(--text-primary);
}

/* 目录里的一条：凸起的小卡片，选中时淡蓝 */
.record-item {
  flex: 0 0 auto;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 10px 12px;
  border: 0;
  border-radius: var(--radius-control);
  background-color: var(--ctl-bg);
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--ctl-ring);
  font: inherit;
  text-align: left;
  color: inherit;
  cursor: pointer;
  transition:
    box-shadow var(--dur-fast) var(--ease-out),
    background-color var(--dur-fast) var(--ease-out),
    transform 140ms var(--ease-out);
}

@media (hover: hover) {
  .record-item:hover {
    box-shadow: var(--ctl-lift) !important;
    transform: translateY(-1px);
  }
}

.record-item:active {
  transform: scale(0.985);
  box-shadow: var(--ctl-pressed) !important;
}

.record-item.is-active {
  background-color: var(--accent-primary-soft);
  box-shadow: var(--ctl-shadow), 0 0 0 1px var(--accent-primary) !important;
}

.record-item b {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-primary);
}

.record-item > span:not(.record-preview) {
  font-size: var(--fs-caption);
  color: var(--text-secondary);
}

/* 回复的开头两行，用来认是哪一条 */
.record-preview {
  display: -webkit-box;
  margin-top: 2px;
  overflow: hidden;
  font-size: var(--fs-caption);
  line-height: 1.45;
  color: var(--text-secondary);
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.records-empty {
  padding: 12px 8px;
  font-size: var(--fs-label);
}

.records-body {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  padding: 16px 20px 0;
}

/* 切换“回复 / 推理过程 / 提示词”的一行固定在上面，只有下面的正文滚动 */
.record-toolbar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--table-divider);
}

.record-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 0 6px 24px 0;
}

/* 回复按字段摊开后的样子：小标题 + “字段名 内容”，层级用缩进 */
.record-body {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.record-heading {
  margin-top: 8px;
  font-size: var(--fs-label);
  font-weight: 600;
  color: var(--text-primary);
}

.record-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  font-size: var(--fs-label);
  line-height: 1.6;
}

.record-key {
  flex: 0 0 auto;
  min-width: 4em;
  color: var(--text-secondary);
}

.record-text {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--text-primary);
  white-space: pre-wrap;
  word-break: break-word;
}

.record-plain {
  margin: 0;
  font-family: var(--font-mono);
  font-size: var(--fs-caption);
  line-height: 1.6;
  color: var(--text-primary);
  white-space: pre-wrap;
  word-break: break-word;
}

/* 点详情抽屉：一栏，只有正文滚动；最上面是这个点的来历和状态 */
.point-detail-body {
  height: 100%;
  min-height: 0;
  overflow-y: auto;
  padding: 16px 20px 24px;
}

.point-detail-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}

/* 开跑前体检的弹窗（挂在 body 下，所以要写成全局的）：上面是角色对应表，下面是逐条发现。
   提醒用琥珀色，和这一页里“本次不生效”那类提醒是同一个颜色 */
:global(.precheck-body) {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 4px;
  font-size: var(--fs-body);
  line-height: 1.65;
  color: var(--text-primary);
}

:global(.precheck-heading) {
  margin-top: 2px;
  font-size: var(--fs-label);
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--text-tertiary);
}

:global(.precheck-roles) {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 14px;
  padding: 8px 12px;
  border-radius: var(--radius-control);
  background: var(--surface-subtle);
  font-family: var(--font-mono);
  font-size: var(--fs-caption);
}

:global(.precheck-role-key) {
  font-family: var(--font-sans);
  color: var(--text-secondary);
}

:global(.precheck-roles .is-missing) {
  color: var(--accent-amber);
}

:global(.precheck-finding) {
  padding-left: 10px;
  border-left: 2px solid var(--border-default);
}

:global(.precheck-finding.is-warn) {
  border-left-color: var(--accent-amber);
}

:global(.precheck-tag) {
  margin-right: 8px;
  font-size: var(--fs-label);
  color: var(--text-tertiary);
}

:global(.precheck-finding.is-warn .precheck-tag) {
  color: var(--accent-amber);
}

:global(.precheck-note) {
  font-size: var(--fs-caption);
  color: var(--text-secondary);
}

:global(.precheck-foot) {
  font-size: var(--fs-caption);
  color: var(--text-tertiary);
}
</style>
