<template>
  <n-modal
    :show="visible && !blocked"
    :mask-closable="false"
    :close-on-esc="false"
    :auto-focus="false"
    transform-origin="center"
  >
    <div class="setup-modal-card" role="dialog" aria-modal="true" aria-labelledby="addon-setup-title">
      <div class="setup-header">
        <div class="setup-badge">
          <Download :size="16" :stroke-width="2" aria-hidden="true" />
          <span>{{ pendingFlow ? "安装时勾选的可选组件" : "可选功能组件" }}</span>
        </div>
        <h2 id="addon-setup-title" class="setup-title">
          {{ pendingFlow ? "现在下载安装时勾选的组件吗" : "下载可选功能组件" }}
        </h2>
        <p class="setup-desc">
          <template v-if="pendingFlow">
            安装时勾了下面这些组件。安装包里不带它们，第一次启动时从网上下载。可以现在下，也可以跳过，以后在设置页的「可选功能组件」里装。
          </template>
          <template v-else>
            下面这些组件不在安装包里，从网上下载后装到扩展目录，装好立即生效，不用重启。
          </template>
        </p>
      </div>

      <!-- 还没开始：选要下载的组件 -->
      <div v-if="!showProgress" class="setup-block">
        <div class="section-row">
          <span class="section-label">要下载的组件</span>
          <span class="section-note">装到：{{ status.addons_dir || "—" }}</span>
        </div>
        <div
          v-for="name in targets"
          :key="name"
          class="addon-option"
          :class="{ 'is-selected': Boolean(selected[name]) }"
        >
          <n-checkbox
            :checked="Boolean(selected[name])"
            @update:checked="(checked) => (selected = toggleAddon(selected, name, checked))"
          >
            <div class="addon-text">
              <div class="addon-name-row">
                <span class="addon-name">{{ items[name]?.label || name }}</span>
                <n-tag size="tiny" :bordered="false">未安装</n-tag>
              </div>
              <div class="addon-sub">{{ items[name]?.description || "" }}</div>
              <div class="addon-meta">{{ items[name]?.size_hint || "" }}</div>
              <div v-if="name === 'embedding' && items[name] && !items[name].kb_ready" class="addon-meta">
                知识库内容（kb_data 文件夹）不在下载范围里，要自己放到 {{ items[name].kb_dir }}
              </div>
            </div>
          </n-checkbox>
        </div>
      </div>

      <!-- 开始之后：每个组件一行状态，加当前这一项的进度 -->
      <div v-else class="setup-block">
        <div v-for="name in job.requested" :key="name" class="step-row">
          <span class="step-dot" :class="`is-${stepState(job, name)}`" aria-hidden="true"></span>
          <span class="step-name">{{ items[name]?.label || name }}</span>
          <span class="step-state">{{ stepText(job, name) }}</span>
        </div>

        <template v-if="busy">
          <n-progress
            type="line"
            :percentage="percent"
            :show-indicator="false"
            :processing="percent === 0"
            :height="8"
          />
          <div class="progress-text" role="status">
            <span>{{ job.message }}</span>
            <span v-if="job.detail" class="mono">{{ job.detail }}</span>
            <span v-if="job.stage === 'downloading' && job.item_total" class="mono">
              {{ formatBytes(job.item_done) }} / {{ formatBytes(job.item_total) }}
              <template v-if="speed.bps">
                · {{ formatSpeed(speed.bps) }}
                <template v-if="speed.eta != null">，约剩 {{ formatDuration(speed.eta) }}</template>
              </template>
            </span>
            <span v-if="job.source" class="section-note">（{{ job.source }}）</span>
          </div>
        </template>

        <div v-else-if="job.stage === 'error'" class="verify-banner is-err" role="alert">
          <AlertCircle :size="15" class="banner-icon" />
          <div class="banner-text"><strong>没装成：</strong>{{ job.error }}</div>
        </div>
        <div v-else-if="job.stage === 'cancelled'" class="verify-banner is-err" role="status">
          <AlertCircle :size="15" class="banner-icon" />
          <div class="banner-text">{{ job.message }}</div>
        </div>
        <div v-else-if="job.stage === 'done'" class="verify-banner is-ok" role="status">
          <CheckCircle2 :size="15" class="banner-icon" />
          <div class="banner-text"><strong>装好了，已经生效。</strong>{{ doneNote }}</div>
        </div>
      </div>

      <div class="setup-footer">
        <button type="button" class="skip-link" :disabled="busy" @click="skip">
          {{ pendingFlow && job.stage === "idle" && !busy ? "暂不安装，以后在设置里装" : "关闭" }}
        </button>
        <div class="footer-actions">
          <n-button v-if="busy" secondary @click="cancel">取消下载</n-button>
          <n-button
            v-else-if="['error', 'cancelled'].includes(job.stage) && remaining.length"
            type="primary"
            @click="start(remaining)"
          >
            {{ job.stage === "error" ? "重试" : "接着下载" }}
          </n-button>
          <n-button v-else-if="showProgress" type="primary" @click="close">完成</n-button>
          <n-button v-else type="primary" :disabled="!chosen.length" @click="start(chosen)">开始下载</n-button>
        </div>
      </div>
    </div>
  </n-modal>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import axios from "axios";
import { useMessage } from "naive-ui";
import { AlertCircle, CheckCircle2, Download } from "lucide-vue-next";
import { installAuthInterceptor } from "../utils/desktopBridge";
import {
  ADDON_DEPENDS,
  chosenAddons,
  createSpeedTracker,
  formatBytes,
  formatDuration,
  formatSpeed,
  jobPercent,
  remainingAddons,
  stepState,
  stepText,
  toggleAddon,
} from "../utils/addonSetup";

const props = defineProps({
  // 别的引导窗口（CST 路径和数据库）正开着时先等它关掉
  blocked: { type: Boolean, default: false },
});
const emit = defineEmits(["completed", "visibility"]);

const message = useMessage();

const IDLE_JOB = () => ({ stage: "idle", running: false, requested: [], finished: [] });

const visible = ref(false);
const status = ref({ addons_dir: "", items: {}, pending: [], selection: null });
const job = ref(IDLE_JOB());
// 这次让用户选的组件
const targets = ref([]);
const selected = ref({});
// true：安装时勾了、没装，启动时来问；false：从设置页打开
const pendingFlow = ref(false);
const speed = ref({ bps: null, eta: null });

let timer = null;
// 启动时发现有待装的组件，只自动开一次
let autoOpened = false;
const tracker = createSpeedTracker();

const busy = computed(() => Boolean(job.value.running));
const items = computed(() => status.value.items || {});
const chosen = computed(() => chosenAddons(selected.value));
const remaining = computed(() => remainingAddons(job.value));
const percent = computed(() => jobPercent(job.value));
const showProgress = computed(() => busy.value || job.value.stage !== "idle");
const doneNote = computed(() => {
  if (job.value.requested.includes("embedding") && items.value.embedding && !items.value.embedding.kb_ready) {
    return "知识库内容（kb_data）还没放进去，放好之前检索查不到东西。";
  }
  return "";
});

watch(visible, (value) => emit("visibility", value));

const fetchStatus = async () => {
  const res = await axios.get("/api/setup/addons");
  status.value = res.data;
  job.value = res.data.job || IDLE_JOB();
};

const stopPolling = () => {
  if (timer) {
    clearTimeout(timer);
    timer = null;
  }
};

const startPolling = () => {
  stopPolling();
  const tick = async () => {
    try {
      await fetchStatus();
      speed.value = job.value.stage === "downloading" ? tracker.push(job.value) : { bps: null, eta: null };
      if (!job.value.running) {
        return;
      }
    } catch {
      // 后端一时没应答，下一轮再问
    }
    timer = setTimeout(tick, 800);
  };
  timer = setTimeout(tick, 400);
};

const show = async (names, { pending = false, keepJob = false } = {}) => {
  pendingFlow.value = pending;
  targets.value = names;
  const next = {};
  for (const name of names) next[name] = true;
  selected.value = next;
  if (!keepJob) {
    job.value = IDLE_JOB();
    speed.value = { bps: null, eta: null };
  }
  visible.value = true;
};

const close = () => {
  stopPolling();
  visible.value = false;
  const installed = job.value.stage === "done";
  if (installed) window.dispatchEvent(new CustomEvent("hpm-addons-changed", { detail: { installed: true } }));
  emit("completed", installed);
};

const skip = async () => {
  if (busy.value) return;
  if (pendingFlow.value && job.value.stage === "idle" && targets.value.length) {
    try {
      await axios.post("/api/setup/addons/dismiss", { names: targets.value });
    } catch {
      // 没记上也不拦着，大不了下次启动再问一遍
    }
  }
  close();
};

const start = async (names) => {
  if (!names.length || busy.value) return;
  try {
    const res = await axios.post("/api/setup/addons/install", { names });
    job.value = res.data.job;
    tracker.reset();
    speed.value = { bps: null, eta: null };
    startPolling();
  } catch (err) {
    message.error(err.response?.data?.message || `没能开始下载：${err.message}`);
  }
};

const cancel = async () => {
  try {
    await axios.post("/api/setup/addons/cancel");
  } catch (err) {
    message.error(err.response?.data?.message || `没能取消：${err.message}`);
  }
};

const maybeAutoOpen = () => {
  if (props.blocked || autoOpened || visible.value) return;
  const pendingNames = status.value.pending || [];
  if (!pendingNames.length) return;
  autoOpened = true;
  show(pendingNames, { pending: true });
};

// 设置页的「下载安装」：把要用的前提组件带上，已经装好的不算
const open = async (names) => {
  try {
    await fetchStatus();
  } catch (err) {
    message.error(err.response?.data?.detail || `读取组件状态失败：${err.message}`);
    return;
  }
  if (job.value.running) {
    await show(job.value.requested, { keepJob: true });
    startPolling();
    return;
  }
  const wanted = [...new Set((names || []).flatMap((name) => [...(ADDON_DEPENDS[name] || []), name]))]
    .filter((name) => !items.value[name]?.available);
  if (!wanted.length) {
    message.info("这些组件已经装好了，不用再装。");
    return;
  }
  autoOpened = true;
  await show(wanted);
};

watch(() => props.blocked, (value) => {
  if (!value) maybeAutoOpen();
});

onMounted(async () => {
  installAuthInterceptor();
  try {
    await fetchStatus();
  } catch {
    return;
  }
  if (job.value.running) {
    // 上次下载到一半时刷新了页面：接着把进度显示出来
    autoOpened = true;
    await show(job.value.requested, { keepJob: true });
    startPolling();
    return;
  }
  maybeAutoOpen();
});

onBeforeUnmount(stopPolling);

defineExpose({ open });
</script>

<style scoped>
.setup-modal-card {
  width: min(620px, calc(100vw - 32px));
  max-height: calc(100vh - 48px);
  overflow-y: auto;
  padding: 26px 28px;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-overlay);
  color: var(--text-primary);
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.setup-header {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.setup-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  width: fit-content;
  padding: 4px 10px;
  border-radius: var(--radius-pill);
  background-color: var(--accent-primary-soft);
  color: var(--accent-primary);
  font-size: var(--fs-caption);
  font-weight: 600;
}

.setup-title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.01em;
}

.setup-desc {
  margin: 0;
  font-size: var(--fs-body);
  line-height: 1.55;
  color: var(--text-secondary);
}

.setup-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border-radius: var(--radius-card);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.section-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.section-label {
  font-size: var(--fs-label);
  font-weight: 600;
  color: var(--text-primary);
}

.section-note {
  font-size: 12.5px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.addon-option {
  padding: 10px 12px;
  border-radius: var(--radius-control);
  border: 1px solid var(--border-default);
  background-color: var(--surface-card);
  transition:
    border-color var(--dur-fast) var(--ease-out),
    background-color var(--dur-fast) var(--ease-out);
}

.addon-option.is-selected {
  border-color: var(--accent-primary-solid);
  background-color: var(--accent-primary-soft);
}

.addon-text {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding-top: 1px;
}

.addon-name-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.addon-name {
  font-size: var(--fs-body);
  font-weight: 600;
}

.addon-sub {
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--text-secondary);
}

.addon-meta {
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--text-muted);
  word-break: break-all;
}

.step-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-caption);
}

.step-dot {
  flex-shrink: 0;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  border: 1.5px solid var(--border-default);
  background-color: transparent;
}

.step-dot.is-active {
  border-color: var(--accent-primary-solid);
  background-color: var(--accent-primary-solid);
}

.step-dot.is-done {
  border-color: #157347;
  background-color: #157347;
}

.step-dot.is-error,
.step-dot.is-cancelled {
  border-color: #c81e1e;
  background-color: #c81e1e;
}

:global(.dark-mode) .step-dot.is-done {
  border-color: #34d399;
  background-color: #34d399;
}

:global(.dark-mode) .step-dot.is-error,
:global(.dark-mode) .step-dot.is-cancelled {
  border-color: #f87171;
  background-color: #f87171;
}

.step-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-primary);
}

.step-state {
  flex-shrink: 0;
  color: var(--text-muted);
}

.progress-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--text-secondary);
}

.mono {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-muted);
}

.verify-banner {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--radius-control);
  font-size: var(--fs-caption);
  line-height: 1.5;
}

.verify-banner.is-ok {
  background-color: rgba(21, 115, 71, 0.11);
  color: #157347;
}

:global(.dark-mode) .verify-banner.is-ok {
  background-color: rgba(52, 211, 153, 0.12);
  color: #34d399;
}

.verify-banner.is-err {
  background-color: rgba(200, 30, 30, 0.1);
  color: #c81e1e;
}

:global(.dark-mode) .verify-banner.is-err {
  background-color: rgba(248, 113, 113, 0.12);
  color: #f87171;
}

.banner-icon {
  flex-shrink: 0;
  margin-top: 2px;
}

.banner-text {
  word-break: break-word;
  flex: 1;
  white-space: pre-line;
}

.setup-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 8px;
  border-top: 1px solid var(--table-divider);
}

.skip-link {
  appearance: none;
  border: 0;
  background: transparent;
  padding: 4px 2px;
  font-family: inherit;
  font-size: var(--fs-caption);
  color: var(--text-muted);
  cursor: pointer;
}

.skip-link:hover {
  color: var(--text-secondary);
  text-decoration: underline;
}

.skip-link:disabled {
  cursor: default;
  text-decoration: none;
  color: var(--text-muted);
}

.footer-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
</style>
