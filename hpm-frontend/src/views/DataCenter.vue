<template>
  <div class="data-center-container" :class="isDarkMode ? 'dark-mode' : 'light-mode'">
<!-- ================= 模块 1: 左侧任务档案列表与分类过滤 (Sidebar) ================= -->
    <div class="sidebar">
      <div class="sider-header">
        <div class="archive-title-row">
          <n-h3 class="archive-title">
            <n-icon color="#3b82f6"><Database /></n-icon> 任务归档
          </n-h3>
          <n-button quaternary circle size="small" @click="fetchTasks">
            <n-icon><RefreshCw /></n-icon>
          </n-button>
        </div>
        <n-radio-group v-model:value="taskFilter" size="small" class="task-filter">
          <n-radio-button value="all">全部</n-radio-button>
          <n-radio-button value="opt">联合优化</n-radio-button>
          <n-radio-button value="sweep">网格扫参</n-radio-button>
          <n-radio-button value="nn">在线微调</n-radio-button>
        </n-radio-group>
      </div>

      <n-scrollbar class="task-scrollbar">
        <n-list hoverable clickable class="task-list">
          <n-list-item
            v-for="task in filteredTasks"
            :key="task.id"
            :class="{ 'active-task': selectedTaskId === task.id }"
            @click="selectTask(task)"
          >
            <n-thing class="task-thing" :title="task.name" :description="task.id">
              <div class="task-meta">
                <n-text depth="3" style="font-size: 13px">{{
                  formatDate(task.created_at)
                }}</n-text>
              </div>
              <div class="task-actions">
                <n-tag :type="getStatusType(task.status)" size="tiny" :bordered="false">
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
            </n-thing>
          </n-list-item>
        </n-list>
      </n-scrollbar>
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
                  ghost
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
                <div class="best-metrics">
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
        <n-tabs
          v-model:value="activeMainTab"
          type="card"
          animated
          @update:value="handleMainTabChange"
          class="data-tabs"
        >
          <n-tab-pane v-if="!isLogArchive" name="data" tab="详细数据列表" display-directive="show">
            <n-data-table
              :columns="columns"
              :data="individualData"
              :pagination="pagination"
              :bordered="false"
              style="padding: 0 16px 16px; box-sizing: border-box"
            />
          </n-tab-pane>
          <n-tab-pane v-if="!isLogArchive" name="config" tab="原始配置快照 (JSON)">
            <div class="json-code">
              <pre>{{ JSON.stringify(selectedTask.config_json, null, 2) }}</pre>
            </div>
          </n-tab-pane>
          <n-tab-pane v-if="isNnTask" name="monitor" tab="神经网络微调监控" display-directive="show">
            <div ref="nnLogChartRef" style="height: 400px; width: 100%; padding: 16px; box-sizing: border-box;"></div>
          </n-tab-pane>
        </n-tabs>
<!-- ================= 模块 4: 个体物理波形深度审查抽屉 (Waveform Drawer) ================= -->
        <n-drawer
          v-model:show="showWaveformModal"
          :width="720"
          placement="right"
          class="cyber-drawer"
        >
          <n-drawer-content closable>
            <template #header>
              <div style="display: flex; align-items: center; gap: 12px">
                <n-icon size="24" color="#22a87a"><Activity /></n-icon>
                <span
                  >个体 #{{ currentViewingInd?.ind_index }} 深度仿真档案</span
                >
              </div>
            </template>

            <n-card
              size="small"
              title="优化案例结构参数 (Params)"
              style="margin-bottom: 16px"
            >
              <div style="display: flex; flex-wrap: wrap; gap: 8px">
                <n-tag
                  v-for="(v, k) in currentViewingInd?.params_json"
                  :key="k"
                  type="info"
                  bordered="false"
                >
                  {{ k }}:
                  <span style="font-weight: bold; margin-left: 4px">{{
                    v
                  }}</span>
                </n-tag>
              </div>
            </n-card>

            <n-card size="small" title="时频域联合分析">
              <n-tabs
                v-if="Object.keys(fetchedWaves).length > 0"
                v-model:value="activeWaveTab"
                type="segment"
                animated
                @update:value="renderSelectedWave"
              >
                <n-tab-pane
                  v-for="key in Object.keys(fetchedWaves)"
                  :key="key"
                  :name="key"
                  :tab="key"
                ></n-tab-pane>
              </n-tabs>

              <div
                v-else
                style="padding: 40px; text-align: center; color: gray"
              >
                该个体未记录任何波形数据
              </div>

              <div
                ref="waveformChartRef"
                style="height: 400px; width: 100%; margin-top: 16px"
                v-show="Object.keys(fetchedWaves).length > 0"
              ></div>
            </n-card>

            <template #footer>
              <n-text depth="3" style="font-size: 13px"
                >数据库 ID: {{ currentViewingInd?.id }} | 提取自 waveforms
                表</n-text
              >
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
  </div>
</template>

<script setup>
import { NIcon, useMessage, NButton, NTag } from "naive-ui";
import { ref, onMounted, reactive, h, nextTick, onUnmounted, computed, inject } from "vue";
import {
  Database,
  RefreshCw,
  Download,
  Trash2,
  Activity,
  RotateCcw,
} from "lucide-vue-next";
import axios from "axios";
import * as echarts from "echarts";
import { CHART_THEME } from "../chartTheme";
import { formatScore } from "../format";

const message = useMessage();
const isDarkMode = inject("globalTheme", ref(true));
const API_BASE = "/api";
const tooltipFrostedGlass = {
  backgroundColor: "rgba(27, 30, 40, 0.94)",
  borderColor: "rgba(236, 238, 242, 0.14)",
  borderWidth: 1,
  textStyle: { color: "#eceef2", fontSize: 13 },
  extraCssText:
    "box-shadow: 0 12px 28px rgba(0, 0, 0, 0.28); border-radius: 10px;",
};
const pagination = ref({ pageSize: 15 });
const tasks = ref([]);
const taskFilter = ref("all");
const selectedTaskId = ref(null);
const selectedTask = ref(null);
let taskRequest;
let waveformRequest;
let taskListRequest;
const individualData = ref([]);
const selectedTaskStats = reactive({
  totalGens: 0,
  topScore: 0,
  bestMetrics: {}, //替代以前写死的 topEff 等
  totalInds: 0,
  storage: 0,
});

const showWaveformModal = ref(false);
const waveformChartRef = ref(null);
const currentViewingInd = ref(null);
let waveformChart = null;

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

        const gens = res.data.map(d => `G${d.gen_index}`);
        const losses = res.data.map(d => d.loss);
        const errors = res.data.map(d => d.error);

        nnLogChart.setOption({
          tooltip: { trigger: 'axis', ...tooltipFrostedGlass },
          legend: { data: ['反向传播 Loss', '预测误差 (vs CST)'], textStyle: { color: '#e2e8f0' } },
          grid: { left: '5%', right: '5%', bottom: '10%', top: '15%', containLabel: true },
          xAxis: { type: 'category', data: gens, axisLabel: { color: '#e2e8f0' } },
          yAxis: [
            { type: 'value', name: 'Loss', position: 'left', splitLine: { lineStyle: { color: 'rgba(255,255,255,0.1)' } }, axisLabel: { color: '#f59e0b' }, nameTextStyle: { color: '#f59e0b' } },
            { type: 'value', name: 'Error', position: 'right', splitLine: { show: false }, axisLabel: { color: '#ef4444' }, nameTextStyle: { color: '#ef4444' } }
          ],
          series: [
            { name: '反向传播 Loss', type: 'line', smooth: true, itemStyle: { color: '#f59e0b' }, lineStyle: { width: 3 }, areaStyle: { color: 'rgba(245, 158, 11, 0.1)' }, data: losses },
            { name: '预测误差 (vs CST)', type: 'line', smooth: true, yAxisIndex: 1, itemStyle: { color: '#ef4444' }, lineStyle: { width: 3 }, data: errors }
          ]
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
  showWaveformModal.value = false;
  currentViewingInd.value = row;
  fetchedWaves.value = {};
  activeWaveTab.value = "";
  try {
    message.loading("正在解析物理波形序列...", { duration: 800 });
    const res = await axios.get(
      `${API_BASE}/individuals/${row.id}/waveform`, { signal },
    );

    if (!signal.aborted && res.data.status === "success") {
      fetchedWaves.value = res.data.waveforms || {}; // 收纳后端全量动态波形字典
      const availableKeys = Object.keys(fetchedWaves.value);
      if (availableKeys.length > 0) activeWaveTab.value = availableKeys[0];

      showWaveformModal.value = true;

      nextTick(() => {
        if (!signal.aborted && waveformChartRef.value) {
          if (waveformChart != null) waveformChart.dispose();
          waveformChart = echarts.init(waveformChartRef.value, CHART_THEME);
          if (availableKeys.length > 0) renderSelectedWave(activeWaveTab.value);
        }
      });
    }
  } catch (e) {
    if (!signal.aborted) message.error("波形库调取失败 (可能未起振或提取异常)");
  }
};

const renderSelectedWave = (type) => {
  if (!waveformChart || !fetchedWaves.value[type]) return;

  const data = fetchedWaves.value[type];
  let timeData = [];
  let valueData = [];

  // 泛化解析 {x: [...], y: [...]}
  if (data && data.x && data.y && Array.isArray(data.x)) {
    timeData = data.x;
    valueData = data.y;
  }

  const isFreq =
    type.toLowerCase().includes("freq") || type.toLowerCase().includes("fft");
  const xName = isFreq ? "Frequency (GHz)" : "Time (ns)";
  const yName = isFreq ? "幅度 (Amplitude)" : type;

  waveformChart.clear();
  waveformChart.setOption(
    {
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        ...tooltipFrostedGlass,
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
        data: timeData,
      },
      yAxis: {
        type: "value",
        name: yName,
        splitLine: { lineStyle: { type: "dashed", color: "#333" } },
        scale: true,
      },
      series: [
        {
          type: "line",
          data: valueData,
          smooth: true,
          showSymbol: false,
          lineStyle: { width: 3, color: "#22a87a" },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: "#22a87a60" },
              { offset: 1, color: "#22a87a00" },
            ]),
          },
        },
      ],
    },
    true,
  );
};

const resumeTask = async (task) => {
  try {
    message.loading(`正在恢复 [${task.name}]...`);
    const res = await axios.post(`${API_BASE}/resume_optimization/${task.id}`);
    if (res.data.status === "success") {
      message.success(res.data.message || `[${task.name}] 已恢复运行`);
      fetchTasks(); // 刷新列表，状态会变成 running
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
    if (selectedTaskId.value) {
      const latest = tasks.value.find(task => task.id === selectedTaskId.value);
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
    totalGens: 0, topScore: null, bestMetrics: {}, totalInds: 0, storage: 0,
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
          const safeId = String(row.id || '--');
          const displayId = safeId.length > 8 ? safeId.substring(0, 8) : safeId;
          
          return h(
            NTag,
            { size: "small", type: "default", bordered: false, class: "archive-id-tag" },
            { default: () => displayId }
          );
        }
      },
      {
        title: "优化参数 (Params)",
        key: "params_json",
        width: 220,
        render(row) {
          if (!row.params_json)
            return h("span", { style: "color: gray" }, "--");
          const cfgParams = selectedTask.value?.config_json?.paramsList;
          const optNames = cfgParams
            ? new Set(cfgParams.filter(p => isSweepTask.value ? p.isSweep : p.opt).map(p => p.name))
            : null;
          const entries = optNames
            ? Object.entries(row.params_json).filter(([k]) => optNames.has(k))
            : Object.entries(row.params_json);
          if (entries.length === 0)
            return h("span", { style: "color: gray" }, "--");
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
        render: (row) => row.score == null ? "--" : formatScore(row.score),
        sorter: (row1, row2) => (row1.score ?? -1e12) - (row2.score ?? -1e12),
      },
    ];

    let dynamicCols = [];
    if (inds.length > 0) {
      const metricKeys = new Set(inds.flatMap((i) => Object.keys(i.metrics_json || {})));
      const displayKeys = [...metricKeys].filter(
        (k) => k !== "_bo" && !k.includes('_fluc') && !k.includes('_side_ratio')
      );
      if (metricKeys.has("_bo")) {
        const statusLabels = { feasible: "达标", infeasible: "未达标", unavailable: "指标缺失",
          solve_error: "求解失败", interrupted: "中断" };
        baseCols.push({
          title: "仿真状态", key: "bo_status", width: 145,
          render: (row) => {
            const bo = row.metrics_json?._bo;
            return bo ? `${bo.label} · ${statusLabels[bo.status]}` : "--";
          },
        });
      }
      dynamicCols = displayKeys.map((k) => ({
        title: k,
        key: `metrics_json.${k}`,
        width: 86,
        render: (row) => {
          const val = row.metrics_json?.[k];
          return val !== undefined
            ? val > 1000
              ? Number(val).toExponential(2)
              : Number(val).toFixed(2)
            : "--";
        },
        sorter: (a, b) =>
          (a.metrics_json?.[k] || 0) - (b.metrics_json?.[k] || 0),
      }));

      // 提取最佳分数和最佳指标
      const bestInd = inds.filter((i) => i.score != null).reduce((prev, current) =>
        !prev || current.score > prev.score ? current : prev, null,
      );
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
      width: 80,
      fixed: "right",
      render(row) {
        return h(
          NButton,
          {
            size: "small",
            type: "primary",
            secondary: true,
            disabled: row.has_waveform === false,
            onClick: () => fetchAndShowWaveform(row),
          },
          { default: () => "看波形" },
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
  window.open(`${API_BASE}/tasks/${id}/export`);
};

const getStatusType = (s) =>
  s === "completed" ? "success" : s === "error" ? "error" : "info";
const formatDate = (d) => d ? new Date(d).toLocaleString() : "—";

onMounted(() => {
  fetchTasks();
});
</script>

<style scoped>
/* ==========================================================================
   DataCenter — Unified Borderless Elevated Card Layout (Tokens-Driven)
   ========================================================================== */
.data-center-container {
  display: flex;
  gap: var(--gap-card);
  height: calc(100vh - var(--app-header-height));
  /* 这一页是宽表格页，左右留白比首页窄，主区才放得下详情表格 */
  padding: var(--pad-page-y) 24px;
  box-sizing: border-box;
  overflow: hidden;
  background-color: var(--bg-page);
  color: var(--text-primary);
}

.sidebar {
  flex: 0 0 340px;
  min-width: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-sizing: border-box;
  border: none;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  box-shadow: var(--shadow-card);
}

.sider-header {
  display: grid;
  gap: 14px;
  padding: 22px 24px 18px;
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

.task-filter {
  display: flex !important;
  width: 100%;
  min-width: 0;
}

:deep(.task-filter .n-radio-button) {
  flex: 1 1 0 !important;
  min-width: 0 !important;
  text-align: center;
}

:deep(.task-filter .n-radio-button__label) {
  display: block;
  min-width: 0;
  padding: 0 6px !important;
  overflow: hidden;
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-scrollbar {
  flex: 1;
  min-height: 0;
}

.task-list {
  padding: 10px;
  background: transparent;
}

.task-list :deep(.n-list-item) {
  min-width: 0;
  margin-bottom: 6px;
  padding: 12px 14px !important;
  overflow: hidden;
  border: none !important;
  border-radius: var(--radius-control) !important;
  transition: background-color var(--dur-fast) var(--ease-out);
}

.task-list :deep(.n-list-item:hover) {
  background-color: var(--surface-subtle) !important;
}

.task-list :deep(.n-list-item__main),
.task-list :deep(.n-thing-header-wrapper),
.task-list :deep(.n-thing),
.task-list :deep(.n-thing-main),
.task-list :deep(.n-thing-main__content) {
  min-width: 0;
}

.task-list :deep(.n-thing-header__title),
.task-list :deep(.n-thing-main__description) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-meta {
  margin-top: 6px;
}

.task-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
}

.active-task {
  background-color: var(--accent-primary-soft) !important;
  border-radius: var(--radius-control) !important;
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

.text-neon-orange {
  color: var(--accent-amber);
  font-variant-numeric: tabular-nums;
}

.text-neon-blue {
  color: var(--accent-primary);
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
  max-height: 46px;
  margin-top: 6px;
  overflow-y: auto;
  font-family: var(--font-mono);
}

.metric-chip {
  max-width: 100%;
  overflow: hidden;
  font-size: 13px;
  line-height: 1.35;
  text-align: center;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.data-tabs {
  overflow: hidden;
  border: none;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  box-shadow: var(--shadow-card);
}

.detail-container :deep(.n-tabs-pane-wrapper) {
  overflow: visible !important;
}

.detail-container :deep(.n-tab-pane) {
  padding-bottom: 12px;
}

.data-tabs :deep(.n-tabs-nav) {
  padding: 12px 16px 10px;
  background: transparent;
}

/* 选中的标签页沿用全站样式的黑底白字，这里不再改底色，否则会变成浅底白字 */
.data-tabs :deep(.n-tabs-tab) {
  border-radius: var(--radius-chip) !important;
  background: transparent !important;
  border: none !important;
}

.data-tabs :deep(.n-tabs-tab--active) {
  background-color: var(--pill-active-bg) !important;
  font-weight: 600;
}

.data-tabs :deep(.n-data-table),
.data-tabs :deep(.n-data-table-base-table),
.data-tabs :deep(.n-data-table-table) {
  background: transparent !important;
}

.data-tabs :deep(.n-data-table-th) {
  border-bottom: 1px solid var(--table-divider) !important;
  background-color: var(--surface-subtle) !important;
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
  background-color: var(--surface-subtle);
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

.json-code {
  padding: 16px 20px;
  border-radius: 0 0 var(--radius-card-lg) var(--radius-card-lg);
  background-color: var(--surface-code);
  font-family: var(--font-mono);
  font-size: 13px;
  color: var(--text-primary);
  overflow-x: auto;
}

.empty-placeholder {
  height: 100%;
  min-height: 320px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  box-shadow: var(--shadow-card);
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
  /* 抽屉和页面用同一块底面 */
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
  border: none !important;
  border-radius: var(--radius-card) !important;
  box-shadow: var(--shadow-card) !important;
}
</style>
