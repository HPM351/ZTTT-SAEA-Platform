<template>
  <div class="data-center-container" :class="isDarkMode ? 'dark-mode' : 'light-mode'">
<!-- ================= 模块 1: 左侧任务档案列表与分类过滤 (Sidebar) ================= -->
    <div class="sidebar">
      <div class="sider-header">
        <div class="archive-title-row">
          <n-h3 class="archive-title">
            <n-icon color="var(--accent-primary)"><Database /></n-icon> 任务归档
          </n-h3>
          <n-button secondary circle size="small" @click="fetchTasks" title="刷新任务列表">
            <template #icon><n-icon><RefreshCw /></n-icon></template>
          </n-button>
        </div>

        <!-- 对齐联合优化页的新拟态凹槽轨道 + 滑动凸起深色胶囊，四格等宽严格居中 -->
        <div class="task-filter-rail" role="tablist" aria-label="任务类型筛选">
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
                  {{ task.status === "archived_logs" ? "仅存日志" : task.status }}
                </n-tag>
                <n-button
                  v-if="task.has_checkpoint && task.status !== 'running'"
                  size="tiny"
                  type="warning"
                  secondary
                  :bordered="false"
                  @click.stop="resumeTask(task)"
                >
                  <template #icon><n-icon :size="14"><RotateCcw /></n-icon></template>
                  断点续跑
                </n-button>
              </div>
            </div>

            <div v-if="filteredTasks.length === 0" class="task-list-empty">
              暂无符合条件的归档任务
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
            <n-button
              v-if="!isLogArchive"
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
              @click="exportToExcel(selectedTask.id)"
            >
              <template #icon
                ><n-icon><Download /></n-icon
              ></template>
              导出 Excel
            </n-button>
            <n-popconfirm :key="selectedTask.id" @positive-click="deleteTask(selectedTask.id)">
              <template #trigger>
                <n-button
                  type="error"
                  secondary
                  :disabled="selectedTask.status === 'running'"
                >
                  <template #icon
                    ><n-icon><Trash2 /></n-icon
                  ></template>
                  彻底删除
                </n-button>
              </template>
              确定要删除该任务及其所有波形数据吗？此操作不可逆，将释放大量磁盘空间。
            </n-popconfirm>
          </n-space>
        </div>

        <n-grid v-if="!isLogArchive" :x-gap="24" :y-gap="24" :cols="isSweepTask ? 3 : 4" class="stats-grid">
          <n-gi>
            <n-card size="small" title="总迭代代数" class="stat-card">
              <span class="stat-value">{{ selectedTaskStats.totalGens }}</span>
            </n-card>
          </n-gi>

          <n-gi v-if="!isSweepTask">
            <n-card
              size="small"
              title="历史冠军 (Top Score)"
              class="stat-card champion-card"
            >
              <div class="champion-content">
                <span
                  class="stat-value text-neon-white"
                  style="font-size: 22px"
                >
                  {{ formatScore(selectedTaskStats.topScore) }}
                </span>
                <div v-if="Object.keys(selectedTaskStats.bestMetrics).length" class="best-metrics">
                  <span
                    v-for="(val, key) in selectedTaskStats.bestMetrics"
                    :key="key"
                    class="text-neon-green metric-chip"
                  >
                    {{ key }}:
                    {{
                      typeof val === "number"
                        ? val > 1000
                          ? val.toExponential(2)
                          : val.toFixed(3)
                        : val
                    }}
                  </span>
                </div>
              </div>
            </n-card>
          </n-gi>

          <n-gi>
            <n-card size="small" title="样本总数" class="stat-card">
              <span class="stat-value">{{ selectedTaskStats.totalInds }}</span>
            </n-card>
          </n-gi>
          <n-gi>
            <n-card size="small" title="数据库占用" class="stat-card">
              <span class="stat-value">{{ selectedTaskStats.storage }} MB</span>
            </n-card>
          </n-gi>
        </n-grid>
<!-- ================= 模块 3: 多维度数据视图切换 (数据表/JSON/微调监控) ================= -->
        <div class="data-tabs-card">
          <n-tabs
            v-model:value="activeMainTab"
            type="segment"
            animated
            @update:value="handleMainTabChange"
            class="data-tabs"
          >
            <n-tab-pane v-if="!isLogArchive" name="data" tab="详细数据列表" display-directive="show">
              <div class="table-hint-bar">
                点击任意数据行或右侧「详情 / 波形」，查看该点在本轮优化中的角色、各启用策略对它的影响与物理波形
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
              <div ref="nnLogChartRef" class="nn-log-chart"></div>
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
                <span>
                  第 {{ currentViewingInd?.gen_index ?? "--" }} 步 · 个体 #{{ currentViewingInd?.ind_index ?? "--" }} 深度档案
                </span>
              </div>
            </template>

            <!-- 1. 点角色与定位总览 -->
            <n-card
              v-if="currentPointAnalysis"
              size="small"
              title="点角色与优化定位"
              class="drawer-section-card"
            >
              <div class="point-role-tags">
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

              <div class="point-role-note">
                {{ currentPointAnalysis.roleNote }}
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
                <div v-if="currentViewingInd?.score != null" class="point-metric-pill">
                  <span class="point-metric-name">综合得分</span>
                  <strong class="point-metric-val is-score">{{ formatScore(currentViewingInd.score) }}</strong>
                </div>
              </div>
            </n-card>

            <!-- 2. 本轮启用策略对本点的影响 -->
            <n-card
              v-if="currentPointAnalysis && currentPointAnalysis.strategyImpacts.length"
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
              title="大模型建议与 GP 事后对照"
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
                <div class="detail-kv-heading">GP 代理对该名额点的事后裁判</div>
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
              title="优化案例结构参数 (Params)"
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
                {{ waveformLoading ? "正在读取物理波形序列..." : "该个体未记录波形数据（例如求解异常或未起振）" }}
              </div>

              <div
                ref="waveformChartRef"
                class="waveform-chart-box"
                v-show="Object.keys(fetchedWaves).length > 0"
              ></div>
            </n-card>

            <template #footer>
              <n-text depth="3" style="font-size: 13px">
                数据库 ID: {{ currentViewingInd?.id }} | 策略元数据来自 individuals / tasks 表，波形来自 waveforms 表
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
      </div>
    </div>
    <AIPanel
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
import { ref, onMounted, reactive, h, nextTick, onUnmounted, computed, inject, watch } from "vue";
import { useRoute } from "vue-router";
import {
  Database,
  RefreshCw,
  Download,
  Trash2,
  Activity,
  RotateCcw,
  Sparkles,
} from "lucide-vue-next";
import AIPanel from "../components/AIPanel.vue";
import axios from "axios";
import * as echarts from "echarts";
import { CHART_THEME } from "../chartTheme";
import { formatScore } from "../format";
import { analyzePoint, BO_STATUS_META } from "../utils/boPointAnalysis";

const TASK_FILTER_OPTIONS = [
  { value: "all", label: "全部" },
  { value: "opt", label: "联合优化" },
  { value: "sweep", label: "网格扫参" },
  { value: "nn", label: "在线微调" },
];

const message = useMessage();
const route = useRoute();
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
const aiPanelVisible = ref(false);
let consumedRouteTaskId = "";
let taskRequest;
let waveformRequest;
let taskListRequest;
const individualData = ref([]);
const selectedTaskStats = reactive({
  totalGens: 0,
  topScore: 0,
  bestMetrics: {},
  totalInds: 0,
  storage: 0,
});

const showWaveformModal = ref(false);
const waveformLoading = ref(false);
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
  return tasks.value;
});
const nnLogChartRef = ref(null);
let nnLogChart = null;
const fetchAndRenderNnLogs = async (taskId, signal) => {
  try {
    const res = await axios.get(`${API_BASE}/tasks/${taskId}/nn_logs`, { signal });
    if (signal.aborted) return;
    if (!res.data || res.data.length === 0) {
      if (nnLogChart) {
        nnLogChart.dispose();
        nnLogChart = null;
      }
      return;
    }
    if (res.data && res.data.length > 0) {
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
    if (!signal.aborted) console.warn("暂无微调日志或后端未提供接口");
  }
};

const fetchAndShowWaveform = async (row) => {
  waveformRequest?.abort();
  waveformRequest = new AbortController();
  const { signal } = waveformRequest;
  currentViewingInd.value = row;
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

    if (!signal.aborted && res.data.status === "success") {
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
      // 波形不存在时依然保留点角色与策略分析抽屉，只轻提示无波形
      fetchedWaves.value = {};
    }
  } finally {
    if (!signal.aborted) waveformLoading.value = false;
  }
};

const renderSelectedWave = (type) => {
  if (!waveformChart || !fetchedWaves.value[type]) return;

  const data = fetchedWaves.value[type];
  let timeData = [];
  let valueData = [];

  if (data && data.x && data.y && Array.isArray(data.x)) {
    timeData = data.x;
    valueData = data.y;
  }

  const isFreq =
    type.toLowerCase().includes("freq") || type.toLowerCase().includes("fft");
  const xName = isFreq ? "Frequency (GHz)" : "Time (ns)";
  const yName = isFreq ? "幅度 (Amplitude)" : type;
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
        type: "category",
        name: xName,
        nameLocation: "middle",
        nameGap: 25,
        nameTextStyle: { color: tc },
        axisLabel: { color: tc },
        data: timeData,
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
          data: valueData,
          smooth: true,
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

const resumeTask = async (task) => {
  try {
    message.loading(`正在恢复 [${task.name}]...`);
    const res = await axios.post(`${API_BASE}/resume_optimization/${task.id}`);
    if (res.data.status === "success") {
      message.success(res.data.message || `[${task.name}] 已恢复运行`);
      fetchTasks();
    }
  } catch (e) {
    const detail = e.response?.data || "未知错误";
    const msg = typeof detail === "string" ? detail : JSON.stringify(detail);
    message.error(`恢复失败: ${msg}`);
  }
};

const fetchTasks = async () => {
  taskListRequest?.abort();
  taskListRequest = new AbortController();
  const { signal } = taskListRequest;
  try {
    const res = await axios.get(`${API_BASE}/tasks`, { signal });
    if (signal.aborted) return;
    tasks.value = res.data.tasks ? res.data.tasks : res.data;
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
      if (latest) selectedTask.value = latest;
      else selectTask(null);
    }
  } catch (e) {
    if (!signal.aborted) message.error("数据获取失败");
  }
};

const selectTask = async (task) => {
  taskRequest?.abort();
  waveformRequest?.abort();
  selectedTaskId.value = task?.id ?? null;
  selectedTask.value = task;
  activeMainTab.value = isLogArchive.value ? "monitor" : "data";
  individualData.value = [];
  columns.value = [];
  Object.assign(selectedTaskStats, {
    totalGens: 0,
    topScore: null,
    bestMetrics: {},
    totalInds: 0,
    storage: 0,
  });
  currentViewingInd.value = null;
  fetchedWaves.value = {};
  showWaveformModal.value = false;
  waveformChart?.dispose();
  waveformChart = null;
  nnLogChart?.dispose();
  nnLogChart = null;
  if (!task) return;
  taskRequest = new AbortController();
  const { signal } = taskRequest;
  if (isNnTask.value) fetchAndRenderNnLogs(task.id, signal);
  if (isLogArchive.value) return;
  try {
    const res = await axios.get(`${API_BASE}/tasks/${task.id}/individuals`, { signal });
    if (signal.aborted) return;
    const inds = Array.isArray(res.data)
      ? res.data
      : res.data.individuals || [];
    individualData.value = inds;

    if (res.data.stats) {
      selectedTaskStats.totalGens = res.data.stats.totalGens;
      selectedTaskStats.totalInds = res.data.stats.totalInds;
      selectedTaskStats.storage = res.data.stats.storage;
    }

    const baseCols = [
      { title: "代数", key: "gen_index", width: 72, sorter: "default" },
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
      {
        title: "综合得分",
        key: "score",
        width: 100,
        render: (row) => (row.score == null ? "--" : formatScore(row.score)),
        sorter: (row1, row2) => (row1.score ?? -1e12) - (row2.score ?? -1e12),
      },
    ];

    let dynamicCols = [];
    if (inds.length > 0) {
      const metricKeys = new Set(inds.flatMap((i) => Object.keys(i.metrics_json || {})));
      const displayKeys = [...metricKeys].filter(
        (k) => k !== "_bo" && !k.includes("_fluc") && !k.includes("_side_ratio"),
      );
      if (metricKeys.has("_bo")) {
        baseCols.push({
          title: "点角色 / 状态",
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
                h("span", { style: "font-weight: 500;" }, bo.label || bo.phase || "--"),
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
        width: 88,
        render: (row) => {
          const val = row.metrics_json?.[k];
          return val !== undefined
            ? val > 1000
              ? Number(val).toExponential(2)
              : Number(val).toFixed(2)
            : "--";
        },
        sorter: (a, b) => (a.metrics_json?.[k] || 0) - (b.metrics_json?.[k] || 0),
      }));

      const bestInd = inds
        .filter((i) => i.score != null)
        .reduce((prev, current) => (!prev || current.score > prev.score ? current : prev), null);
      selectedTaskStats.topScore = bestInd?.score ?? (metricKeys.has("_bo") ? null : 0);
      selectedTaskStats.bestMetrics = Object.fromEntries(
        Object.entries(bestInd?.metrics_json || {}).filter(
          ([key]) => key !== "_bo" && !key.includes("_fluc") && !key.includes("_side_ratio"),
        ),
      );
    } else {
      selectedTaskStats.topScore = 0;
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
    if (!signal.aborted) message.error("无法读取任务明细数据");
  }
};

onUnmounted(() => {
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
  try {
    await axios.delete(`${API_BASE}/tasks/${id}`);
    message.success("任务已永久删除");
    if (selectedTaskId.value === id) selectTask(null);
    fetchTasks();
  } catch (e) {
    const detail =
      e.response?.data?.detail ||
      e.response?.data?.message ||
      e.message;
    message.error(`删除失败: ${detail}`);
  }
};

const exportToExcel = (id) => {
  message.info("准备导出...");
  const link = document.createElement("a");
  link.href = `${API_BASE}/tasks/${id}/export`;
  link.setAttribute("download", "");
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
};

const getStatusType = (s) =>
  s === "completed" ? "success" : s === "error" ? "error" : "info";
const formatDate = (d) => (d ? new Date(d).toLocaleString() : "—");

watch(
  () => route.query.taskId,
  async (nextId) => {
    const requestedId = String(nextId || "").trim();
    if (!requestedId || requestedId === consumedRouteTaskId) return;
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

onMounted(() => {
  fetchTasks();
});
</script>

<style scoped>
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

/* 凹槽轨道 + 滑动凸起深色胶囊，四格严格等宽居中 */
.task-filter-rail {
  position: relative;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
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
  width: calc((100% - 8px) / 4);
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

.archive-table {
  padding: 0 16px 12px;
  box-sizing: border-box;
}

.data-tabs :deep(.n-data-table),
.data-tabs :deep(.n-data-table-base-table),
.data-tabs :deep(.n-data-table-table) {
  background: transparent !important;
}

.data-tabs :deep(.n-data-table-th) {
  border-bottom: 1px solid var(--table-divider) !important;
  background-color: var(--tray-bg) !important;
  color: var(--text-secondary) !important;
}

.data-tabs :deep(.n-data-table-td) {
  border-bottom: 1px solid var(--table-divider) !important;
  background: transparent !important;
  transition: background-color var(--dur-fast) var(--ease-out);
}

.data-tabs :deep(.n-data-table-tr:hover .n-data-table-td) {
  background-color: var(--surface-subtle) !important;
}

.data-tabs :deep(.n-data-table-tr:last-child .n-data-table-td) {
  border-bottom-color: transparent !important;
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

.empty-placeholder {
  height: 100%;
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
