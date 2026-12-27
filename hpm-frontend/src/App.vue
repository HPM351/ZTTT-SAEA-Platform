<template>
  <n-config-provider :theme="theme" :theme-overrides="themeOverrides">
    <n-global-style />
    <n-message-provider :container-style="{ paddingTop: '72px' }">
      <n-dialog-provider>
        <div class="app-shell">
          <!-- ================= 全站统一顶部导航栏（非悬浮，不压内容） ================= -->
          <header class="global-header">
            <div class="header-inner">
              <router-link :to="{ name: 'Home' }" class="brand-lockup" aria-label="HPM-OPT Lab 首页">
                <svg class="brand-emblem" viewBox="0 0 28 28" fill="none" aria-hidden="true">
                  <g class="brand-emblem-outer">
                    <path
                      d="M14 2.5 A11.5 11.5 0 1 1 6.3 5.5"
                      stroke="currentColor"
                      stroke-width="1.65"
                      stroke-linecap="round"
                    />
                  </g>
                  <g class="brand-emblem-inner">
                    <path
                      d="M9.6 10.6 A5.6 5.6 0 0 1 18.4 10.6"
                      stroke="currentColor"
                      stroke-opacity="0.62"
                      stroke-width="1.4"
                      stroke-linecap="round"
                    />
                    <path
                      d="M18.4 17.4 A5.6 5.6 0 0 1 9.6 17.4"
                      stroke="currentColor"
                      stroke-opacity="0.62"
                      stroke-width="1.4"
                      stroke-linecap="round"
                    />
                  </g>
                  <g class="brand-emblem-dots">
                    <circle cx="17.2" cy="7.4" r="1.75" fill="#e86f1f" />
                    <circle cx="10.8" cy="20.6" r="1.75" fill="#e86f1f" />
                  </g>
                  <circle cx="14" cy="14" r="1.45" fill="currentColor" />
                </svg>
                <span class="brand-name">
                  <span class="brand-name-main">HPM-OPT</span>
                  <span class="brand-name-sub">Lab</span>
                </span>
              </router-link>

              <nav ref="primaryNavRef" class="primary-nav" aria-label="主导航">
                <span
                  class="nav-slider"
                  :class="{ 'is-ready': navSliderReady, 'is-hidden': !navSliderVisible }"
                  :style="navSliderStyle"
                  aria-hidden="true"
                ></span>
                <router-link
                  v-for="pill in navPills"
                  :key="pill.key"
                  :to="{ name: pill.key }"
                  :data-nav-key="pill.key"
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
                    <span class="task-pill-text">{{ activeTaskPhase || "任务运行中" }}</span>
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
                            <span v-if="state.phase" class="task-popover-sub">{{ state.phase }}</span>
                            <n-button
                              size="tiny"
                              type="error"
                              quaternary
                              :disabled="!state.taskId || state.controlState === 'stopping'"
                              @click="stopTaskById(state.taskId)"
                            >
                              {{ state.controlState === "stopping" ? "正在停止" : "终止" }}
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

                <!-- 系统设置入口：路径、CST、LLM、可选组件与桌面更新 -->
                <router-link
                  :to="{ name: 'Settings' }"
                  class="header-icon-btn"
                  :class="{ 'is-active': activeKey === 'Settings' }"
                  title="打开系统设置"
                  :aria-current="activeKey === 'Settings' ? 'page' : undefined"
                >
                  <Settings :size="15" :stroke-width="1.8" aria-hidden="true" />
                  <span class="header-btn-text">设置</span>
                </router-link>

                <!-- 全站唯一深浅主题切换（凹槽轨道 + 滑动胶囊） -->
                <div ref="themeSegmentedRef" class="theme-segmented" role="group" aria-label="深浅主题切换">
                  <span
                    class="theme-slider"
                    :class="{ 'is-ready': themeSliderReady }"
                    :style="themeSliderStyle"
                    aria-hidden="true"
                  ></span>
                  <button
                    type="button"
                    data-theme-opt="light"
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
                    data-theme-opt="dark"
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
            <router-view v-slot="{ Component, route: currentRoute }">
              <transition :name="routeTransitionName" mode="out-in">
                <component :is="Component" :key="currentRoute.name || currentRoute.path" />
              </transition>
            </router-view>
          </div>
        </div>
        <PlatformManual />
        <CstSetupModal ref="cstSetupModalRef" :blocked="updatePromptVisible" @visibility="onCstSetupVisibility" @completed="setupResult = $event" />
        <AddonSetupModal ref="addonSetupModalRef" :blocked="cstSetupVisible || updatePromptVisible"
          @visibility="addonSetupVisible = $event" />
        <n-modal
          v-model:show="updatePromptVisible"
          preset="card"
          :closable="!installingAutoUpdate"
          :mask-closable="!installingAutoUpdate"
          :close-on-esc="!installingAutoUpdate"
          :title="`发现新版本 v${pendingUpdate?.latest_version || ''}`"
          style="width: min(480px, 92vw)"
          :bordered="false"
        >
          <div v-if="pendingUpdate" class="update-modal-body">
            <div class="update-modal-meta">
              <span>当前版本 v{{ pendingUpdate.current_version }} → 最新版本 v{{ pendingUpdate.latest_version }}</span>
              <n-tag size="tiny" round :bordered="false">
                {{ pendingUpdate.fallback_used ? `${pendingUpdate.source_label}（自动回退）` : pendingUpdate.source_label }}
              </n-tag>
            </div>
            <pre v-if="pendingUpdate.notes" class="update-modal-notes">{{ pendingUpdate.notes }}</pre>
            <p class="update-modal-hint" role="status">
              <template v-if="installerLaunched">更新程序已启动，正在退出应用。</template>
              <template v-else-if="installingAutoUpdate">正在下载并校验更新包，请稍候。</template>
              <template v-else-if="pendingUpdate.can_install">校验通过后将退出应用并安装更新。请先保存工作。</template>
              <template v-else>此版本缺少可验证的官方更新包，请前往发布页下载。</template>
            </p>
            <p v-if="updateInstallError" role="alert" class="update-modal-hint">{{ updateInstallError }}</p>
            <div class="update-modal-actions">
              <n-button secondary :disabled="installingAutoUpdate" @click="updatePromptVisible = false">{{ installerLaunched ? "关闭提示" : "暂不更新" }}</n-button>
              <n-button
                v-if="pendingUpdate.kind === 'patch' && pendingUpdate.full_sha256 && !installerLaunched"
                secondary
                :disabled="installingAutoUpdate"
                @click="startAutoUpdateInstall('full')"
              >
                {{ updateDownloadLabel(pendingUpdate, "full") }}
              </n-button>
              <n-button
                v-if="pendingUpdate.can_install && !installerLaunched"
                type="primary"
                :disabled="installingAutoUpdate"
                @click="startAutoUpdateInstall()"
              >
                {{ updateDownloadLabel(pendingUpdate) }}
              </n-button>
              <n-button
                v-else-if="!installerLaunched && pendingUpdate.release_page_url"
                type="primary"
                tag="a"
                :href="pendingUpdate.release_page_url"
                target="_blank"
                rel="noopener"
              >
                前往发布页下载
              </n-button>
            </div>
          </div>
        </n-modal>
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
  nextTick,
  onMounted,
  onUnmounted,
} from "vue";
import { useRoute } from "vue-router";
import axios from "axios";
import { darkTheme } from "naive-ui";
import { controlFromSnapshot, setIslandControl } from "./utils/taskControl";
import { installDesktopUpdate, updateDownloadLabel } from "./utils/desktopUpdate";
import PlatformManual from "./components/PlatformManual.vue";
import CstSetupModal from "./components/CstSetupModal.vue";
import AddonSetupModal from "./components/AddonSetupModal.vue";
import { STRUCT_OPT_ENABLED } from "./featureFlags";
import {
  isTauriDesktop,
  notifyAppReady,
  syncWindowTheme,
  sendDesktopNotification,
} from "./utils/desktopBridge";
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
  Settings,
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
      updateThemeSlider();
    });
  });
};
provide("setGlobalTheme", setTheme);

const cstSetupModalRef = ref(null);
const setupResult = ref(null);
provide("cstSetupResult", setupResult);
// CST 引导窗口开着时，选装组件的下载页先等一等，两个窗口不同时弹
const cstSetupVisible = ref(false);
const onCstSetupVisibility = (value) => {
  cstSetupVisible.value = Boolean(value);
};
provide("openCstSetupModal", () => {
  cstSetupModalRef.value?.open?.();
});

// 设置页「可选功能组件」里的下载安装
const addonSetupModalRef = ref(null);
const addonSetupVisible = ref(false);
provide("openAddonSetupModal", (names) => {
  addonSetupModalRef.value?.open?.(names);
});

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
    syncWindowTheme(isDark);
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
      railColor: dark ? "#0b0c0f" : "#dde2ec",
      railColorActive: dark ? "#eceef2" : "#14161c",
      buttonColor: dark ? "#c9cfd9" : "#ffffff",
      boxShadowFocus: dark
        ? "0 0 0 2px rgba(96, 165, 250, 0.45)"
        : "0 0 0 2px rgba(37, 99, 235, 0.35)",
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
const activeTaskPhase = computed(() => Object.values(islandState).find((state) => state.isRunning)?.phase);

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
    const state = islandState[getRouteKeyForTask(taskId)];
    if (state?.taskId === taskId && data.task_status === "stopping") {
      setIslandControl(state, "stopping");
    }
  } catch (error) {
    stopFeedback.value = { id: taskId, text: error.message };
  }
};

let pollInFlight = false;
const syncGlobalTaskState = async () => {
  if (pollInFlight) return;
  pollInFlight = true;
  const previousIds = Object.values(islandState).map((state) => state.taskId);
  const previousControls = Object.fromEntries(Object.entries(islandState).map(([key, state]) => [key, state.controlState]));
  try {
    const response = await fetch("/api/get_running_task");
    if (!response.ok) return;
    const data = await response.json();
    if (Object.values(islandState).some((state, index) => state.taskId !== previousIds[index])) {
      return;
    }
    if (data.status !== "none" && !(data.status === "success" && data.task_id)) return;
    const activeTaskId = data.status === "success" ? data.task_id : null;

    Object.values(islandState).forEach((state) => {
      if (state.taskId && state.taskId !== activeTaskId) {
        state.isRunning = false;
        state.taskId = null;
        state.progress = 0;
        delete state.progressTotal;
        setIslandControl(state, "none");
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
    // A command or acknowledgement may have arrived after this poll started.
    if (isNew || data.task_status === "stopping" || state.controlState === previousControls[routeKey]) {
      setIslandControl(state, controlFromSnapshot(data));
    }
    const total = Number(data.totalGen);
    if (total > 0) {
      const percent = Math.min(100, Math.max(0, Math.round(((Number(data.currentGen) || 0) / total) * 100)));
      // 轮询到的可能比页面刚收到的消息旧一点：同一个任务内只往前走，不往回退
      const expanded = state.progressTotal != null && total > state.progressTotal;
      state.progress = isNew || expanded ? percent : Math.max(state.progress, percent);
      state.progressTotal = total;
    }
  } catch {
    // 后端暂时不可达时保留当前状态
  } finally {
    pollInFlight = false;
  }
};

let lastRunningTaskLabel = null;
watch(
  () => ({
    running: isGlobalRunning.value,
    label: islandState.CstOpt.isRunning
      ? islandState.CstOpt.taskName || islandState.CstOpt.taskId
      : islandState.CstSweep.isRunning
        ? islandState.CstSweep.taskName || islandState.CstSweep.taskId
        : islandState.NeuralNet.isRunning
          ? islandState.NeuralNet.modelName || islandState.NeuralNet.taskId
          : "",
  }),
  (curr, prev) => {
    if (curr.running) {
      lastRunningTaskLabel = curr.label || "仿真任务";
    } else if (prev?.running && lastRunningTaskLabel) {
      const finishedName = lastRunningTaskLabel;
      lastRunningTaskLabel = null;
      sendDesktopNotification(
        "HPM-OPT Lab · 任务已结束",
        `任务「${finishedName}」已结束运行，可返回主界面查看结果。`,
      );
    }
  },
);

let taskStatusPoll = null;
const startupUpdate = new AbortController();
let navResizeObserver = null;
let themeResizeObserver = null;

const updatePromptVisible = ref(false);
const queuedUpdate = ref(null);
const pendingUpdate = ref(null);
const installingAutoUpdate = ref(false);
const installerLaunched = ref(false);
const updateInstallError = ref("");

// Keep whichever wizard is already open in front. Once shown, an update won't
// be interrupted by a delayed setup probe or reopen when the user dismisses it.
watch([queuedUpdate, cstSetupVisible, addonSetupVisible], ([info, setup, addons]) => {
  if (!info || setup || addons) return;
  pendingUpdate.value = info;
  queuedUpdate.value = null;
  updatePromptVisible.value = true;
});

const runStartupUpdateCheck = async () => {
  if (!isTauriDesktop()) return;
  try {
    // The server reads the saved preference without waiting for CST or add-on detection.
    const { data } = await axios.post("/api/desktop/check_update", { startup: true },
      { signal: startupUpdate.signal, timeout: 6500 });
    if (!startupUpdate.signal.aborted && data?.status === "success" && data.has_update) {
      queuedUpdate.value = data;
    }
  } catch {
    // 离线或尚未发布 Release 时保持静默，不打扰用户工作
  }
};

const startAutoUpdateInstall = async (kind) => {
  const info = pendingUpdate.value;
  if (!info?.can_install || installingAutoUpdate.value || installerLaunched.value) return;
  updateInstallError.value = "";
  installingAutoUpdate.value = true;
  try {
    await installDesktopUpdate(info, kind);
    installerLaunched.value = true;
  } catch (error) {
    updateInstallError.value = error.response?.data?.message || error.message || "更新失败，请重试。";
  } finally {
    installingAutoUpdate.value = false;
  }
};

// ================= 顶部胶囊滑块几何测量 & 路由方向过渡 =================
const primaryNavRef = ref(null);
const navSliderReady = ref(false);
const navSliderVisible = ref(false);
const navSliderGeom = reactive({ x: 0, width: 0 });
const navSliderStyle = computed(() => ({
  transform: `translate3d(${navSliderGeom.x}px, 0, 0)`,
  width: `${navSliderGeom.width}px`,
}));

const updateNavSlider = (enableTransition = true) => {
  const nav = primaryNavRef.value;
  if (!nav) return;
  const activeEl = nav.querySelector(`.nav-pill[data-nav-key="${activeKey.value}"]`);
  if (!activeEl) {
    navSliderVisible.value = false;
    return;
  }
  navSliderGeom.x = activeEl.offsetLeft;
  navSliderGeom.width = activeEl.offsetWidth;
  navSliderVisible.value = true;
  if (enableTransition && !navSliderReady.value) {
    window.requestAnimationFrame(() => {
      navSliderReady.value = true;
    });
  }
};

const themeSegmentedRef = ref(null);
const themeSliderReady = ref(false);
const themeSliderGeom = reactive({ x: 0, width: 0 });
const themeSliderStyle = computed(() => ({
  transform: `translate3d(${themeSliderGeom.x}px, 0, 0)`,
  width: `${themeSliderGeom.width}px`,
}));

const updateThemeSlider = (enableTransition = true) => {
  const container = themeSegmentedRef.value;
  if (!container) return;
  const key = isDarkMode.value ? "dark" : "light";
  const activeEl = container.querySelector(`.theme-option[data-theme-opt="${key}"]`);
  if (!activeEl) return;
  themeSliderGeom.x = activeEl.offsetLeft;
  themeSliderGeom.width = activeEl.offsetWidth;
  if (enableTransition && !themeSliderReady.value) {
    window.requestAnimationFrame(() => {
      themeSliderReady.value = true;
    });
  }
};

const ROUTE_ORDER = [
  "Home",
  "CstSweep",
  "CstOpt",
  "StructOpt",
  "NeuralNet",
  "DataCenter",
  "Settings",
];
const routeTransitionName = ref("view-fade");

onMounted(() => {
  syncGlobalTaskState();
  taskStatusPoll = window.setInterval(syncGlobalTaskState, 2500);
  nextTick(() => {
    updateNavSlider(true);
    updateThemeSlider(true);
    if (typeof ResizeObserver !== "undefined") {
      if (primaryNavRef.value) {
        navResizeObserver = new ResizeObserver(() => updateNavSlider(false));
        navResizeObserver.observe(primaryNavRef.value);
      }
      if (themeSegmentedRef.value) {
        themeResizeObserver = new ResizeObserver(() => updateThemeSlider(false));
        themeResizeObserver.observe(themeSegmentedRef.value);
      }
    }
  });
  window.requestAnimationFrame(() => {
    notifyAppReady();
  });
  void runStartupUpdateCheck();
});
onUnmounted(() => {
  if (taskStatusPoll) window.clearInterval(taskStatusPoll);
  startupUpdate.abort();
  if (focusTimer) window.clearTimeout(focusTimer);
  if (navResizeObserver) navResizeObserver.disconnect();
  if (themeResizeObserver) themeResizeObserver.disconnect();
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
  (name, prevName) => {
    const next = name || "Home";
    const prev = prevName || activeKey.value;
    const nextIdx = ROUTE_ORDER.indexOf(String(next));
    const prevIdx = ROUTE_ORDER.indexOf(String(prev));
    if (prevName && nextIdx >= 0 && prevIdx >= 0 && nextIdx !== prevIdx) {
      routeTransitionName.value = nextIdx > prevIdx ? "view-slide-forward" : "view-slide-backward";
    } else {
      routeTransitionName.value = "view-fade";
    }
    activeKey.value = next;
    nextTick(() => updateNavSlider(true));
  },
  { immediate: true },
);
</script>

<style scoped>
/* ================= 全站基础骨架：带色晕的底面 + 半透明顶栏 + 独立滚动内容区 ================= */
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

/* 顶栏不加 backdrop-filter：内容区在顶栏下沿自己滚动，没有东西从顶栏底下经过，模糊不出可见效果，
   却会让顶栏里的文字从亚像素抗锯齿变成灰度抗锯齿（100% 缩放下发虚）。真有内容从底下经过的浮层才磨砂 */
.global-header {
  flex: 0 0 var(--app-header-height);
  height: var(--app-header-height);
  background-color: var(--prism-header-bg);
  box-shadow: var(--prism-header-shadow);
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
  border-radius: 10px;
  padding: 4px 8px 4px 2px;
  transition: transform 140ms var(--ease-out), opacity var(--dur-fast) var(--ease-out);
}

.brand-lockup:active {
  transform: scale(0.97);
}

.brand-lockup:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.brand-emblem {
  width: 26px;
  height: 26px;
  flex-shrink: 0;
  color: var(--text-primary);
  filter: var(--brand-emblem-shadow);
  transition: transform 220ms var(--ease-out);
}

.brand-emblem-outer {
  transform-origin: 14px 14px;
  animation: emblem-orbit-cw 18s linear infinite;
}

.brand-emblem-inner {
  transform-origin: 14px 14px;
  animation: emblem-orbit-ccw 24s linear infinite;
}

.brand-emblem-dots {
  transform-origin: 14px 14px;
  animation: emblem-orbit-cw 12s linear infinite;
}

@keyframes emblem-orbit-cw {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

@keyframes emblem-orbit-ccw {
  from {
    transform: rotate(360deg);
  }
  to {
    transform: rotate(0deg);
  }
}

@media (hover: hover) {
  .brand-lockup:hover .brand-emblem {
    transform: scale(1.06);
  }
}

/* 新拟态浮雕字标：由 tokens.css 驱动，避免 Vue scoped :global(.dark-mode) 编译器坑 */
.brand-name {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
  font-size: 15.5px;
  line-height: 1;
  white-space: nowrap;
  color: var(--brand-text);
  text-shadow: var(--brand-text-shadow);
}

.brand-name-main {
  font-weight: 800;
  letter-spacing: 0.025em;
}

.brand-name-sub {
  font-weight: 600;
  letter-spacing: 0.04em;
  opacity: 0.84;
}

/* 居中导航胶囊条：凹槽轨道 + 悬浮厚亚克力镜片滑块（深色模式保持原有反色胶囊） */
.primary-nav {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 4px;
  border: 0;
  border-radius: var(--radius-pill);
  background-color: var(--prism-nav-rail-bg);
  box-shadow: var(--prism-nav-rail-shadow);
}

.nav-slider {
  position: absolute;
  top: 4px;
  bottom: 4px;
  left: 0;
  border-radius: var(--radius-pill);
  background: var(--prism-nav-pill-bg);
  box-shadow: var(--prism-nav-pill-shadow);
  pointer-events: none;
  z-index: 0;
  opacity: 1;
}

@supports ((mask-composite: exclude) or (-webkit-mask-composite: xor)) {
  .nav-slider::after,
  .theme-slider::after {
    content: "";
    position: absolute;
    inset: 0;
    border-radius: inherit;
    padding: 1.5px;
    pointer-events: none;
    background: var(--prism-nav-pill-edge);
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

.nav-slider.is-ready {
  transition:
    transform 260ms var(--ease-out),
    width 260ms var(--ease-out),
    opacity 180ms var(--ease-out);
}

.nav-slider.is-hidden {
  opacity: 0;
}

.nav-pill {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px 0 12px;
  border-radius: var(--radius-pill);
  text-decoration: none;
  color: var(--text-secondary);
  font-size: var(--fs-label);
  font-weight: 500;
  white-space: nowrap;
  -webkit-tap-highlight-color: transparent;
  transition:
    color var(--dur-fast) var(--ease-out),
    transform 140ms var(--ease-out);
}

.nav-pill:active {
  transform: scale(0.96);
}

.nav-pill:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

.nav-pill.is-active {
  color: var(--prism-nav-active-text);
  font-weight: 600;
}

.nav-running-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background-color: var(--accent-cyan);
  flex-shrink: 0;
  animation: pulse-soft 2.2s ease-in-out infinite;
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
  height: 36px;
  padding: 0 13px 0 11px;
  border: 1px solid transparent;
  border-radius: var(--radius-pill);
  background-color: var(--accent-primary-soft);
  box-shadow: var(--ctl-shadow);
  color: var(--accent-primary);
  font-family: inherit;
  font-size: var(--fs-caption);
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  -webkit-tap-highlight-color: transparent;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    transform 140ms var(--ease-out),
    box-shadow var(--dur-fast) var(--ease-out);
}

.task-pill:active {
  transform: scale(0.96);
  box-shadow: var(--ctl-pressed);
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
  animation: pulse-soft 2.2s ease-in-out infinite;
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
  transform-origin: top right;
  overscroll-behavior: contain;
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
  position: relative;
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0 13px 0 11px;
  border: 0;
  border-radius: var(--radius-pill);
  background: var(--prism-hdr-btn-bg);
  box-shadow: var(--prism-hdr-btn-shadow);
  color: var(--text-secondary);
  font-family: inherit;
  font-size: var(--fs-label);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  text-decoration: none;
  -webkit-tap-highlight-color: transparent;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out),
    box-shadow var(--dur-fast) var(--ease-out),
    transform 140ms var(--ease-out);
}

.header-icon-btn:active {
  transform: scale(0.96);
  box-shadow: var(--ctl-pressed);
}

.header-icon-btn.is-active {
  background: var(--prism-nav-pill-bg);
  box-shadow: var(--prism-nav-pill-shadow);
  color: var(--prism-nav-active-text);
  font-weight: 600;
}

.header-icon-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.theme-segmented {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border: 0;
  border-radius: var(--radius-pill);
  background-color: var(--prism-nav-rail-bg);
  box-shadow: var(--prism-nav-rail-shadow);
}

.theme-slider {
  position: absolute;
  top: 3px;
  bottom: 3px;
  left: 0;
  border-radius: var(--radius-pill);
  background: var(--prism-nav-pill-bg);
  box-shadow: var(--prism-nav-pill-shadow);
  pointer-events: none;
  z-index: 0;
}

.theme-slider.is-ready {
  transition:
    transform 240ms var(--ease-out),
    width 240ms var(--ease-out);
}

.theme-option {
  position: relative;
  z-index: 1;
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 11px 0 9px;
  border: 0;
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: var(--fs-caption);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  text-decoration: none;
  -webkit-tap-highlight-color: transparent;
  transition:
    color var(--dur-fast) var(--ease-out),
    transform 140ms var(--ease-out);
}

.theme-option:active {
  transform: scale(0.96);
}

.theme-option.is-selected {
  color: var(--prism-nav-active-text);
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

/* 方向感知页面过渡：退出快 (130ms)、进入柔和 (220ms)，微位移 8px 与顶部胶囊滑块同向 */
.view-fade-enter-active {
  transition: opacity 200ms var(--ease-out);
}
.view-fade-leave-active {
  transition: opacity 130ms var(--ease-out);
}
.view-fade-enter-from,
.view-fade-leave-to {
  opacity: 0;
}

.view-slide-forward-enter-active,
.view-slide-backward-enter-active {
  transition:
    opacity 220ms var(--ease-out),
    transform 220ms var(--ease-out);
}
.view-slide-forward-leave-active,
.view-slide-backward-leave-active {
  transition:
    opacity 130ms var(--ease-out),
    transform 130ms var(--ease-out);
}

.view-slide-forward-enter-from {
  opacity: 0;
  transform: translate3d(8px, 0, 0);
}
.view-slide-forward-leave-to {
  opacity: 0;
  transform: translate3d(-6px, 0, 0);
}

.view-slide-backward-enter-from {
  opacity: 0;
  transform: translate3d(-8px, 0, 0);
}
.view-slide-backward-leave-to {
  opacity: 0;
  transform: translate3d(6px, 0, 0);
}

/* 浮层从触发点轻展开（进 200ms、退 130ms） */
.popover-fade-enter-active {
  transition:
    opacity 200ms var(--ease-out),
    transform 200ms var(--ease-out);
}
.popover-fade-leave-active {
  transition:
    opacity 130ms var(--ease-out),
    transform 130ms var(--ease-out);
}
.popover-fade-enter-from,
.popover-fade-leave-to {
  opacity: 0;
  transform: translateY(-6px) scale(0.97);
}

@keyframes pulse-soft {
  0%, 100% {
    opacity: 1;
    box-shadow: 0 0 0 0 currentColor;
  }
  50% {
    opacity: 0.72;
    box-shadow: 0 0 0 3px transparent;
  }
}

@media (prefers-reduced-motion: reduce) {
  .view-slide-forward-enter-from,
  .view-slide-forward-leave-to,
  .view-slide-backward-enter-from,
  .view-slide-backward-leave-to,
  .popover-fade-enter-from,
  .popover-fade-leave-to {
    transform: none;
  }
  .brand-emblem-outer,
  .brand-emblem-inner,
  .brand-emblem-dots,
  .nav-running-dot,
  .task-pill-dot {
    animation: none;
  }
}

@media (hover: hover) {
  .nav-pill:not(.is-active):hover {
    color: var(--text-primary);
  }

  .header-icon-btn:not(.is-active):hover {
    color: var(--text-primary);
    box-shadow: var(--hdr-btn-hover-shadow);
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

  /* 中间一列是 1fr：胶囊不跟着拉满一行，按内容宽、居中 */
  .primary-nav {
    justify-self: center;
  }

  .brand-name,
  .nav-pill-label {
    display: none;
  }
}

.update-modal-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.update-modal-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 13px;
  color: var(--text-secondary);
}

.update-modal-notes {
  margin: 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 13px;
  line-height: 1.55;
  white-space: pre-wrap;
  max-height: 220px;
  overflow-y: auto;
}

.update-modal-hint {
  margin: 0;
  font-size: 13.5px;
  color: var(--text-secondary);
}

.update-modal-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 4px;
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
