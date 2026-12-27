<template>
  <div class="home-page">
    <main class="home-wrap">
      <!-- ================= 顶部精简页头 ================= -->
      <header class="page-head">
        <div class="page-head-copy">
          <h1>工作台概览</h1>
          <p>查看本地仿真状态、最近实验进度，或直接进入对应模块。</p>
        </div>
        <div class="page-head-actions">
          <button
            type="button"
            class="pill-btn is-secondary"
            @click="refreshHomePage"
          >
            <RefreshCw :size="14" :stroke-width="1.85" aria-hidden="true" />
            <span>刷新状态</span>
          </button>
        </div>
      </header>

      <!-- ================= 第 1 行：核心状态摘要（4 张卡，2 张重点渐变 + 2 张白卡） ================= -->
      <section class="summary-grid" aria-label="关键状态摘要">
        <!-- 重点卡 1（冷蓝青渐变）：当前或最近任务进度 -->
        <article class="kpi-card is-grad-cool">
          <div class="kpi-top">
            <span class="kpi-label">{{ primaryTaskLabel }}</span>
            <span class="kpi-chip is-on-grad">{{ primaryTaskStatusText }}</span>
          </div>
          <div class="kpi-value tabular-nums">
            {{ primaryTaskBigValue
            }}<span v-if="primaryTaskBigUnit" class="kpi-unit">{{ primaryTaskBigUnit }}</span>
            <!-- 进入按钮放在大数字这一行的右端，下面的说明文字就能占满整行宽度 -->
            <button
              v-if="primaryTask"
              type="button"
              class="circle-arrow is-on-grad kpi-go"
              title="进入该任务工作台"
              aria-label="进入该任务工作台"
              @click="openTaskWorkspace(primaryTask)"
            >
              <ArrowUpRight :size="15" :stroke-width="2" aria-hidden="true" />
            </button>
            <router-link
              v-else
              :to="{ name: 'CstOpt' }"
              class="circle-arrow is-on-grad kpi-go"
              title="前往联合优化"
              aria-label="前往联合优化"
            >
              <ArrowUpRight :size="15" :stroke-width="2" aria-hidden="true" />
            </router-link>
          </div>
          <div v-if="primaryTaskStats.length" class="kpi-stats">
            <span v-for="stat in primaryTaskStats" :key="stat">{{ stat }}</span>
          </div>
          <div class="kpi-foot">
            <span class="kpi-sub" :title="primaryTaskSubtitle">{{ primaryTaskSubtitle }}</span>
          </div>
        </article>

        <!-- 重点卡 2（暖珊瑚琥珀渐变）：这根管子的纪录（最近一个任务那根管子上，混合 BO 的达标点里的最高效率和最大功率） -->
        <article class="kpi-card is-grad-warm">
          <div class="kpi-top">
            <span class="kpi-label">这根管子的纪录</span>
            <span class="kpi-chip is-on-grad" :title="recordView.chipTitle || null">{{ recordView.chip }}</span>
          </div>
          <div class="kpi-value tabular-nums">
            {{ recordView.value
            }}<span v-if="recordView.unit" class="kpi-unit">{{ recordView.unit }}</span>
            <button
              v-if="recordView.taskId"
              type="button"
              class="circle-arrow is-on-grad kpi-go"
              title="到联合优化页面查看，再从历史任务里选它"
              aria-label="到联合优化页面查看，再从历史任务里选它"
              @click="openRecordTask"
            >
              <ArrowUpRight :size="15" :stroke-width="2" aria-hidden="true" />
            </button>
          </div>
          <div v-if="recordView.stats.length" class="kpi-stats">
            <span v-for="stat in recordView.stats" :key="stat">{{ stat }}</span>
          </div>
          <div class="kpi-foot">
            <span class="kpi-sub" :title="recordView.subtitle">{{ recordView.subtitle }}</span>
          </div>
        </article>

        <!-- 摘要卡 3（白卡）：CST 与 FastAPI 服务状态 -->
        <article class="kpi-card">
          <div class="kpi-top">
            <span class="kpi-label">服务连接</span>
            <button
              type="button"
              class="inline-chip-btn"
              title="重新检查后台能否导入 CST 的 Python 接口"
              :disabled="cstProbing"
              @click="recheckService"
            >
              <RefreshCw :size="12" :stroke-width="1.85" aria-hidden="true" />
              <span>{{ cstProbing ? "检测中" : "重新检测" }}</span>
            </button>
          </div>
          <div class="kpi-value" :class="serviceHeadlineClass">{{ serviceHeadlineText }}</div>
          <div class="service-pair">
            <div class="mini-chip">
              <span class="mini-chip-name">CST</span>
              <span
                class="status-tag"
                :class="{ 'is-online': cstStatus === 'running', 'is-offline': cstStatus === 'error' }"
                :title="cstDetail || null"
              >
                <span class="dot" aria-hidden="true"></span>
                <span>{{ cstStatus === "running" ? "在线" : cstStatus === "error" ? "离线" : "待检测" }}</span>
              </span>
            </div>
            <div class="mini-chip">
              <span class="mini-chip-name">后台</span>
              <span class="status-tag" :class="{ 'is-online': apiStatus === 'running', 'is-offline': apiStatus === 'error' }">
                <span class="dot" aria-hidden="true"></span>
                <span>{{ apiStatus === "running" ? "在线" : apiStatus === "error" ? "离线" : "待检测" }}</span>
              </span>
            </div>
          </div>
        </article>

        <!-- 摘要卡 4（白卡）：最近 RECENT_DAYS 天的实验，数字是真实任务数（不受下面列表的本地隐藏影响） -->
        <article class="kpi-card">
          <div class="kpi-top">
            <span class="kpi-label">最近实验</span>
            <router-link :to="{ name: 'DataCenter' }" class="inline-chip-link">
              <span>全部数据</span>
              <ArrowRight :size="12" :stroke-width="1.85" aria-hidden="true" />
            </router-link>
          </div>
          <div class="kpi-value tabular-nums">
            {{ recentWindow.total }}<span class="kpi-unit">条</span>
          </div>
          <div class="kpi-foot">
            <span class="kpi-sub">{{ recentCountSummary }}</span>
          </div>
        </article>
      </section>

      <!-- ================= 第 2 行：系统遥测条（大号 CPU / 内存 + 运行环境） ================= -->
      <section class="telemetry-card" aria-label="主机硬件与运行环境">
        <div class="telemetry-meters">
          <div class="meter-item">
            <div class="meter-head">
              <span class="meter-label">CPU 负载</span>
              <span class="meter-number tabular-nums" :style="{ color: cpuNumberColor }">
                {{ cpuUsage ?? "—" }}<small v-if="cpuUsage != null">%</small>
              </span>
            </div>
            <div class="meter-rail">
              <div
                class="meter-fill"
                :style="{ width: `${cpuUsage ?? 0}%`, backgroundColor: cpuColor }"
              ></div>
            </div>
          </div>

          <div class="meter-item">
            <div class="meter-head">
              <span class="meter-label">内存占用</span>
              <span class="meter-number tabular-nums" :style="{ color: ramNumberColor }">
                {{ ramUsage ?? "—" }}<small v-if="ramUsage != null">%</small>
              </span>
            </div>
            <div class="meter-rail">
              <div
                class="meter-fill"
                :style="{ width: `${ramUsage ?? 0}%`, backgroundColor: ramColor }"
              ></div>
            </div>
          </div>
        </div>

        <dl class="env-chips">
          <div class="env-chip">
            <dt>Python</dt>
            <dd class="tabular-nums" :title="sysEnv.python">{{ sysEnv.python }}</dd>
          </div>
          <div class="env-chip">
            <dt>PyTorch</dt>
            <dd class="tabular-nums" :title="sysEnv.pytorch">{{ sysEnv.pytorch }}</dd>
          </div>
          <div class="env-chip">
            <dt>CST</dt>
            <dd class="tabular-nums" :title="sysEnv.cst">{{ cstShortName }}</dd>
          </div>
        </dl>
      </section>

      <!-- ================= 第 3 行：最近实验记录 + 真实收敛曲线（仅在有真实优化数据时显示） ================= -->
      <section
        class="records-layout"
        :class="{ 'has-chart': hasRealConvergence }"
        aria-label="最近实验记录与收敛趋势"
      >
        <article class="section-card records-card">
          <header class="card-head">
            <div class="card-head-left">
              <h2>最近实验记录</h2>
              <span class="count-pill tabular-nums">{{ recentWindow.total }}</span>
              <span v-if="recentWindow.error" class="count-note" role="status">任务列表更新失败</span>
              <span v-else-if="recentWindow.fallback" class="count-note">近 {{ RECENT_DAYS }} 天没有实验，显示的是更早的</span>
            </div>
            <div class="card-head-actions">
              <button type="button" class="inline-chip-btn" @click="restoreTaskDisplay">
                <RotateCcw :size="13" :stroke-width="1.8" aria-hidden="true" />
                <span>恢复历史</span>
              </button>
              <button
                type="button"
                class="inline-chip-btn"
                :disabled="recentTasks.length === 0"
                @click="clearTaskDisplay"
              >
                <Trash2 :size="13" :stroke-width="1.8" aria-hidden="true" />
                <span>清空显示</span>
              </button>
            </div>
          </header>

          <div v-if="recentTasks.length > 0" class="table-scroll">
            <table class="records-table">
              <thead>
                <tr>
                  <th scope="col">任务名称</th>
                  <th scope="col">状态</th>
                  <th scope="col">进度</th>
                  <th scope="col" title="混合 BO 是最优可行点的主目标（名字里带单位）；别的算法是综合得分">最优值</th>
                  <th scope="col" class="col-right">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in recentTasks" :key="row.id || row.name">
                  <td>
                    <div class="task-cell">
                      <span class="task-title" :title="row.name">{{ row.name }}</span>
                      <span
                        v-if="showTypePill"
                        class="type-pill"
                      >{{ taskTypeLabel(row.type) }}</span>
                    </div>
                  </td>
                  <td>
                    <span class="status-tag" :class="`status-${row.status || 'default'}`">
                      <span class="dot" aria-hidden="true"></span>
                      <span>{{ taskStatusLabel(row.status) }}</span>
                    </span>
                  </td>
                  <td>
                    <span v-if="row.status === 'error'" class="state-text is-danger">异常中断</span>
                    <span v-else-if="row.status === 'stopped'" class="state-text is-warning">手动终止</span>
                    <div v-else class="progress-inline">
                      <div
                        class="progress-rail"
                        role="progressbar"
                        :aria-valuenow="taskProgressPct(row)"
                        aria-valuemin="0"
                        aria-valuemax="100"
                      >
                        <div
                          class="progress-fill"
                          :style="{ width: `${taskProgressPct(row)}%` }"
                        ></div>
                      </div>
                      <span class="progress-text tabular-nums">{{ taskProgressPct(row) }}%</span>
                    </div>
                  </td>
                  <td class="score-cell tabular-nums">
                    <span v-if="row.objective" class="score-name">{{ row.objective }}</span>
                    {{ formatBestScore(row) }}
                  </td>
                  <td class="col-right">
                    <button
                      type="button"
                      class="row-enter-btn"
                      title="在数据库中查看该实验数据"
                      aria-label="在数据库中查看该实验数据"
                      @click="openTaskData(row)"
                    >
                      <ArrowRight :size="15" :stroke-width="1.9" aria-hidden="true" />
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div v-else class="empty-bar">
            <span class="empty-text">
              {{
                recentWindow.error
                  ? "无法读取最近实验，请检查后台连接后刷新状态。"
                  : recentWindow.total === "—" ? "正在读取最近实验…"
                  : hasHiddenTasks
                  ? "当前列表为空（部分历史任务已在本地隐藏，可点击“恢复历史”重新显示）。"
                  : "暂无最近实验记录，启动扫参或优化任务后将在此显示。"
              }}
            </span>
          </div>
          <div v-if="convergenceMeta.taskId && !hasRealConvergence" class="curve-notice">
            <span role="status">
              <strong>{{ convergenceMeta.taskName }} · 迭代曲线</strong>
              <span v-if="convergenceMeta.state === 'error'">{{ convergenceMeta.error }}</span>
              <span v-else-if="convergenceMeta.state === 'empty'">尚未记录两个有效的迭代步。</span>
              <span v-else>正在读取曲线数据…</span>
            </span>
            <button v-if="convergenceMeta.state !== 'loading'" class="inline-chip-btn" type="button"
              :disabled="convergenceMeta.pending" @click="fetchLatestConvergence(true)">
              重新读取
            </button>
          </div>
        </article>

        <!-- 仅当真实拉取到最近一次优化任务的数据时才渲染；曲线是“截至每一步的最优值”：混合 BO 是最优可行点的主目标，别的算法是综合得分 -->
        <article v-if="hasRealConvergence" class="section-card chart-panel" data-focus-id="home-convergence">
          <header class="card-head">
            <div class="card-head-left">
              <h2>最近任务 · 迭代曲线</h2>
            </div>
            <span class="chart-task-name" :title="convergenceMeta.taskName">
              {{ convergenceMeta.taskName }}
            </span>
          </header>
          <div ref="convergenceChartRef" class="convergence-chart"></div>
        </article>
      </section>

      <!-- ================= 第 4 行：模块入口（紧凑一行，保留原版模块 Logo） ================= -->
      <section class="block-section" aria-labelledby="modules-heading">
        <div class="block-head">
          <h2 id="modules-heading">功能模块</h2>
        </div>

        <div class="modules-row" :class="{ 'has-five': workspaceCards.length >= 5 }">
          <router-link
            v-for="card in workspaceCards"
            :key="card.route"
            :to="{ name: card.route }"
            class="module-card"
          >
            <div class="module-logo-box">
              <img
                v-if="card.logo"
                :src="card.logo"
                :alt="card.logoAlt"
                class="module-logo-img"
              />
              <component
                v-else
                :is="card.icon"
                :size="22"
                :stroke-width="1.8"
                aria-hidden="true"
              />
            </div>

            <div class="module-copy">
              <h3>{{ card.title }}</h3>
              <p>{{ card.description }}</p>
            </div>

            <span class="circle-arrow is-subtle" aria-hidden="true">
              <ArrowUpRight :size="14" :stroke-width="1.9" />
            </span>
          </router-link>
        </div>
      </section>

      <!-- ================= 第 5 行：平台手册与混合 BO 策略图解 ================= -->
      <section class="block-section" aria-label="文档与混合 BO 策略图解">
        <div class="tools-row">
          <button type="button" class="tool-card" @click="showDocs = true">
            <span class="tool-icon" aria-hidden="true">
              <BookOpen :size="18" :stroke-width="1.8" />
            </span>
            <span class="tool-copy">
              <strong>平台使用手册</strong>
              <span>查看运行指南与各模块图表解读</span>
            </span>
            <span class="pill-tag">查看手册</span>
          </button>

          <button
            type="button"
            class="tool-card"
            :aria-expanded="showBoGuide"
            @click="showBoGuide = !showBoGuide"
          >
            <span class="tool-icon" aria-hidden="true">
              <Workflow :size="18" :stroke-width="1.8" />
            </span>
            <span class="tool-copy">
              <strong>混合 BO 策略图解</strong>
              <span>通过交互示例与示意图了解联合优化各可选功能如何运行</span>
            </span>
            <span class="pill-tag" :class="{ 'is-active': showBoGuide }">
              {{ showBoGuide ? "收起图解" : "展开图解" }}
            </span>
          </button>
        </div>

        <transition name="sandbox-fade">
          <div v-if="showBoGuide" class="sandbox-panel">
            <BoStrategyGuide />
          </div>
        </transition>
      </section>
    </main>
  </div>
</template>

<script setup>
import {
  ref,
  reactive,
  computed,
  inject,
  watch,
  nextTick,
  onMounted,
  onUnmounted,
} from "vue";
import { useRoute, useRouter } from "vue-router";
import { useMessage } from "naive-ui";
import * as echarts from "echarts";
import { CHART_THEME } from "../chartTheme";
import { formatScore } from "../format";
import { isRankedPoint } from "../utils/boPointAnalysis";
import { coldBoObjective, isColdBoConfig, trueScore } from "../utils/boScore";
import axios from "axios";
import {
  ArrowRight,
  ArrowUpRight,
  BookOpen,
  Box,
  BrainCircuit,
  Cpu,
  Grid3X3,
  RefreshCw,
  RotateCcw,
  Trash2,
  Workflow,
} from "lucide-vue-next";
import BoStrategyGuide from "@/components/BoStrategyGuide.vue";
import { STRUCT_OPT_ENABLED } from "@/featureFlags";

const router = useRouter();
const route = useRoute();
const message = useMessage();
const isDarkMode = inject("globalTheme", ref(true));
const showDocs = inject("globalDocsVisible", ref(false));
const islandState = inject("islandState", null);

const API_BASE = "/api";
const HIDDEN_TASKS_KEY = "zttt_hidden_tasks";

// ================= 模块入口（保留原版三方软件位图 Logo） =================
const workspaceCards = computed(() => [
  {
    route: "CstSweep",
    title: "CST 联合扫参",
    description: "多维参数遍历，构建样本空间",
    logo: "/cst-logo.png",
    logoAlt: "CST",
  },
  {
    route: "CstOpt",
    title: "CST 联合仿真优化",
    description: "电磁仿真与代理辅助多目标演化",
    logo: "/cst-logo.png",
    logoAlt: "CST",
  },
  {
    route: "NeuralNet",
    title: "神经网络预测",
    description: "代理模型秒级预测与在线微调",
    logo: "/pycharm-logo.png",
    logoAlt: "神经网络",
  },
  ...(STRUCT_OPT_ENABLED
    ? [
        {
          route: "StructOpt",
          title: "结构优化规划",
          description: "几何参数预览与结构优化配置",
          icon: Box,
        },
      ]
    : []),
  {
    route: "DataCenter",
    title: "数据资产管理",
    description: "历史任务查询、波形回放与导出",
    logo: "/datagrip-logo.png",
    logoAlt: "数据库",
  },
]);

// ================= 系统探针真实状态 =================
const apiStatus = ref("unknown");
const cstStatus = ref("unknown");
const cpuUsage = ref(null);
const ramUsage = ref(null);
const showBoGuide = ref(false);

// 联合优化页的开关旁点了「图解」会带着 ?guide=<页签> 回到首页：直接展开图解、滚到它那儿，页签由图解自己认
const openGuideFromQuery = () => {
  if (typeof route.query.guide !== "string" || !route.query.guide) return;
  showBoGuide.value = true;
  nextTick(() => {
    document.querySelector(".bo-guide-card")?.scrollIntoView({ block: "start" });
  });
};
watch(() => route.query.guide, openGuideFromQuery);

const sysEnv = reactive({
  python: "检测中",
  pytorch: "检测中",
  cst: "检测中",
});

const cpuColor = computed(() => {
  if (cpuUsage.value > 85) return "var(--accent-danger)";
  if (cpuUsage.value > 65) return "var(--accent-amber)";
  return "var(--accent-primary)";
});

const ramColor = computed(() => {
  if (ramUsage.value > 85) return "var(--accent-danger)";
  if (ramUsage.value > 70) return "var(--accent-amber)";
  return "var(--accent-cyan)";
});

// 数值平时用深色，只在偏高时染色；颜色主要留给进度条和状态
const cpuNumberColor = computed(() =>
  cpuUsage.value > 65 ? cpuColor.value : "var(--text-primary)",
);
const ramNumberColor = computed(() =>
  ramUsage.value > 70 ? ramColor.value : "var(--text-primary)",
);

// CST 版本只显示短名，完整名称放在悬停提示里
const cstShortName = computed(() => {
  const full = sysEnv.cst || "";
  const matched = full.match(/^CST Studio Suite\s+(\d{4}(?:\s+SP\d+)?)(.*)$/i);
  if (matched) {
    const rest = matched[2].trim();
    return `CST ${matched[1]}${rest ? ` ${rest}` : ""}`;
  }
  return full.length > 22 ? `${full.slice(0, 20)}…` : full;
});

const serviceHeadlineText = computed(() => {
  if (apiStatus.value === "unknown") return "检测中";
  if (apiStatus.value === "running" && cstStatus.value === "running") return "全部在线";
  if (apiStatus.value === "running") return "后台在线";
  return "未连接";
});

const serviceHeadlineClass = computed(() => {
  if (apiStatus.value === "unknown") return "";
  if (apiStatus.value === "running" && cstStatus.value === "running") return "is-online-text";
  if (apiStatus.value === "running") return "is-warn-text";
  return "is-offline-text";
});

const fetchEnvInfo = async () => {
  try {
    const res = await axios.get(`${API_BASE}/env_info`);
    if (res.data.status === "success" && res.data.data) {
      sysEnv.python = res.data.data.python;
      sysEnv.pytorch = res.data.data.pytorch;
      sysEnv.cst = res.data.data.cst;
    } else {
      sysEnv.python = sysEnv.pytorch = sysEnv.cst = "获取失败";
    }
  } catch {
    sysEnv.python = "未连接";
    sysEnv.pytorch = "未连接";
    sysEnv.cst = "未连接";
  }
};

// CST 在不在：后端真试一次任务启动时要做的那个导入（import cst.interface），能导入才算在线；鼠标停上去能看到依据。
// 后端还没试出来时给的是 null，这时保持上一次的显示，不闪成“离线”
const cstDetail = ref("");

// force 为真时让后端跳过缓存、现在就真试一次（用户点了“重新检测”）；平时轮询拿的是 5 秒内的结论
const refreshSystemStatus = async (force = false) => {
  try {
    const res = await axios.get(`${API_BASE}/health`, { params: force ? { force: 1 } : {} });
    if (res.data?.status !== "ok") throw new Error("健康检查失败");
    apiStatus.value = "running";
    if (res.data.cst_alive === true || res.data.cst_alive === false) {
      cstStatus.value = res.data.cst_alive ? "running" : "error";
      cstDetail.value = res.data.cst_detail || "";
    }
  } catch {
    apiStatus.value = "error";
    cstStatus.value = "unknown";
    cstDetail.value = "无法连接后台，暂时无法检测 CST";
  }
};

const fetchHardwareStatus = async () => {
  try {
    const res = await axios.get(`${API_BASE}/system_status`);
    const { status, cpu, ram } = res.data;
    cpuUsage.value = status === "success" && Number.isFinite(cpu) ? Math.round(cpu) : null;
    ramUsage.value = status === "success" && Number.isFinite(ram) ? Math.round(ram) : null;
  } catch {
    cpuUsage.value = null;
    ramUsage.value = null;
  }
};

// 页头的“刷新状态”：把这一页的数据各取一遍（CST 状态照常取 5 秒内的结论）
const refreshHomePage = () => {
  refreshSystemStatus();
  fetchHardwareStatus();
  fetchEnvInfo();
  fetchRecentTasks();
  fetchTubeRecords();
};

// “重新检测”：等后端真试一次再回来。后端第一次导入 cst.interface 可能要好几秒，所以按钮在等的时候显示“检测中”
const cstProbing = ref(false);
const recheckService = async () => {
  if (cstProbing.value) return;
  cstProbing.value = true;
  try {
    await refreshSystemStatus(true);
  } finally {
    cstProbing.value = false;
  }
};

// ================= 最近几天的任务与状态摘要（100% 真实数据）=================
// 首页把“最近”定成近 RECENT_DAYS 天：列表和右上角的数字都用它。这个窗口里一个任务都没有时，
// 后端退回给最新的 5 个（fallback），页面照实注明。数字是窗口里的真实任务数，不受列表的本地隐藏影响
const RECENT_DAYS = 7;
const recentTasks = ref([]);
const windowTasks = ref([]);
let workspaceRequests = new AbortController();
const recentWindow = reactive({ total: "—", fallback: false, error: false, loading: false, closed: false });
const hasHiddenTasks = ref(false);

const readHiddenIds = () => {
  try {
    const parsed = JSON.parse(localStorage.getItem(HIDDEN_TASKS_KEY) || "[]");
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
};

const syncHiddenState = () => {
  hasHiddenTasks.value = readHiddenIds().length > 0;
};

const taskTypeLabel = (type) => {
  const map = { opt: "联合优化", sweep: "网格扫参", nn: "在线学习" };
  return map[type] || "计算任务";
};

const taskStatusLabel = (status) => {
  const map = {
    running: "运行中",
    stopping: "正在停止",
    completed: "已完成",
    error: "异常中断",
    stopped: "已停止",
  };
  return map[status] || status || "未知";
};

const taskProgressPct = (row) => {
  if (!row || !row.totalGen) return 0;
  const pct = Math.round((row.currentGen / row.totalGen) * 100);
  return Math.max(0, Math.min(100, pct));
};

// 列表里只有一种任务类型时，类型标签是多余的：不显示，把宽度让给任务名
const showTypePill = computed(
  () => new Set(recentTasks.value.map((task) => task.type)).size > 1,
);

// 后端给的是 "Score: 1.98e+00" 这样的字符串，去掉前缀后按统一格式显示。
// 混合 BO 的这个数不是综合分，是最优可行点的主目标（是哪个目标写在格子的上一行）；最小化目标在库里记的是相反数，这里换回原来的值
const formatBestScore = (row) => {
  const bestEff = row?.bestEff;
  if (!bestEff || bestEff === "--") return "—";
  const raw = String(bestEff).replace(/^Score:\s*/i, "").trim();
  const num = Number(raw);
  if (!Number.isFinite(num)) return raw;
  return formatScore(row.objectiveMinimize ? -num : num);
};

// “最近实验”卡下面那一句：这段时间里有几个任务，运行中、已完成、中断各多少；窗口里一个都没有时说显示的是更早的
const windowCountSummary = (window, tasks, days) => {
  if (window.fallback) return `近 ${days} 天没有实验，显示的是更早的 ${window.total} 个`;
  if (!window.total) return `近 ${days} 天还没有实验`;
  const count = (states) => tasks.filter((t) => states.includes(t.status)).length;
  const parts = [`运行中 ${count(["running"])}`, `已完成 ${count(["completed"])}`];
  const stopping = count(["stopping"]);
  if (stopping) parts.push(`正在停止 ${stopping}`);
  const broken = count(["error", "stopped"]);
  if (broken) parts.push(`中断 ${broken}`);
  return `近 ${days} 天 · ${parts.join(" · ")}`;
};

const runningTask = computed(() =>
  windowTasks.value.find((t) => ["running", "stopping"].includes(t.status)) || null,
);

const primaryTask = computed(() => runningTask.value || recentTasks.value[0] || null);

const primaryTaskLabel = computed(() =>
  runningTask.value?.status === "stopping" ? "正在停止" : runningTask.value ? "正在运行" : "最近任务",
);

const primaryTaskStatusText = computed(() => {
  if (primaryTask.value) return taskStatusLabel(primaryTask.value.status);
  if (islandState && Object.values(islandState).some((s) => s.isRunning)) return "运行中";
  if (recentWindow.error) return "暂不可用";
  return recentWindow.total === "—" ? "读取中" : "空闲";
});

// 已结束的任务不再显示进度，改显示结果：取该任务趋势数据的最后一个点
const primaryTaskResult = computed(() => {
  const task = primaryTask.value;
  if (!task || runningTask.value) return null;
  if (latestTrend.taskId !== task.id) return null;
  const last = (name) => {
    const series = latestTrend.metrics[name];
    if (!Array.isArray(series) || series.length === 0) return null;
    const value = series[series.length - 1];
    return typeof value === "number" && Number.isFinite(value) ? value : null;
  };
  return {
    power: last("功率 (GW)"),
    efficiency: last("效率 (%)"),
    frequency: last("频率 (GHz)"),
  };
});

const primaryTaskBigValue = computed(() => {
  const task = primaryTask.value;
  if (!task) return recentWindow.error || recentWindow.total === "—" ? "—" : "空闲";
  if (task.status === "error") return "中断";
  if (task.status === "stopped") return "已停";
  if (runningTask.value) return `${taskProgressPct(task)}%`;
  const result = primaryTaskResult.value;
  if (result?.power != null) return result.power.toFixed(2);
  if (result?.efficiency != null) return result.efficiency.toFixed(1);
  return "—";
});

const primaryTaskBigUnit = computed(() => {
  if (runningTask.value) return "";
  const result = primaryTaskResult.value;
  if (result?.power != null) return "GW";
  if (result?.efficiency != null) return "%";
  return "";
});

const primaryTaskStats = computed(() => {
  if (runningTask.value) return [];
  const result = primaryTaskResult.value;
  const stats = [];
  if (result?.power != null && result.efficiency != null) {
    stats.push(`效率 ${result.efficiency.toFixed(1)}%`);
  }
  if (result?.frequency != null) stats.push(`频率 ${result.frequency.toFixed(2)} GHz`);
  return stats;
});

const primaryTaskSubtitle = computed(() => {
  if (recentWindow.error) return "无法更新任务列表";
  if (recentWindow.total === "—") return "正在读取任务列表";
  if (!primaryTask.value) return "当前没有运行中或可显示的任务";
  return `${primaryTask.value.name} · ${primaryTask.value.currentGen}/${primaryTask.value.totalGen}`;
});

const recentCountSummary = computed(() => {
  if (recentWindow.error) return recentWindow.total === "—" ? "任务数量暂不可用" : "更新失败，显示上次读取的数量";
  if (recentWindow.total === "—") return "正在读取实验数量";
  return windowCountSummary(recentWindow, windowTasks.value, RECENT_DAYS);
});

// ================= 这根管子的纪录（后端 /api/tube_records）=================
// 最近一个任务那根管子上，全部混合 BO 任务的达标点里最高的效率和最大的功率，各记出自哪个任务
const tubeRecords = ref(null);
const recordLoadState = ref("loading");

const fetchTubeRecords = async () => {
  const { signal } = workspaceRequests;
  try {
    const res = await axios.get(`${API_BASE}/tube_records`, { signal });
    if (signal.aborted) return;
    if (res.data?.status !== "success") throw new Error("读取纪录失败");
    tubeRecords.value = res.data;
    recordLoadState.value = "ready";
  } catch {
    if (!signal.aborted) recordLoadState.value = "error";
  }
};

// 纪录卡上显示什么：大字是最高效率（这根管子没有效率目标时是最大功率），下面是另一个纪录和这一点上的频率
const recordCard = (data) => {
  const records = data?.records || [];
  const efficiency = records.find((r) => r.kind === "efficiency");
  const power = records.find((r) => r.kind === "power");
  const main = efficiency || power;
  const separateUnits = records.length > Number(Boolean(efficiency)) + Number(Boolean(power));
  if (!main) {
    return {
      value: "—",
      unit: "",
      stats: [],
      subtitle: "这根管子还没有混合 BO 的达标点",
      taskId: null,
      chip: data?.tube ? "暂无纪录" : "暂无任务",
    };
  }
  const shown = (name, record) =>
    record ? `${name} ${formatScore(record.value)}${record.unit ? ` ${record.unit}` : ""}` : `${name} —`;
  const frequency = main.with?.frequency;
  return {
    value: formatScore(main.value),
    unit: main.unit,
    stats: [
      main === efficiency ? shown(separateUnits ? "功率纪录" : "最大功率", power) : shown("最高效率", efficiency),
      frequency ? `这一点频率 ${formatScore(frequency.value)}${frequency.unit ? ` ${frequency.unit}` : ""}` : null,
    ].filter(Boolean),
    // 哪一项、第几点写在前面，任务名放在最后：卡片窄，截掉的是任务名（完整文字在 title 里）
    subtitle: `${data.tube} · ${main.label}纪录出自第 ${main.index} 点 ·「${main.task_name}」`,
    taskId: main.task_id,
    // 角标要短，长了会把标题挤成几行；任务数放到提示里
    chip: separateUnits ? "按单位分组" : `${data.points} 个达标点`,
    chipTitle: separateUnits ? "历史任务单位或倍率无法统一，分别显示各指标最近一组的纪录" : `${data.tasks} 个混合 BO 任务的达标点里挑出来的`,
  };
};

// 联合优化页不支持带着任务号跳转，只能到那一页，再从历史任务里选
const recordView = computed(() => {
  const card = recordCard(tubeRecords.value);
  if (recordLoadState.value === "loading") return { ...card, chip: "读取中", subtitle: "正在读取任务纪录" };
  if (recordLoadState.value === "error") return {
    ...card, chip: "更新失败",
    subtitle: tubeRecords.value ? "显示上次读取的纪录，可刷新重试" : "无法读取任务纪录，请刷新重试",
  };
  return card;
});

const openRecordTask = () => router.push({ name: "CstOpt" });

const openTaskWorkspace = (row) => {
  if (row.type === "sweep") router.push({ name: "CstSweep" });
  else if (row.type === "nn") router.push({ name: "NeuralNet" });
  else router.push({ name: "CstOpt" });
};

const openTaskData = (row) => {
  if (row?.id) {
    router.push({ name: "DataCenter", query: { taskId: row.id } });
  } else {
    router.push({ name: "DataCenter" });
  }
};

// ================= 真实最近优化任务收敛曲线（无真实数据时不显示） =================
const convergenceChartRef = ref(null);
let convergenceChart = null;
let loadedConvergenceTaskId = null;
let convergenceRequest = null;

const convergenceMeta = reactive({
  taskId: "",
  taskName: "",
  state: "",
  error: "",
  pending: false,
  seriesName: "",
  xName: "",
  axis: [],
  values: [],
});

// 最近一次优化任务的完整趋势，供状态卡显示结果用
const latestTrend = reactive({ taskId: "", metrics: {} });

const hasRealConvergence = computed(
  () => convergenceMeta.axis.length > 1 && convergenceMeta.values.length > 1,
);

const renderConvergenceChart = () => {
  if (!hasRealConvergence.value || !convergenceChartRef.value) return;
  if (!convergenceChart) {
    convergenceChart = echarts.init(convergenceChartRef.value, CHART_THEME);
  }
  const styles = window.getComputedStyle(document.documentElement);
  const accent = styles.getPropertyValue("--accent-primary").trim() || "#2563eb";
  const textMuted = styles.getPropertyValue("--text-muted").trim() || "#5b6475";
  const divider = styles.getPropertyValue("--table-divider").trim() || "rgba(31,36,58,0.08)";
  const surface = styles.getPropertyValue("--surface-card").trim() || "#ffffff";
  const textPrimary = styles.getPropertyValue("--text-primary").trim() || "#1a1c22";

  convergenceChart.setOption({
    animation: false,
    // 上边留给纵轴名，下边留给刻度和横轴名
    grid: { top: 40, right: 16, bottom: 46, left: 48 },
    tooltip: {
      trigger: "axis",
      backgroundColor: surface,
      borderWidth: 0,
      textStyle: { color: textPrimary, fontSize: 13 },
      // 数照全站的习惯留两位小数；第一行说清是第几个点（别的算法是第几代）
      formatter: (params) => {
        const point = Array.isArray(params) ? params[0] : params;
        if (!point) return "";
        const where = convergenceMeta.xName === "仿真点序号" ? `第 ${point.axisValue} 点` : `第 ${point.axisValue} 代`;
        return `${where}<br/>${point.marker}${point.seriesName}　${formatScore(point.value)}`;
      },
    },
    xAxis: {
      type: "category",
      name: convergenceMeta.xName,
      nameLocation: "middle",
      nameGap: 28,
      nameTextStyle: { color: textMuted, fontSize: 13 },
      data: convergenceMeta.axis,
      axisLine: { lineStyle: { color: divider } },
      axisTick: { show: false },
      // 刻度间隔交给图表库自己定：卡片窄、点数多时自动隔几个标一个，和联合优化页的趋势图一致。
      // 不写 interval: 0（每个点都标）：两栏布局下这张图只有 450 px 左右宽，48 个点的序号会叠成一串
      axisLabel: { color: textMuted, fontSize: 13 },
    },
    yAxis: {
      type: "value",
      // 纵轴名和图例是同一句话：画的是哪个量，名字里带着单位
      name: convergenceMeta.seriesName,
      // 轴名从纵轴的位置往右写，长了也不会伸出卡片左边
      nameTextStyle: { color: textMuted, fontSize: 13, align: "left" },
      splitLine: { lineStyle: { color: divider } },
      axisLabel: { color: textMuted, fontSize: 13 },
    },
    series: [
      {
        name: convergenceMeta.seriesName,
        type: "line",
        smooth: 0.25,
        showSymbol: convergenceMeta.axis.length <= 16,
        symbolSize: 6,
        lineStyle: { width: 2.2, color: accent },
        itemStyle: { color: accent },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: isDarkMode.value ? "rgba(96, 165, 250, 0.22)" : "rgba(37, 99, 235, 0.16)" },
            { offset: 1, color: "rgba(37, 99, 235, 0)" },
          ]),
        },
        data: convergenceMeta.values,
      },
    ],
  });
};

const fetchLatestConvergence = async (force = false) => {
  const targetTask = recentTasks.value.find((t) => t.type === "opt" || t.type === "nn");
  if (convergenceRequest) {
    if (targetTask?.id === convergenceRequest.taskId) return;
    convergenceRequest.controller.abort();
    convergenceRequest = null;
  }
  const clearPlot = () => {
    convergenceMeta.axis = [];
    convergenceMeta.values = [];
    convergenceChart?.dispose();
    convergenceChart = null;
  };
  if (convergenceMeta.taskId !== (targetTask?.id || "")) {
    clearPlot();
    loadedConvergenceTaskId = null;
    latestTrend.taskId = "";
    latestTrend.metrics = {};
    Object.assign(convergenceMeta, {
      taskId: targetTask?.id || "", taskName: targetTask?.name || "",
      state: targetTask ? "loading" : "", error: "", pending: false,
    });
  }
  if (!targetTask) return;
  const terminal = !["running", "stopping"].includes(targetTask.status);
  if (!force && terminal && loadedConvergenceTaskId === targetTask.id) return;
  const controller = new AbortController();
  convergenceRequest = { taskId: targetTask.id, controller };
  convergenceMeta.pending = true;
  try {
    const res = await axios.get(`${API_BASE}/get_task_data/${encodeURIComponent(targetTask.id)}`, {
      signal: controller.signal,
      params: { include_waveforms: false },
    });
    if (controller.signal.aborted) return;
    if (res.data?.status !== "success") throw new Error(res.data?.message || "未收到有效的任务数据");

    const trend = res.data.trend_data || {};
    latestTrend.taskId = targetTask.id;
    latestTrend.metrics = Object.fromEntries(
      Object.entries(trend).filter(([key, value]) => key !== "axis" && Array.isArray(value)),
    );

    // 内部得分统一按越大越优选择，展示时转换为目标的真实量值。
    // 没有逐点得分时才退回趋势数据，并把画的指标写进标题。
    const scatter = Array.isArray(res.data.scatter_data) ? res.data.scatter_data : [];
    const bestPerStep = new Map();
    for (const item of scatter) {
      if (!Number.isFinite(item?.gen)) continue;
      const step = item.gen;
      if (!bestPerStep.has(step)) bestPerStep.set(step, -Infinity);
      if (!isRankedPoint(item)) continue;
      const prev = bestPerStep.get(step);
      if (Number(item.score) > prev) bestPerStep.set(step, Number(item.score));
    }
    const steps = [...bestPerStep.keys()].sort((a, b) => a - b);

    let axis = [];
    // 逐点有得分的算法里只有混合 BO 的“得分”不是综合分：可行点记的是主目标的值（同 engine/task_bo.py 的 _record_attempt），
    // 图例和纵轴名里写明是哪个目标；别的算法才是综合得分。BO-ONLINE 是清洗前的名字，和 BO-COLD 是同一套引擎
    const taskConfig = res.data.config_json || {};
    const isColdBo = isColdBoConfig(taskConfig);
    let seriesName = isColdBo ? `最优可行点的${coldBoObjective(taskConfig)?.name || "主目标"}` : "最优得分";
    let values = [];
    if (isColdBo && taskConfig.algo?.bo?.objective && !coldBoObjective(taskConfig)) {
      seriesName = "存档主目标失配，无法排名";
    } else if (steps.length > 1) {
      let best = -Infinity;
      const running = new Map();
      for (const step of steps) {
        best = Math.max(best, bestPerStep.get(step));
        running.set(step, best);
      }
      const first = steps[0];
      const last = steps[steps.length - 1];
      // 中间没有有效得分的步（死点）也占一格，得分沿用上一步，横轴不会被压缩
      const continuous = Number.isInteger(first) && Number.isInteger(last) && last - first <= 500;
      axis = continuous
        ? Array.from({ length: last - first + 1 }, (_, index) => first + index)
        : steps;
      let carried = -Infinity;
      values = axis.map((step) => {
        carried = Math.max(carried, running.get(step) ?? -Infinity);
        return Number.isFinite(carried) ? trueScore(carried, taskConfig) : null;
      });
    } else if (!scatter.length || scatter.every(isRankedPoint)) {
      const positions = Array.isArray(trend.axis) ? trend.axis : [];
      for (const [name, samples] of Object.entries(latestTrend.metrics)) {
        if (isColdBo && name !== coldBoObjective(taskConfig)?.name) continue;
        const validSteps = new Set(positions.filter((step, i) => Number.isFinite(step) && Number.isFinite(samples[i])));
        if (validSteps.size < 2) continue;
        seriesName = name;
        positions.forEach((step, i) => {
          if (!Number.isFinite(step)) return;
          axis.push(step);
          values.push(Number.isFinite(samples[i]) ? samples[i] : null);
        });
        break;
      }
    }

    if (axis.length > 1 && values.some(Number.isFinite)) {
      convergenceMeta.state = "ready";
      convergenceMeta.seriesName = seriesName;
      // 混合 BO 的横轴是点号（一代只仿真一个点），别的算法是代数
      convergenceMeta.xName = isColdBo ? "仿真点序号" : "代数";
      convergenceMeta.axis = axis;
      convergenceMeta.values = values;
      await nextTick();
      if (controller.signal.aborted) return;
      renderConvergenceChart();
    } else {
      clearPlot();
      convergenceMeta.state = "empty";
    }
    loadedConvergenceTaskId = terminal ? targetTask.id : null;
  } catch (error) {
    if (controller.signal.aborted) return;
    clearPlot();
    latestTrend.taskId = "";
    latestTrend.metrics = {};
    loadedConvergenceTaskId = null;
    convergenceMeta.state = "error";
    convergenceMeta.error = `读取迭代曲线失败：${error.response?.data?.message || error.message || "请检查后台连接"}`;
  } finally {
    if (!controller.signal.aborted) {
      convergenceMeta.pending = false;
      convergenceRequest = null;
    }
  }
};

const fetchRecentTasks = async () => {
  if (recentWindow.loading || recentWindow.closed) return;
  const { signal } = workspaceRequests;
  recentWindow.loading = true;
  syncHiddenState();
  try {
    const res = await axios.get(`${API_BASE}/recent_tasks`, {
      signal,
      params: { task_type: "all", days: RECENT_DAYS, limit: 0 },
    });
    if (signal.aborted || recentWindow.closed) return;
    if (res.data.status === "success" && Array.isArray(res.data.tasks)) {
      recentWindow.error = false;
      const all = res.data.tasks;
      windowTasks.value = all;
      recentWindow.total = res.data.total ?? all.length;
      recentWindow.fallback = !!res.data.fallback;
      const hiddenTaskIds = readHiddenIds();
      recentTasks.value = all.filter((t) => !hiddenTaskIds.includes(t.id));
      fetchLatestConvergence();
    } else {
      recentWindow.error = true;
    }
  } catch {
    if (!signal.aborted) recentWindow.error = true;
  } finally {
    if (!signal.aborted) recentWindow.loading = false;
  }
};

const restoreTaskDisplay = () => {
  localStorage.removeItem(HIDDEN_TASKS_KEY);
  syncHiddenState();
  fetchRecentTasks();
  message.success("已恢复历史任务显示");
};

const clearTaskDisplay = () => {
  if (recentTasks.value.length === 0) {
    message.info("当前任务列表为空");
    return;
  }
  const hiddenTaskIds = readHiddenIds();
  const currentIds = recentTasks.value.map((t) => t.id);
  const newHidden = [...new Set([...hiddenTaskIds, ...currentIds])];
  localStorage.setItem(HIDDEN_TASKS_KEY, JSON.stringify(newHidden));
  syncHiddenState();
  recentTasks.value = [];
  fetchLatestConvergence();
  message.success("已清空列表显示，后台数据仍保留");
};

// ================= 生命周期 =================
let pollInterval = null;

const onWorkspaceChanged = () => {
  workspaceRequests.abort();
  workspaceRequests = new AbortController();
  recentTasks.value = [];
  windowTasks.value = [];
  Object.assign(recentWindow, { total: "—", fallback: false, error: false, loading: false });
  fetchLatestConvergence();
  tubeRecords.value = null;
  recordLoadState.value = "loading";
  refreshHomePage();
};

const handleResize = () => {
  convergenceChart?.resize();
};

watch(isDarkMode, () => {
  nextTick(renderConvergenceChart);
});

onMounted(() => {
  window.addEventListener("hpm-workspace-changed", onWorkspaceChanged);
  syncHiddenState();
  refreshHomePage();
  openGuideFromQuery();
  window.addEventListener("resize", handleResize, { passive: true });

  pollInterval = window.setInterval(() => {
    refreshSystemStatus();
    fetchHardwareStatus();
    fetchRecentTasks();
    if (["检测中", "未连接", "获取失败"].includes(sysEnv.python)) {
      fetchEnvInfo();
    }
  }, 2500);
});

onUnmounted(() => {
  window.removeEventListener("hpm-workspace-changed", onWorkspaceChanged);
  workspaceRequests.abort();
  recentWindow.closed = true;
  convergenceRequest?.controller.abort();
  if (pollInterval) window.clearInterval(pollInterval);
  window.removeEventListener("resize", handleResize);
  if (convergenceChart) {
    convergenceChart.dispose();
    convergenceChart = null;
  }
});
</script>

<style scoped>
/* 首页容器透明，带色晕的底面画在不滚动的外壳（.app-shell）上 */
.home-page {
  min-height: 100%;
  color: var(--text-primary);
}

/* 卡片阴影、凹槽、小按钮的镜片材质 12-10 起是全站浅色的默认值（见 tokens.css 的 Lens Tokens），
   首页不再单独改名；深色下这组名字指回原来的深色值，首页和全站一致 */

.home-wrap {
  max-width: var(--page-max-width);
  margin: 0 auto;
  padding: var(--pad-page-y) var(--pad-page-x) 64px;
  display: flex;
  flex-direction: column;
  gap: var(--gap-card);
  box-sizing: border-box;
}

/* ================= 页头 ================= */
.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.page-head-copy {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.page-head-copy h1 {
  margin: 0;
  font-size: var(--fs-page);
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: -0.01em;
  color: var(--text-primary);
}

.page-head-copy p {
  margin: 0;
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.page-head-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.pill-btn {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 40px;
  padding: 0 20px;
  border: 0;
  border-radius: var(--radius-pill);
  font-family: inherit;
  font-size: var(--fs-label);
  font-weight: 500;
  text-decoration: none;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out),
    box-shadow var(--dur-fast) var(--ease-out);
}

.pill-btn.is-primary {
  background-color: var(--pill-active-bg);
  color: var(--pill-active-text);
  box-shadow: var(--shadow-raised);
}

.pill-btn.is-secondary {
  position: relative;
  background: var(--prism-lens-bg);
  color: var(--text-primary);
  box-shadow: var(--prism-lens-shadow);
}

.pill-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

/* ================= 第 1 行：4 张状态摘要卡 ================= */
.summary-grid {
  position: relative;
  isolation: isolate;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--gap-card);
}

/* 卡片里的块从上往下等间距排：四张卡的大数字落在同一高度，不会因为谁多一行胶囊就上下错开 */
.kpi-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 176px;
  padding: var(--pad-card);
  border-radius: var(--radius-card-lg);
  background: var(--prism-card-bg);
  box-shadow: var(--shadow-card);
  box-sizing: border-box;
  transition: box-shadow 200ms var(--ease-out), transform 200ms var(--ease-out);
}

/* 最后一块（说明文字、状态芯片）贴着卡片底边，多出来的高度都留给它上面 */
.kpi-card > :last-child {
  margin-top: auto;
}

.kpi-card.is-grad-cool {
  background: var(--prism-cool-bg);
  box-shadow: var(--grad-cool-shadow);
  color: var(--on-gradient);
}

.kpi-card.is-grad-warm {
  background: var(--prism-warm-bg);
  box-shadow: var(--grad-warm-shadow);
  color: var(--on-gradient);
}

.kpi-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.kpi-label {
  font-size: var(--fs-label);
  font-weight: 500;
  color: var(--text-secondary);
}

.is-grad-cool .kpi-label,
.is-grad-warm .kpi-label {
  color: var(--on-gradient-muted);
}

.kpi-chip {
  display: inline-flex;
  align-items: center;
  height: 26px;
  padding: 0 12px;
  border-radius: var(--radius-pill);
  font-size: var(--fs-caption);
  font-weight: 500;
  white-space: nowrap;
}

/* 重点卡上的状态标签恢复原有深色高对比胶囊 */
.kpi-chip.is-on-grad {
  background-color: var(--chip-on-grad-bg);
  color: var(--chip-on-grad-text);
  box-shadow: 0 3px 8px -2px rgba(20, 22, 28, 0.24);
  font-weight: 600;
}

.kpi-value {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
  font-size: var(--fs-kpi);
  font-weight: 700;
  line-height: 1.1;
  letter-spacing: -0.02em;
  color: var(--text-primary);
}

.is-grad-cool .kpi-value,
.is-grad-warm .kpi-value {
  color: var(--on-gradient);
}

.kpi-value.is-online-text {
  color: var(--text-primary);
}

.kpi-value.is-warn-text {
  color: var(--accent-amber);
}

.kpi-value.is-offline-text {
  color: var(--accent-danger);
}

.kpi-unit {
  font-size: var(--fs-label);
  font-weight: 500;
  letter-spacing: 0;
  color: var(--text-muted);
}

.is-grad-cool .kpi-unit,
.is-grad-warm .kpi-unit {
  color: var(--on-gradient-muted);
}

.kpi-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.kpi-stats span {
  display: inline-flex;
  align-items: center;
  height: 26px;
  padding: 0 10px;
  border-radius: var(--radius-pill);
  background: var(--prism-chip-bg);
  box-shadow: var(--prism-chip-shadow);
  color: var(--prism-chip-text);
  font-size: var(--fs-caption);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.kpi-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-width: 0;
}

/* 说明文字不截成两行：写不下就换行，卡片跟着长高；最多四行（大约 85 个汉字），再长的留悬停提示。
   长文件名在任何位置都能断开，不会撑出卡片 */
.kpi-sub {
  min-width: 0;
  font-size: var(--fs-caption);
  line-height: 1.45;
  color: var(--text-muted);
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
}

/* 重点卡的进入按钮：放在大数字这一行的右端，不占下面说明文字的宽度 */
.kpi-go {
  margin-left: auto;
  align-self: center;
}

.is-grad-cool .kpi-sub,
.is-grad-warm .kpi-sub {
  color: var(--on-gradient-muted);
}

.circle-arrow {
  appearance: none;
  display: inline-grid;
  place-items: center;
  width: 32px;
  height: 32px;
  flex-shrink: 0;
  border: 0;
  border-radius: 50%;
  text-decoration: none;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    box-shadow var(--dur-fast) var(--ease-out);
}

.circle-arrow.is-on-grad {
  position: relative;
  background: var(--prism-lens-bg);
  box-shadow: var(--prism-lens-shadow);
  color: var(--prism-lens-icon);
}

.kpi-card.is-grad-warm .circle-arrow.is-on-grad {
  background: var(--prism-lens-warm-bg);
}

.circle-arrow.is-subtle {
  position: relative;
  background: var(--prism-lens-bg);
  box-shadow: var(--prism-lens-shadow);
  color: var(--prism-lens-icon);
}

.circle-arrow:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.inline-chip-btn,
.inline-chip-link {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radius-pill);
  background-color: var(--surface-raised);
  box-shadow: var(--shadow-subtle);
  color: var(--text-secondary);
  font-family: inherit;
  font-size: var(--fs-caption);
  font-weight: 500;
  text-decoration: none;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out);
}

.inline-chip-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.inline-chip-btn:focus-visible,
.inline-chip-link:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.service-pair {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

/* 不用操作的信息块是凹槽：比卡片深一档、带内阴影 */
.mini-chip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 8px 12px;
  border-radius: var(--radius-chip);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.mini-chip-name {
  font-size: var(--fs-caption);
  font-weight: 500;
  color: var(--text-secondary);
}

.status-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-caption);
  font-weight: 500;
  white-space: nowrap;
}

.status-tag .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background-color: currentColor;
  flex-shrink: 0;
}

.status-tag.is-online,
.status-tag.status-running {
  color: var(--accent-primary);
}

.status-tag.status-completed {
  color: var(--accent-success);
}

.status-tag.status-stopping,
.status-tag.status-stopped {
  color: var(--accent-amber);
}

.status-tag.is-offline,
.status-tag.status-error {
  color: var(--accent-danger);
}

/* ================= 第 2 行：遥测条（镜片卡） ================= */
.telemetry-card {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  align-items: center;
  gap: 24px;
  padding: 20px 24px;
  border-radius: var(--radius-card);
  background: var(--prism-card-bg);
  box-shadow: var(--shadow-card);
}

.telemetry-meters {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 24px;
}

.meter-item {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.meter-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.meter-label {
  font-size: var(--fs-label);
  font-weight: 500;
  color: var(--text-secondary);
}

.meter-number {
  font-size: 32px;
  font-weight: 700;
  line-height: 1;
  color: var(--text-primary);
}

.meter-number small {
  margin-left: 2px;
  font-size: var(--fs-label);
  font-weight: 500;
}

.meter-rail {
  height: 8px;
  border-radius: var(--radius-pill);
  background-color: var(--track-bg);
  /* 底座是一道凹槽（深色下是 none，保持平面） */
  box-shadow: var(--home-rail-shadow);
  overflow: hidden;
}

.meter-fill {
  height: 100%;
  border-radius: inherit;
  transition: width var(--dur-base) var(--ease-out);
}

.env-chips {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin: 0;
}

.env-chip {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  padding: 10px 14px;
  border-radius: var(--radius-chip);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.env-chip dt {
  margin: 0;
  font-size: var(--fs-caption);
  font-weight: 400;
  color: var(--text-muted);
}

.env-chip dd {
  margin: 0;
  font-size: var(--fs-label);
  font-weight: 500;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ================= 第 3 行：最近实验记录 + 真实收敛曲线 ================= */
.records-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--gap-card);
}

.records-layout.has-chart {
  grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr);
}

.section-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: var(--pad-card);
  border-radius: var(--radius-card);
  background: var(--prism-card-bg);
  box-shadow: var(--shadow-card);
  min-width: 0;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.card-head-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.card-head h2 {
  margin: 0;
  font-size: var(--fs-title);
  font-weight: 600;
  color: var(--text-primary);
}

.count-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 26px;
  height: 24px;
  padding: 0 9px;
  border-radius: var(--radius-pill);
  background: var(--prism-chip-bg);
  box-shadow: var(--prism-chip-shadow);
  color: var(--prism-chip-text);
  font-size: var(--fs-caption);
  font-weight: 600;
}

.card-head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* 近 7 天的任务可能不少：列表在卡片里滚动（大约八行一屏），右侧的迭代曲线不受影响；表头吸顶 */
.table-scroll {
  width: 100%;
  max-height: 384px;
  overflow: auto;
}

/* border-collapse 下吸顶的表头会丢掉下边线，用阴影补一条 */
.records-table th {
  position: sticky;
  top: 0;
  z-index: 1;
  background-color: var(--prism-table-head-bg);
  -webkit-backdrop-filter: blur(12px);
  backdrop-filter: blur(12px);
  box-shadow: 0 1px 0 var(--table-divider);
}

.count-note {
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

/* 固定列宽：名称列吃掉剩余空间，其余列收窄，表格不再出现横向滚动条 */
.records-table {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
}

.records-table th {
  padding: 8px 12px;
  text-align: left;
  font-size: var(--fs-caption);
  font-weight: 500;
  color: var(--text-muted);
  border-bottom: 1px solid var(--table-divider);
  white-space: nowrap;
}

/* th 是 content-box：写的是内容宽，左右各 12px 内边距另算 */
.records-table th:nth-child(2) {
  width: 88px;
}

.records-table th:nth-child(3) {
  width: 126px;
}

.records-table th:nth-child(4) {
  width: 66px;
}

.records-table th:nth-child(5) {
  width: 34px;
}

.records-table td {
  padding: 12px;
  font-size: var(--fs-body);
  color: var(--text-primary);
  border-bottom: 1px solid var(--table-divider);
  vertical-align: middle;
}

.records-table tbody tr:last-child td {
  border-bottom: 0;
}

.records-table .col-right {
  text-align: right;
}

.task-cell {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.task-title {
  flex: 1;
  min-width: 0;
  font-weight: 500;
  line-height: 1.4;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.type-pill {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 8px;
  border-radius: var(--radius-pill);
  background-color: var(--surface-subtle);
  color: var(--text-secondary);
  font-size: var(--fs-caption);
  font-weight: 400;
  white-space: nowrap;
}

/* 表格里的状态用浅色胶囊：浅底色配同色文字 */
.records-table .status-tag {
  padding: 3px 10px;
  border-radius: var(--radius-pill);
}

.records-table .status-tag.status-running {
  background-color: var(--accent-primary-soft);
}

.records-table .status-tag.status-completed {
  background-color: var(--accent-success-soft);
}

.records-table .status-tag.status-stopping,
.records-table .status-tag.status-stopped {
  background-color: var(--accent-amber-soft);
}

.records-table .status-tag.status-error {
  background-color: var(--accent-danger-soft);
}

.progress-inline {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.progress-rail {
  flex: 1;
  height: 6px;
  border-radius: var(--radius-pill);
  background-color: var(--track-bg);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  border-radius: inherit;
  background-color: var(--accent-primary-solid);
}

.progress-text {
  min-width: 40px;
  font-size: var(--fs-caption);
  font-weight: 500;
  color: var(--text-secondary);
  text-align: right;
}

.state-text {
  font-size: var(--fs-caption);
  font-weight: 500;
}

.state-text.is-danger {
  color: var(--accent-danger);
}

.state-text.is-warning {
  color: var(--accent-amber);
}

/* 这一格放两行（混合 BO 上面一行是主目标名，名字里带单位）：两行加起来不超过旁边进度那一格的高度，行高不变 */
.score-cell {
  font-size: var(--fs-body);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--text-primary);
  white-space: nowrap;
  line-height: 19px;
}

.score-name {
  display: block;
  font-size: var(--fs-caption);
  font-weight: 400;
  line-height: 15px;
  color: var(--text-muted);
  white-space: normal;
  overflow-wrap: anywhere;
}

.row-enter-btn {
  appearance: none;
  display: inline-grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border: 0;
  border-radius: 50%;
  background-color: var(--surface-raised);
  box-shadow: var(--shadow-subtle);
  color: var(--text-primary);
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out);
}

.row-enter-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.empty-bar {
  padding: 18px 16px;
  border-radius: var(--radius-chip);
  background-color: var(--surface-subtle);
}

.empty-text {
  font-size: var(--fs-body);
  color: var(--text-secondary);
}

.curve-notice {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--table-divider);
  color: var(--text-secondary);
  font-size: var(--fs-caption);
  overflow-wrap: anywhere;
}

.curve-notice strong {
  margin-inline-end: 8px;
  color: var(--text-primary);
}

.chart-task-name {
  flex: 1 1 0;
  min-width: 0;
  font-size: var(--fs-caption);
  color: var(--text-muted);
  text-align: right;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.convergence-chart {
  width: 100%;
  height: 240px;
}

/* ================= 第 4 行：模块入口（磨砂面） ================= */
.block-section {
  display: flex;
  flex-direction: column;
  gap: 16px;
  margin-top: 12px;
}

.block-head h2 {
  margin: 0;
  font-size: var(--fs-title);
  font-weight: 600;
  color: var(--text-primary);
}

.modules-row {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--gap-card);
}

.modules-row.has-five {
  grid-template-columns: repeat(5, minmax(0, 1fr));
}

.module-card {
  position: relative;
  display: grid;
  grid-template-columns: 44px minmax(0, 1fr) auto;
  align-items: center;
  gap: 12px;
  padding: 18px;
  border-radius: var(--radius-card);
  background: var(--prism-card-bg);
  box-shadow: var(--shadow-card);
  color: inherit;
  text-decoration: none;
  transition: box-shadow 200ms var(--ease-out), transform 200ms var(--ease-out);
}

.module-card:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.module-logo-box {
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  padding: 6px;
  border-radius: 12px;
  background-color: var(--surface-raised);
  box-shadow: var(--shadow-subtle);
  box-sizing: border-box;
  color: var(--accent-primary);
}

.module-logo-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}

.module-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.module-copy h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.module-copy p {
  margin: 0;
  font-size: var(--fs-caption);
  line-height: 1.45;
  color: var(--text-muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* ================= 第 5 行：手册与评分沙盒（镜片卡） ================= */
.tools-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--gap-card);
}

.tool-card {
  position: relative;
  appearance: none;
  display: grid;
  grid-template-columns: 44px minmax(0, 1fr) auto;
  align-items: center;
  gap: 14px;
  width: 100%;
  padding: 18px 22px;
  border: 0;
  border-radius: var(--radius-card);
  background: var(--prism-card-bg);
  box-shadow: var(--shadow-card);
  color: var(--text-primary);
  font-family: inherit;
  text-align: left;
  cursor: pointer;
  transition: box-shadow 200ms var(--ease-out), transform 200ms var(--ease-out);
}

.tool-card:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.tool-icon {
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background-color: var(--surface-raised);
  box-shadow: var(--shadow-subtle);
  color: var(--text-primary);
}

.tool-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.tool-copy strong {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.tool-copy span {
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.pill-tag {
  display: inline-flex;
  align-items: center;
  height: 32px;
  padding: 0 14px;
  border-radius: var(--radius-pill);
  background-color: var(--surface-raised);
  box-shadow: var(--shadow-subtle);
  color: var(--text-primary);
  font-size: var(--fs-caption);
  font-weight: 500;
  white-space: nowrap;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out);
}

.pill-tag.is-active {
  background-color: var(--pill-active-bg);
  color: var(--pill-active-text);
}

.sandbox-panel {
  margin-top: 4px;
}

.sandbox-fade-enter-active,
.sandbox-fade-leave-active {
  transition: opacity var(--dur-base) var(--ease-out);
}

.sandbox-fade-enter-from,
.sandbox-fade-leave-to {
  opacity: 0;
}

/* 小按钮做成厚亚克力镜片键：左上微凸柔光 + 清晰白切面描边 + 轻盈接触影 */
.circle-arrow.is-subtle,
.circle-arrow.is-on-grad,
.inline-chip-btn,
.inline-chip-link,
.row-enter-btn,
.pill-tag:not(.is-active),
.module-logo-box,
.tool-icon {
  position: relative;
  background: var(--prism-lens-bg);
  box-shadow: var(--prism-lens-shadow);
  color: var(--prism-lens-icon);
  transition:
    transform 160ms var(--ease-out),
    box-shadow 180ms var(--ease-out),
    color 150ms var(--ease-out),
    background 160ms var(--ease-out);
}

.kpi-card.is-grad-warm .circle-arrow.is-on-grad {
  background: var(--prism-lens-warm-bg);
}

/* 厚玻璃切面描边（左上 100% 迎光 -> 中间 20% 过渡 -> 右下 96% 反光）：
   仅浅色启用；深色下 --prism-card-edge 为 none，自动静默 */
@supports ((mask-composite: exclude) or (-webkit-mask-composite: xor)) {
  .kpi-card::after,
  .telemetry-card::after,
  .section-card::after,
  .module-card::after,
  .tool-card::after,
  .pill-btn.is-secondary::after,
  .circle-arrow.is-subtle::after,
  .circle-arrow.is-on-grad::after,
  .inline-chip-btn::after,
  .inline-chip-link::after,
  .row-enter-btn::after,
  .pill-tag:not(.is-active)::after,
  .module-logo-box::after,
  .tool-icon::after {
    content: "";
    position: absolute;
    inset: 0;
    border-radius: inherit;
    padding: 1.5px;
    pointer-events: none;
    background: var(--prism-card-edge);
    -webkit-mask:
      linear-gradient(#000 0 0) content-box,
      linear-gradient(#000 0 0);
    -webkit-mask-composite: xor;
    mask:
      linear-gradient(#000 0 0) content-box,
      linear-gradient(#000 0 0);
    mask-composite: exclude;
  }
}

/* 按下去就凹进去 */
.pill-btn.is-secondary:active:not(:disabled),
.circle-arrow:active:not(:disabled),
.inline-chip-btn:active:not(:disabled),
.inline-chip-link:active,
.row-enter-btn:active:not(:disabled) {
  transform: scale(0.96);
  box-shadow: var(--ctl-pressed);
}

/* ================= Hover（仅指针设备） ================= */
@media (hover: hover) {
  .pill-btn.is-primary:hover {
    background-color: var(--pill-active-hover);
  }

  .pill-btn.is-secondary:hover {
    transform: translateY(-1px);
    box-shadow: var(--prism-lens-hover-shadow);
  }

  .module-card:hover,
  .tool-card:hover {
    transform: translateY(-2px);
    box-shadow: var(--shadow-card-hover);
  }

  .inline-chip-btn:not(:disabled):hover,
  .inline-chip-link:hover,
  .row-enter-btn:hover,
  .circle-arrow.is-on-grad:hover,
  .module-card:hover .circle-arrow.is-subtle,
  .tool-card:hover .pill-tag:not(.is-active) {
    transform: translateY(-1px);
    box-shadow: var(--prism-lens-hover-shadow);
    color: var(--text-primary);
  }
}

/* ================= 响应式 ================= */
@media (max-width: 1180px) {
  .summary-grid,
  .modules-row,
  .modules-row.has-five {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .telemetry-card,
  .records-layout.has-chart {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 720px) {
  .home-wrap {
    padding: 20px 20px 40px;
  }

  .summary-grid,
  .telemetry-meters,
  .env-chips,
  .modules-row,
  .modules-row.has-five,
  .tools-row {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
