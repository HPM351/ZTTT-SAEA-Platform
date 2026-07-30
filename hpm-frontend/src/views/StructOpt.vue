<template>
  <div class="struct-page" :class="isDarkMode ? 'theme-dark' : 'theme-light'">
    <header class="hero-bar">
      <div class="hero-title">
        <div class="eyebrow">STRUCTURE OPTIMIZATION BOARD</div>
        <div class="title-row">
          <h1>结构优化看板</h1>
          <n-tag :type="isRunning ? 'success' : 'default'" round :bordered="false" size="large">
            {{ isRunning ? "模拟运行中" : "前端演示模式" }}
          </n-tag>
        </div>
        <p>面向全腔提取相对论磁控管的几何参数预览、优化过程监控与结果看板。</p>
      </div>
      <div class="hero-actions">
        <n-button secondary round @click="resetDemo">
          <template #icon><n-icon><RotateCcw /></n-icon></template>
          重置视图
        </n-button>
        <n-button type="primary" round size="large" @click="isRunning ? stopDemo() : startDemo()">
          <template #icon>
            <n-icon><component :is="isRunning ? Square : Play" /></n-icon>
          </template>
          {{ isRunning ? "停止演示" : "开始演示" }}
        </n-button>
      </div>
    </header>

    <div class="board-layout">
      <aside class="control-column">
        <n-card class="panel-card project-card" size="small">
          <template #header>
            <div class="card-heading">
              <n-icon :size="17"><FolderOpen /></n-icon>
              <span>项目与任务</span>
            </div>
          </template>
          <n-form label-placement="top" :show-feedback="false">
            <n-form-item label="快速回顾">
              <n-select
                v-model:value="config.selectedHistoryTask"
                :options="historyTaskOptions"
                placeholder="选择一组演示任务"
                @update:value="loadMockTask"
              />
            </n-form-item>
            <n-form-item label="CST 项目路径">
              <n-input v-model:value="config.cstPath" placeholder="仅用于展示，不请求后端" />
            </n-form-item>
            <n-form-item label="任务名称">
              <n-input v-model:value="config.taskName" placeholder="例如 FullCavity_Struct_Demo" />
            </n-form-item>
            <div class="mini-actions">
              <n-button secondary size="small" @click="saveConfigLocal">
                <template #icon><n-icon><Save /></n-icon></template>
                保存到页面状态
              </n-button>
              <n-button secondary size="small" @click="fillDemoParams">
                <template #icon><n-icon><Wand2 /></n-icon></template>
                填入演示参数
              </n-button>
            </div>
          </n-form>
        </n-card>

        <n-card class="panel-card" size="small">
          <template #header>
            <div class="card-heading">
              <n-icon :size="17"><SlidersHorizontal /></n-icon>
              <span>几何参数</span>
            </div>
          </template>
          <div class="slider-field">
            <div class="field-label">
              <span>矩形宽度 W</span>
              <b>{{ geomParams.W.toFixed(1) }} mm</b>
            </div>
            <n-slider v-model:value="geomParams.W" :min="10" :max="80" :step="0.1" />
          </div>
          <div class="slider-field">
            <div class="field-label">
              <span>矩形高度 H</span>
              <b>{{ geomParams.H.toFixed(1) }} mm</b>
            </div>
            <n-slider v-model:value="geomParams.H" :min="8" :max="60" :step="0.1" />
          </div>
          <div class="slider-field">
            <div class="field-label">
              <span>正弦振幅 A</span>
              <b>{{ geomParams.A.toFixed(2) }} mm</b>
            </div>
            <n-slider v-model:value="geomParams.A" :min="0.1" :max="12" :step="0.05" />
          </div>
          <div class="slider-field">
            <div class="field-label">
              <span>周期数</span>
              <b>{{ geomParams.periods.toFixed(1) }}</b>
            </div>
            <n-slider v-model:value="geomParams.periods" :min="0.5" :max="8" :step="0.1" />
          </div>
          <div class="param-grid">
            <n-form-item label="采样点数 N">
              <n-input-number v-model:value="geomParams.N" :min="40" :max="400" :step="10" />
            </n-form-item>
            <n-form-item label="预览模式">
              <n-select
                v-model:value="geomParams.previewMode"
                :options="[
                  { label: '上下对称', value: 'symmetric' },
                  { label: '单边上壁', value: 'top' },
                  { label: '单边下壁', value: 'bottom' },
                ]"
              />
            </n-form-item>
          </div>
        </n-card>

        <n-card class="panel-card" size="small">
          <template #header>
            <div class="card-heading">
              <n-icon :size="17"><Target /></n-icon>
              <span>优化目标</span>
            </div>
          </template>
          <div class="target-card-grid">
            <button
              v-for="(target, index) in config.targetsList"
              :key="target.id"
              type="button"
              class="target-summary-card"
              :class="`mode-${target.mode}`"
              :aria-label="`编辑优化目标：${target.name}`"
              @click="openTargetEditor(target)"
            >
              <div class="target-card-top">
                <span class="target-index">{{ String(index + 1).padStart(2, "0") }}</span>
                <n-tag
                  size="tiny"
                  :type="getTargetModeMeta(target.mode).tagType"
                  round
                  :bordered="false"
                >
                  {{ getTargetModeMeta(target.mode).label }}
                </n-tag>
              </div>
              <div class="target-card-name">{{ target.name }}</div>
              <div class="target-card-value">{{ getTargetReferenceText(target) }}</div>
              <div class="target-card-meta">
                <span>权重 {{ target.weight }}</span>
                <span>{{ getExtractMethodLabel(target.extractMethod) }}</span>
              </div>
              <div class="target-card-edit">
                <n-icon :size="13"><Pencil /></n-icon>
                查看配置
              </div>
            </button>

            <button type="button" class="target-summary-card add-target-card" @click="addTarget">
              <span class="add-target-icon">
                <n-icon :size="20"><Plus /></n-icon>
              </span>
              <b>新增优化目标</b>
              <small>创建新的评价指标</small>
            </button>
          </div>
        </n-card>

        <n-card class="panel-card" size="small">
          <template #header>
            <div class="card-heading">
              <n-icon :size="17"><Settings2 /></n-icon>
              <span>算法演示参数</span>
            </div>
          </template>
          <div class="param-grid">
            <n-form-item label="种群规模">
              <n-input-number v-model:value="config.algo.nPop" :min="4" :max="80" />
            </n-form-item>
            <n-form-item label="迭代代数">
              <n-input-number v-model:value="config.algo.nGen" :min="5" :max="100" />
            </n-form-item>
          </div>
          <div class="slider-field compact">
            <div class="field-label">
              <span>交叉率 Pc</span>
              <b>{{ config.algo.ga.pc.toFixed(2) }}</b>
            </div>
            <n-slider v-model:value="config.algo.ga.pc" :min="0.1" :max="1" :step="0.01" />
          </div>
          <div class="slider-field compact">
            <div class="field-label">
              <span>变异率 Pm</span>
              <b>{{ config.algo.ga.pm.toFixed(2) }}</b>
            </div>
            <n-slider v-model:value="config.algo.ga.pm" :min="0.01" :max="0.5" :step="0.01" />
          </div>
        </n-card>
      </aside>

      <main class="dashboard-column">
        <section class="kpi-grid">
          <div class="kpi-card accent-cyan">
            <span class="kpi-label">Best Score</span>
            <b>{{ bestScore }}</b>
            <span class="kpi-sub">当前演示最优综合分</span>
          </div>
          <div class="kpi-card accent-green">
            <span class="kpi-label">Generation</span>
            <b>{{ currentGen }} / {{ config.algo.nGen }}</b>
            <span class="kpi-sub">前端模拟迭代进度</span>
          </div>
          <div class="kpi-card accent-violet">
            <span class="kpi-label">Progress</span>
            <b>{{ progressPct }}%</b>
            <n-progress type="line" :percentage="progressPct" :show-indicator="false" :height="8" border-radius="8px" />
          </div>
          <div class="kpi-card accent-orange">
            <span class="kpi-label">Elapsed</span>
            <b>{{ formatElapsed(elapsedSec) }}</b>
            <span class="kpi-sub">演示运行时间</span>
          </div>
        </section>

        <section class="metric-strip">
          <div v-for="item in metricCards" :key="item.name" class="metric-pill">
            <span>{{ item.name }}</span>
            <b>{{ item.value }}</b>
          </div>
        </section>

        <section class="visual-grid">
          <n-card class="board-card geometry-board" size="small">
            <template #header>
              <div class="board-heading">
                <div>
                  <span>几何预览</span>
                  <small>本地生成，不调用后端</small>
                </div>
                <n-button secondary size="small" @click="generateGeometry">
                  <template #icon><n-icon><RefreshCw /></n-icon></template>
                  重新生成
                </n-button>
              </div>
            </template>
            <div ref="geoChartRef" class="chart geometry-chart"></div>
            <div class="geometry-readout">
              <span>W {{ geomParams.W.toFixed(1) }} mm</span>
              <span>H {{ geomParams.H.toFixed(1) }} mm</span>
              <span>A {{ geomParams.A.toFixed(2) }} mm</span>
              <span>{{ geomParams.periods.toFixed(1) }} periods</span>
            </div>
          </n-card>

          <n-card class="board-card trend-board" size="small">
            <template #header>
              <div class="board-heading">
                <div>
                  <span>收敛趋势</span>
                  <small>多目标最优值随代数变化</small>
                </div>
                <n-tag size="small" round :bordered="false" type="info">GA Demo</n-tag>
              </div>
            </template>
            <div ref="trendChartRef" class="chart trend-chart"></div>
          </n-card>
        </section>

        <section class="lower-grid">
          <n-card class="board-card wave-board" size="small">
            <template #header>
              <div class="board-heading">
                <div>
                  <span>波形观察台</span>
                  <small>功率 / 效率 / 频谱演示曲线</small>
                </div>
                <n-radio-group v-model:value="activeWaveTab" size="small">
                  <n-radio-button v-for="tab in waveTabs" :key="tab" :value="tab">{{ tab }}</n-radio-button>
                </n-radio-group>
              </div>
            </template>
            <div ref="waveChartRef" class="chart wave-chart"></div>
          </n-card>

          <n-card class="board-card log-board" size="small">
            <template #header>
              <div class="board-heading">
                <div>
                  <span>运行日志</span>
                  <small>前端模拟事件流</small>
                </div>
                <n-button quaternary size="small" @click="logs = []">清空</n-button>
              </div>
            </template>
            <div ref="logRef" class="log-window">
              <div v-for="(log, index) in logs" :key="index" class="log-line">
                <span class="log-index">{{ String(index + 1).padStart(3, "0") }}</span>
                <span v-html="log"></span>
              </div>
              <div v-if="!logs.length" class="empty-log">暂无日志。点击“开始演示”查看模拟优化过程。</div>
            </div>
          </n-card>
        </section>
      </main>
    </div>

    <n-modal v-model:show="targetEditor.visible" :mask-closable="false" transform-origin="center">
      <div class="target-editor-shell" :class="isDarkMode ? 'theme-dark' : 'theme-light'">
        <div class="target-editor-header">
          <div class="target-editor-heading">
            <span class="target-editor-icon">
              <n-icon :size="22"><Target /></n-icon>
            </span>
            <div>
              <small>TARGET CONFIGURATION</small>
              <h2>{{ targetEditor.isNew ? "新增优化目标" : `编辑 · ${targetEditor.draft.name}` }}</h2>
            </div>
          </div>
          <n-button quaternary circle aria-label="关闭目标编辑" @click="closeTargetEditor">
            <template #icon><n-icon><X /></n-icon></template>
          </n-button>
        </div>

        <div class="target-editor-body">
          <div class="editor-intro">
            <div>
              <b>目标定义</b>
              <span>完成详细配置后，看板仅保留关键摘要，减少主界面的信息负担。</span>
            </div>
            <n-tag round :bordered="false" type="info">前端规划预览</n-tag>
          </div>

          <n-form label-placement="top" :show-feedback="false">
            <section class="editor-section">
              <div class="editor-section-heading">
                <span>01</span>
                <div>
                  <b>基础信息</b>
                  <small>定义指标名称、数据来源及结果单位</small>
                </div>
              </div>
              <div class="editor-grid">
                <n-form-item label="目标名称">
                  <n-input v-model:value="targetEditor.draft.name" placeholder="例如：输出效率" />
                </n-form-item>
                <n-form-item label="结果单位">
                  <n-input v-model:value="targetEditor.draft.unit" placeholder="例如：%、MW、GHz" />
                </n-form-item>
                <n-form-item class="span-2" label="CST 结果树路径">
                  <n-input
                    v-model:value="targetEditor.draft.path"
                    placeholder="例如：Tables\\1D Results\\EFF"
                  />
                </n-form-item>
                <n-form-item label="数据提取方式">
                  <n-select
                    v-model:value="targetEditor.draft.extractMethod"
                    :options="extractMethodOptions"
                  />
                </n-form-item>
                <n-form-item label="优化方向">
                  <n-select v-model:value="targetEditor.draft.mode" :options="targetModeOptions" />
                </n-form-item>
              </div>
            </section>

            <section class="editor-section">
              <div class="editor-section-heading">
                <span>02</span>
                <div>
                  <b>评分参数</b>
                  <small>设置目标在综合评分中的尺度和重要程度</small>
                </div>
              </div>
              <div class="editor-grid">
                <n-form-item label="目标权重">
                  <n-input-number
                    v-model:value="targetEditor.draft.weight"
                    :min="0.1"
                    :step="0.5"
                    placeholder="1.0"
                  />
                </n-form-item>
                <n-form-item label="参考尺度">
                  <n-input-number
                    v-model:value="targetEditor.draft.reference_scale"
                    :min="0"
                    :step="1"
                    placeholder="100"
                  />
                </n-form-item>
                <template v-if="targetEditor.draft.mode === 'target'">
                  <n-form-item label="目标值">
                    <n-input-number v-model:value="targetEditor.draft.target_val" :step="0.01" />
                  </n-form-item>
                  <n-form-item label="允许容差">
                    <n-input-number
                      v-model:value="targetEditor.draft.tolerance"
                      :min="0"
                      :step="0.01"
                    />
                  </n-form-item>
                </template>
              </div>
            </section>
          </n-form>
        </div>

        <div class="target-editor-footer">
          <div>
            <n-popconfirm
              v-if="!targetEditor.isNew"
              positive-text="确认移除"
              negative-text="取消"
              @positive-click="removeCurrentTarget"
            >
              <template #trigger>
                <n-button quaternary type="error">
                  <template #icon><n-icon><Trash2 /></n-icon></template>
                  移除目标
                </n-button>
              </template>
              从当前优化方案中移除“{{ targetEditor.draft.name }}”？
            </n-popconfirm>
          </div>
          <div class="target-editor-actions">
            <n-button secondary @click="closeTargetEditor">取消</n-button>
            <n-button type="primary" @click="saveTargetEditor">
              <template #icon><n-icon><Save /></n-icon></template>
              保存并返回
            </n-button>
          </div>
        </div>
      </div>
    </n-modal>
  </div>
</template>

<script setup>
import { computed, inject, nextTick, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { useMessage } from "naive-ui";
import * as echarts from "echarts";
import {
  FolderOpen,
  LineChart,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Settings2,
  SlidersHorizontal,
  Square,
  Target,
  Trash2,
  Wand2,
  Waves,
  X,
} from "lucide-vue-next";

const isDarkMode = inject("globalTheme", ref(true));
const message = useMessage();

const generateId = () => Math.random().toString(36).slice(2, 10);

const geomParams = reactive({
  W: 34,
  H: 18,
  A: 2.8,
  periods: 2.5,
  N: 160,
  previewMode: "symmetric",
});

const config = reactive({
  cstPath: "F:\\cst files\\20260518\\C_260515\\C_260515.cst",
  taskName: "FullCavity_Struct_Demo",
  selectedHistoryTask: null,
  targetsList: [
    {
      id: generateId(),
      name: "效率",
      mode: "maximize",
      weight: 5,
      reference_scale: 100,
      extractMethod: "time_mean",
      path: "Tables\\1D Results\\EFF",
      unit: "%",
      target_val: 0,
      tolerance: 0,
    },
    {
      id: generateId(),
      name: "功率",
      mode: "maximize",
      weight: 3,
      reference_scale: 1200,
      extractMethod: "time_mean",
      path: "Tables\\1D Results\\Power",
      unit: "MW",
      target_val: 0,
      tolerance: 0,
    },
    {
      id: generateId(),
      name: "频率",
      mode: "target",
      weight: 2,
      reference_scale: 5.75,
      extractMethod: "freq_peak",
      path: "1D Results\\Frequency Spectrum",
      unit: "GHz",
      target_val: 5.75,
      tolerance: 0.02,
    },
  ],
  algo: {
    type: "SAEA-GA",
    nPop: 20,
    nGen: 30,
    ga: { pc: 0.72, pm: 0.12 },
  },
});

const historyTaskOptions = [
  { label: "C_Band 全腔提取基线 [1864.32]", value: "baseline" },
  { label: "叶片倒角快速验证 [1932.10]", value: "chamfer" },
  { label: "正弦矩形腔扫描 [2018.77]", value: "sine" },
];

const targetModeOptions = [
  { label: "最大化", value: "maximize" },
  { label: "最小化", value: "minimize" },
  { label: "逼近目标值", value: "target" },
];

const extractMethodOptions = [
  { label: "稳态区间均值", value: "time_mean" },
  { label: "频谱主峰", value: "freq_peak" },
  { label: "单值结果", value: "scalar" },
  { label: "带宽结果", value: "bandwidth" },
];

const targetModeMeta = {
  maximize: { label: "最大化", tagType: "success" },
  minimize: { label: "最小化", tagType: "warning" },
  target: { label: "目标值", tagType: "info" },
};

const createTargetDraft = (index = config.targetsList.length + 1) => ({
  id: null,
  name: `目标 ${index}`,
  mode: "maximize",
  weight: 1,
  reference_scale: 100,
  extractMethod: "time_mean",
  path: "",
  unit: "",
  target_val: 0,
  tolerance: 0.1,
});

const targetEditor = reactive({
  visible: false,
  isNew: true,
  originalId: null,
  draft: createTargetDraft(),
});

const isRunning = ref(false);
const currentGen = ref(0);
const progressPct = ref(0);
const elapsedSec = ref(0);
const bestScore = ref("--");
const bestMetrics = reactive({
  效率: "--",
  功率: "--",
  频率: "--",
});

const metricCards = computed(() => [
  { name: "效率", value: bestMetrics.效率 },
  { name: "功率", value: bestMetrics.功率 },
  { name: "频率", value: bestMetrics.频率 },
]);

const geoChartRef = ref(null);
const trendChartRef = ref(null);
const waveChartRef = ref(null);
const logRef = ref(null);
let geoChart = null;
let trendChart = null;
let waveChart = null;
let demoTimer = null;
let clockTimer = null;
let startedAt = 0;

const logs = ref([]);
const geometryPoints = ref([]);
const trendAxis = ref([]);
const trendSeries = reactive({ 效率: [], 功率: [], 频率: [] });
const waveTabs = ["功率", "效率", "频率"];
const activeWaveTab = ref("功率");
const waveData = reactive({
  功率: { x: [], y: [] },
  效率: { x: [], y: [] },
  频率: { x: [], y: [] },
});

const palette = computed(() => ({
  text: isDarkMode.value ? "rgba(255,255,255,0.72)" : "rgba(15,23,42,0.72)",
  grid: isDarkMode.value ? "rgba(255,255,255,0.08)" : "rgba(15,23,42,0.10)",
  cyan: "#22d3ee",
  green: "#3fe0a3",
  violet: "#a78bfa",
  orange: "#f59e0b",
  blue: "#60a5fa",
}));

const formatElapsed = (seconds) => {
  const min = Math.floor(seconds / 60);
  const sec = seconds % 60;
  return `${String(min).padStart(2, "0")}:${String(sec).padStart(2, "0")}`;
};

const pushLog = (html) => {
  logs.value.push(html);
  nextTick(() => {
    if (logRef.value) logRef.value.scrollTop = logRef.value.scrollHeight;
  });
};

const getTargetModeMeta = (mode) => targetModeMeta[mode] || targetModeMeta.maximize;

const getExtractMethodLabel = (method) => (
  extractMethodOptions.find((option) => option.value === method)?.label || "未设置提取方式"
);

const formatTargetNumber = (value) => {
  if (typeof value !== "number") return value || "--";
  return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)));
};

const getTargetReferenceText = (target) => {
  const unit = target.unit === "%" ? "%" : target.unit ? ` ${target.unit}` : "";
  if (target.mode === "target") {
    return `目标 ${formatTargetNumber(target.target_val)}${unit}`;
  }
  return `参考 ${formatTargetNumber(target.reference_scale)}${unit}`;
};

const addTarget = () => {
  targetEditor.isNew = true;
  targetEditor.originalId = null;
  targetEditor.draft = createTargetDraft();
  targetEditor.visible = true;
};

const openTargetEditor = (target) => {
  targetEditor.isNew = false;
  targetEditor.originalId = target.id;
  targetEditor.draft = { ...target };
  targetEditor.visible = true;
};

const closeTargetEditor = () => {
  targetEditor.visible = false;
};

const saveTargetEditor = () => {
  const normalizedName = targetEditor.draft.name.trim();
  if (!normalizedName) {
    message.warning("请填写目标名称");
    return;
  }

  const nextTarget = {
    ...targetEditor.draft,
    id: targetEditor.originalId || generateId(),
    name: normalizedName,
  };

  if (targetEditor.isNew) {
    config.targetsList.push(nextTarget);
  } else {
    const index = config.targetsList.findIndex((target) => target.id === targetEditor.originalId);
    if (index !== -1) Object.assign(config.targetsList[index], nextTarget);
  }

  targetEditor.visible = false;
  message.success(targetEditor.isNew ? "已添加优化目标" : "目标配置已更新");
};

const removeCurrentTarget = () => {
  const index = config.targetsList.findIndex((target) => target.id === targetEditor.originalId);
  if (index !== -1) config.targetsList.splice(index, 1);
  targetEditor.visible = false;
  message.info("已移除优化目标");
};

const fillDemoParams = () => {
  Object.assign(geomParams, { W: 36.4, H: 19.2, A: 3.15, periods: 3.0, N: 180, previewMode: "symmetric" });
  message.success("已填入一组演示几何参数");
};

const saveConfigLocal = () => {
  message.success("前端演示模式：配置已保留在当前页面状态");
};

const loadMockTask = (value) => {
  const map = {
    baseline: { name: "C_Band 全腔提取基线", score: "1864.32", eff: "52.0%", power: "860 MW", freq: "5.75 GHz" },
    chamfer: { name: "叶片倒角快速验证", score: "1932.10", eff: "56.4%", power: "935 MW", freq: "5.74 GHz" },
    sine: { name: "正弦矩形腔扫描", score: "2018.77", eff: "58.1%", power: "980 MW", freq: "5.76 GHz" },
  };
  const item = map[value];
  if (!item) return;
  config.taskName = item.name;
  bestScore.value = item.score;
  bestMetrics.效率 = item.eff;
  bestMetrics.功率 = item.power;
  bestMetrics.频率 = item.freq;
  pushLog(`<span style="color:${palette.value.blue}">[DEMO]</span> 已载入演示任务视图：${item.name}`);
};

const generateGeometry = () => {
  const { W, H, A, periods, N, previewMode } = geomParams;
  const top = [];
  const bottom = [];
  const center = [];
  for (let i = 0; i < N; i += 1) {
    const x = (W * i) / (N - 1);
    const phase = Math.sin(2 * Math.PI * periods * (x / W));
    const topY = H / 2 + (previewMode === "bottom" ? 0 : A * phase);
    const bottomY = -H / 2 - (previewMode === "top" ? 0 : A * phase);
    top.push([Number(x.toFixed(4)), Number(topY.toFixed(4))]);
    bottom.push([Number(x.toFixed(4)), Number(bottomY.toFixed(4))]);
    center.push([Number(x.toFixed(4)), Number(((topY + bottomY) / 2).toFixed(4))]);
  }
  geometryPoints.value = { top, bottom, center };
  nextTick(() => renderGeoChart());
};

const renderGeoChart = () => {
  if (!geoChartRef.value || !geometryPoints.value.top) return;
  if (!geoChart) geoChart = echarts.init(geoChartRef.value, isDarkMode.value ? "dark" : undefined);
  const p = palette.value;
  geoChart.setOption({
    backgroundColor: "transparent",
    animationDuration: 500,
    grid: { left: 52, right: 18, top: 28, bottom: 42 },
    tooltip: { trigger: "axis" },
    xAxis: {
      type: "value",
      name: "X / mm",
      axisLabel: { color: p.text },
      splitLine: { lineStyle: { color: p.grid } },
    },
    yAxis: {
      type: "value",
      name: "Y / mm",
      axisLabel: { color: p.text },
      splitLine: { lineStyle: { color: p.grid } },
    },
    series: [
      {
        name: "上壁",
        type: "line",
        data: geometryPoints.value.top,
        symbol: "none",
        smooth: true,
        lineStyle: { width: 3, color: p.cyan },
        areaStyle: { color: "rgba(34,211,238,0.12)" },
      },
      {
        name: "下壁",
        type: "line",
        data: geometryPoints.value.bottom,
        symbol: "none",
        smooth: true,
        lineStyle: { width: 3, color: p.violet },
        areaStyle: { color: "rgba(167,139,250,0.10)" },
      },
      {
        name: "中心线",
        type: "line",
        data: geometryPoints.value.center,
        symbol: "none",
        smooth: true,
        lineStyle: { width: 1.5, type: "dashed", color: p.orange },
      },
    ],
  }, { notMerge: true });
};

const renderTrendChart = () => {
  if (!trendChartRef.value) return;
  if (!trendChart) trendChart = echarts.init(trendChartRef.value, isDarkMode.value ? "dark" : undefined);
  const p = palette.value;
  const series = Object.keys(trendSeries).map((name, idx) => ({
    name,
    type: "line",
    smooth: true,
    symbol: "circle",
    symbolSize: 5,
    data: trendSeries[name],
    lineStyle: { width: 2.5, color: [p.green, p.cyan, p.orange][idx % 3] },
  }));
  trendChart.setOption({
    backgroundColor: "transparent",
    grid: { left: 54, right: 18, top: 30, bottom: 52 },
    tooltip: { trigger: "axis" },
    legend: { bottom: 0, textStyle: { color: p.text } },
    xAxis: { type: "category", name: "Gen", data: trendAxis.value, axisLabel: { color: p.text }, splitLine: { show: false } },
    yAxis: { type: "value", name: "Best Value", axisLabel: { color: p.text }, splitLine: { lineStyle: { color: p.grid } } },
    series,
  }, { notMerge: true });
};

const renderWaveChart = () => {
  if (!waveChartRef.value) return;
  if (!waveChart) waveChart = echarts.init(waveChartRef.value, isDarkMode.value ? "dark" : undefined);
  const p = palette.value;
  const wave = waveData[activeWaveTab.value];
  const data = wave.x.map((x, i) => [x, wave.y[i]]);
  waveChart.setOption({
    backgroundColor: "transparent",
    grid: { left: 56, right: 18, top: 30, bottom: 42 },
    tooltip: { trigger: "axis" },
    xAxis: { type: "value", name: activeWaveTab.value === "频率" ? "Frequency / GHz" : "Time / ns", axisLabel: { color: p.text }, splitLine: { lineStyle: { color: p.grid } } },
    yAxis: { type: "value", name: activeWaveTab.value, axisLabel: { color: p.text }, splitLine: { lineStyle: { color: p.grid } } },
    series: [{
      name: activeWaveTab.value,
      type: "line",
      data,
      symbol: "none",
      smooth: true,
      lineStyle: { width: 2.4, color: activeWaveTab.value === "功率" ? p.cyan : activeWaveTab.value === "效率" ? p.green : p.orange },
      areaStyle: { color: activeWaveTab.value === "功率" ? "rgba(34,211,238,0.12)" : activeWaveTab.value === "效率" ? "rgba(63,224,163,0.12)" : "rgba(245,158,11,0.12)" },
    }],
  }, { notMerge: true });
};

const disposeCharts = () => {
  geoChart?.dispose();
  trendChart?.dispose();
  waveChart?.dispose();
  geoChart = null;
  trendChart = null;
  waveChart = null;
};

const renderAllCharts = () => {
  renderGeoChart();
  renderTrendChart();
  renderWaveChart();
};

const seedWaveforms = () => {
  const xs = Array.from({ length: 220 }, (_, i) => Number((i * 0.12).toFixed(3)));
  waveData.功率.x = xs;
  waveData.功率.y = xs.map((x) => Number((820 + 90 * Math.sin(x / 2.8) + 22 * Math.sin(x * 1.7)).toFixed(2)));
  waveData.效率.x = xs;
  waveData.效率.y = xs.map((x) => Number((52 + 4.6 * Math.sin(x / 3.1) + 1.4 * Math.sin(x * 2.2)).toFixed(2)));
  const fx = Array.from({ length: 260 }, (_, i) => Number((5.45 + i * 0.0025).toFixed(4)));
  waveData.频率.x = fx;
  waveData.频率.y = fx.map((x) => Number((Math.exp(-Math.pow((x - 5.75) * 34, 2)) + 0.18 * Math.exp(-Math.pow((x - 5.92) * 42, 2))).toFixed(4)));
};

const seedStaticBoard = () => {
  seedWaveforms();
  trendAxis.value = Array.from({ length: 12 }, (_, i) => i + 1);
  trendSeries.效率 = [48.2, 49.1, 50.0, 50.8, 51.6, 52.4, 53.0, 53.8, 54.4, 55.1, 55.7, 56.2];
  trendSeries.功率 = [780, 805, 824, 846, 860, 881, 895, 910, 922, 936, 948, 955];
  trendSeries.频率 = [5.71, 5.72, 5.73, 5.73, 5.74, 5.74, 5.75, 5.75, 5.75, 5.76, 5.76, 5.76];
  bestScore.value = "1932.10";
  bestMetrics.效率 = "56.2%";
  bestMetrics.功率 = "955 MW";
  bestMetrics.频率 = "5.76 GHz";
  currentGen.value = 12;
  progressPct.value = Math.round((12 / config.algo.nGen) * 100);
};

const updateWaveForGen = (gen) => {
  const xs = waveData.功率.x;
  waveData.功率.y = xs.map((x) => Number((840 + gen * 6 + 88 * Math.sin(x / 2.8 + gen * 0.08) + 18 * Math.sin(x * 1.9)).toFixed(2)));
  waveData.效率.y = xs.map((x) => Number((52 + gen * 0.28 + 4.4 * Math.sin(x / 3.0 + gen * 0.06)).toFixed(2)));
  waveData.频率.y = waveData.频率.x.map((x) => Number((Math.exp(-Math.pow((x - (5.73 + gen * 0.002)) * 36, 2)) + 0.14 * Math.exp(-Math.pow((x - 5.91) * 44, 2))).toFixed(4)));
};

const startDemo = () => {
  if (demoTimer) clearInterval(demoTimer);
  if (clockTimer) clearInterval(clockTimer);

  isRunning.value = true;
  currentGen.value = 0;
  progressPct.value = 0;
  elapsedSec.value = 0;
  startedAt = Date.now();
  trendAxis.value = [];
  Object.keys(trendSeries).forEach((key) => { trendSeries[key] = []; });
  logs.value = [];
  pushLog(`<span style="color:${palette.value.green}">[START]</span> 前端演示任务已启动：${config.taskName}`);

  clockTimer = setInterval(() => {
    elapsedSec.value = Math.floor((Date.now() - startedAt) / 1000);
  }, 1000);

  demoTimer = setInterval(() => {
    currentGen.value += 1;
    const gen = currentGen.value;
    const eff = Math.min(62, 49 + gen * 0.42 + Math.sin(gen * 0.7) * 0.5);
    const power = Math.min(1180, 790 + gen * 13 + Math.sin(gen * 0.5) * 24);
    const freq = 5.71 + Math.min(0.06, gen * 0.0018);
    const score = Math.round((eff * 18 + power * 0.72 + (1 - Math.abs(5.75 - freq)) * 80) * 100) / 100;

    trendAxis.value.push(gen);
    trendSeries.效率.push(Number(eff.toFixed(2)));
    trendSeries.功率.push(Number(power.toFixed(2)));
    trendSeries.频率.push(Number(freq.toFixed(4)));
    updateWaveForGen(gen);

    bestScore.value = score.toFixed(2);
    bestMetrics.效率 = `${eff.toFixed(1)}%`;
    bestMetrics.功率 = `${Math.round(power)} MW`;
    bestMetrics.频率 = `${freq.toFixed(3)} GHz`;
    progressPct.value = Math.min(100, Math.round((gen / config.algo.nGen) * 100));

    if (gen === 1 || gen % 5 === 0 || gen === config.algo.nGen) {
      pushLog(`<span style="color:${palette.value.cyan}">[GEN ${String(gen).padStart(2, "0")}]</span> 当前最优：效率 ${eff.toFixed(1)}%，功率 ${Math.round(power)} MW，频率 ${freq.toFixed(3)} GHz`);
    }

    renderTrendChart();
    renderWaveChart();

    if (gen >= config.algo.nGen) {
      stopDemo(false);
      pushLog(`<span style="color:${palette.value.green}">[FINISH]</span> 演示运行完成，已生成一组模拟收敛曲线`);
      message.success("前端演示运行完成");
    }
  }, 520);
};

const stopDemo = (manual = true) => {
  if (demoTimer) clearInterval(demoTimer);
  if (clockTimer) clearInterval(clockTimer);
  demoTimer = null;
  clockTimer = null;
  isRunning.value = false;
  if (manual) {
    pushLog(`<span style="color:${palette.value.orange}">[STOP]</span> 用户停止了前端演示`);
    message.warning("演示已停止");
  }
};

const resetDemo = () => {
  stopDemo(false);
  logs.value = [];
  elapsedSec.value = 0;
  seedStaticBoard();
  generateGeometry();
  nextTick(() => renderAllCharts());
  message.info("看板已重置为演示初始状态");
};

const handleResize = () => {
  geoChart?.resize();
  trendChart?.resize();
  waveChart?.resize();
};

watch(geomParams, () => generateGeometry(), { deep: true });
watch(activeWaveTab, () => nextTick(() => renderWaveChart()));
watch(isDarkMode, () => {
  nextTick(() => {
    disposeCharts();
    renderAllCharts();
  });
});

onMounted(async () => {
  seedStaticBoard();
  generateGeometry();
  await nextTick();
  renderAllCharts();
  window.addEventListener("resize", handleResize);
  pushLog(`<span style="color:${palette.value.blue}">[BOARD]</span> 结构优化看板已进入前端演示模式`);
});

onUnmounted(() => {
  stopDemo(false);
  window.removeEventListener("resize", handleResize);
  disposeCharts();
});
</script>

<style scoped>
.struct-page {
  min-height: 100vh;
  padding: 26px 30px 30px;
  position: relative;
  isolation: isolate;
  overflow-x: clip;
  background: transparent;
  color: var(--n-text-color);
  box-sizing: border-box;
}

.struct-page.theme-light {
  background: var(--n-body-color);
}

.struct-page > * {
  position: relative;
  z-index: 1;
}

.hero-bar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 24px;
  padding: 22px 24px;
  margin-bottom: 20px;
  border: 1px solid rgba(148, 163, 184, 0.18);
  border-radius: 22px;
  background: rgba(255, 255, 255, 0.025);
  box-shadow: 0 22px 60px rgba(0, 0, 0, 0.22), inset 0 1px 0 rgba(255, 255, 255, 0.06);
  backdrop-filter: blur(18px);
}

.theme-light .hero-bar {
  background: linear-gradient(135deg, rgba(255, 255, 255, 0.86), rgba(248, 250, 252, 0.74));
  box-shadow: 0 18px 50px rgba(15, 23, 42, 0.10), inset 0 1px 0 rgba(255, 255, 255, 0.8);
}

.eyebrow {
  color: #22d3ee;
  font-size: 12px;
  letter-spacing: 2.6px;
  font-weight: 800;
  margin-bottom: 8px;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.title-row h1 {
  margin: 0;
  font-size: 34px;
  line-height: 1.1;
  letter-spacing: 0.5px;
}

.hero-title p {
  margin: 10px 0 0;
  color: var(--n-text-color-3);
  font-size: 14px;
}

.hero-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.board-layout {
  display: grid;
  grid-template-columns: 360px minmax(0, 1fr);
  gap: 20px;
  align-items: start;
}

.control-column {
  display: flex;
  flex-direction: column;
  gap: 14px;
  position: sticky;
  top: 18px;
}

.panel-card,
.board-card {
  border-radius: 18px;
  border: 1px solid rgba(148, 163, 184, 0.16) !important;
  background: rgba(255, 255, 255, 0.025) !important;
  box-shadow: 0 14px 40px rgba(0, 0, 0, 0.16), inset 0 1px 0 rgba(255, 255, 255, 0.04) !important;
  backdrop-filter: blur(14px);
}

.theme-light .panel-card,
.theme-light .board-card {
  background: rgba(255, 255, 255, 0.82) !important;
  box-shadow: 0 12px 34px rgba(15, 23, 42, 0.08), inset 0 1px 0 rgba(255, 255, 255, 0.85) !important;
}

.card-heading,
.board-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
}

.card-heading {
  justify-content: flex-start;
  font-weight: 700;
  letter-spacing: 0.3px;
}

.board-heading > div {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.board-heading span {
  font-weight: 750;
  font-size: 15px;
}

.board-heading small {
  color: var(--n-text-color-3);
  font-size: 12px;
}

.mini-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 6px;
}

.slider-field {
  padding: 10px 0 12px;
  border-bottom: 1px dashed rgba(148, 163, 184, 0.16);
}

.slider-field:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.slider-field.compact {
  padding: 8px 0 10px;
}

.field-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
  color: var(--n-text-color-2);
  font-size: 13px;
}

.field-label b {
  color: var(--n-text-color);
  font-family: "JetBrains Mono", monospace;
}

.param-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}

.target-card-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 9px;
}

.target-summary-card {
  --target-accent: #22d3ee;
  appearance: none;
  position: relative;
  min-width: 0;
  min-height: 126px;
  padding: 12px;
  overflow: hidden;
  color: var(--n-text-color);
  font: inherit;
  text-align: left;
  cursor: pointer;
  border: 1px solid rgba(148, 163, 184, 0.16);
  border-radius: 14px;
  background:
    linear-gradient(145deg, color-mix(in srgb, var(--target-accent) 7%, transparent), transparent 62%),
    rgba(148, 163, 184, 0.05);
  transition:
    transform 0.22s ease,
    border-color 0.22s ease,
    box-shadow 0.22s ease,
    background 0.22s ease;
}

.target-summary-card::before {
  content: "";
  position: absolute;
  inset: 0 0 auto;
  height: 2px;
  background: linear-gradient(90deg, var(--target-accent), transparent 72%);
  opacity: 0.85;
}

.target-summary-card:hover {
  transform: translateY(-2px);
  border-color: color-mix(in srgb, var(--target-accent) 44%, transparent);
  background:
    linear-gradient(145deg, color-mix(in srgb, var(--target-accent) 12%, transparent), transparent 64%),
    rgba(148, 163, 184, 0.07);
  box-shadow: 0 10px 24px color-mix(in srgb, var(--target-accent) 10%, transparent);
}

.target-summary-card:focus-visible {
  outline: 2px solid var(--target-accent);
  outline-offset: 2px;
}

.target-summary-card.mode-minimize {
  --target-accent: #f59e0b;
}

.target-summary-card.mode-target {
  --target-accent: #60a5fa;
}

.target-card-top,
.target-card-meta,
.target-card-edit {
  display: flex;
  align-items: center;
}

.target-card-top {
  justify-content: space-between;
  gap: 8px;
}

.target-index {
  color: var(--target-accent);
  font-family: "JetBrains Mono", monospace;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 1px;
}

.target-card-name {
  margin-top: 11px;
  overflow: hidden;
  font-size: 15px;
  font-weight: 750;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.target-card-value {
  margin-top: 3px;
  overflow: hidden;
  color: var(--n-text-color-2);
  font-family: "JetBrains Mono", monospace;
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.target-card-meta {
  justify-content: space-between;
  gap: 6px;
  margin-top: 11px;
  color: var(--n-text-color-3);
  font-size: 10px;
}

.target-card-meta span:last-child {
  overflow: hidden;
  text-align: right;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.target-card-edit {
  gap: 4px;
  margin-top: 8px;
  color: var(--target-accent);
  font-size: 11px;
  font-weight: 650;
  opacity: 0;
  transform: translateY(3px);
  transition: opacity 0.2s ease, transform 0.2s ease;
}

.target-summary-card:hover .target-card-edit,
.target-summary-card:focus-visible .target-card-edit {
  opacity: 1;
  transform: translateY(0);
}

.add-target-card {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 6px;
  color: var(--n-text-color-2);
  text-align: center;
  border-style: dashed;
  background: rgba(148, 163, 184, 0.035);
}

.add-target-card::before {
  display: none;
}

.add-target-card:hover {
  color: var(--n-text-color);
}

.add-target-icon {
  display: grid;
  width: 36px;
  height: 36px;
  place-items: center;
  color: #22d3ee;
  border: 1px solid rgba(34, 211, 238, 0.28);
  border-radius: 50%;
  background: rgba(34, 211, 238, 0.09);
}

.add-target-card b {
  font-size: 13px;
}

.add-target-card small {
  color: var(--n-text-color-3);
  font-size: 10px;
}

.target-card-grid > .add-target-card:nth-child(odd):last-child {
  display: grid;
  grid-column: 1 / -1;
  grid-template-columns: 36px auto;
  grid-template-rows: auto auto;
  align-content: center;
  justify-content: center;
  min-height: 86px;
  column-gap: 12px;
  row-gap: 2px;
  text-align: left;
}

.target-card-grid > .add-target-card:nth-child(odd):last-child .add-target-icon {
  grid-row: 1 / 3;
}

.theme-light .target-summary-card {
  background:
    linear-gradient(145deg, color-mix(in srgb, var(--target-accent) 8%, white), rgba(255, 255, 255, 0.72) 64%),
    rgba(248, 250, 252, 0.78);
  box-shadow: 0 6px 16px rgba(15, 23, 42, 0.035);
}

.theme-light .target-summary-card:hover {
  border-color: color-mix(in srgb, var(--target-accent) 38%, white);
  box-shadow: 0 10px 24px color-mix(in srgb, var(--target-accent) 12%, transparent);
}

.target-editor-shell {
  width: min(760px, calc(100vw - 64px));
  max-height: calc(100vh - 96px);
  overflow: hidden;
  color: rgba(248, 250, 252, 0.94);
  border: 1px solid rgba(148, 163, 184, 0.18);
  border-radius: 22px;
  background:
    radial-gradient(circle at 10% 0%, rgba(34, 211, 238, 0.065), transparent 34%),
    rgba(14, 14, 18, 0.88);
  box-shadow: 0 32px 90px rgba(0, 0, 0, 0.42), inset 0 1px 0 rgba(255, 255, 255, 0.05);
  backdrop-filter: blur(24px);
}

.target-editor-shell.theme-light {
  color: #182230;
  border-color: rgba(100, 116, 139, 0.16);
  background:
    radial-gradient(circle at 10% 0%, rgba(34, 211, 238, 0.10), transparent 28%),
    rgba(250, 252, 255, 0.98);
  box-shadow: 0 28px 80px rgba(15, 23, 42, 0.18), inset 0 1px 0 rgba(255, 255, 255, 0.9);
}

.target-editor-header,
.target-editor-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  padding: 20px 24px;
}

.target-editor-header {
  border-bottom: 1px solid rgba(148, 163, 184, 0.14);
}

.target-editor-heading {
  display: flex;
  align-items: center;
  gap: 14px;
}

.target-editor-icon {
  display: grid;
  width: 46px;
  height: 46px;
  flex: 0 0 auto;
  place-items: center;
  color: #67e8f9;
  border: 1px solid rgba(34, 211, 238, 0.30);
  border-radius: 14px;
  background: rgba(34, 211, 238, 0.10);
  box-shadow: 0 0 24px rgba(34, 211, 238, 0.08);
}

.target-editor-heading small {
  display: block;
  margin-bottom: 4px;
  color: #22d3ee;
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 1.8px;
}

.target-editor-heading h2 {
  margin: 0;
  font-size: 21px;
  line-height: 1.2;
}

.target-editor-body {
  max-height: calc(100vh - 270px);
  padding: 22px 24px 8px;
  overflow-y: auto;
}

.editor-intro {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 18px;
  padding: 13px 14px;
  border: 1px solid rgba(34, 211, 238, 0.15);
  border-radius: 14px;
  background: rgba(34, 211, 238, 0.055);
}

.editor-intro b,
.editor-intro span {
  display: block;
}

.editor-intro b {
  margin-bottom: 3px;
  font-size: 13px;
}

.editor-intro span {
  color: var(--n-text-color-3);
  font-size: 12px;
}

.editor-section {
  padding: 16px;
  border: 1px solid rgba(148, 163, 184, 0.13);
  border-radius: 16px;
  background: rgba(148, 163, 184, 0.035);
}

.editor-section + .editor-section {
  margin-top: 12px;
}

.editor-section-heading {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

.editor-section-heading > span {
  color: #22d3ee;
  font-family: "JetBrains Mono", monospace;
  font-size: 11px;
  font-weight: 800;
}

.editor-section-heading b,
.editor-section-heading small {
  display: block;
}

.editor-section-heading b {
  font-size: 14px;
}

.editor-section-heading small {
  margin-top: 2px;
  color: var(--n-text-color-3);
  font-size: 11px;
}

.editor-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 14px;
}

.editor-grid .span-2 {
  grid-column: 1 / -1;
}

.target-editor-shell :deep(.n-form-item) {
  margin-bottom: 13px;
}

.target-editor-shell :deep(.n-form-item-label) {
  font-size: 12px;
  font-weight: 650;
}

.target-editor-shell :deep(.n-input-number) {
  width: 100%;
}

.target-editor-footer {
  border-top: 1px solid rgba(148, 163, 184, 0.14);
  background: rgba(0, 0, 0, 0.18);
}

.target-editor-shell.theme-light .target-editor-footer {
  background: rgba(241, 245, 249, 0.62);
}

.target-editor-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.dashboard-column {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.kpi-card {
  position: relative;
  overflow: hidden;
  min-height: 118px;
  padding: 18px;
  border-radius: 18px;
  border: 1px solid rgba(148, 163, 184, 0.16);
  background: rgba(255, 255, 255, 0.025);
  box-shadow: 0 16px 44px rgba(0, 0, 0, 0.16), inset 0 1px 0 rgba(255, 255, 255, 0.05);
}

.theme-light .kpi-card {
  background: linear-gradient(145deg, rgba(255, 255, 255, 0.90), rgba(248, 250, 252, 0.76));
  box-shadow: 0 12px 34px rgba(15, 23, 42, 0.08), inset 0 1px 0 rgba(255, 255, 255, 0.85);
}

.kpi-card::before {
  content: "";
  position: absolute;
  inset: 0 auto 0 0;
  width: 4px;
  background: var(--accent, #22d3ee);
  box-shadow: 0 0 18px var(--accent, #22d3ee);
}

.accent-cyan { --accent: #22d3ee; }
.accent-green { --accent: #3fe0a3; }
.accent-violet { --accent: #a78bfa; }
.accent-orange { --accent: #f59e0b; }

.kpi-label,
.kpi-sub {
  display: block;
  color: var(--n-text-color-3);
  font-size: 12px;
  letter-spacing: 0.8px;
  text-transform: uppercase;
}

.kpi-card b {
  display: block;
  margin: 8px 0 8px;
  font-size: 30px;
  line-height: 1;
  letter-spacing: -0.6px;
}

.kpi-sub {
  text-transform: none;
  letter-spacing: 0;
}

.metric-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.metric-pill {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-radius: 999px;
  border: 1px solid rgba(148, 163, 184, 0.16);
  background: rgba(148, 163, 184, 0.07);
}

.metric-pill span {
  color: var(--n-text-color-3);
  font-size: 13px;
}

.metric-pill b {
  font-family: "JetBrains Mono", monospace;
  font-size: 15px;
}

.visual-grid {
  display: grid;
  grid-template-columns: minmax(360px, 0.9fr) minmax(460px, 1.1fr);
  gap: 16px;
}

.lower-grid {
  display: grid;
  grid-template-columns: minmax(520px, 1.35fr) minmax(300px, 0.65fr);
  gap: 16px;
}

.chart {
  width: 100%;
}

.geometry-chart {
  height: 330px;
}

.trend-chart {
  height: 330px;
}

.wave-chart {
  height: 300px;
}

.geometry-readout {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  padding-top: 10px;
  border-top: 1px dashed rgba(148, 163, 184, 0.16);
}

.geometry-readout span {
  padding: 6px 10px;
  border-radius: 999px;
  background: rgba(34, 211, 238, 0.10);
  color: #67e8f9;
  font-family: "JetBrains Mono", monospace;
  font-size: 12px;
}

.log-window {
  height: 300px;
  overflow-y: auto;
  padding: 12px;
  border-radius: 14px;
  background: rgba(0, 0, 0, 0.28);
  border: 1px solid rgba(148, 163, 184, 0.12);
  font-family: "JetBrains Mono", monospace;
  font-size: 12px;
}

.theme-light .log-window {
  background: rgba(248, 250, 252, 0.92);
}

.log-line {
  display: flex;
  gap: 10px;
  padding: 5px 0;
  color: var(--n-text-color-2);
}

.log-index {
  color: #22d3ee;
  flex: 0 0 auto;
}

.empty-log {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--n-text-color-3);
  text-align: center;
  padding: 20px;
}


@media (max-width: 1280px) {
  .board-layout {
    grid-template-columns: 1fr;
  }

  .control-column {
    position: static;
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 980px) {
  .hero-bar {
    align-items: flex-start;
    flex-direction: column;
  }

  .kpi-grid,
  .metric-strip,
  .visual-grid,
  .lower-grid,
  .control-column {
    grid-template-columns: 1fr;
  }

  .struct-page {
    padding: 18px;
  }
}
</style>
