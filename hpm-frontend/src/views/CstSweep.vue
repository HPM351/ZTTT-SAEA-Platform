<template>
  <div class="cst-container" :class="isDarkMode ? 'dark-mode' : 'light-mode'">
    <div class="sidebar">
      <div class="sidebar-header">
        <n-space align="center">
          <h2 style="margin: 0">
            联合扫参配置
          </h2>
        </n-space>
        <n-space align="center">
          <n-tag
            :type="isRunning ? 'primary' : 'default'"
            round
            :bordered="false"
            size="large"
          >
            {{ isRunning ? "扫描引擎执行中" : "系统空闲" }}
          </n-tag>
        </n-space>
      </div>

      <n-scrollbar style="max-height: calc(100vh - 180px); padding-right: 16px">
        <n-form label-placement="top" :show-feedback="false">
<!-- ================= 模块 1: 项目与任务配置 (扫参配置加载) ================= -->
          <n-card class="modern-card project-task-card" size="small">
            <template #header>
              <span class="card-title card-title-inline">
                <n-icon size="16"><FolderOpen /></n-icon>
                <span>项目与任务</span>
              </span>
            </template>
            <!-- 字段组：和联合优化页同一套。字段名在上、输入框在下，字段组之间隔开 -->
            <div class="field-group">
              <span class="field-label">加载历史扫描任务</span>
              <n-select
                v-model:value="config.selectedHistoryTask"
                :disabled="isRunning"
                :options="historyTaskOptions"
                placeholder="选择一个历史扫描任务..."
                @update:value="loadHistoricalTask"
              />
            </div>

            <div class="field-group">
              <span class="field-label">CST 项目路径</span>
              <n-input-group>
                <n-input
                  v-model:value="config.cstPath"
                  placeholder="请输入完整 .cst 路径"
                  clearable
                  :disabled="isRunning"
                  @blur="syncSweepPath(config.cstPath)"
                />
                <n-button type="primary" secondary :disabled="isRunning" @click="triggerFileInput">
                  <template #icon><n-icon><FolderOpen /></n-icon></template>
                  本地浏览
                </n-button>
              </n-input-group>
              <span v-if="sweepLoading" class="text-sub">正在读取工程数据…</span>
              <span v-else-if="!config.targetsList.length" class="text-sub">请导入本工程变量，并添加监控目标和结果路径。</span>
              <span v-else-if="!isRunning" class="text-sub">切换工程会重载配置，请先保存当前修改。</span>
            </div>

            <div class="field-group">
              <span class="field-label">当前扫描任务名称</span>
              <n-input
                v-model:value="config.taskName"
                :disabled="isRunning || sweepLoading"
                placeholder="例如: Sweep_Plan_A"
                clearable
              />
            </div>
          </n-card>
<!-- ================= 模块 2: 变量遍历控制 (笛卡尔积/步长设置) ================= -->
          <div class="config-launch-stack">
            <button
              type="button"
              class="config-launch-card"
              :disabled="isRunning || sweepLoading"
              @click="openConfigWorkspace('variables')"
            >
              <span class="config-launch-index">01</span>
              <span class="config-launch-copy">
                <b>变量管理</b>
                <span>
                  {{ config.paramsList.length }} 个变量 ·
                  {{ config.paramsList.filter((item) => item.isSweep).length }} 个扫描维度
                </span>
              </span>
              <span class="config-launch-action">配置 →</span>
            </button>

            <button
              type="button"
              class="config-launch-card target-launch-card"
              :disabled="isRunning || sweepLoading"
              @click="openConfigWorkspace('targets')"
            >
              <span class="config-launch-index">02</span>
              <span class="config-launch-copy">
                <b>目标监控</b>
                <span>{{ config.targetsList.length }} 个监控目标 · CST 动态结果路径</span>
              </span>
              <span class="config-launch-action">配置 →</span>
            </button>
          </div>

          <n-drawer
            v-model:show="configWorkspaceVisible"
            :width="1040"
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
                  <span>扫参配置工作台</span>
                  <n-button
                    type="primary"
                    secondary
                    size="small"
                    :disabled="isRunning || sweepLoading"
                    @click="saveConfig"
                  >保存配置</n-button>
                </div>
              </template>
              <div
                class="config-workspace-surface"
                :class="isDarkMode ? 'workspace-dark' : 'workspace-light'"
              >
              <div class="workspace-intro">
                <div>
                  <b>扫参配置工作区</b>
                  <span class="workspace-intro-sub">在此完成扫描维度、步长与结果监控路径设置</span>
                </div>
                <n-tag round :bordered="false" type="info" class="workspace-task-tag">{{ config.taskName }}</n-tag>
              </div>

              <n-tabs v-model:value="configWorkspaceTab" type="segment" animated class="workspace-tabs">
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
                  :disabled="isRunning || sweepLoading"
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
              >+ 新增变量维度</n-button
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
                  :y-gap="8"
                  :cols="24"
                  style="align-items: center"
                >
                  <n-gi :span="6">
                    <n-input v-model:value="item.name" placeholder="变量名" clearable />
                  </n-gi>
                  <template v-if="item.isSweep">
                    <n-gi :span="4">
                      <n-input-number
                        v-model:value="item.min"
                        :show-button="false"
                      >
                        <template #prefix
                          ><span class="inner-label">Min</span></template
                        >
                      </n-input-number>
                    </n-gi>
                    <n-gi :span="4">
                      <n-input-number
                        v-model:value="item.max"
                        :show-button="false"
                      >
                        <template #prefix
                          ><span class="inner-label">Max</span></template
                        >
                      </n-input-number>
                    </n-gi>
                    <n-gi :span="3">
                      <n-input-number
                        v-model:value="item.points"
                        :show-button="false"
                        :min="1"
                      >
                        <template #prefix
                          ><span class="inner-label">Pts</span></template
                        >
                      </n-input-number>
                    </n-gi>
                  </template>
                  <n-gi v-else :span="11">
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
                      v-model="item.isSweep"
                      :options="SWEEP_MODE_OPTIONS"
                      aria-label="变量扫参或固定模式"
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
                  <n-gi
                    v-if="item.isSweep && item.points > 1"
                    :offset="6"
                    :span="11"
                    class="sweep-step-inline"
                  >
                    步长:
                    {{ ((item.max - item.min) / (item.points - 1)).toFixed(4) }}
                  </n-gi>
                </n-grid>
              </div>
            </transition-group>

            <div class="total-count-tag" v-if="totalCombinations > 0">
              预计总仿真次数:
              <span class="text-neon-blue">{{ totalCombinations }}</span>
            </div>
          </n-card>
                </n-tab-pane>
                <n-tab-pane
                  name="targets"
                  tab="目标监控"
                  class="targets-workspace-pane"
                >
<!-- ================= 模块 3: 动态目标与指标路径注册 ================= -->
          <n-collapse :default-expanded-names="['paths']">
            <n-collapse-item title="CST 动态监控目标配置" name="paths">
              <div class="inner-panel">
                <n-space align="center">
                  <n-switch v-model:value="config.env.useStableTime" />
                  <span>截取稳态区间</span>
                  <n-input-number v-if="config.env.useStableTime" v-model:value="config.env.stableTime"
                    size="small" placeholder="起始时间" :show-button="false" />
                  <span class="text-sub">起始时间按 CST 时间轴原单位填写。关闭时使用整段时域数据。</span>
                </n-space>
              </div>
              <CstTargetBuilder sweep :key="JSON.stringify([config.cstPath, config.projectRevision])"
                :targets="config.targetsList" :disabled="isRunning || sweepLoading" @add="addTarget" />
              <n-button dashed block @click="addTarget()" style="margin-bottom: 12px;">+ 自定义监控目标</n-button>
              <div v-for="(t, idx) in config.targetsList" :key="idx" class="inner-panel">
                <n-grid :cols="24" :x-gap="12">
                  <n-gi :span="6"><n-input v-model:value="t.name" size="small" placeholder="变量名(英文)" /></n-gi>
                  <n-gi :span="6"><n-input v-model:value="t.display" size="small" placeholder="显示名(中文)" /></n-gi>
                  <n-gi :span="10"><n-input v-model:value="t.path" size="small" placeholder="CST 结果树路径" /></n-gi>
                  <n-gi :span="2">
                    <n-button type="error" quaternary size="small" @click="config.targetsList.splice(idx, 1)" title="删除监控目标">
                      <template #icon><n-icon><Trash2 /></n-icon></template>
                    </n-button>
                  </n-gi>
                </n-grid>
                <n-grid :cols="2" :x-gap="12">
                  <n-gi>
                    <n-select size="small" :value="t.extractMethod" @update:value="value => setSweepExtraction(t, value)"
                      :options="[{label:'时域均值', value:'time_mean'}, {label:'频域主峰', value:'freq_peak'}, {label:'时域信号 FFT', value:'time_fft'}, {label:'零维标量', value:'0d_scalar'}]" />
                  </n-gi>
                  <n-gi>
                    <n-input-number size="small" :value="t.multiplier"
                      @update:value="value => editMeasurement(t, 'multiplier', value)" placeholder="量纲倍率 (如 1e-6)" />
                  </n-gi>
                </n-grid>
                <n-select v-if="['freq_peak', 'time_fft'].includes(t.extractMethod)" size="small"
                  :value="t.sourceFrequencyUnit"
                  :placeholder="t.extractMethod === 'time_fft' ? '原时间轴 → FFT 频率' : '原频谱横轴'"
                  :options="unitOptions('frequency', t.extractMethod === 'time_fft')"
                  @update:value="value => editMeasurement(t, 'sourceFrequencyUnit', value)" />
                <span v-if="t.quantity" class="text-sub">{{ quantities[t.quantity]?.label }} · {{ t.sourceUnit }} → {{ t.outputUnit }}</span>
                <span v-else class="text-sub">修改倍率或原单位后，请核对显示名称和单位。</span>
              </div>
            </n-collapse-item>
          </n-collapse>
                </n-tab-pane>
              </n-tabs>
              </div>
            </n-drawer-content>
          </n-drawer>
        </n-form>
      </n-scrollbar>
<!-- ================= 模块 4: 扫参引擎动作触发区 ================= -->
      <div class="action-area">
        <n-button
          v-if="!isRunning"
          type="primary"
          size="large"
          class="start-btn"
          :disabled="sweepLoading"
          @click="startSweep"
          >启动网格扫参</n-button
        >
        <n-button
          v-else
          type="error"
          size="large"
          class="start-btn"
          @click="stopOptimization"
          :disabled="!currentTaskId"
          >强制终止 (Kill)</n-button
        >
      </div>
    </div>

    <div class="main-content">
<!-- ================= 模块 5: 总体扫描进度面板 ================= -->
      <n-grid :x-gap="16" :cols="1" style="margin-bottom: 16px">
        <n-gi>
          <n-card class="metric-card metric-accent-cyan" size="small">
            <n-statistic label="总体扫描进度 (Sweep Progress)">
              <div style="display: flex; align-items: center; min-height: 45px">
                <n-progress
                  type="line"
                  :percentage="
                    totalCombinations
                      ? Math.round((currentSweepIdx / totalCombinations) * 100)
                      : 0
                  "
                  :height="14"
                  status="info"
                  processing
                  style="width: 100%"
                >
                  <span
                    class="metric-progress-value"
                    style="
                      font-weight: 800;
                      font-size: 24px;
                      margin-left: 14px;
                    "
                  >
                    {{ currentSweepIdx }}
                    <span class="text-sub" style="font-size: 18px"
                      >/ {{ totalCombinations }}</span
                    >
                  </span>
                </n-progress>
              </div>
            </n-statistic>
          </n-card>
        </n-gi>
      </n-grid>
<!-- ================= 模块 6: 结构预览面板 ================= -->
      <div class="middle-row">
        <n-card
          class="chart-card model-card"
          data-focus-id="sweep-structure"
          style="flex: 3"
          content-style="padding: 0; display: flex; flex-direction: column;"
        >
          <div class="card-header">
            <span class="card-title">结构预览</span>
            <n-button
              size="tiny"
              secondary
              type="info"
              @click="fetchModelPreview"
              :loading="isFetchingImage"
              >刷新</n-button
            >
          </div>
          <div class="model-preview-container">
            <img
              v-if="modelImageUrl"
              :src="modelImageUrl"
              class="model-image"
            />
            <div v-else class="hologram-scanner">等待模型预览 (.dib)</div>
          </div>
        </n-card>
<!-- ================= 模块 7: 扫参波形动态审查 (按需加载) ================= -->
        <n-card
          class="chart-card wave-card"
          data-focus-id="sweep-inspector"
          style="flex: 7"
          content-style="padding: 0; display: flex; flex-direction: column;"
        >
          <div
            class="card-header"
            style="
              flex-direction: column;
              align-items: flex-start;
              gap: 14px;
              padding: 16px;
            "
          >
            <div
              style="
                display: flex;
                justify-content: space-between;
                align-items: center;
                width: 100%;
                flex-wrap: wrap;
                gap: 12px;
              "
            >
              <n-space align="center" :size="16" wrap>
                <span class="card-title" style="white-space: nowrap"
                  >波形审查台
                  <span
                    style="font-weight: normal; font-size: 14px"
                    class="text-sub"
                    >| ID: {{ inspectIdx }}</span
                  ></span
                >
                <SegmentedToggle
                  v-model="activeWaveTab"
                  :options="waveTabOptions"
                  size="small"
                  aria-label="波形目标切换"
                  @change="updateInspectorChart"
                />
              </n-space>

              <n-space align="center" :size="12" wrap style="margin-left: auto">
                <n-input-group style="width: auto">
                  <n-input-group-label size="small" style="padding: 0 8px"
                    >ID</n-input-group-label
                  >
                  <n-select
                    v-model:value="inspectIdx"
                    :options="sweepIdxOptions"
                    size="small"
                    style="width: 100px"
                    @update:value="updateInspectorChart"
                  />
                </n-input-group>
                <n-button
                  quaternary
                  circle
                  size="small"
                  @click="toggleFullscreen"
                  ><n-icon><Maximize /></n-icon
                ></n-button>
              </n-space>
            </div>

            <div
              class="param-tags-container"
              style="margin-top: 4px; align-items: center"
            >
              <span
                style="font-size: 14px; margin-right: 12px; flex-shrink: 0"
                class="text-sub"
                >组合参数:</span
              >
              <div
                v-if="inspectedParams"
                class="param-tags-wrapper"
                style="gap: 8px"
              >
                <n-tag
                  v-for="(v, k) in inspectedParams"
                  :key="k"
                  size="small"
                  type="info"
                  :bordered="false"
                  style="
                    font-family: var(--font-mono);
                    font-size: 14px;
                    padding: 0 8px;
                  "
                >
                  {{ k }}:
                  {{ typeof v === "number" && v % 1 !== 0 ? v.toFixed(3) : v }}
                </n-tag>
              </div>
              <span v-else style="font-size: 14px" class="text-sub"
                >等待数据传入...</span
              >
            </div>
          </div>

          <div style="flex: 1; position: relative; min-width: 0; min-height: 0">
            <div
              ref="inspectorChartRef"
              style="
                position: absolute;
                top: 0;
                left: 0;
                right: 0;
                bottom: 0;
                width: 100%;
                height: 100%;
                border-radius: 0 0 8px 8px;
                overflow: hidden;
              "
            ></div>
          </div>
        </n-card>
      </div>

      <div class="bottom-row">
<!-- ================= 模块 8: 多维遍历结果分布 (全量散点) ================= -->
        <n-card
          class="chart-card scatter-card"
          data-focus-id="sweep-scatter"
          style="flex: 6.5"
          content-style="padding: 0; display: flex; flex-direction: column;"
        >
          <div class="card-header">
            <span class="card-title">多维结果分布 (散点映射)</span>
            <n-space align="center" :size="12">
              <n-input-group>
                <n-input-group-label size="small">X轴</n-input-group-label>
                <n-select
                  v-model:value="scatterConfig.xAxis"
                  :options="axisOptions"
                  size="small"
                  style="width: 130px"
                  @update:value="refreshScatterChart"
                />
              </n-input-group>
              <n-input-group>
                <n-input-group-label size="small">Y轴</n-input-group-label>
                <n-select
                  v-model:value="scatterConfig.yAxis"
                  :options="axisOptions"
                  size="small"
                  style="width: 130px"
                  @update:value="refreshScatterChart"
                />
              </n-input-group>
              <n-input-group>
                <n-input-group-label size="small">颜色轴</n-input-group-label>
                <n-select
                  v-model:value="scatterConfig.color"
                  :options="axisOptions"
                  size="small"
                  style="width: 130px"
                  @update:value="refreshScatterChart"
                />
              </n-input-group>
              <n-button quaternary circle size="small" @click="toggleFullscreen"
                ><n-icon><Maximize /></n-icon
              ></n-button>
            </n-space>
          </div>
          <div style="flex: 1; position: relative">
            <div
              ref="scatterChartRef"
              style="position: absolute; inset: 0"
            ></div>
          </div>
        </n-card>
<!-- ================= 模块 9: 扫参运行终端 (WebSocket) ================= -->
        <n-card
          class="chart-card terminal-card"
          style="flex: 3.5"
          content-style="padding: 0; display: flex; flex-direction: column;"
        >
          <div class="card-header">
            <span class="card-title">Sweep Log</span>
          </div>
          <div style="flex: 1; position: relative;">
            <div class="log-window" ref="logWindowRef">
              <div v-for="(log, i) in logs" :key="i" class="log-item">
                <span class="log-prefix">root@sweep:~$</span
                ><span>{{ log }}</span>
              </div>
            </div>
          </div>
        </n-card>
      </div>
    </div>
  </div>
</template>

<script setup>
import { waveformSeries } from "../utils/waveformSeries";
import {
  ref,
  reactive,
  onMounted,
  onUnmounted,
  computed,
  inject,
  nextTick,
  watch,
} from "vue";
import { FolderOpen, Maximize, Trash2 } from "lucide-vue-next";
import { NIcon, useMessage, useDialog } from "naive-ui";
import * as echarts from "echarts";
import { CHART_THEME } from "../chartTheme";
import axios from "axios";
import {
  browseFile,
  isTauriDesktop,
  onCstFileDropped,
} from "../utils/desktopBridge";
import SegmentedToggle from "../components/SegmentedToggle.vue";
import CstTargetBuilder from "../components/CstTargetBuilder.vue";
import { editMeasurement, quantities, sweepInputError, sweepPointCount, unitOptions } from "../utils/cstTargets";

const SWEEP_MODE_OPTIONS = [
  { label: "扫参", value: true },
  { label: "固定", value: false },
];
const waveTabOptions = computed(() =>
  (config.targetsList || []).map((t) => ({
    label: t.display || t.name,
    value: t.name,
  })),
);

// === 响应式状态与主题管理 ===
const isDarkMode = inject("globalTheme", ref(true));
const islandState = inject("islandState");
const message = useMessage();
const dialog = useDialog();
const configWorkspaceVisible = ref(false);
const configWorkspaceTab = ref("variables");
const openConfigWorkspace = (tab) => {
  configWorkspaceTab.value = tab;
  configWorkspaceVisible.value = true;
};
const API_BASE = "/api";
const WS_PROTOCOL = window.location.protocol === "https:" ? "wss" : "ws";
const WS_BASE = `${WS_PROTOCOL}://${window.location.host}/ws`;
const currentTaskId = ref(null);
const historyTaskOptions = ref([]);

// 1. 读取历史任务列表
const fetchHistoryTasks = async () => {
  try {
    const res = await axios.get(`${API_BASE}/recent_tasks?task_type=sweep`); 
    if (res.data.status === "success") {
      historyTaskOptions.value = res.data.tasks.map((t) => ({
        label: t.name,
        value: t.id,
      }));
    }
  } catch (err) {
    console.error("获取历史任务失败", err);
  }
};

// 2. 点击历史任务后，恢复界面和数据
const loadHistoricalTask = async (taskId) => {
  if (!taskId || isRunning.value) return;
  const request = ++sweepRequest;
  sweepLoading.value = true;
  const current = () => request === sweepRequest && !isRunning.value && !isPageUnmounting && config.selectedHistoryTask === taskId;
  message.loading(`正在还原任务 [${taskId}] ...`);
  try {
    const resData = await axios.get(`${API_BASE}/get_task_data/${taskId}`, {
      params: { include_waveforms: false },
    });
    if (!current()) return;
    
    // 拦截后端的错误报错并显示出来
    if (resData.data.status !== "success") {
      message.error(resData.data.message || "读取历史数据失败");
      return;
    }

    const d = resData.data;
    
    applySweepConfig(d.config_json || {}, d.config_json?.cstPath || d.cst_path || "", taskId);
    fetchModelPreview();

    // 2. 只建立完整个体索引；波形在审查台选中时按需加载。
    clearSweepResults();
    indexArchivedIndividuals(d.scatter_data);

    // 3. 恢复指针和进度
    const keys = Object.keys(allDataPool);
    if (keys.length > 0) {
      currentSweepIdx.value = Math.max(...keys.map(Number));
      const candidates = (d.scatter_data || []).filter(
        (item) =>
          item.has_waveform !== false &&
          item.score !== null &&
          item.score !== undefined &&
          Number.isFinite(Number(item.score)),
      );
      const bestIndividual = candidates.reduce(
        (best, item) =>
          !best || Number(item.score) > Number(best.score) ? item : best,
        null,
      );
      const fallbackIndividual = (d.scatter_data || []).find(
        (item) => item.has_waveform !== false,
      );
      inspectIdx.value = Number(
        (bestIndividual || fallbackIndividual)?.ind ?? currentSweepIdx.value,
      );
    }

    await nextTick();
    if (!current()) return;
    refreshScatterChart();
    await updateInspectorChart();
    
    if (current()) message.success("已载入历史扫描记录");
  } catch (err) {
    if (current()) message.error("网络异常，数据恢复失败");
  } finally {
    if (request === sweepRequest) sweepLoading.value = false;
  }
};

// 配置、历史任务和变量导入共享请求序号，防止 A → B → A 时旧响应覆盖新工程。
let sweepRequest = 0;
let boundSweepPath = "";
const sweepLoading = ref(false);
const sweepPathKey = path => {
  const name = String(path || "").trim().replace(/\\/g, "/");
  return /^(?:[a-z]:|\/\/)/i.test(name) ? name.toLowerCase() : name;
};
const resetSweepAxes = () => {
  const names = config.targetsList.map(t => "metric:" + t.name);
  activeWaveTab.value = config.targetsList[0]?.name || "";
  scatterConfig.xAxis = names[0] || "";
  scatterConfig.yAxis = names[1] || names[0] || "";
  scatterConfig.color = names[2] || names[0] || "";
};
const applySweepConfig = (saved, path, taskId = null) => {
  const blank = blankSweep();
  boundSweepPath = sweepPathKey(path);
  Object.assign(config, blank, {
    cstPath: path, projectRevision: saved.projectRevision ?? null,
    selectedHistoryTask: taskId, taskName: saved.taskName || blank.taskName,
    env: { ...blank.env, ...saved.env },
    paramsList: (Array.isArray(saved.paramsList) ? saved.paramsList : []).map(p => ({
      ...p, id: Math.random().toString(36).slice(2),
    })),
    targetsList: Array.isArray(saved.targetsList) ? saved.targetsList.map(t => ({ ...t })) : [],
  });
  resetSweepAxes();
};
const syncSweepPath = async (value, force = false) => {
  if (isRunning.value || isPageUnmounting) return;
  const path = String(value || "").trim();
  const key = sweepPathKey(path);
  config.cstPath = path;
  if (!force && boundSweepPath === key && !sweepLoading.value) return;
  const request = ++sweepRequest;
  sweepLoading.value = Boolean(path);
  if ((boundSweepPath || config.selectedHistoryTask) && boundSweepPath !== key) {
    applySweepConfig({}, path);
    clearSweepResults();
    logs.value = [];
  }
  boundSweepPath = key;
  config.selectedHistoryTask = null;
  fetchModelPreview();
  if (!path) return;
  const current = () => request === sweepRequest && config.cstPath === path && !isPageUnmounting && !isRunning.value;
  try {
    const { data } = await axios.post(`${API_BASE}/load_config`, { cstPath: path, configType: "sweep" });
    if (!current()) return;
    const saved = data.config;
    const mismatched = saved && ((saved.configType && saved.configType !== "sweep") ||
      (saved.cstPath && sweepPathKey(saved.cstPath) !== key));
    const revisionChanged = config.projectRevision && data.projectRevision && config.projectRevision !== data.projectRevision;
    if (data.status === "project_changed" || mismatched || (revisionChanged && data.status === "not_found")) {
      applySweepConfig({ projectRevision: data.projectRevision }, path);
      clearSweepResults();
      logs.value = [];
      message.warning(data.message || "工程路径或配置类型不匹配，已清空原扫参配置。");
      return;
    }
    if (data.status === "not_found") {
      config.projectRevision = data.projectRevision ?? config.projectRevision;
      message.info("本工程没有已保存的扫参配置，请核对变量和目标。");
      return;
    }
    if (data.status !== "success" || !saved) return message.error(data.message || "读取工程配置失败");
    applySweepConfig({ ...saved, projectRevision: data.projectRevision ?? saved.projectRevision }, path);
    sortParamsList();
    clearSweepResults();
    logs.value = [];
    if (data.legacyConfig) message.warning("已载入未记录工程版本的旧扫参配置，请核对变量、结果树和时间区间。");
    else message.success("已载入这个工程上次保存的扫参配置");
  } catch (err) {
    if (current()) message.error("读取扫参配置失败，请核对工程路径。");
  } finally {
    if (request === sweepRequest) sweepLoading.value = false;
  }
};
const sweepPayload = () => {
  const { selectedHistoryTask, ...payload } = config;
  return JSON.parse(JSON.stringify(payload));
};

// 4. 保存当前配置到本地
const saveConfig = async () => {
  if (sweepLoading.value || isRunning.value) return;
  if (!config.cstPath) {
    message.warning("请先填写 CST 路径再保存！");
    return;
  }
  const submitted = sweepPayload();
  const request = sweepRequest;
  try {
    const res = await axios.post(`${API_BASE}/save_config`, submitted);
    if (request !== sweepRequest || config.cstPath !== submitted.cstPath || isPageUnmounting) return;
    if (res.data.status === "success") {
      config.projectRevision = res.data.projectRevision ?? config.projectRevision;
      message.success("扫参配置已保存！");
    }
  } catch (err) {
    if (request !== sweepRequest || config.cstPath !== submitted.cstPath || isPageUnmounting) return;
    const detail = err.response?.data?.detail || err.response?.data?.message || err.message;
    message.error(`保存失败: ${detail}`);
  }
};

// 5. 从 CST 导入变量
const readFromCST = async () => {
  const path = config.cstPath;
  if (!path) return message.warning("请先填写 CST 项目路径！");
  if (isRunning.value || sweepLoading.value) return;
  const request = ++sweepRequest;
  sweepLoading.value = true;
  const current = () => request === sweepRequest && config.cstPath === path && !isPageUnmounting && !isRunning.value;
  message.loading("正在扫描 CST 变量...");
  try {
    const res = await axios.post(`${API_BASE}/parse_cst_params`, { cstPath: path });
    if (!current()) return;
    if (res.data.status === "success") {
      const revision = res.data.projectRevision;
      if (revision && config.projectRevision && config.projectRevision !== revision) {
        applySweepConfig({}, path);
        clearSweepResults();
        logs.value = [];
        message.warning("工程文件已变化，已清空旧的扫参变量和目标。请核对本次导入结果。");
      }
      config.projectRevision = revision ?? config.projectRevision;
      const values = Object.values(res.data.params || {});
      if (!values.length || !values.every(Number.isFinite)) {
        return message.warning("没有读到完整的数值变量表，已保留当前配置。");
      }
      config.paramsList = [];
      let count = 0;
      for (const [p_name, p_val] of Object.entries(res.data.params)) {
        let p_min = p_val === 0 ? -10.0 : p_val > 0 ? p_val * 0.5 : p_val * 1.5;
        let p_max = p_val === 0 ? 10.0 : p_val > 0 ? p_val * 1.5 : p_val * 0.5;

        config.paramsList.push({
          id: Math.random().toString(36).substr(2, 9),
          name: p_name,
          min: p_min,
          max: p_max,
          val: p_val,
          points: 5, 
          isSweep: false, 
        });
        count++;
      }
      message.success(`成功导入 ${count} 个变量！`);
    } else {
      message.warning(res.data.message);
    }
  } catch (err) {
    if (current()) message.error(err.response?.data?.message || "变量读取失败，请检查后端连接");
  } finally {
    if (request === sweepRequest) sweepLoading.value = false;
  }
};

const blankSweep = () => ({
  configType: "sweep", cstPath: "", projectRevision: null, selectedHistoryTask: null, taskName: "Sweep_Task_001",
  env: { useStableTime: true, stableTime: 20 },
  paramsList: [], targetsList: [],
});
const config = reactive(blankSweep());

const addTarget = (fields = {}) => {
  config.targetsList.push({ name: "NewMetric", display: "新指标", path: "", extractMethod: "time_mean", multiplier: 1, ...fields });
};
const setSweepExtraction = (target, method) => {
  if (target.extractMethod === method) return;
  editMeasurement(target, "extractMethod", method);
  delete target.sourceFrequencyUnit;
};

// 计算总仿真组合数 (Cartesian Product)
const totalCombinations = computed(() => {
  const sweepVars = config.paramsList.filter((p) => p.isSweep);
  if (sweepVars.length === 0) return 0;
  return sweepVars.reduce((acc, curr) => acc * sweepPointCount(curr.points), 1);
});

const isRunning = ref(false);
const currentSweepIdx = ref(0);
const inspectIdx = ref(1);
const activeWaveTab = ref(config.targetsList[0]?.name || "");
const logs = ref(["[SYSTEM] READY FOR PARAMETER SWEEP."]);
const logWindowRef = ref(null);
const modelImageUrl = ref("");
const isFetchingImage = ref(false);

const allDataPool = reactive({}); // 扁平化存储：{ sweepIdx: data }
const sweepWaveformRequests = new Map();
let sweepInspectorRequestToken = 0;
const clearSweepResults = () => {
  sweepInspectorRequestToken++;
  Object.keys(allDataPool).forEach(key => delete allDataPool[key]);
  currentSweepIdx.value = 0;
  inspectIdx.value = 1;
  inspectorChart?.hideLoading();
  inspectorChart?.clear();
  scatterChart?.clear();
};
const sweepIdxOptions = computed(() =>
  Object.keys(allDataPool).map((idx) => ({
    label: `ID: ${idx}`,
    value: parseInt(idx),
  })),
);
const inspectedParams = computed(
  () => allDataPool[inspectIdx.value]?.params || null,
);

// 散点图多维配置
const scatterConfig = reactive({
  xAxis: "",
  yAxis: "",
  color: "",
});
// 动态生成坐标轴可选项 (包含参数和结果)
const axisOptions = computed(() => {
  const options = [];
  config.paramsList.forEach(p => {
    if (p.isSweep) options.push({ label: `[参数] ${p.name}`, value: "param:" + p.name });
  });
  config.targetsList.forEach(t => {
    options.push({ label: `[指标] ${t.display || t.name}`, value: "metric:" + t.name });
  });
  return options;
});

// === ECharts 初始化 ===
let inspectorChart = null;
let scatterChart = null;
let inspectorResizeObserver = null;
let scatterResizeObserver = null;
const inspectorChartRef = ref(null);
const scatterChartRef = ref(null);

const getThemeColor = () =>
  isDarkMode.value ? "#a7adba" : "#4b5568";
const getGridColor = () =>
  isDarkMode.value ? "rgba(236, 238, 242, 0.08)" : "rgba(31, 36, 58, 0.08)";

const initCharts = () => {
  if (isPageUnmounting) return;
  if (inspectorChartRef.value) {
    inspectorChart = echarts.init(inspectorChartRef.value, CHART_THEME);
  
    inspectorResizeObserver = new ResizeObserver(() => {
      if (inspectorChart) inspectorChart.resize();
    });
    inspectorResizeObserver.observe(inspectorChartRef.value);
  }
  
  if (scatterChartRef.value) {
    scatterChart = echarts.init(scatterChartRef.value, CHART_THEME);
    
    // 监听散点图点击事件，联动波形台
    scatterChart.on('click', (params) => {
      if (params.data && params.data.id) {
        inspectIdx.value = Number(params.data.id);
        updateInspectorChart();
        message.info(`已切换至扫描点 ID: ${params.data.id}`);
      }
    });
    
    scatterResizeObserver = new ResizeObserver(() => {
      if (scatterChart) scatterChart.resize();
    });
    scatterResizeObserver.observe(scatterChartRef.value);
    
    refreshScatterChart();
  }
};

const updateInspectorChart = async () => {
  if (!inspectorChart) return;
  const requestToken = ++sweepInspectorRequestToken;
  const selectedIdx = inspectIdx.value;
  inspectorChart.hideLoading();

  // 1. 取出当前选中的 Sweep ID 对应的数据
  const currentData = allDataPool[selectedIdx];
  if (!currentData) {
    inspectorChart.clear(); // 没数据时清空画布
    return;
  }

  const targetName = activeWaveTab.value;

  // 补全按需加载逻辑。如果内存里没有波形数据，但存在 db_id，就向后端 DataCenter 发起请求拉取波形
  if (
    !currentData.waveform_loaded &&
    currentData.has_waveform !== false &&
    currentData.db_id
  ) {
    inspectorChart.showLoading("default", {
      text: "正在加载波形...",
      color: "#d6a76c",
      textColor: getThemeColor(),
      maskColor: "rgba(0, 0, 0, 0.28)",
    });

    try {
      let request = sweepWaveformRequests.get(currentData.db_id);
      if (!request) {
        request = axios
          .get(`${API_BASE}/individuals/${currentData.db_id}/waveform`)
          .then((res) => res.data.waveforms || {});
        sweepWaveformRequests.set(currentData.db_id, request);
      }

      currentData.waves = await request;
      currentData.waveform_loaded = true;
    } catch (e) {
      console.warn(`[Sweep] 按需加载波形失败 (ID: ${currentData.db_id})`, e);
      if (requestToken === sweepInspectorRequestToken) {
        message.warning("该扫描点的波形数据加载失败");
      }
    } finally {
      sweepWaveformRequests.delete(currentData.db_id);
    }

    if (
      requestToken !== sweepInspectorRequestToken ||
      selectedIdx !== inspectIdx.value
    ) return;
    inspectorChart.hideLoading();
  }

  // 2. 根据选中的标签提取对应的波形坐标数组
  let wave = null;
  if (currentData.waves && currentData.waves[targetName]) {
    wave = currentData.waves[targetName];           // 走实时扫参或刚拉取的数据流
  } else if (currentData[targetName]) {
    wave = currentData[targetName];                 // 兼容接管运行任务时的数据库格式
  } else if (currentData[`${targetName}_curve`]) {
    wave = currentData[`${targetName}_curve`];      // 兼容历史老版本格式
  }

  if (!wave || !wave.x || !wave.y || wave.x.length === 0) {
    inspectorChart.clear();
    return;
  }

  const textColor = getThemeColor();
  const gridColor = getGridColor();

  const currentTargetConfig = config.targetsList.find(t => t.name === activeWaveTab.value);
  const series = waveformSeries(wave, currentTargetConfig, targetName);
  // 4. 组装 ECharts 渲染参数 (与优化界面保持一致的霓虹绿渐变风格)
  const option = {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "cross" },
    },
    grid: { top: 40, right: 40, bottom: 40, left: 60 },
    xAxis: {
      name: series.xName,
      type: "value",
      scale: true,
      axisLabel: { color: textColor },
      splitLine: { show: false },
    },
    yAxis: {
      name: series.yName,
      type: "value",
      scale: true,
      axisLabel: { color: textColor },
      splitLine: { lineStyle: { color: gridColor, type: "dashed" } },
    },
    series: [
      {
        type: "line",
        data: series.x.map((x, i) => [x, series.y[i]]),
        smooth: false,
        showSymbol: false,
        lineStyle: { width: 3, color: "#22a87a" }, // 主题绿
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: "rgba(16,185,129,0.3)" },
            { offset: 1, color: "rgba(16,185,129,0.05)" },
          ]),
        },
      },
    ],
  };
  inspectorChart.setOption(option, true);
};

const refreshScatterChart = () => {
  if (!scatterChart) return;
  const textColor = getThemeColor();
  const gridColor = getGridColor();

  let minColorVal = Infinity;
  let maxColorVal = -Infinity;

  // 组装数据并提取当前颜色维度的极小值与极大值
  const seriesData = Object.entries(allDataPool).flatMap(([idx, data]) => {
    if (data.is_valid === false) return [];
    const getVal = (key) => {
      const raw = key?.startsWith("metric:") ? data.metrics?.[key.slice(7)]
        : key?.startsWith("param:") ? data.params?.[key.slice(6)] : null;
      if (raw == null || typeof raw === "boolean" || String(raw).trim() === "") return null;
      const value = Number(raw);
      return Number.isFinite(value) ? value : null;
    };

    const x = getVal(scatterConfig.xAxis);
    const y = getVal(scatterConfig.yAxis);
    const cVal = getVal(scatterConfig.color);
    if (x == null || y == null || cVal == null) return [];
    if (cVal < minColorVal) minColorVal = cVal;
    if (cVal > maxColorVal) maxColorVal = cVal;

    return {
      value: [x, y, cVal],
      id: idx,
      params: data.params,
    };
  });

  // 如果当前只有一个点，或者所有点的颜色映射值都一样，强行拉开极值，防止 ECharts 颜色条崩溃
  if (minColorVal === Infinity || minColorVal === maxColorVal) {
    minColorVal = minColorVal === Infinity ? 0 : minColorVal - 1;
    maxColorVal = minColorVal + 2;
  }

  // 辅助函数：根据选项值获取中文 Label
  const getLabel = (val) =>
    axisOptions.value.find((o) => o.value === val)?.label || val;

  const option = {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "item",
      formatter: (params) => {
        // 解析扫参变量
        let paramHtml = "";
        if (params.data.params) {
          for (let k in params.data.params) {
            let v = params.data.params[k];
            paramHtml += `${k}: <span style="color:#3b82f6">${Number.isFinite(v) && v % 1 !== 0 ? v.toFixed(3) : v ?? "—"}</span><br/>`;
          }
        }
        if (!paramHtml)
          paramHtml = "<span style='color: gray;'>等待数据传入...</span>";

        // 组装悬浮框
        return `<div style="font-family: var(--font-mono);">
                  <b>Sweep ID: ${params.data.id}</b><br/>
                  <hr style="margin:6px 0; border:0; border-top:1px solid rgba(255,255,255,0.1)" />
                  ${getLabel(scatterConfig.xAxis)}: <span style="color:#f59e0b">${params.value[0].toFixed(3)}</span><br/>
                  ${getLabel(scatterConfig.yAxis)}: <span style="color:#22a87a">${params.value[1].toFixed(3)}</span><br/>
                  ${getLabel(scatterConfig.color)}: <span style="color:#ef4444">${params.value[2].toFixed(3)}</span><br/>
                  <hr style="margin:6px 0; border:0; border-top:1px dashed rgba(255,255,255,0.2)" />
                  <span style="font-size:13px; color:var(--n-text-color-3);">[当前扫描参数组合]</span><br/>
                  ${paramHtml}
                </div>`;
      },
    },
    grid: { top: 36, right: 84, bottom: 44, left: 60 },
    xAxis: {
      name: getLabel(scatterConfig.xAxis),
      nameLocation: "middle",
      nameGap: 24,
      nameTextStyle: { color: textColor },
      type: "value",
      scale: true,
      axisLabel: { color: textColor },
      splitLine: { lineStyle: { color: gridColor, type: "dashed" } },
    },
    yAxis: {
      name: getLabel(scatterConfig.yAxis),
      nameTextStyle: { color: textColor },
      type: "value",
      scale: true,
      axisLabel: { color: textColor },
      splitLine: { lineStyle: { color: gridColor, type: "dashed" } },
    },
    visualMap: {
      min: minColorVal,
      max: maxColorVal,
      dimension: 2,
      calculable: true,
      orient: "vertical",
      itemHeight: 96,
      right: 10,
      top: "middle",
      textStyle: { color: textColor },
      inRange: {
        // 冷色到暖色的经典科学映射
        color: [
          "#313695",
          "#4575b4",
          "#abd9e9",
          "#fee090",
          "#f46d43",
          "#a50026",
        ],
      },
    },
    series: [
      {
        type: "scatter",
        data: seriesData,
        symbolSize: 10,
        itemStyle: {
          opacity: 0.8,
          borderColor: "var(--n-card-color)",
          borderWidth: 1,
        },
      },
    ],
  };

  scatterChart.setOption(option, true);
};

// === 核心业务逻辑 (迁移自 CstOpt) ===

const triggerFileInput = async () => {
  try {
    const payload = isTauriDesktop()
      ? await browseFile({
          title: "选择 CST 工程文件",
          extensions: [".cst"],
        })
      : (await axios.get(`${API_BASE}/browse_cst`)).data;
    if (payload.status === "success") {
      syncSweepPath(payload.path, true);
    }
  } catch (err) {
    message.error("唤起资源管理器失败");
  }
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

let ws = null;
let pendingSnapshot = null;
const indexArchivedIndividuals = (rows, keepLive = false) => {
  (rows || []).forEach((item) => {
    if (keepLive && allDataPool[item.ind]) {
      allDataPool[item.ind].db_id = item.id;
      allDataPool[item.ind].has_waveform = item.has_waveform;
      return;
    }
    allDataPool[item.ind] = {
      db_id: item.id,
      is_valid: item.is_valid,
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

const resetSweepRuntime = () => {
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
  currentTaskId.value = null;
  if (islandState && islandState.CstSweep.taskId === taskId) {
    islandState.CstSweep.isRunning = false;
    islandState.CstSweep.taskId = null;
    islandState.CstSweep.progress = 0;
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
    () => islandState.CstSweep.isRunning,
    async (active) => {
      if (!active && isRunning.value && currentTaskId.value) {
        const taskId = currentTaskId.value;
        await restoreMonitorSnapshot(taskId, ws, false);
        if (currentTaskId.value === taskId && !isPageUnmounting && !islandState.CstSweep.isRunning) resetSweepRuntime();
      }
    },
  );
}

const restoreMonitorSnapshot = async (taskId, socket, attaching) => {
  if (attaching) message.loading("正在恢复扫描进度与图表...");
  try {
    const resData = await axios.get(
      `${API_BASE}/get_task_data/${taskId}`, { params: { include_waveforms: false }, timeout: 10000 },
    );
    if (ws !== socket || isPageUnmounting || currentTaskId.value !== taskId) return;
    if (resData.data.status === "success") {
      const d = resData.data;

      if (attaching) {
        applySweepConfig(d.config_json || {}, d.config_json?.cstPath || d.cst_path || "");
        clearSweepResults();
        fetchModelPreview();
      }
      indexArchivedIndividuals(d.scatter_data, !attaching);

      // 2. 更新最高扫参进度索引
      const keys = Object.keys(allDataPool);
      if (keys.length > 0) {
        currentSweepIdx.value = Math.max(...keys.map(Number));
        if (attaching || !inspectIdx.value) inspectIdx.value = currentSweepIdx.value;
      }

      if (islandState && totalCombinations.value > 0) {
        islandState.CstSweep.progress = Math.round(100 * currentSweepIdx.value / totalCombinations.value);
      }

      // 3. 推迟重绘
      await nextTick();
      refreshScatterChart();
      updateInspectorChart();
      if (attaching) message.success("已恢复扫描记录");
      return true;
    } else {
      if (attaching) message.error(resData.data.message || "扫描记录读取失败");
    }
  } catch (error) {
    if (ws === socket && !isPageUnmounting && currentTaskId.value === taskId) {
      message.error("历史记录读取失败，监控台继续接收实时消息");
    }
  }
};

const connectWebSocket = (taskId, attaching = false) => {
  if (isPageUnmounting) return;
  if (ws) {
    const previousSocket = ws;
    ws = null;
    previousSocket.close();
  }
  const socket = new WebSocket(`${WS_BASE}/progress/${taskId}`);
  ws = socket;
  socket.onmessage = async (event) => {
    if (pendingSnapshot) await pendingSnapshot;
    if (ws !== socket || currentTaskId.value !== taskId || isPageUnmounting) return;
    const data = JSON.parse(event.data);
    if (data.type === "sweep_progress") {
      currentSweepIdx.value = Math.max(currentSweepIdx.value, data.current);
      // 确保响应式赋值
      allDataPool[data.current] = data.data;

      if (
        currentSweepIdx.value === 1 ||
        inspectIdx.value === data.current - 1
      ) {
        inspectIdx.value = data.current;
        updateInspectorChart();
      }

      if (islandState && islandState.CstSweep.isRunning) {
        islandState.CstSweep.progress = totalCombinations.value
          ? Math.round((currentSweepIdx.value / totalCombinations.value) * 100)
          : 0;
      }

      // 等待 DOM 更新后刷新散点图
      await nextTick();
      refreshScatterChart();

      //这里必须加 .value，否则脚本会在此处崩溃导致后续不执行
      logs.value.push(
        `[PROGRESS] 扫描组合 ${data.current}/${totalCombinations.value} ${data.data?.is_valid === false ? "仿真失败或读数缺失，已保留记录并跳过绘点" : "完成"}`,
      );
      scrollToBottom();
    } else if (data.type === "finish") {
      resetSweepRuntime();
      if (data.failed) message.warning(data.message);
      else message.success(data.message || "网格扫参任务全部完成！");
      if (data.message) logs.value.push(data.message);
    } else if (data.type === "stopped") {
      resetSweepRuntime();
      logs.value.push(
        `[STOPPED] ${data.message || "任务已安全停止"}`,
      );
      scrollToBottom();
    } else if (data.type === "error") {
      resetSweepRuntime();
      message.error(data.message || "扫参失败，已保留记录");
      logs.value.push(
        `[ERROR] 引擎中断: ${data.message}`,
      );
      scrollToBottom();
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

const startSweep = async () => {
  if (isRunning.value || sweepLoading.value) return;
  if (config.env.useStableTime && !Number.isFinite(config.env.stableTime)) {
    return message.error("请填写稳态起始时间，或关闭稳态截取。");
  }
  if (!config.cstPath?.trim()) return message.error("路径不能为空");
  const inputError = sweepInputError(config);
  if (inputError) return message.error(inputError);
  isRunning.value = true;

  logs.value.push(
    "[INFO] 扫参任务已提交至后台...",
  );
  try {
    const res = await axios.post(`${API_BASE}/start_sweep`, sweepPayload());
    if (res.data.status !== "success" || !res.data.task_id) {
      throw new Error(res.data.message || "后台未返回有效的任务编号");
    }
    clearSweepResults();
    resetSweepAxes();
    config.selectedHistoryTask = null;
    logs.value = [`[SYSTEM] 扫参任务 ${res.data.task_id} 已启动`];
    currentTaskId.value = res.data.task_id;
    if (islandState) Object.assign(islandState.CstSweep, {
      isRunning: true, taskId: res.data.task_id, progress: 0,
      taskName: config.taskName || res.data.task_id, filePath: config.cstPath,
    });
    connectWebSocket(res.data.task_id);
  } catch (e) {
    resetSweepRuntime();
    const detail =
      e.response?.data?.message ||
      e.response?.data?.detail ||
      (typeof e.response?.data === "string" && e.response.data) || e.message;
    message.error(`任务启动失败: ${detail}`);
  }
};

const stopOptimization = async () => {
  const targetTaskId = currentTaskId.value;
  if (!targetTaskId) {
    message.warning("当前没有运行中的任务可停止");
    return;
  }
  message.loading("正在向后台发送急停指令...");
  try {
    const res = await axios.post(
      `${API_BASE}/stop_optimization/${targetTaskId}`,
    );
    if (res.data.status === "success") {
      const statusMessage = res.data.message || "已提交终止请求";
      message.success(statusMessage);
      logs.value.push(`[SYSTEM] ${statusMessage}`);
      scrollToBottom();
    } else {
      message.error(res.data.message);
    }
  } catch (e) {
    message.error("急停指令下发失败，请检查网络或后台状态");
  }
};

const movingVarId = ref(null);
let varSettleTimer = null;

const sortParamsList = () => {
  config.paramsList.sort((a, b) => {
    if (a.isSweep === b.isSweep) return 0;
    return a.isSweep ? -1 : 1; // true 排在 false 前面
  });
};

const handleVarModeChange = (item) => {
  if (varSettleTimer) {
    window.clearTimeout(varSettleTimer);
    varSettleTimer = null;
  }

  const currentIdx = config.paramsList.findIndex((p) => p.id === item.id);
  const nextOrder = [...config.paramsList].sort((a, b) => {
    if (a.isSweep === b.isSweep) return 0;
    return a.isSweep ? -1 : 1;
  });
  const targetIdx = nextOrder.findIndex((p) => p.id === item.id);

  if (currentIdx === targetIdx) {
    movingVarId.value = null;
    return;
  }

  movingVarId.value = item.id;
  sortParamsList();
  varSettleTimer = window.setTimeout(() => {
    movingVarId.value = null;
    varSettleTimer = null;
  }, 500);
};

// === 辅助函数 ===
const addVariable = () => {
  config.paramsList.push({
    id: Date.now().toString(),
    name: "new_var",
    min: 0,
    max: 1,
    val: 0.5,
    points: 5,
    isSweep: false,
  });
};
const removeVariable = (id) => {
  const idx = config.paramsList.findIndex((p) => p.id === id);
  if (idx !== -1) config.paramsList.splice(idx, 1);
};
const scrollToBottom = async () => {
  await nextTick();
  if (logWindowRef.value)
    logWindowRef.value.scrollTop = logWindowRef.value.scrollHeight;
};
const toggleFullscreen = (e) => {
  const card = e.currentTarget.closest(".chart-card");
  if (document.fullscreenElement) document.exitFullscreen();
  else card.requestFullscreen();
};

const handleResize = () => {
  if (inspectorChart) inspectorChart.resize();
  if (scatterChart) scatterChart.resize();
};

const handleFullscreenChange = () => {
  const isFullscreen = !!document.fullscreenElement;

  // 设定全屏和非全屏的字号大小
  const axisFontSize = isFullscreen ? 16 : 12;
  const tooltipFontSize = isFullscreen ? 18 : 13;

  const tc = getThemeColor();
  const gc = getGridColor();
  const dashStyle = { lineStyle: { color: gc, type: "dashed" } };

  const fontUpdateOption = {
    tooltip: { textStyle: { fontSize: tooltipFontSize } },
    xAxis: {
      axisLabel: { fontSize: axisFontSize, color: tc },
      splitLine: dashStyle,
    },
    yAxis: {
      axisLabel: { fontSize: axisFontSize, color: tc },
      splitLine: dashStyle,
    },
  };

  // 1. 更新波形图字号
  if (inspectorChart) inspectorChart.setOption(fontUpdateOption);

  // 2. 更新散点图字号及散点大小
  if (scatterChart) {
    scatterChart.setOption({
      ...fontUpdateOption,
      series: [{ symbolSize: isFullscreen ? 16 : 10 }], // 全屏散点变大
    });
  }

  // 触发重绘
  handleResize();
  setTimeout(handleResize, 100);
  setTimeout(handleResize, 300);
  setTimeout(handleResize, 600);
};

// 进页面时后台跑着别的页面的任务（联合优化、神经网络）：这一页接管不了，点启动也会被后端拒绝，先说清楚（同联合优化页）
const foreignTaskKind = (taskId) => (taskId.startsWith("sim_") ? "联合优化"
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
  fetchHistoryTasks();
  initCharts();
  window.addEventListener("resize", handleResize);
  document.addEventListener("fullscreenchange", handleFullscreenChange);
  unsubscribeCstDrop = onCstFileDropped((droppedPath) => {
    syncSweepPath(droppedPath, true);
  });

  try {
    const resTask = await axios.get(`${API_BASE}/get_running_task`);
    if (isPageUnmounting) return;
    if (resTask.data.status === "success") {
      const activeTaskId = resTask.data.task_id;

      //只认 sweep_ 开头的任务；别的页面的任务这一页接管不了
      if (activeTaskId.startsWith("sweep_")) {
        const stopping = resTask.data.task_status === "stopping";
        dialog.warning({
          title: stopping ? "扫描任务正在停止" : "发现运行中的扫描任务",
          content: stopping ? `扫描任务 [${activeTaskId}] 正在收尾，可接管监控台查看进度。`
            : `扫描任务 [${activeTaskId}] 正在运行。可以接管监控台，也可以向后台提交停止请求。`,
          positiveText: "接管监控台",
          negativeText: stopping ? "关闭" : "请求停止",
          onPositiveClick: async () => {
            if (isPageUnmounting) return;
            ++sweepRequest;
            sweepLoading.value = false;
            currentTaskId.value = activeTaskId;
            isRunning.value = true;
            connectWebSocket(activeTaskId, true);

            // 接管任务时，同步通知外层 App.vue 唤醒灵动岛；任务名和工程路径用当前任务接口报的，拿不到才临时显示任务编号
            if (islandState) {
              islandState.CstSweep.isRunning = true;
              islandState.CstSweep.taskId = activeTaskId;
              islandState.CstSweep.taskName = resTask.data.task_name || activeTaskId;
              islandState.CstSweep.filePath = resTask.data.cst_path || config.cstPath || "恢复中...";
              islandState.CstSweep.progress = 0;
            }


          },
          onNegativeClick: async () => {
            if (isPageUnmounting || stopping) return;
            message.loading("正在提交停止请求...");
            try {
              const { data } = await axios.post(`${API_BASE}/stop_optimization/${activeTaskId}`);
              if (data.status !== "success") throw new Error(data.message);
              message.success(data.message || "终止指令已下发");
            } catch (e) {
              message.error("清理失败");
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
  if (varSettleTimer) window.clearTimeout(varSettleTimer);
  // 关闭 WebSocket 连接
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
  
  if (inspectorChart) inspectorChart.dispose();
  if (scatterChart) scatterChart.dispose();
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

/* ---------- 左侧栏：字段组（和联合优化页同一套） ---------- */
.field-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field-group + .field-group {
  margin-top: 20px;
}

.field-label {
  font-size: var(--fs-label);
  font-weight: 500;
  color: var(--text-secondary);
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

.middle-row {
  display: flex;
  gap: var(--gap-card);
  margin-bottom: var(--gap-card);
  flex: 1.05;
  min-height: 0;
}

.bottom-row {
  display: flex;
  gap: var(--gap-card);
  flex: 0.95;
  min-height: 0;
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
  transition:
    background-color var(--dur-base) var(--ease-out),
    box-shadow var(--dur-base) var(--ease-out);
}

.config-launch-card:hover {
  background-color: var(--surface-raised);
  box-shadow: var(--shadow-card);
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

/* 固定值的数字框比联合优化页的宽：扫参的固定值常是电压这类位数多的数，要能看全 */
.fix-value-input {
  flex: 0 0 150px;
  width: 150px;
}

/* 内容面板是凹槽；里面的块与块之间等距 */
.inner-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 16px;
  border-radius: var(--radius-control);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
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

/* ---------- 抽屉：表单 ---------- */
/* 字段名：比正文浅一档、加重一点，和下面的数值分出层次 */
.config-workspace-surface :deep(.n-form-item-label) {
  padding-bottom: 8px;
  font-weight: 500;
  color: var(--text-secondary);
}

/* 组件库把行间距直接写在网格元素自己的行内样式里，样式表里不加 !important 盖不过它 */
.targets-workspace-pane :deep(.n-grid) {
  row-gap: 16px !important;
}

/* 同一格子里上下叠着的两个字段之间也要隔开 */
.config-workspace-surface :deep(.n-form-item + .n-form-item) {
  margin-top: 16px;
}

/* 监控目标一条是一格凹槽，凹槽与凹槽之间隔开 */
.targets-workspace-pane .inner-panel + .inner-panel {
  margin-top: 16px;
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

.config-workspace-surface :deep(.n-alert) {
  border: 0;
  border-radius: var(--radius-control);
  box-shadow: var(--tray-shadow);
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

.variables-workspace-pane .var-fix-row,
.variables-workspace-pane .sweep-row {
  animation: var-subrow-reveal 300ms cubic-bezier(0.4, 0, 0.2, 1);
}

.variables-workspace-pane .sweep-step-inline {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-muted);
  text-align: right;
  line-height: 1.2;
  padding-right: 4px;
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

.variables-workspace-pane .var-fix-row {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--table-divider);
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
  .middle-row,
  .bottom-row {
    flex-direction: column;
    min-height: 360px;
  }
}
</style>
