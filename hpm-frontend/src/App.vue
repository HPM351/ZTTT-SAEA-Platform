<template>
  <n-config-provider :theme="theme" :theme-overrides="themeOverrides">
    <n-global-style />
    <n-message-provider :container-style="{ paddingTop: isHome ? '0' : '80px' }">
      <n-dialog-provider>
        <n-layout
          position="absolute"
          class="root-layout"
          style="user-select: none"
        >
          <transition name="nav-fade">
<!-- ================= 模块 1: 全局顶部导航栏 (Logo/发光Pill导航/主题切换) ================= -->
            <n-layout-header
              v-if="!isHome"
              bordered
              class="global-header"
              :class="isDarkMode ? 'dark-header' : 'light-header'"
            >
              <div class="logo-lockup">
                <div class="logo">ZTTT SAEA Platform</div>
                <div class="logo-subtitle">RESEARCH WORKBENCH</div>
              </div>
              <div class="nav-underline-wrap" ref="navWrapRef">
                <div
                  v-for="pill in navPills"
                  :key="pill.key"
                  class="underline-tab"
                  :class="{ 'is-active': activeKey === pill.key }"
                  :style="{ '--tab-accent': pill.color }"
                  :data-key="pill.key"
                  :title="pill.label"
                  :aria-label="pill.label"
                  @click="navigateTo(pill.key)"
                >
                  <n-icon :size="17"><component :is="pill.icon" /></n-icon>
                  <span class="underline-label">{{ pill.label }}</span>
                  <span v-if="pill.hasPulse && islandState[pill.key]?.isRunning" class="underline-pulse"></span>
                </div>
                <div class="track-line" :style="trackStyle"></div>
              </div>
              <div class="header-control-cluster">
                <div class="header-island">
                <transition name="island-fade">
                  <div
                    v-if="isGlobalRunning"
                    class="dynamic-island"
                    :class="{ 'is-expanded': isIslandExpanded }"
                    @mouseenter="isIslandExpanded = true"
                    @mouseleave="isIslandExpanded = false"
                  >
                    <div class="island-content-compact" v-show="!isIslandExpanded">
                      <div class="status-group">
                        <span class="task-indicator">⚙️</span>
                        <span class="pulse-dot"></span>
                      </div>
                      <span class="compact-text">SAEA 引擎处理中...</span>
                    </div>
                    <div class="island-content-detailed" v-if="isIslandExpanded">
                      <div class="detail-header">实时任务监控</div>
                      <template v-for="(state, routeKey) in islandState" :key="routeKey">
                        <div class="task-row dynamic-task-row" v-if="state.isRunning">
                          <div class="task-info">
                            <template v-if="routeKey === 'CstSweep' || routeKey === 'CstOpt'">
                              <span class="task-label">⚙️ {{ state.taskName || routeKey }}</span>
                              <span class="task-subtext" :title="state.filePath">{{ state.filePath || state.taskId }}</span>
                              <n-progress type="line" :percentage="state.progress" indicator-placement="inside" processing status="success" />
                            </template>
                            <template v-if="routeKey === 'NeuralNet'">
                              <span class="task-label">{{ state.modelName || "神经网络进程" }}</span>
                              <span class="task-subtext" v-if="state.isOnlineLearning" :title="state.filePath">微调路径: {{ state.filePath }}</span>
                              <span class="task-subtext" v-else>在线微调: 未启用</span>
                              <n-progress type="line" :percentage="state.progress" indicator-placement="inside" processing color="#3b82f6" />
                            </template>
                          </div>
                          <n-button size="tiny" type="error" quaternary :disabled="!state.taskId" @click="stopTaskById(state.taskId)">终止</n-button>
                          <span v-if="stopFeedback?.id === state.taskId" role="status">{{ stopFeedback.text }}</span>
                        </div>
                      </template>
                    </div>
                  </div>
                </transition>
                </div>
                <div class="header-actions">
                  <div class="theme-control" :title="isDarkMode ? '切换至浅色模式' : '切换至深色模式'">
                    <span class="theme-label">{{ isDarkMode ? "DARK" : "LIGHT" }}</span>
                    <n-switch v-model:value="isDarkMode" size="medium">
                      <template #checked-icon>🌙</template>
                      <template #unchecked-icon>☀️</template>
                    </n-switch>
                  </div>
                </div>
              </div>
            </n-layout-header>
          </transition>

          <n-layout-content
            class="global-content"
            :class="{ 'is-home': isHome }"
          >
            <router-view v-slot="{ Component }">
              <transition name="fade" mode="out-in">
                <component :is="Component" />
              </transition>
            </router-view>
          </n-layout-content>
        </n-layout> </n-dialog-provider
    ></n-message-provider>
  </n-config-provider>
</template>

<script setup>
import {
  ref,
  computed,
  watch,
  provide,
  reactive,
  onMounted,
  onUnmounted,
} from "vue";
import { useRoute, useRouter } from "vue-router";
import { darkTheme } from "naive-ui";
import { STRUCT_OPT_ENABLED } from "./featureFlags";
import {
  Grid3X3,
  Cpu,
  BrainCircuit,
  Box,
  Database,
  Home,
} from "lucide-vue-next";

const route = useRoute();
const router = useRouter();

// ================= 模块 1: 主题配置与 UI 引擎 (Naive UI Provider) =================
const isDarkMode = ref(true);
provide("globalTheme", isDarkMode);
const theme = computed(() => (isDarkMode.value ? darkTheme : null));
watch(
  isDarkMode,
  (isDark) => {
    if (isDark) {
      document.body.classList.add("dark-mode");
      document.body.classList.remove("light-mode");
    } else {
      document.body.classList.add("light-mode");
      document.body.classList.remove("dark-mode");
    }
  },
  { immediate: true },
);

// 导航配置: 扩展路由只需在此数组追加一项
const navPills = [
  { key: "Home", label: "主页", icon: Home, color: "#c4c4c4", hasPulse: false },
  { key: "CstSweep", label: "联合扫参", icon: Grid3X3, color: "#5cadff", hasPulse: true },
  { key: "CstOpt", label: "联合优化", icon: Cpu, color: "#3fe0a3", hasPulse: true },
  ...(STRUCT_OPT_ENABLED
    ? [{ key: "StructOpt", label: "结构优化", icon: Box, color: "#22d3ee", hasPulse: false }]
    : []),
  { key: "NeuralNet", label: "神经网络", icon: BrainCircuit, color: "#b38fff", hasPulse: true },
  { key: "DataCenter", label: "数据库", icon: Database, color: "#ffbd30", hasPulse: false },
];

// 滑动底线追踪
const navWrapRef = ref(null);

const trackStyle = computed(() => {
  const wrapEl = navWrapRef.value;
  if (!wrapEl) return { opacity: 0, width: 0 };
  const activeTab = wrapEl.querySelector(`[data-key="${activeKey.value}"]`);
  if (!activeTab) return { opacity: 0, width: 0 };
  const wrapRect = wrapEl.getBoundingClientRect();
  const tabRect = activeTab.getBoundingClientRect();
  const activePill = navPills.find(p => p.key === activeKey.value);
  return {
    left: `${tabRect.left - wrapRect.left + tabRect.width * 0.1}px`,
    width: `${tabRect.width * 0.8}px`,
    opacity: 1,
    '--track-color': activePill?.color || '#fff',
  };
});

const themeOverrides = computed(() => {
  const acrylicBg = isDarkMode.value
    ? "rgba(30, 30, 34, 0.65)"
    : "rgba(255, 255, 255, 0.75)";

  return {
    common: {
      primaryColor: "#22a87a",
      primaryColorHover: "#1a8a62",
      borderRadius: "12px",
      color: isDarkMode.value ? "#0e0e12" : "#f5f5f7",
      cardColor: isDarkMode.value ? "rgba(255, 255, 255, 0.04)" : "rgba(255, 255, 255, 0.85)",
    },
    Message: {
      color: acrylicBg,
      colorInfo: acrylicBg,
      colorSuccess: acrylicBg,
      colorWarning: acrylicBg,
      colorError: acrylicBg,
      colorLoading: acrylicBg,
      boxShadow: isDarkMode.value
        ? "0 8px 32px rgba(0, 0, 0, 0.4)"
        : "0 8px 32px rgba(0, 0, 0, 0.2)",
    },
    Dialog: {
      color: acrylicBg,
    },
  };
});


const isDocsVisible = ref(false);
provide("globalDocsVisible", isDocsVisible);
// ================= 模块 2: 全局状态注入与灵动岛数据核心 =================
const islandState = reactive({
  CstSweep: {
    isRunning: false,
    taskId: null,
    taskName: "",
    filePath: "",
    progress: 0,
  },
  CstOpt: {
    isRunning: false,
    taskId: null,
    taskName: "",
    filePath: "",
    progress: 0,
  },
  NeuralNet: {
    isRunning: false,
    taskId: null,
    modelName: "",
    progress: 0,
    isOnlineLearning: false,
    filePath: "",
  },
});
provide("islandState", islandState);

// 兼容旧逻辑，只要有一个在跑，导航栏就亮灯
const isGlobalRunning = computed(() => {
  return Object.values(islandState).some((state) => state.isRunning);
});
provide("isGlobalRunning", isGlobalRunning);
const isIslandExpanded = ref(false); // 控制岛屿是否展开

const getRouteKeyForTask = (taskId) => {
  if (taskId?.startsWith("sweep_")) return "CstSweep";
  if (taskId?.startsWith("sim_")) return "CstOpt";
  if (taskId?.startsWith("nn_")) return "NeuralNet";
  return null;
};

const stopFeedback = ref(null);
const stopTaskById = async (taskId) => {
  if (!taskId) return;
  try {
    const response = await fetch(`/api/stop_optimization/${taskId}`, { method: "POST" });
    const data = await response.json();
    if (!response.ok || data.status !== "success") throw new Error(data.message || "停止请求失败");
    stopFeedback.value = { id: taskId, text: data.message || "已发送停止请求" };
  } catch (error) {
    stopFeedback.value = { id: taskId, text: error.message };
  }
};

let pollInFlight = false;
const syncGlobalTaskState = async () => {
  if (pollInFlight) return;
  pollInFlight = true;
  const previousIds = Object.values(islandState).map(state => state.taskId);
  try {
    const response = await fetch("/api/get_running_task");
    if (!response.ok) return;
    const data = await response.json();
    if (Object.values(islandState).some((state, index) => state.taskId !== previousIds[index])) return;
    const activeTaskId = data.status === "success" ? data.task_id : null;

    Object.values(islandState).forEach((state) => {
      if (state.taskId && state.taskId !== activeTaskId) {
        state.isRunning = false;
        state.taskId = null;
        state.progress = 0;
      }
    });

    const routeKey = getRouteKeyForTask(activeTaskId);
    if (!routeKey) return;

    const state = islandState[routeKey];
    if (state.taskId !== activeTaskId) {
      state.filePath = "";
      if (routeKey === "NeuralNet") {
        state.modelName = data.model_id || activeTaskId;
        state.isOnlineLearning = Boolean(data.nn_config?.online?.enable);
        state.filePath = data.nn_config?.online?.cstPath || "";
      } else {
        state.taskName = activeTaskId;
      }
    }
    state.isRunning = true;
    state.taskId = activeTaskId;
  } catch {
    // 后端暂时不可达时保留当前显示，避免短暂网络波动误清任务状态。
  } finally {
    pollInFlight = false;
  }
};

let taskStatusPoll = null;
onMounted(() => {
  syncGlobalTaskState();
  taskStatusPoll = window.setInterval(syncGlobalTaskState, 2500);
});
onUnmounted(() => {
  if (taskStatusPoll) window.clearInterval(taskStatusPoll);
});

// 导航跳转
const isHome = computed(() => {
  return (
    route.path === "/" ||
    route.path === "/home" ||
    route.name === "Home" ||
    route.name === "home"
  );
});

const activeKey = ref("Home");

const navigateTo = (name) => {
  activeKey.value = name;
  router.push({ name });
};

// 路由变化时同步激活态
watch(
  () => route.name,
  (name) => {
    activeKey.value = name || "Home";
  },
  { immediate: true },
);
</script>

<style scoped>
/* ===== 导航栏框架 — 磨砂玻璃 ===== */
.global-header {
  display: grid;
  grid-template-columns: minmax(190px, 1fr) auto minmax(190px, 1fr);
  align-items: center;
  gap: 18px;
  padding: 0 32px;
  height: var(--app-header-height);
  position: absolute;
  top: 0; left: 0; right: 0;
  z-index: 1000;
  background: rgba(14, 14, 18, 0.66) !important;
  backdrop-filter: blur(24px) saturate(185%);
  -webkit-backdrop-filter: blur(24px) saturate(185%);
  border-bottom: 1px solid rgba(255, 255, 255, 0.08) !important;
  box-shadow:
    0 10px 34px rgba(0, 0, 0, 0.14),
    inset 0 -1px 0 rgba(255, 255, 255, 0.025);
}
.global-header::before {
  content: '';
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 1px;
  background: linear-gradient(90deg,
    transparent 0%, rgba(255,255,255,0.1) 20%,
    rgba(255,255,255,0.18) 50%, rgba(255,255,255,0.1) 80%,
    transparent 100%);
  pointer-events: none; z-index: 1;
}
.light-header.global-header {
  background: rgba(245, 245, 247, 0.76) !important;
  border-bottom-color: rgba(0, 0, 0, 0.06) !important;
  box-shadow:
    0 10px 30px rgba(15, 23, 42, 0.07),
    inset 0 -1px 0 rgba(255, 255, 255, 0.7);
}

.logo-lockup {
  display: grid;
  justify-self: start;
  gap: 2px;
  min-width: 176px;
  max-width: 240px;
}

.logo {
  font-size: 21px;
  font-weight: 900;
  letter-spacing: 1px;
  white-space: nowrap;
  flex-shrink: 0;
  font-family:
    "Montserrat",
    "SF Pro Display",
    -apple-system,
    BlinkMacSystemFont,
    "Segoe UI",
    Roboto,
    sans-serif;
  background: linear-gradient(90deg, #22a87a, #3b82f6);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
}

.logo-subtitle {
  padding-left: 1px;
  color: rgba(255, 255, 255, 0.38);
  font-family: "Outfit", sans-serif;
  font-size: 9px;
  font-weight: 750;
  letter-spacing: 2.25px;
  line-height: 1;
}

.light-header .logo-subtitle {
  color: rgba(15, 23, 42, 0.38);
}

/* ===== 液态水滴胶囊导航 ===== */
.nav-underline-wrap {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 4px;
  position: relative;
  white-space: nowrap;
  min-width: 0;
  flex: 0 1 auto;
  justify-self: center;
  padding: 5px;
  border: 1px solid rgba(148, 163, 184, 0.13);
  border-radius: 17px;
  background: rgba(255, 255, 255, 0.032);
  box-shadow:
    0 10px 28px rgba(0, 0, 0, 0.13),
    inset 0 1px 0 rgba(255, 255, 255, 0.045);
  backdrop-filter: blur(18px) saturate(170%);
  -webkit-backdrop-filter: blur(18px) saturate(170%);
}

.light-header .nav-underline-wrap {
  border-color: rgba(15, 23, 42, 0.09);
  background: rgba(255, 255, 255, 0.48);
  box-shadow:
    0 8px 24px rgba(15, 23, 42, 0.06),
    inset 0 1px 0 rgba(255, 255, 255, 0.8);
}

/* 单个标签 */
.underline-tab {
  display: flex;
  align-items: center;
  gap: 7px;
  min-height: 40px;
  padding: 0 16px;
  box-sizing: border-box;
  border: 1px solid transparent;
  border-radius: 12px;
  cursor: pointer;
  position: relative;
  z-index: 2;
  user-select: none;
  color: rgba(255, 255, 255, 0.45);
  flex: 0 0 auto;
  transition:
    color 0.24s ease,
    background 0.24s ease,
    border-color 0.24s ease,
    box-shadow 0.24s ease,
    transform 0.24s ease;
  background: transparent;
}
.underline-tab:hover {
  color: rgba(255, 255, 255, 0.9);
  border-color: color-mix(in srgb, var(--tab-accent) 18%, transparent);
  background: color-mix(in srgb, var(--tab-accent) 6%, rgba(255, 255, 255, 0.025));
  transform: translateY(-1px);
}
.underline-tab.is-active {
  color: #fff;
  font-weight: 700;
  border-color: color-mix(in srgb, var(--tab-accent) 25%, transparent);
  background:
    linear-gradient(135deg, color-mix(in srgb, var(--tab-accent) 13%, transparent), transparent 78%),
    rgba(255, 255, 255, 0.035);
  box-shadow:
    0 8px 20px color-mix(in srgb, var(--tab-accent) 9%, transparent),
    inset 0 1px 0 rgba(255, 255, 255, 0.055);
}

.underline-tab :deep(.n-icon) {
  color: color-mix(in srgb, var(--tab-accent) 78%, rgba(255, 255, 255, 0.52));
  transition: color 0.24s ease, filter 0.24s ease, transform 0.24s ease;
}

.underline-tab:hover :deep(.n-icon),
.underline-tab.is-active :deep(.n-icon) {
  color: var(--tab-accent);
  filter: drop-shadow(0 0 6px color-mix(in srgb, var(--tab-accent) 48%, transparent));
  transform: scale(1.06);
}

.light-header .underline-tab {
  color: rgba(0, 0, 0, 0.45);
}
.light-header .underline-tab:hover {
  color: rgba(0, 0, 0, 0.75);
}
.light-header .underline-tab.is-active {
  color: rgba(0, 0, 0, 0.9);
}

/* ==== 底线追踪 (霓虹) ==== */
.track-line {
  position: absolute;
  bottom: 4px;
  height: 2px;
  border-radius: 999px;
  z-index: 1;
  pointer-events: none;
  background: var(--track-color, #fff);
  box-shadow:
    0 0 6px color-mix(in srgb, var(--track-color, #fff) 60%, transparent),
    0 0 12px color-mix(in srgb, var(--track-color, #fff) 25%, transparent);
  transition:
    left 0.35s cubic-bezier(0.25, 0.8, 0.25, 1.2),
    width 0.35s cubic-bezier(0.25, 0.8, 0.25, 1.2),
    opacity 0.2s ease;
}

/* 运行脉冲点 */
.underline-pulse {
  position: absolute;
  top: 3px;
  right: 6px;
  width: 5px;
  height: 5px;
  background: #3fe0a3;
  border-radius: 50%;
  box-shadow: 0 0 6px #3fe0a3;
  animation: pill-pulse 1.2s infinite ease-in-out;
  z-index: 2;
}

@keyframes pill-pulse {
  0%, 100% { transform: scale(0.7); opacity: 0.5; }
  50% { transform: scale(1.3); opacity: 1; box-shadow: 0 0 10px #3fe0a3; }
}
.underline-label {
  font-size: 14px;
  font-weight: 620;
  letter-spacing: 0.5px;
  white-space: nowrap;
}

/* 脉冲点：定位到胶囊右上角 */
.underline-pulse {
  position: absolute;
  top: 6px;
  right: 8px;
  width: 6px;
  height: 6px;
  background: #22a87a;
  border-radius: 50%;
  box-shadow: 0 0 8px #22a87a;
  animation: pill-pulse 1.2s infinite ease-in-out;
  z-index: 2;
}

@keyframes pill-pulse {
  0%, 100% { transform: scale(0.8); opacity: 0.5; }
  50% { transform: scale(1.4); opacity: 1; box-shadow: 0 0 12px #22a87a; }
}

@keyframes island-pulse {
  0% {
    transform: scale(0.8);
    opacity: 0.5;
  }
  50% {
    transform: scale(1.3);
    opacity: 1;
    box-shadow: 0 0 16px #22a87a;
  }
  100% {
    transform: scale(0.8);
    opacity: 0.5;
  }
}

/* 灵动岛内部任务行 */
.dynamic-task-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-bottom: 8px;
}
.dynamic-task-row:not(:last-child) {
  border-bottom: 1px solid var(--border-subtle);
  margin-bottom: 8px;
}
.dynamic-task-row:last-child {
  padding-bottom: 0;
}

/* ===== 页面内容区域适配 ===== */
.global-content {
  padding-top: var(--app-header-height);
  min-height: 100vh;
  box-sizing: border-box;
  transition: padding-top 0.4s ease;
  background-color: var(--bg-base);
  position: relative;
}

.header-control-cluster {
  display: flex;
  align-items: center;
  justify-self: end;
  gap: 10px;
  min-width: 0;
}

.global-header .header-actions {
  gap: 8px;
}

.theme-control {
  display: flex;
  align-items: center;
  gap: 9px;
  min-height: 42px;
  padding: 0 11px;
  border: 1px solid rgba(148, 163, 184, 0.14);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.032);
  box-shadow:
    0 9px 24px rgba(0, 0, 0, 0.12),
    inset 0 1px 0 rgba(255, 255, 255, 0.045);
  backdrop-filter: blur(18px) saturate(165%);
  -webkit-backdrop-filter: blur(18px) saturate(165%);
}

.light-header .theme-control {
  border-color: rgba(15, 23, 42, 0.09);
  background: rgba(255, 255, 255, 0.5);
  box-shadow:
    0 8px 22px rgba(15, 23, 42, 0.055),
    inset 0 1px 0 rgba(255, 255, 255, 0.8);
}

.theme-label {
  color: rgba(255, 255, 255, 0.42);
  font-family: "Outfit", sans-serif;
  font-size: 9px;
  font-weight: 800;
  letter-spacing: 1.3px;
}

.light-header .theme-label {
  color: rgba(15, 23, 42, 0.43);
}

@media (max-width: 1180px) {
  .global-header {
    gap: 12px;
    padding-inline: 20px;
  }

  .logo-lockup {
    min-width: 158px;
  }

  .logo {
    font-size: 18px;
  }

  .logo-subtitle,
  .theme-label {
    display: none;
  }

  .underline-tab {
    gap: 5px;
    padding-inline: 12px;
  }

  .underline-label {
    font-size: 13px;
  }

  .theme-control {
    padding-inline: 9px;
  }

  .dynamic-island {
    min-width: 44px !important;
  }

  .dynamic-island .compact-text {
    display: none;
  }

  .island-content-compact {
    padding-inline: 13px;
  }
}

@media (max-width: 900px) {
  .global-header {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 8px;
    padding-inline: 12px;
  }

  .logo-lockup {
    display: none;
  }

  .nav-underline-wrap {
    justify-self: start;
    max-width: calc(100vw - 98px);
    overflow: hidden;
  }
}

@media (max-width: 620px) {
  .nav-underline-wrap {
    gap: 2px;
  }

  .underline-tab {
    width: 42px;
    padding-inline: 0;
    justify-content: center;
  }

  .underline-label {
    display: none;
  }
}

.global-content.is-home {
  padding-top: 0;
  isolation: isolate;
  overflow-x: clip;
}
/* 动态 mesh gradient 背景 — 跟随页面滚动 */

/* ===== 动画 ===== */
.nav-fade-enter-active,
.nav-fade-leave-active {
  transition:
    opacity 0.4s ease,
    transform 0.4s ease;
}
.nav-fade-enter-from,
.nav-fade-leave-to {
  opacity: 0;
  transform: translateY(-20px);
}
.fade-enter-active,
.fade-leave-active {
  transition:
    opacity 0.3s ease,
    transform 0.3s ease;
}
.fade-enter-from {
  opacity: 0;
  transform: translateX(20px);
}
.fade-leave-to {
  opacity: 0;
  transform: translateX(-20px);
}
</style>

<style>
@import url('https://cdn.jsdelivr.net/npm/misans@4.1/lib/Normal/MiSans-Regular.min.css');
@import url('https://cdn.jsdelivr.net/npm/misans@4.1/lib/Normal/MiSans-Medium.min.css');
@import url('https://cdn.jsdelivr.net/npm/misans@4.1/lib/Normal/MiSans-Semibold.min.css');
@import url('https://cdn.jsdelivr.net/npm/misans@4.1/lib/Normal/MiSans-Bold.min.css');
@import url('https://fonts.googleapis.com/css2?family=Outfit:wght@400;600;700;800;900&display=swap');

/* ===== Design Tokens ===== */
:root {
  --app-header-height: 72px;

  /* 颜色 */
  --color-primary: #22a87a;
  --color-blue: #3b82f6;
  --color-purple: #8b5cf6;
  --color-amber: #f59e0b;
  --color-pink: #ec4899;
  --color-gray: #9ca3af;
  --color-danger: #ef4444;

  /* 背景 */
  --bg-base: #0e0e12;
  --bg-surface: rgba(255, 255, 255, 0.04);
  --bg-surface-hover: rgba(255, 255, 255, 0.06);

  /* 边框 */
  --border-subtle: rgba(255, 255, 255, 0.06);
  --border-default: rgba(255, 255, 255, 0.1);

  /* 文字 */
  --text-primary: rgba(255, 255, 255, 0.9);
  --text-secondary: rgba(255, 255, 255, 0.6);
  --text-tertiary: rgba(255, 255, 255, 0.4);

  /* 字号 */
  --fs-xs: 12px;
  --fs-sm: 14px;
  --fs-base: 16px;
  --fs-lg: 20px;
  --fs-xl: 28px;

  /* 间距 */
  --sp-xs: 4px;
  --sp-sm: 8px;
  --sp-md: 12px;
  --sp-lg: 16px;
  --sp-xl: 24px;

  /* 等宽字体 */
  --font-mono: "JetBrains Mono", "Fira Code", Consolas, monospace;
}

.light-mode {
  --bg-base: #f5f5f7;
  --bg-surface: rgba(0, 0, 0, 0.02);
  --bg-surface-hover: rgba(0, 0, 0, 0.04);
  --border-subtle: rgba(0, 0, 0, 0.06);
  --border-default: rgba(0, 0, 0, 0.1);
  --text-primary: rgba(0, 0, 0, 0.9);
  --text-secondary: rgba(0, 0, 0, 0.6);
  --text-tertiary: rgba(0, 0, 0, 0.4);
}

html, body {
  margin: 0;
  padding: 0;
  font-family: 'MiSans', 'Outfit', system-ui, -apple-system, sans-serif;
  background-color: var(--bg-base);
}
.dark-mode, .dark-mode html, .dark-mode body {
  background-color: var(--bg-base) !important;
}
.light-mode, .light-mode html, .light-mode body {
  background-color: var(--bg-base) !important;
}
.dark-mode .root-layout, .dark-mode .root-layout .n-layout-content {
  background-color: var(--bg-base) !important;
}
.light-mode .root-layout, .light-mode .root-layout .n-layout-content {
  background-color: var(--bg-base) !important;
}

/* ===== Shared route ambience and liquid-glass surfaces ===== */
.global-content:not(.is-home) {
  isolation: isolate;
  overflow-x: clip;
}

.global-content:not(.is-home)::before {
  content: "";
  position: absolute;
  top: -300px;
  right: -400px;
  bottom: -300px;
  left: -400px;
  z-index: 0;
  pointer-events: none;
  background:
    radial-gradient(ellipse 700px 500px at 15% 30%, rgba(59, 130, 246, 0.12) 0%, transparent 70%),
    radial-gradient(ellipse 600px 400px at 80% 25%, rgba(34, 168, 122, 0.10) 0%, transparent 70%),
    radial-gradient(ellipse 500px 400px at 45% 75%, rgba(139, 92, 246, 0.09) 0%, transparent 70%),
    radial-gradient(ellipse 450px 350px at 85% 80%, rgba(245, 158, 11, 0.08) 0%, transparent 70%),
    radial-gradient(ellipse 400px 300px at 25% 85%, rgba(236, 72, 153, 0.08) 0%, transparent 70%);
  animation: global-mesh-drift 16s ease-in-out infinite alternate;
}

.light-mode .global-content:not(.is-home)::before {
  opacity: 0.30;
}

.dark-mode .global-content:not(.is-home) :is(
  .cst-container,
  .struct-page,
  .data-center-container,
  .main-content
) {
  background: transparent !important;
  background-color: transparent !important;
}

.dark-mode .global-content:not(.is-home) :is(
  .n-card,
  .sidebar,
  .hero-bar,
  .kpi-card,
  .config-launch-card,
  .target-summary-card,
  .inner-panel,
  .param-bound-box
) {
  border-color: rgba(255, 255, 255, 0.07) !important;
  background: rgba(255, 255, 255, 0.025) !important;
  background-color: rgba(255, 255, 255, 0.025) !important;
  box-shadow:
    0 2px 10px rgba(0, 0, 0, 0.16),
    inset 0 1px 0 rgba(255, 255, 255, 0.08) !important;
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
}

.dark-mode .global-content:not(.is-home) .n-card-header {
  background: linear-gradient(90deg, rgba(255, 255, 255, 0.035), transparent 68%);
}

body.dark-mode .config-workspace-drawer.workspace-drawer-dark {
  isolation: isolate;
  overflow: hidden;
  background: #0e0e12 !important;
}

body.dark-mode .config-workspace-drawer.workspace-drawer-dark::before {
  content: "";
  position: absolute;
  top: -300px;
  right: -400px;
  bottom: -300px;
  left: -400px;
  z-index: 0;
  pointer-events: none;
  background:
    radial-gradient(ellipse 700px 500px at 15% 30%, rgba(59, 130, 246, 0.12) 0%, transparent 70%),
    radial-gradient(ellipse 600px 400px at 80% 25%, rgba(34, 168, 122, 0.10) 0%, transparent 70%),
    radial-gradient(ellipse 500px 400px at 45% 75%, rgba(139, 92, 246, 0.09) 0%, transparent 70%),
    radial-gradient(ellipse 450px 350px at 85% 80%, rgba(245, 158, 11, 0.08) 0%, transparent 70%),
    radial-gradient(ellipse 400px 300px at 25% 85%, rgba(236, 72, 153, 0.08) 0%, transparent 70%);
  animation: global-mesh-drift 16s ease-in-out infinite alternate;
}

body.dark-mode .config-workspace-drawer.workspace-drawer-dark .n-drawer-content {
  position: relative !important;
  z-index: 1 !important;
  background: transparent !important;
}

body.dark-mode .config-workspace-drawer.workspace-drawer-dark :is(
  .n-card,
  .workspace-intro,
  .var-item,
  .inner-panel,
  .targets-workspace-pane,
  .algorithm-workspace-pane
) {
  border-color: rgba(255, 255, 255, 0.07) !important;
  background: rgba(255, 255, 255, 0.025) !important;
  box-shadow:
    0 2px 10px rgba(0, 0, 0, 0.16),
    inset 0 1px 0 rgba(255, 255, 255, 0.08) !important;
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
}

@keyframes global-mesh-drift {
  0% { transform: translate(0, 0) scale(1); }
  33% { transform: translate(30px, -20px) scale(1.04); }
  66% { transform: translate(-20px, 15px) scale(0.97); }
  100% { transform: translate(10px, -8px) scale(1.01); }
}

@media (prefers-reduced-motion: reduce) {
  .global-content:not(.is-home)::before,
  body.dark-mode .config-workspace-drawer.workspace-drawer-dark::before {
    animation: none;
  }
}

::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}
::-webkit-scrollbar-track {
  background: transparent;
}
::-webkit-scrollbar-thumb {
  background: var(--border-subtle);
  border-radius: 4px;
}
::-webkit-scrollbar-thumb:hover {
  background: var(--border-default);
}


* {
  scrollbar-width: thin;
  scrollbar-color: var(--border-subtle) transparent;
}

.n-message-container {
  pointer-events: none !important;
}
.n-message,
.n-dialog {
  pointer-events: auto !important;
  backdrop-filter: blur(20px) saturate(180%) !important;
  -webkit-backdrop-filter: blur(20px) saturate(180%) !important;
  border: 1px solid var(--border-default) !important;
}

/* 提升大弹窗的阴影层级，增加悬浮感 */
.n-dialog {
  box-shadow: 0 16px 40px rgba(0, 0, 0, 0.3) !important;
}

.header-island {
  position: relative;
  flex-shrink: 0;
  z-index: 100;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.dynamic-island {
  cursor: pointer;
  background: v-bind(
    'isDarkMode ? "rgba(0, 0, 0, 0.45)" : "rgba(255, 255, 255, 0.5)"'
  );
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
  border: 1px solid var(--border-default);
  border-radius: 22px;
  box-shadow: 0 4px 20px rgba(0, 0, 0, 0.25);

  display: flex;
  flex-direction: column;
  align-items: center;
  overflow: visible;

  height: 36px;
  min-width: 180px;
  transition: all 0.6s cubic-bezier(0.32, 1.15, 0.38, 1);
}

/* 展开: 面板从下方弹出 */
.dynamic-island.is-expanded {
  overflow: visible;
}

.island-content-compact {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 36px;
  padding: 0 16px;
}

.status-group {
  position: relative;
  display: flex;
  align-items: center;
}
.task-indicator {
  font-size: 14px;
}
.pulse-dot {
  position: absolute;
  top: -2px;
  right: -4px;
  width: 6px;
  height: 6px;
  background: #22a87a;
  border-radius: 50%;
  animation: island-pulse 1.5s infinite;
}

.compact-text {
  font-size: 12px;
  font-weight: bold;
  opacity: 0.8;
  white-space: nowrap;
}

/* 展开面板: 绝对定位下沉到导航栏下方 */
.island-content-detailed {
  position: absolute;
  top: calc(100% + 8px);
  left: 50%;
  transform: translateX(-50%);
  width: 300px;
  padding: 16px;
  border-radius: 16px;

  background: v-bind(
    'isDarkMode ? "rgba(0, 0, 0, 0.5)" : "rgba(255, 255, 255, 0.55)"'
  );
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
  border: 1px solid var(--border-default);
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.35);

  display: flex;
  flex-direction: column;
  gap: 12px;
}

.detail-header {
  font-size: 12px;
  text-transform: uppercase;
  letter-spacing: 1px;
  opacity: 0.5;
  font-weight: bold;
  margin-bottom: 4px;
}

.task-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.task-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.task-label {
  font-size: 14px;
  font-weight: 600;
}

/* 岛屿显隐动画 */
.island-fade-enter-active,
.island-fade-leave-active {
  transition: all 0.4s cubic-bezier(0.32, 1.15, 0.38, 1);
}
.island-fade-enter-from,
.island-fade-leave-to {
  opacity: 0;
  transform: scale(0.85);
}

.task-subtext {
  font-size: 12px;
  opacity: 0.6;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 200px;
}
</style>
