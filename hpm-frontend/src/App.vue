<template>
  <n-config-provider :theme="theme" :theme-overrides="themeOverrides">
    <n-global-style />
    <n-message-provider :container-style="{ paddingTop: '72px' }">
      <n-dialog-provider>
        <div class="app-shell">
          <!-- ================= 全站统一顶部导航栏（非悬浮，不压内容） ================= -->
          <header class="global-header">
            <div class="header-inner">
              <router-link :to="{ name: 'Home' }" class="brand-lockup">
                <span class="brand-mark" aria-hidden="true"></span>
                <span class="brand-name">ZTTT SAEA</span>
              </router-link>

              <nav class="primary-nav" aria-label="主导航">
                <router-link
                  v-for="pill in navPills"
                  :key="pill.key"
                  :to="{ name: pill.key }"
                  class="nav-pill"
                  :class="{ 'is-active': activeKey === pill.key }"
                  :aria-current="activeKey === pill.key ? 'page' : undefined"
                >
                  <component :is="pill.icon" :size="15" :stroke-width="1.8" aria-hidden="true" />
                  <span class="nav-pill-label">{{ pill.label }}</span>
                  <span
                    v-if="pill.hasPulse && islandState[pill.key]?.isRunning"
                    class="nav-running-dot"
                    aria-label="运行中"
                  ></span>
                </router-link>
              </nav>

              <div class="header-controls">
                <!-- 实时运行任务状态胶囊（仅存在运行任务时显示） -->
                <div
                  v-if="isGlobalRunning"
                  class="task-status-wrap"
                  @mouseenter="isIslandExpanded = true"
                  @mouseleave="isIslandExpanded = false"
                >
                  <button
                    type="button"
                    class="task-pill"
                    :aria-expanded="isIslandExpanded"
                    @click="isIslandExpanded = !isIslandExpanded"
                  >
                    <Activity :size="14" :stroke-width="1.9" class="task-pill-icon" aria-hidden="true" />
                    <span class="task-pill-text">任务运行中</span>
                    <span class="task-pill-dot" aria-hidden="true"></span>
                  </button>

                  <transition name="popover-fade">
                    <div v-if="isIslandExpanded" class="task-popover" role="region" aria-label="实时任务监控">
                      <div class="task-popover-header">实时任务监控</div>
                      <template v-for="(state, routeKey) in islandState" :key="routeKey">
                        <div v-if="state.isRunning" class="task-popover-row">
                          <div class="task-popover-info">
                            <template v-if="routeKey === 'CstSweep' || routeKey === 'CstOpt'">
                              <span class="task-popover-title">
                                <Cpu :size="14" :stroke-width="1.8" aria-hidden="true" />
                                <span>{{ state.taskName || routeKey }}</span>
                              </span>
                              <span class="task-popover-sub" :title="state.filePath">
                                {{ state.filePath || state.taskId }}
                              </span>
                              <n-progress
                                type="line"
                                :percentage="state.progress"
                                indicator-placement="inside"
                                processing
                              />
                            </template>
                            <template v-if="routeKey === 'NeuralNet'">
                              <span class="task-popover-title">
                                <BrainCircuit :size="14" :stroke-width="1.8" aria-hidden="true" />
                                <span>{{ state.modelName || "神经网络进程" }}</span>
                              </span>
                              <span v-if="state.isOnlineLearning" class="task-popover-sub" :title="state.filePath">
                                微调路径：{{ state.filePath }}
                              </span>
                              <span v-else class="task-popover-sub">在线微调：未启用</span>
                              <n-progress
                                type="line"
                                :percentage="state.progress"
                                indicator-placement="inside"
                                processing
                              />
                            </template>
                          </div>
                          <div class="task-popover-actions">
                            <n-button
                              size="tiny"
                              type="error"
                              quaternary
                              :disabled="!state.taskId"
                              @click="stopTaskById(state.taskId)"
                            >
                              终止
                            </n-button>
                            <span
                              v-if="stopFeedback?.id === state.taskId"
                              class="stop-feedback"
                              role="status"
                            >
                              {{ stopFeedback.text }}
                            </span>
                          </div>
                        </div>
                      </template>
                    </div>
                  </transition>
                </div>

                <!-- 平台手册入口：抽屉挂在 App 里，在当前页打开，不用先跳回首页 -->
                <button
                  type="button"
                  class="header-icon-btn"
                  title="打开平台使用手册"
                  @click="openManual()"
                >
                  <BookOpen :size="15" :stroke-width="1.8" aria-hidden="true" />
                  <span class="header-btn-text">手册</span>
                </button>

                <!-- 全站唯一深浅主题切换 -->
                <div class="theme-segmented" role="group" aria-label="深浅主题切换">
                  <button
                    type="button"
                    class="theme-option"
                    :class="{ 'is-selected': !isDarkMode }"
                    :aria-pressed="!isDarkMode"
                    aria-label="浅色主题"
                    title="切换至浅色模式"
                    @click="setTheme(false)"
                  >
                    <Sun :size="14" :stroke-width="1.85" aria-hidden="true" />
                    <span class="theme-label">浅色</span>
                  </button>
                  <button
                    type="button"
                    class="theme-option"
                    :class="{ 'is-selected': isDarkMode }"
                    :aria-pressed="isDarkMode"
                    aria-label="深色主题"
                    title="切换至深色模式"
                    @click="setTheme(true)"
                  >
                    <Moon :size="14" :stroke-width="1.85" aria-hidden="true" />
                    <span class="theme-label">深色</span>
                  </button>
                </div>
              </div>
            </div>
          </header>

          <!-- ================= 主视图容器（独立滚动，绝不被顶栏压住） ================= -->
          <div class="app-main" :class="{ 'is-home': isHome }">
            <router-view v-slot="{ Component }">
              <transition name="view-fade" mode="out-in">
                <component :is="Component" />
              </transition>
            </router-view>
          </div>
        </div>
        <PlatformManual />
      </n-dialog-provider>
    </n-message-provider>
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
import { useRoute } from "vue-router";
import { darkTheme } from "naive-ui";
import PlatformManual from "./components/PlatformManual.vue";
import { STRUCT_OPT_ENABLED } from "./featureFlags";
import {
  Activity,
  BookOpen,
  Box,
  BrainCircuit,
  Cpu,
  Database,
  Grid3X3,
  Home,
  Moon,
  Sun,
} from "lucide-vue-next";

const route = useRoute();

// ================= 主题状态（默认浅色，记住上次选择；双主题严格对齐 tokens.css） =================
const THEME_STORAGE_KEY = "zttt_theme";
const readStoredTheme = () => {
  try {
    return localStorage.getItem(THEME_STORAGE_KEY) === "dark";
  } catch {
    return false;
  }
};
const isDarkMode = ref(readStoredTheme());
provide("globalTheme", isDarkMode);
const theme = computed(() => (isDarkMode.value ? darkTheme : null));

const setTheme = (nextDark) => {
  if (isDarkMode.value === nextDark) return;
  const root = document.documentElement;
  root.classList.add("theme-switching");
  isDarkMode.value = nextDark;
  try {
    localStorage.setItem(THEME_STORAGE_KEY, nextDark ? "dark" : "light");
  } catch {
    // 存储不可用时只在本次会话内保持主题
  }
  void root.offsetWidth;
  window.requestAnimationFrame(() => {
    window.requestAnimationFrame(() => {
      root.classList.remove("theme-switching");
    });
  });
};

watch(
  isDarkMode,
  (isDark) => {
    const targets = [document.documentElement, document.body];
    targets.forEach((el) => {
      if (isDark) {
        el.classList.add("dark-mode");
        el.classList.remove("light-mode");
      } else {
        el.classList.add("light-mode");
        el.classList.remove("dark-mode");
      }
    });
  },
  { immediate: true },
);

// 导航配置
const navPills = [
  { key: "Home", label: "首页", icon: Home, hasPulse: false },
  { key: "CstSweep", label: "联合扫参", icon: Grid3X3, hasPulse: true },
  { key: "CstOpt", label: "联合优化", icon: Cpu, hasPulse: true },
  ...(STRUCT_OPT_ENABLED
    ? [{ key: "StructOpt", label: "结构优化", icon: Box, hasPulse: false }]
    : []),
  { key: "NeuralNet", label: "神经网络", icon: BrainCircuit, hasPulse: true },
  { key: "DataCenter", label: "数据库", icon: Database, hasPulse: false },
];

// Naive UI 全局主题变量覆盖（全部无边框卡片 + 系统字体栈 + 语义克制色）
const themeOverrides = computed(() => {
  const dark = isDarkMode.value;
  const fontStack =
    '"PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, -apple-system, sans-serif';
  const monoStack =
    '"Cascadia Mono", "SF Mono", "Consolas", ui-monospace, monospace';

  return {
    common: {
      fontFamily: fontStack,
      fontFamilyMono: monoStack,
      primaryColor: dark ? "#3b82f6" : "#2563eb",
      primaryColorHover: dark ? "#60a5fa" : "#1d4ed8",
      primaryColorPressed: dark ? "#2563eb" : "#1e40af",
      primaryColorSuppl: dark ? "#60a5fa" : "#2563eb",
      infoColor: dark ? "#38bdf8" : "#0e7490",
      infoColorHover: dark ? "#7dd3fc" : "#0891b2",
      successColor: dark ? "#34d399" : "#157347",
      warningColor: dark ? "#fbbf24" : "#b45309",
      errorColor: dark ? "#f87171" : "#c81e1e",
      borderRadius: "10px",
      // 组件库最小一档文字默认 12px，全站正文和标签不小于 13px
      fontSizeMini: "13px",
      fontSizeTiny: "13px",
      // 输入框占位文字：组件库默认的浅灰在浅色下只有 1.65:1
      placeholderColor: dark ? "#9199a8" : "#5b6475",
      bodyColor: dark ? "#090a0c" : "#eaecf4",
      cardColor: dark ? "#15171b" : "#ffffff",
      modalColor: dark ? "#15171b" : "#ffffff",
      popoverColor: dark ? "#15171b" : "#ffffff",
      tableColor: dark ? "#15171b" : "#ffffff",
      inputColor: dark ? "#20232a" : "#f5f6f9",
      textColorBase: dark ? "#eceef2" : "#1a1c22",
      textColor1: dark ? "#eceef2" : "#1a1c22",
      textColor2: dark ? "#a7adba" : "#4b5568",
      textColor3: dark ? "#9199a8" : "#5b6475",
      borderColor: dark ? "rgba(236, 238, 242, 0.14)" : "rgba(31, 36, 58, 0.14)",
      dividerColor: dark ? "rgba(236, 238, 242, 0.08)" : "rgba(31, 36, 58, 0.07)",
    },
    Card: {
      color: dark ? "#15171b" : "#ffffff",
      borderColor: "transparent",
      borderRadius: "16px",
      titleTextColor: dark ? "#eceef2" : "#1a1c22",
      titleFontWeight: "600",
      titleFontSizeSmall: "15px",
      titleFontSizeMedium: "16px",
    },
    Button: {
      borderRadiusSmall: "8px",
      borderRadiusMedium: "10px",
      borderRadiusLarge: "12px",
      fontWeight: "500",
    },
    Switch: {
      railColorActive: "#2563eb",
    },
    Input: {
      borderRadius: "10px",
      color: dark ? "#20232a" : "#f5f6f9",
      colorFocus: dark ? "#20232a" : "#ffffff",
    },
    Select: {
      peers: {
        InternalSelection: {
          borderRadius: "10px",
          color: dark ? "#20232a" : "#f5f6f9",
          colorActive: dark ? "#20232a" : "#ffffff",
        },
      },
    },
    Message: {
      color: dark ? "rgba(21, 23, 27, 0.92)" : "rgba(255, 255, 255, 0.9)",
      colorInfo: dark ? "rgba(21, 23, 27, 0.92)" : "rgba(255, 255, 255, 0.9)",
      colorSuccess: dark ? "rgba(21, 23, 27, 0.92)" : "rgba(255, 255, 255, 0.9)",
      colorWarning: dark ? "rgba(21, 23, 27, 0.92)" : "rgba(255, 255, 255, 0.9)",
      colorError: dark ? "rgba(21, 23, 27, 0.92)" : "rgba(255, 255, 255, 0.9)",
      colorLoading: dark ? "rgba(21, 23, 27, 0.92)" : "rgba(255, 255, 255, 0.9)",
      borderRadius: "12px",
    },
    Dialog: {
      color: dark ? "rgba(21, 23, 27, 0.96)" : "rgba(255, 255, 255, 0.94)",
      borderRadius: "16px",
    },
  };
});

// 平台手册：抽屉挂在 App 里，任何页面点顶栏“手册”都在当前页打开。
// manualTarget 是“打开后落到哪一节”（{ tab, section, item }），各页的“帮助”入口经 openManual 带目标打开
const isDocsVisible = ref(false);
const manualTarget = ref(null);
provide("globalDocsVisible", isDocsVisible);
provide("manualTarget", manualTarget);

const openManual = (target = null) => {
  manualTarget.value = target || null;
  isDocsVisible.value = true;
};
provide("openManual", openManual);

// 从手册“去看这张图”过来：页面带着 ?focus=<id> 打开（或同一页上直接调用）时，滚到那张图并闪一下。
// 页面切换有淡入、图表要等数据，所以找几次再放弃
const focusPageElement = async (id) => {
  const selector = `[data-focus-id="${CSS.escape(String(id))}"]`;
  let el = null;
  for (let left = 8; left >= 0 && !el; left--) {
    el = document.querySelector(selector);
    if (!el && left) await new Promise((resolve) => window.setTimeout(resolve, 250));
  }
  if (!el) return false;
  el.scrollIntoView({ block: "center", behavior: "smooth" });
  el.classList.remove("is-focus-flash");
  void el.offsetWidth;
  el.classList.add("is-focus-flash");
  window.setTimeout(() => el.classList.remove("is-focus-flash"), 1800);
  return true;
};
provide("focusPageElement", focusPageElement);

let focusTimer = null;
watch(
  () => route.fullPath,
  () => {
    const id = route.query.focus;
    if (!id || typeof id !== "string") return;
    if (focusTimer) window.clearTimeout(focusTimer);
    focusTimer = window.setTimeout(() => focusPageElement(id), 300);
  },
  { immediate: true },
);

// ================= 全局运行任务状态同步 =================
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

const isGlobalRunning = computed(() => {
  return Object.values(islandState).some((state) => state.isRunning);
});
provide("isGlobalRunning", isGlobalRunning);

const isIslandExpanded = ref(false);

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
    if (!response.ok || data.status !== "success") {
      throw new Error(data.message || "停止请求失败");
    }
    stopFeedback.value = { id: taskId, text: data.message || "已发送停止请求" };
  } catch (error) {
    stopFeedback.value = { id: taskId, text: error.message };
  }
};

let pollInFlight = false;
const syncGlobalTaskState = async () => {
  if (pollInFlight) return;
  pollInFlight = true;
  const previousIds = Object.values(islandState).map((state) => state.taskId);
  try {
    const response = await fetch("/api/get_running_task");
    if (!response.ok) return;
    const data = await response.json();
    if (Object.values(islandState).some((state, index) => state.taskId !== previousIds[index])) {
      return;
    }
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
    const isNew = state.taskId !== activeTaskId;
    if (isNew) {
      state.filePath = "";
      if (routeKey === "NeuralNet") {
        state.modelName = data.model_id || activeTaskId;
        state.isOnlineLearning = Boolean(data.nn_config?.online?.enable);
        state.filePath = data.nn_config?.online?.cstPath || "";
      } else {
        state.taskName = activeTaskId;
      }
    }
    // 顶栏只有这一处看得到全部运行中的任务。任务自己的页面不在前台时（切到别的页、刷新后还没接管）
    // 没有人往胶囊里写进度，所以任务名、工程路径和进度都用后端报的补上
    if (routeKey !== "NeuralNet") {
      if (data.task_name) state.taskName = data.task_name;
      if (data.cst_path) state.filePath = data.cst_path;
    }
    state.isRunning = true;
    state.taskId = activeTaskId;
    const total = Number(data.totalGen);
    if (total > 0) {
      const percent = Math.round(((Number(data.currentGen) || 0) / total) * 100);
      // 轮询到的可能比页面刚收到的消息旧一点：同一个任务内只往前走，不往回退
      state.progress = isNew ? percent : Math.max(state.progress, percent);
    }
  } catch {
    // 后端暂时不可达时保留当前状态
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
  if (focusTimer) window.clearTimeout(focusTimer);
});

const isHome = computed(() => {
  return (
    route.path === "/" ||
    route.path === "/home" ||
    route.name === "Home" ||
    route.name === "home"
  );
});

const activeKey = ref("Home");
watch(
  () => route.name,
  (name) => {
    activeKey.value = name || "Home";
  },
  { immediate: true },
);
</script>

<style scoped>
/* ================= 全站基础骨架：带色晕的底面 + 磨砂顶栏 + 独立滚动内容区 ================= */
/* 底面画在这个不滚动的外壳上，页面容器一律透明，滚动时色晕不会跟着内容走 */
.app-shell {
  display: flex;
  flex-direction: column;
  height: 100vh;
  width: 100%;
  background-color: var(--bg-base);
  background-image: var(--bg-canvas);
  color: var(--text-primary);
  overflow: hidden;
}

.global-header {
  flex: 0 0 var(--app-header-height);
  height: var(--app-header-height);
  background-color: var(--surface-veil);
  -webkit-backdrop-filter: var(--veil-blur);
  backdrop-filter: var(--veil-blur);
  box-shadow: var(--shadow-header);
  position: relative;
  z-index: 50;
}

.header-inner {
  display: grid;
  grid-template-columns: minmax(150px, 1fr) auto minmax(150px, 1fr);
  align-items: center;
  gap: 16px;
  height: 100%;
  max-width: 1440px;
  margin: 0 auto;
  padding: 0 24px;
  box-sizing: border-box;
}

.brand-lockup {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  justify-self: start;
  text-decoration: none;
  color: var(--text-primary);
  border-radius: 8px;
  padding: 4px 6px 4px 2px;
}

.brand-lockup:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.brand-mark {
  width: 10px;
  height: 10px;
  border-radius: 3px;
  background: var(--accent-primary-solid);
  flex-shrink: 0;
}

.brand-name {
  font-size: 16px;
  font-weight: 700;
  letter-spacing: -0.02em;
  white-space: nowrap;
}

/* 居中导航胶囊条（浮起的白色胶囊；黑底白字选中态 / 深色下白底黑字） */
.primary-nav {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px;
  border-radius: var(--radius-pill);
  background-color: var(--surface-raised);
  box-shadow: var(--shadow-raised);
}

.nav-pill {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0 14px;
  border-radius: var(--radius-pill);
  text-decoration: none;
  color: var(--text-secondary);
  font-size: var(--fs-label);
  font-weight: 500;
  white-space: nowrap;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out);
}

.nav-pill:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.nav-pill.is-active {
  background-color: var(--pill-active-bg);
  color: var(--pill-active-text);
  font-weight: 600;
}

.nav-running-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background-color: var(--accent-cyan);
  flex-shrink: 0;
}

.nav-pill.is-active .nav-running-dot {
  background-color: var(--accent-amber);
}

/* 右侧控制区 */
.header-controls {
  display: flex;
  align-items: center;
  justify-self: end;
  gap: 8px;
}

.task-status-wrap {
  position: relative;
}

.task-pill {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 34px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radius-pill);
  background-color: var(--accent-primary-soft);
  color: var(--accent-primary);
  font-family: inherit;
  font-size: var(--fs-caption);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color var(--dur-fast) var(--ease-out);
}

.task-pill:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.task-pill-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background-color: var(--accent-primary);
}

.task-popover {
  position: absolute;
  top: calc(100% + 8px);
  right: 0;
  width: 310px;
  padding: 16px;
  border-radius: var(--radius-card);
  background-color: var(--surface-overlay);
  backdrop-filter: blur(18px) saturate(150%);
  -webkit-backdrop-filter: blur(18px) saturate(150%);
  box-shadow: var(--shadow-overlay);
  display: flex;
  flex-direction: column;
  gap: 12px;
  z-index: 120;
}

.task-popover-header {
  font-size: var(--fs-caption);
  font-weight: 500;
  color: var(--text-secondary);
}

.task-popover-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--table-divider);
}

.task-popover-row:last-child {
  padding-bottom: 0;
  border-bottom: 0;
}

.task-popover-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}

.task-popover-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-primary);
}

.task-popover-sub {
  font-size: var(--fs-caption);
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.task-popover-actions {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
  flex-shrink: 0;
}

.stop-feedback {
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.header-icon-btn {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radius-pill);
  background-color: var(--surface-raised);
  box-shadow: var(--shadow-raised);
  color: var(--text-secondary);
  font-family: inherit;
  font-size: var(--fs-label);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out);
}

.header-icon-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.theme-segmented {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: var(--radius-pill);
  background-color: var(--surface-raised);
  box-shadow: var(--shadow-raised);
}

.theme-option {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 11px;
  border: 0;
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: var(--fs-caption);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out);
}

.theme-option.is-selected {
  background-color: var(--pill-active-bg);
  color: var(--pill-active-text);
  font-weight: 600;
}

.theme-option:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

/* 主视图内容区（在顶栏下方独立滚动，无遮挡） */
.app-main {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: clip;
  background-color: var(--bg-page);
}

/* 状态过渡 <= 200ms */
.view-fade-enter-active,
.view-fade-leave-active {
  transition: opacity var(--dur-fast) var(--ease-out);
}
.view-fade-enter-from,
.view-fade-leave-to {
  opacity: 0;
}

.popover-fade-enter-active,
.popover-fade-leave-active {
  transition:
    opacity var(--dur-fast) var(--ease-out),
    transform var(--dur-fast) var(--ease-out);
}
.popover-fade-enter-from,
.popover-fade-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

@media (hover: hover) {
  .nav-pill:not(.is-active):hover {
    color: var(--text-primary);
    background-color: var(--surface-subtle-hover);
  }

  .header-icon-btn:hover {
    color: var(--text-primary);
    background-color: var(--surface-subtle-hover);
  }

  .theme-option:not(.is-selected):hover {
    color: var(--text-primary);
  }
}

@media (max-width: 1120px) {
  .header-inner {
    padding: 0 16px;
    gap: 10px;
  }

  .nav-pill {
    padding: 0 10px;
    font-size: 13px;
  }

  .theme-label,
  .header-btn-text {
    display: none;
  }
}

@media (max-width: 820px) {
  .header-inner {
    grid-template-columns: auto 1fr auto;
  }

  .brand-name,
  .nav-pill-label {
    display: none;
  }
}
</style>

<style>
/* 手册“去看这张图”定位到的那块：描边闪一下告诉人看这里。只动描边颜色，不碰卡片自己的阴影 */
[data-focus-id].is-focus-flash {
  outline: 3px solid transparent;
  outline-offset: 6px;
  border-radius: var(--radius-card);
  animation: focus-flash 1.6s var(--ease-out);
}

@keyframes focus-flash {
  0% {
    outline-color: transparent;
  }
  18%,
  62% {
    outline-color: var(--accent-primary);
  }
  100% {
    outline-color: transparent;
  }
}
</style>
