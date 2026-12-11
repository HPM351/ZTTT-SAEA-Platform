<template>
  <!-- 折叠态轻量浮标（仅在未禁用浮标且收起时显示） -->
  <button
    v-if="!visible && showFloatingTrigger"
    type="button"
    class="ai-collapsed-fab"
    title="打开 AI 优化助手 (Ctrl+J)"
    aria-label="打开 AI 优化助手"
    @click="$emit('open')"
  >
    <Sparkles :size="16" :stroke-width="1.9" aria-hidden="true" />
    <span>AI 助手</span>
  </button>

  <Teleport to="body">
    <transition name="ai-scrim-fade">
      <div
        v-if="visible && isFocusMode"
        class="ai-focus-scrim"
        aria-hidden="true"
        @click="isFocusMode = false"
      />
    </transition>

    <transition name="ai-panel-slide">
      <aside
        v-if="visible"
        ref="panelRef"
        class="ai-studio"
        :class="{
          'is-focus': isFocusMode,
          'is-resizing': isResizing,
        }"
        :style="panelInlineStyle"
        role="dialog"
        aria-label="AI 优化助手"
      >
        <!-- 左侧拖拽调宽热区（仅侧栏停靠态生效） -->
        <div
          v-if="!isFocusMode"
          class="ai-resize-handle"
          title="左右拖拽调整宽度"
          @mousedown.prevent="startResize"
        >
          <span class="ai-resize-bar" aria-hidden="true" />
        </div>

        <!-- 顶部工具栏 -->
        <header class="ai-header">
          <div class="ai-header-left">
            <div class="ai-badge-icon" aria-hidden="true">
              <Sparkles :size="15" :stroke-width="1.9" />
            </div>
            <div class="ai-title-stack">
              <span class="ai-title">AI 优化助手</span>
              <span class="ai-subtitle" :title="displayContext">
                {{ displayContext }}
              </span>
            </div>
          </div>

          <div class="ai-header-actions">
            <span class="ai-readonly-pill">只读快照</span>
            <button
              v-if="messages.length > 0"
              type="button"
              class="ai-tool-btn"
              :disabled="loading || clearingConversation"
              title="清空当前任务对话"
              aria-label="清空当前任务对话"
              @click="clearConversation"
            >
              <Trash2 :size="15" :stroke-width="1.8" />
            </button>
            <button
              type="button"
              class="ai-tool-btn"
              :title="isFocusMode ? '退回右侧停靠栏' : '展开居中宽屏阅读'"
              :aria-label="isFocusMode ? '退回右侧停靠栏' : '展开居中宽屏阅读'"
              @click="toggleFocusMode"
            >
              <Minimize2 v-if="isFocusMode" :size="15" :stroke-width="1.85" />
              <Maximize2 v-else :size="15" :stroke-width="1.85" />
            </button>
            <button
              type="button"
              class="ai-tool-btn"
              title="收起 (Esc)"
              aria-label="收起 AI 优化助手"
              @click="$emit('close')"
            >
              <X :size="16" :stroke-width="1.9" />
            </button>
          </div>
        </header>

        <!-- 文档流对话主体 -->
        <div
          ref="chatContainer"
          class="ai-thread"
          @scroll="onThreadScroll"
          @click="onThreadDelegatedClick"
        >
          <div class="ai-thread-inner">
            <!-- 空状态 + 场景化快捷提问 -->
            <div v-if="messages.length === 0" class="ai-empty">
              <div class="ai-empty-emblem" aria-hidden="true">
                <Sparkles :size="20" :stroke-width="1.8" />
              </div>
              <h3 class="ai-empty-title">
                {{ taskId ? "基于当前任务快照进行深度分析" : "尚未选定实验任务" }}
              </h3>
              <p class="ai-empty-desc">
                {{
                  taskId
                    ? "助手会自动读取当前任务的样本数、Top 5 最优解、最近评估轨迹及配置边界，支持 Markdown 对比表格与实时流式输出。"
                    : "请先在工作台启动任务或加载一条历史任务记录，即可开始对话分析。"
                }}
              </p>

              <div v-if="taskId" class="ai-quick-prompts">
                <button
                  v-for="prompt in QUICK_PROMPTS"
                  :key="prompt"
                  type="button"
                  class="ai-prompt-chip"
                  @click="askPrompt(prompt)"
                >
                  <span>{{ prompt }}</span>
                  <ArrowUpRight :size="14" :stroke-width="1.8" class="chip-arrow" aria-hidden="true" />
                </button>
              </div>
            </div>

            <!-- 消息流：用户紧凑胶囊 + AI 全宽文档流 -->
            <template v-for="(msg, i) in messages" :key="msg.id || i">
              <!-- 用户提问 -->
              <div v-if="msg.role === 'user'" class="turn-user">
                <div class="user-bubble">{{ msg.content }}</div>
              </div>

              <!-- AI 文档流回复 -->
              <article v-else class="turn-ai" :class="{ 'is-error': msg.error }">
                <div class="ai-turn-head">
                  <span class="ai-turn-dot" :class="{ 'is-streaming': msg.streaming }" aria-hidden="true" />
                  <span class="ai-turn-name">HPM-OPT 助手</span>
                  <span v-if="msg.model" class="ai-turn-model">
                    {{ msg.model }}<template v-if="msg.thinkingEffort && msg.thinkingEffort !== 'auto'"> · {{ effortLabel(msg.thinkingEffort) }}</template>
                  </span>
                  <span v-if="msg.streaming" class="ai-turn-state">
                    {{ msg.content ? "正在生成…" : msg.reasoning ? "正在思考…" : "正在读取快照…" }}
                  </span>
                </div>

                <!-- 折叠式：已查阅的任务快照依据 -->
                <details
                  v-if="msg.contextFacts && msg.contextFacts.length"
                  class="ai-disclosure"
                >
                  <summary class="ai-disclosure-summary">
                    <Database :size="13" :stroke-width="1.8" aria-hidden="true" />
                    <span>已查阅任务快照（{{ msg.contextFacts.length }} 项依据）</span>
                    <ChevronDown :size="13" class="disclosure-chevron" aria-hidden="true" />
                  </summary>
                  <ul class="ai-facts-list">
                    <li v-for="(fact, fi) in msg.contextFacts" :key="fi">{{ fact }}</li>
                  </ul>
                </details>

                <!-- 折叠式：推理模型思考过程 -->
                <details
                  v-if="msg.reasoning"
                  class="ai-disclosure ai-disclosure--reasoning"
                  :open="msg.streaming && !msg.content"
                >
                  <summary class="ai-disclosure-summary">
                    <Brain :size="13" :stroke-width="1.8" aria-hidden="true" />
                    <span>{{ msg.streaming && !msg.content ? "思考中…" : "思考过程" }}</span>
                    <ChevronDown :size="13" class="disclosure-chevron" aria-hidden="true" />
                  </summary>
                  <div class="ai-reasoning-body">{{ msg.reasoning }}</div>
                </details>

                <!-- 正文 Markdown 渲染（全宽文档排版） -->
                <div
                  v-if="msg.content"
                  class="ai-md-body"
                  :class="{ 'is-streaming': msg.streaming }"
                  v-html="renderSafeMarkdown(msg.content)"
                />

                <!-- 首字到达前的轻呼吸占位 -->
                <div v-else-if="msg.streaming" class="ai-thinking-dots" aria-label="生成中">
                  <span /><span /><span />
                </div>

                <!-- 回复底部轻量操作条 -->
                <div v-if="!msg.streaming && msg.content" class="ai-turn-actions">
                  <button
                    type="button"
                    class="ai-action-btn"
                    @click="copyReply(msg, i)"
                  >
                    <Check v-if="copiedIndex === i" :size="13" :stroke-width="2" />
                    <Copy v-else :size="13" :stroke-width="1.8" />
                    <span>{{ copiedIndex === i ? "已复制" : "复制" }}</span>
                  </button>
                  <button
                    v-if="i === messages.length - 1 && !loading && !clearingConversation"
                    type="button"
                    class="ai-action-btn"
                    @click="regenerateLast"
                  >
                    <RotateCcw :size="13" :stroke-width="1.8" />
                    <span>再次提问</span>
                  </button>
                </div>
              </article>
            </template>
          </div>
        </div>

        <!-- 底部自适应多行输入舱 -->
        <footer class="ai-composer-wrap">
          <div class="ai-composer-inner">
            <div class="ai-composer-box" :class="{ 'is-no-task': !taskId }">
              <textarea
                ref="inputRef"
                v-model="inputText"
                class="ai-textarea"
                :placeholder="taskId ? '输入问题（Enter 发送，Shift+Enter 换行）…' : '请先在工作台选择或启动一个任务'"
                :disabled="!taskId"
                rows="1"
                @input="autoResizeTextarea"
                @keydown.enter.exact.prevent="sendMessage"
              />
              <div class="ai-composer-bar">
                <div class="ai-composer-controls">
                  <n-select
                    v-model:value="selectedModelKey"
                    class="ai-model-select"
                    size="tiny"
                    filterable
                    :loading="refreshingOptions"
                    :title="selectedModelTitle"
                    :options="modelSelectOptions"
                    :disabled="loading || (!refreshingOptions && modelSelectOptions.length === 0)"
                    :placeholder="refreshingOptions ? '拉取模型中…' : chatOptionsError || (chatOptionsLoaded ? '暂无可选模型' : '加载模型…')"
                    :consistent-menu-width="false"
                    @update:show="(show) => show && loadChatOptions(false)"
                    @update:value="onModelSelected"
                  />
                  <button
                    type="button"
                    class="ai-refresh-models-btn"
                    :disabled="loading || refreshingOptions"
                    title="重新从已配置厂商拉取最新模型列表"
                    aria-label="刷新模型列表"
                    @click="loadChatOptions(true)"
                  >
                    <RefreshCw :size="12" :stroke-width="2" :class="{ 'is-spinning': refreshingOptions }" />
                  </button>
                  <n-select
                    v-model:value="selectedEffort"
                    class="ai-effort-select"
                    size="tiny"
                    :options="effortSelectOptions"
                    :disabled="loading"
                    :consistent-menu-width="false"
                    @update:value="onEffortSelected"
                  />
                </div>
                <button
                  v-if="loading"
                  type="button"
                  class="ai-stop-btn"
                  title="停止生成"
                  @click="stopStreaming"
                >
                  <Square :size="12" :stroke-width="2.2" />
                  <span>停止</span>
                </button>
                <button
                  v-else
                  type="button"
                  class="ai-send-btn"
                  :disabled="!taskId || clearingConversation || !inputText.trim()"
                  title="发送 (Enter)"
                  aria-label="发送"
                  @click="sendMessage"
                >
                  <ArrowUp :size="15" :stroke-width="2.2" />
                </button>
              </div>
            </div>
          </div>
        </footer>
      </aside>
    </transition>
  </Teleport>
</template>

<script setup>
import { ref, computed, watch, nextTick, onMounted, onBeforeUnmount } from "vue";
import { useMessage } from "naive-ui";
import {
  ArrowUp,
  ArrowUpRight,
  Brain,
  Check,
  ChevronDown,
  Copy,
  Database,
  Maximize2,
  Minimize2,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Square,
  Trash2,
  X,
} from "lucide-vue-next";
import { renderSafeMarkdown } from "../utils/safeMarkdown";

const props = defineProps({
  visible: Boolean,
  taskId: String,
  contextLabel: String,
  showFloatingTrigger: {
    type: Boolean,
    default: true,
  },
});

const emit = defineEmits(["open", "close"]);
const toast = useMessage();

const QUICK_PROMPTS = [
  "总结当前任务的整体进展与最优解",
  "用表格对比前 3 个高分样本的参数与指标差异",
  "分析最近几步是否存在停滞或约束拦截",
  "结合现有数据，给出下一步参数范围或策略建议",
];

const WIDTH_STORAGE_KEY = "hpm_ai_drawer_width";
const MODEL_STORAGE_KEY = "hpm_ai_chat_model";
const EFFORT_STORAGE_KEY = "hpm_ai_chat_effort";
const MODEL_KEY_SEP = "::";
const MIN_WIDTH = 380;
const MAX_WIDTH = 860;
const DEFAULT_WIDTH = 480;

const DEFAULT_EFFORTS = [
  { value: "auto", label: "默认" },
  { value: "off", label: "关闭" },
  { value: "low", label: "低" },
  { value: "high", label: "高" },
  { value: "max", label: "极高" },
];

const readStoredStr = (key, fallback = "") => {
  try {
    return localStorage.getItem(key) || fallback;
  } catch {
    return fallback;
  }
};

const chatGroups = ref([]);
const chatEfforts = ref([...DEFAULT_EFFORTS]);
const chatOptionsLoaded = ref(false);
const chatOptionsError = ref("");
const refreshingOptions = ref(false);
const selectedModelKey = ref(readStoredStr(MODEL_STORAGE_KEY, "") || null);
const selectedEffort = ref(readStoredStr(EFFORT_STORAGE_KEY, "auto") || "auto");

const effortLabel = (val) => {
  const found = chatEfforts.value.find((item) => item.value === val);
  return found ? `思考:${found.label}` : "";
};

const shortGroupLabel = (label) => {
  const s = String(label || "").trim();
  const m = s.match(/（(?:共用顾问|独立)\s*·\s*([^）]+)）/) || s.match(/（([^）]+)）/);
  return m ? m[1].trim() : s;
};

const modelSelectOptions = computed(() => {
  const counts = new Map();
  for (const group of chatGroups.value) {
    for (const m of group.models || []) {
      counts.set(m, (counts.get(m) || 0) + 1);
    }
  }
  return chatGroups.value.map((group) => {
    const shortName = shortGroupLabel(group.label);
    return {
      type: "group",
      label: group.label,
      key: group.provider_id,
      children: (group.models || []).map((m) => ({
        label: (counts.get(m) || 0) > 1 ? `${m} (${shortName})` : m,
        value: `${group.provider_id}${MODEL_KEY_SEP}${m}`,
      })),
    };
  });
});

const selectedModelTitle = computed(() => {
  const { provider_id, model } = parseSelectedModel();
  if (!model) return "选择前端助手对话模型";
  const grp = chatGroups.value.find((g) => g.provider_id === provider_id);
  return grp ? `${grp.label} · ${model}` : model;
});

const effortSelectOptions = computed(() =>
  chatEfforts.value.map((item) => ({
    label: `思考 · ${item.label}`,
    value: item.value,
  }))
);

const parseSelectedModel = () => {
  const raw = String(selectedModelKey.value || "");
  const sep = raw.indexOf(MODEL_KEY_SEP);
  if (sep <= 0) return { provider_id: undefined, model: undefined };
  return {
    provider_id: raw.slice(0, sep),
    model: raw.slice(sep + MODEL_KEY_SEP.length),
  };
};

const onModelSelected = (val) => {
  try {
    if (val) localStorage.setItem(MODEL_STORAGE_KEY, String(val));
    else localStorage.removeItem(MODEL_STORAGE_KEY);
  } catch {}
};

const onEffortSelected = (val) => {
  try {
    if (val) localStorage.setItem(EFFORT_STORAGE_KEY, String(val));
  } catch {}
};

const loadChatOptions = async (forceRefresh = false) => {
  if (refreshingOptions.value) return;
  refreshingOptions.value = true;
  chatOptionsError.value = "";
  try {
    const url = forceRefresh ? "/api/llm/chat_options?refresh=1" : "/api/llm/chat_options";
    const res = await fetch(url);
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (!Array.isArray(data?.groups)) throw new Error();
    chatGroups.value = data.groups;
    if (Array.isArray(data.efforts) && data.efforts.length > 0) {
      chatEfforts.value = data.efforts;
    }
    const validKeys = new Set();
    for (const g of chatGroups.value) {
      for (const m of g.models || []) {
        validKeys.add(`${g.provider_id}${MODEL_KEY_SEP}${m}`);
      }
    }
    const stored = selectedModelKey.value;
    if (!stored || !validKeys.has(stored)) {
      const defKey =
        data.default_provider_id && data.default_model
          ? `${data.default_provider_id}${MODEL_KEY_SEP}${data.default_model}`
          : Array.from(validKeys)[0] || null;
      selectedModelKey.value = defKey;
    }
    const storedEff = readStoredStr(EFFORT_STORAGE_KEY, "");
    const validEfforts = new Set(chatEfforts.value.map((e) => e.value));
    if (!storedEff || !validEfforts.has(storedEff)) {
      selectedEffort.value = validEfforts.has(data.default_effort) ? data.default_effort : "auto";
    }
  } catch {
    chatOptionsError.value = "模型列表读取失败，可重试";
    if (forceRefresh) toast.error(chatOptionsError.value);
  } finally {
    refreshingOptions.value = false;
    chatOptionsLoaded.value = true;
  }
};

const readStoredWidth = () => {
  try {
    const raw = Number(localStorage.getItem(WIDTH_STORAGE_KEY));
    if (Number.isFinite(raw) && raw >= MIN_WIDTH && raw <= MAX_WIDTH) return raw;
  } catch {}
  return DEFAULT_WIDTH;
};

const drawerWidth = ref(readStoredWidth());
const isFocusMode = ref(false);
const isResizing = ref(false);

const messages = ref([]);
const inputText = ref("");
const loading = ref(false);
const clearingTasks = ref(new Set());
const clearingConversation = computed(() => clearingTasks.value.has(props.taskId));
const copiedIndex = ref(-1);
const stickToBottom = ref(true);

const panelRef = ref(null);
const chatContainer = ref(null);
const inputRef = ref(null);

let revision = 0;
let activeAbortController = null;
let copyResetTimer = null;
let msgSeq = 0;

const nextMsgId = () => `m_${++msgSeq}_${Date.now()}`;

const displayContext = computed(() => {
  const label = String(props.contextLabel || "").trim();
  const id = String(props.taskId || "").trim();
  if (label && id && label !== id) return `${label} · ${id}`;
  return label || id || "未绑定任务";
});

const panelInlineStyle = computed(() => {
  if (isFocusMode.value) return {};
  return {
    width: `${drawerWidth.value}px`,
  };
});

const toggleFocusMode = () => {
  isFocusMode.value = !isFocusMode.value;
};

// ================= 左侧拖拽调宽 =================
let resizeStartX = 0;
let resizeStartWidth = DEFAULT_WIDTH;

const onResizeMove = (event) => {
  if (!isResizing.value) return;
  const maxAllowed = Math.min(MAX_WIDTH, Math.floor(window.innerWidth * 0.78));
  const delta = resizeStartX - event.clientX;
  const next = Math.max(MIN_WIDTH, Math.min(maxAllowed, Math.round(resizeStartWidth + delta)));
  drawerWidth.value = next;
};

const stopResize = () => {
  if (!isResizing.value) return;
  isResizing.value = false;
  document.body.style.userSelect = "";
  document.body.style.cursor = "";
  window.removeEventListener("mousemove", onResizeMove);
  window.removeEventListener("mouseup", stopResize);
  try {
    localStorage.setItem(WIDTH_STORAGE_KEY, String(drawerWidth.value));
  } catch {}
};

const startResize = (event) => {
  isResizing.value = true;
  resizeStartX = event.clientX;
  resizeStartWidth = drawerWidth.value;
  document.body.style.userSelect = "none";
  document.body.style.cursor = "col-resize";
  window.addEventListener("mousemove", onResizeMove);
  window.addEventListener("mouseup", stopResize);
};

// ================= 全局快捷键：Ctrl+J 开关 / Esc 退回或收起 =================
const onGlobalKeydown = (event) => {
  if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "j") {
    event.preventDefault();
    if (props.visible) emit("close");
    else emit("open");
    return;
  }
  if (event.key === "Escape" && props.visible) {
    if (isFocusMode.value) {
      isFocusMode.value = false;
    } else {
      emit("close");
    }
  }
};

const onSettingsUpdated = () => {
  loadChatOptions();
};

onMounted(() => {
  window.addEventListener("keydown", onGlobalKeydown);
  window.addEventListener("hpm-llm-settings-updated", onSettingsUpdated);
  loadChatOptions();
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onGlobalKeydown);
  window.removeEventListener("hpm-llm-settings-updated", onSettingsUpdated);
  stopResize();
  stopStreaming();
  if (copyResetTimer) window.clearTimeout(copyResetTimer);
});

// ================= 输入框自适应高度 =================
const autoResizeTextarea = () => {
  const el = inputRef.value;
  if (!el) return;
  el.style.height = "auto";
  el.style.height = `${Math.min(144, Math.max(24, el.scrollHeight))}px`;
};

const onThreadScroll = () => {
  const el = chatContainer.value;
  if (!el) return;
  stickToBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 90;
};

const scrollToBottom = (force = false) => {
  nextTick(() => {
    const el = chatContainer.value;
    if (!el) return;
    if (force || stickToBottom.value) {
      el.scrollTop = el.scrollHeight;
    }
  });
};

// ================= 会话生命周期与历史加载 =================
const normalizeStoredMessage = (raw) => {
  const facts = Array.isArray(raw.contextFacts)
    ? raw.contextFacts
    : Array.isArray(raw.toolCalls)
      ? raw.toolCalls
      : [];
  return {
    id: nextMsgId(),
    role: raw.role === "user" ? "user" : "ai",
    content: String(raw.content || ""),
    reasoning: String(raw.reasoning || ""),
    contextFacts: facts,
    streaming: false,
    error: Boolean(raw.error),
  };
};

watch(
  () => props.taskId,
  () => {
    stopStreaming();
    revision++;
    messages.value = [];
    inputText.value = "";
    loading.value = false;
    nextTick(autoResizeTextarea);
    if (props.visible && props.taskId) loadHistory();
  },
  { immediate: true },
);

watch(
  () => props.visible,
  async (v) => {
    if (v) {
      loadChatOptions();
      await nextTick();
      autoResizeTextarea();
      inputRef.value?.focus();
      if (messages.value.length === 0 && props.taskId) loadHistory();
      scrollToBottom(true);
    }
  },
);

async function loadHistory() {
  if (!props.taskId) return;
  const version = ++revision;
  try {
    const res = await fetch(`/api/llm/history/${encodeURIComponent(props.taskId)}`);
    const data = await res.json();
    if (version === revision && data.status === "success" && Array.isArray(data.messages)) {
      messages.value = data.messages.map(normalizeStoredMessage);
      scrollToBottom(true);
    }
  } catch {}
}

async function clearConversation() {
  const taskId = props.taskId;
  if (!taskId || loading.value || clearingConversation.value) return;
  clearingTasks.value.add(taskId);
  try {
    const res = await fetch(`/api/llm/history/${encodeURIComponent(taskId)}`, { method: "DELETE" });
    const result = await res.json();
    if (!res.ok || result.status !== "success") throw new Error(result.message || `HTTP ${res.status}`);
    if (props.taskId === taskId) {
      revision++;
      messages.value = [];
    }
  } catch (err) {
    if (props.taskId === taskId) toast.error(`清空对话失败：${err.message}`);
  } finally {
    clearingTasks.value.delete(taskId);
  }
}

function stopStreaming() {
  if (activeAbortController) {
    activeAbortController.abort();
    activeAbortController = null;
  }
  loading.value = false;
  const last = messages.value[messages.value.length - 1];
  if (last && last.streaming) {
    last.streaming = false;
    if (!last.content) {
      last.content = "已停止生成。";
    }
  }
}

// ================= SSE 流式解析与发送 =================
function parseSseFrames(buffer, onFrame) {
  let remaining = buffer;
  let sepIdx = remaining.indexOf("\n\n");
  while (sepIdx !== -1) {
    const rawBlock = remaining.slice(0, sepIdx);
    remaining = remaining.slice(sepIdx + 2);
    let eventName = "token";
    const dataLines = [];
    for (const rawLine of rawBlock.split("\n")) {
      const line = rawLine.replace(/\r$/, "");
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (dataLines.length > 0) {
      try {
        onFrame(eventName, JSON.parse(dataLines.join("\n")));
      } catch {
        // Ignore malformed partial frame
      }
    }
    sepIdx = remaining.indexOf("\n\n");
  }
  return remaining;
}

const askPrompt = (text) => {
  if (!props.taskId || loading.value) return;
  inputText.value = text;
  sendMessage();
};

const regenerateLast = () => {
  if (loading.value || !props.taskId) return;
  // Find the most recent user message and resend
  for (let idx = messages.value.length - 1; idx >= 0; idx--) {
    if (messages.value[idx].role === "user") {
      const lastQuestion = messages.value[idx].content;
      inputText.value = lastQuestion;
      sendMessage();
      return;
    }
  }
};

async function sendMessage() {
  const text = inputText.value.trim();
  if (!text || loading.value || clearingConversation.value || !props.taskId) return;

  const version = ++revision;
  messages.value.push({
    id: nextMsgId(),
    role: "user",
    content: text,
  });

  const { provider_id, model } = parseSelectedModel();
  const thinking_effort = selectedEffort.value || "auto";

  const aiMsg = {
    id: nextMsgId(),
    role: "ai",
    content: "",
    reasoning: "",
    contextFacts: [],
    model: model || "",
    thinkingEffort: thinking_effort,
    streaming: true,
    error: false,
  };
  messages.value.push(aiMsg);
  const reactiveAiMsg = messages.value[messages.value.length - 1];

  inputText.value = "";
  nextTick(autoResizeTextarea);
  loading.value = true;
  stickToBottom.value = true;
  scrollToBottom(true);

  const controller = new AbortController();
  activeAbortController = controller;

  try {
    const reqBody = {
      task_id: props.taskId,
      message: text,
      thinking_effort,
    };
    if (provider_id) reqBody.provider_id = provider_id;
    if (model) reqBody.model = model;

    const res = await fetch("/api/llm/discuss/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(reqBody),
      signal: controller.signal,
    });

    if (!res.ok || !res.body) {
      throw new Error(`服务返回异常状态（HTTP ${res.status}）`);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let sseBuffer = "";

    const handleFrame = (eventName, payload) => {
      if (version !== revision) return;
      if (eventName === "status") {
        if (Array.isArray(payload.facts)) {
          reactiveAiMsg.contextFacts = payload.facts;
        }
        if (typeof payload.model === "string" && payload.model) {
          reactiveAiMsg.model = payload.model;
        }
        if (typeof payload.thinking_effort === "string" && payload.thinking_effort) {
          reactiveAiMsg.thinkingEffort = payload.thinking_effort;
        }
      } else if (eventName === "reasoning") {
        if (typeof payload.delta === "string") {
          reactiveAiMsg.reasoning += payload.delta;
          scrollToBottom(false);
        }
      } else if (eventName === "token") {
        if (typeof payload.delta === "string") {
          reactiveAiMsg.content += payload.delta;
          scrollToBottom(false);
        }
      } else if (eventName === "done") {
        if (typeof payload.reply === "string" && !reactiveAiMsg.content) {
          reactiveAiMsg.content = payload.reply;
        }
        if (typeof payload.reasoning === "string" && !reactiveAiMsg.reasoning) {
          reactiveAiMsg.reasoning = payload.reasoning;
        }
        if (Array.isArray(payload.context_facts)) {
          reactiveAiMsg.contextFacts = payload.context_facts;
        }
        if (typeof payload.model === "string" && payload.model) {
          reactiveAiMsg.model = payload.model;
        }
        if (typeof payload.thinking_effort === "string" && payload.thinking_effort) {
          reactiveAiMsg.thinkingEffort = payload.thinking_effort;
        }
        reactiveAiMsg.streaming = false;
      } else if (eventName === "error") {
        reactiveAiMsg.error = true;
        reactiveAiMsg.streaming = false;
        const msg = payload.message || "请求失败";
        reactiveAiMsg.content = reactiveAiMsg.content
          ? `${reactiveAiMsg.content}\n\n> ${msg}`
          : msg;
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      sseBuffer += decoder.decode(value, { stream: true });
      sseBuffer = parseSseFrames(sseBuffer, handleFrame);
    }
    sseBuffer += decoder.decode();
    if (sseBuffer.trim()) {
      parseSseFrames(`${sseBuffer}\n\n`, handleFrame);
    }
    if (version === revision) {
      if (reactiveAiMsg.streaming) throw new Error("连接已关闭，尚未收到完整回复。");
      reactiveAiMsg.streaming = false;
      if (!reactiveAiMsg.content) {
        reactiveAiMsg.content = "(空回复)";
      }
    }
  } catch (err) {
    if (version !== revision) return;
    reactiveAiMsg.streaming = false;
    if (err?.name === "AbortError") {
      if (!reactiveAiMsg.content) {
        reactiveAiMsg.content = "已停止生成。";
      }
    } else {
      reactiveAiMsg.error = true;
      reactiveAiMsg.content = reactiveAiMsg.content
        ? `${reactiveAiMsg.content}\n\n> 请求中断：${err.message}`
        : `请求失败：${err.message}`;
    }
  } finally {
    if (activeAbortController === controller) {
      activeAbortController = null;
    }
    if (version === revision) {
      loading.value = false;
      scrollToBottom(false);
    }
  }
}

// ================= 复制正文与代码块 =================
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    try {
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      return document.execCommand("copy");
    } catch {
      return false;
    } finally {
      ta.remove();
    }
  }
}

async function copyReply(msg, idx) {
  const ok = await copyText(msg.content || "");
  if (!ok) {
    toast.warning("请选中回复正文手动复制。");
    return;
  }
  copiedIndex.value = idx;
  if (copyResetTimer) window.clearTimeout(copyResetTimer);
  copyResetTimer = window.setTimeout(() => {
    copiedIndex.value = -1;
  }, 1600);
}

async function onThreadDelegatedClick(event) {
  const btn = event.target?.closest?.(".md-code-copy");
  if (!btn) return;
  const code = btn.getAttribute("data-copy-code") || "";
  const ok = await copyText(code);
  if (ok) {
    const prev = btn.textContent;
    btn.textContent = "已复制";
    window.setTimeout(() => {
      btn.textContent = prev || "复制";
    }, 1400);
  } else {
    toast.warning("请选中代码手动复制。");
  }
}
</script>

<style scoped>
/* ================= 折叠态浮标 ================= */
.ai-collapsed-fab {
  position: fixed;
  right: 22px;
  bottom: 24px;
  z-index: 90;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 40px;
  padding: 0 15px 0 13px;
  border: 0;
  border-radius: var(--radius-pill);
  background: var(--pill-active-bg);
  color: var(--pill-active-text);
  box-shadow: var(--shadow-overlay);
  font-family: var(--font-sans);
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  transition:
    transform 160ms var(--ease-out),
    opacity 160ms var(--ease-out),
    box-shadow 180ms var(--ease-out);
}

@media (hover: hover) {
  .ai-collapsed-fab:hover {
    transform: translateY(-2px);
  }
}

.ai-collapsed-fab:active {
  transform: scale(0.96);
}

/* ================= 居中专注模式遮罩 ================= */
.ai-focus-scrim {
  position: fixed;
  inset: 0;
  z-index: 1990;
  background: rgba(10, 12, 18, 0.36);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}

/* ================= 双形态主面板（侧栏磨砂抽屉 ↔ 居中专注模式） ================= */
.ai-studio {
  position: fixed;
  top: calc(var(--app-header-height) + 12px);
  right: 14px;
  bottom: 14px;
  z-index: 2000;
  max-width: calc(100vw - 28px);
  display: flex;
  flex-direction: column;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-overlay);
  backdrop-filter: blur(22px) saturate(155%);
  -webkit-backdrop-filter: blur(22px) saturate(155%);
  box-shadow: var(--shadow-overlay), inset 0 0 0 1px var(--border-subtle);
  color: var(--text-primary);
  overflow: hidden;
  transition:
    width 240ms cubic-bezier(0.2, 0, 0, 1),
    height 240ms cubic-bezier(0.2, 0, 0, 1),
    top 240ms cubic-bezier(0.2, 0, 0, 1),
    right 240ms cubic-bezier(0.2, 0, 0, 1),
    bottom 240ms cubic-bezier(0.2, 0, 0, 1),
    transform 240ms cubic-bezier(0.2, 0, 0, 1);
}

.ai-studio.is-resizing {
  transition: none !important;
}

.ai-studio.is-focus {
  top: 50%;
  left: 50%;
  right: auto;
  bottom: auto;
  width: min(920px, 88vw) !important;
  height: min(84vh, 860px);
  transform: translate(-50%, -50%);
}

/* 左侧拖拽调宽热区 */
.ai-resize-handle {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: 10px;
  cursor: col-resize;
  z-index: 12;
  display: flex;
  align-items: center;
  justify-content: flex-start;
  padding-left: 2px;
}

.ai-resize-bar {
  width: 3px;
  height: 44px;
  border-radius: 99px;
  background: transparent;
  transition: background-color 160ms var(--ease-out), height 180ms var(--ease-out);
}

.ai-resize-handle:hover .ai-resize-bar,
.ai-studio.is-resizing .ai-resize-bar {
  height: 76px;
  background: var(--accent-primary);
}

/* ================= 顶栏 ================= */
.ai-header {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px 12px 18px;
  border-bottom: 1px solid var(--table-divider);
}

.ai-header-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.ai-badge-icon {
  width: 32px;
  height: 32px;
  flex-shrink: 0;
  border-radius: var(--radius-chip);
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  color: var(--accent-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.ai-title-stack {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 2px;
}

.ai-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.2;
}

.ai-subtitle {
  font-size: 12px;
  color: var(--text-muted);
  font-family: var(--font-mono);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ai-header-actions {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.ai-readonly-pill {
  padding: 3px 9px;
  border-radius: var(--radius-pill);
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  font-size: 11.5px;
  font-weight: 500;
  color: var(--text-secondary);
  white-space: nowrap;
}

.ai-tool-btn {
  width: 30px;
  height: 30px;
  border: 0;
  border-radius: 9px;
  background: var(--ctl-bg);
  box-shadow: var(--ctl-shadow);
  color: var(--text-secondary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition:
    color 140ms var(--ease-out),
    transform 140ms var(--ease-out),
    box-shadow 140ms var(--ease-out);
}

.ai-tool-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

@media (hover: hover) {
  .ai-tool-btn:not(:disabled):hover {
    color: var(--text-primary);
  }
}

.ai-tool-btn:not(:disabled):active {
  transform: scale(0.94);
  box-shadow: var(--ctl-pressed);
}

/* ================= 对话文档流 ================= */
.ai-thread {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 20px 20px 24px;
}

.ai-thread-inner {
  display: flex;
  flex-direction: column;
  gap: 20px;
  width: 100%;
  margin: 0 auto;
}

.ai-studio.is-focus .ai-thread-inner,
.ai-studio.is-focus .ai-composer-inner {
  max-width: 740px;
}

/* 空状态 */
.ai-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 28px 10px 12px;
}

.ai-empty-emblem {
  width: 46px;
  height: 46px;
  border-radius: 14px;
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  color: var(--accent-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 14px;
}

.ai-empty-title {
  margin: 0 0 8px;
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
}

.ai-empty-desc {
  margin: 0 0 20px;
  max-width: 440px;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--text-secondary);
}

.ai-quick-prompts {
  width: 100%;
  display: grid;
  grid-template-columns: 1fr;
  gap: 8px;
}

.ai-studio.is-focus .ai-quick-prompts {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.ai-prompt-chip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 11px 14px;
  border: 0;
  border-radius: 12px;
  background: var(--ctl-bg);
  box-shadow: var(--ctl-shadow);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 13px;
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
  transition:
    transform 160ms var(--ease-out),
    box-shadow 160ms var(--ease-out),
    color 150ms var(--ease-out);
}

.ai-prompt-chip .chip-arrow {
  flex-shrink: 0;
  color: var(--text-muted);
  transition: transform 160ms var(--ease-out), color 150ms var(--ease-out);
}

@media (hover: hover) {
  .ai-prompt-chip:hover {
    transform: translateY(-1px);
  }
  .ai-prompt-chip:hover .chip-arrow {
    color: var(--accent-primary);
    transform: translate(2px, -2px);
  }
}

.ai-prompt-chip:active {
  transform: scale(0.985);
  box-shadow: var(--ctl-pressed);
}

/* 用户消息（紧凑右对齐） */
.turn-user {
  display: flex;
  justify-content: flex-end;
}

.user-bubble {
  max-width: 82%;
  padding: 10px 15px;
  border-radius: 16px 16px 5px 16px;
  background: var(--pill-active-bg);
  color: var(--pill-active-text);
  box-shadow: var(--shadow-subtle);
  font-size: 14px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

/* AI 回复（去气泡全宽文档流） */
.turn-ai {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--table-divider);
}

.turn-ai:last-child {
  border-bottom: 0;
  padding-bottom: 4px;
}

.ai-turn-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ai-turn-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent-primary);
}

.ai-turn-dot.is-streaming {
  animation: ai-dot-pulse 1.2s ease-in-out infinite;
}

.ai-turn-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-secondary);
  letter-spacing: 0.01em;
}

.ai-turn-state {
  font-size: 12px;
  color: var(--accent-primary);
}

/* 折叠式上下文依据 / 思考过程 */
.ai-disclosure {
  border-radius: 10px;
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  overflow: hidden;
}

.ai-disclosure-summary {
  list-style: none;
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 7px 11px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--text-secondary);
  cursor: pointer;
  user-select: none;
}

.ai-disclosure-summary::-webkit-details-marker {
  display: none;
}

.disclosure-chevron {
  margin-left: auto;
  transition: transform 180ms var(--ease-out);
}

.ai-disclosure[open] .disclosure-chevron {
  transform: rotate(180deg);
}

.ai-facts-list {
  margin: 0;
  padding: 0 14px 9px 28px;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--text-secondary);
}

.ai-reasoning-body {
  padding: 2px 12px 10px;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--text-muted);
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 220px;
  overflow-y: auto;
}

/* ================= Markdown 文档流排版 ================= */
.ai-md-body {
  font-size: 14px;
  line-height: 1.72;
  color: var(--text-primary);
  word-break: break-word;
}

.turn-ai.is-error .ai-md-body {
  color: var(--accent-danger);
}

.ai-md-body :deep(.md-p) {
  margin: 0 0 10px;
}

.ai-md-body :deep(.md-p:last-child) {
  margin-bottom: 0;
}

.ai-md-body :deep(.md-h) {
  margin: 14px 0 6px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.35;
}

.ai-md-body :deep(.md-h:first-child) {
  margin-top: 2px;
}

.ai-md-body :deep(.md-h1) { font-size: 16.5px; }
.ai-md-body :deep(.md-h2) { font-size: 15.5px; }
.ai-md-body :deep(.md-h3) { font-size: 14.5px; }
.ai-md-body :deep(.md-h4) { font-size: 14px; }

.ai-md-body :deep(.md-list) {
  margin: 4px 0 10px;
  padding-left: 20px;
}

.ai-md-body :deep(.md-list li) {
  margin-bottom: 4px;
}

.ai-md-body :deep(.md-inline-code) {
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--tray-bg);
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--accent-primary);
}

.ai-md-body :deep(.md-quote) {
  margin: 8px 0 10px;
  padding: 6px 12px;
  border-left: 3px solid var(--accent-primary);
  background: var(--tray-bg);
  border-radius: 0 8px 8px 0;
  color: var(--text-secondary);
  font-size: 13.5px;
}

.ai-md-body :deep(.md-hr) {
  border: 0;
  border-top: 1px solid var(--table-divider);
  margin: 12px 0;
}

.ai-md-body :deep(.md-link) {
  color: var(--accent-primary);
  text-decoration: underline;
  text-underline-offset: 2px;
}

/* 可横向滚动的参数/指标对比表格 */
.ai-md-body :deep(.md-table-wrap) {
  width: 100%;
  overflow-x: auto;
  margin: 10px 0 12px;
  border-radius: 10px;
  background: var(--surface-card);
  box-shadow: var(--ctl-shadow);
}

.ai-md-body :deep(.md-table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}

.ai-md-body :deep(.md-table th),
.ai-md-body :deep(.md-table td) {
  padding: 8px 12px;
  border-bottom: 1px solid var(--table-divider);
  white-space: nowrap;
}

.ai-md-body :deep(.md-table th) {
  background: var(--tray-bg);
  color: var(--text-secondary);
  font-weight: 600;
}

.ai-md-body :deep(.md-table tbody tr:last-child td) {
  border-bottom: 0;
}

/* 代码块 */
.ai-md-body :deep(.md-code-block) {
  margin: 10px 0 12px;
  border-radius: 10px;
  background: var(--surface-code);
  box-shadow: var(--tray-shadow);
  overflow: hidden;
}

.ai-md-body :deep(.md-code-head) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 12px;
  border-bottom: 1px solid var(--table-divider);
}

.ai-md-body :deep(.md-code-lang) {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-muted);
  text-transform: uppercase;
}

.ai-md-body :deep(.md-code-copy) {
  border: 0;
  background: transparent;
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: 12px;
  cursor: pointer;
  padding: 2px 6px;
  border-radius: 5px;
}

.ai-md-body :deep(.md-code-copy:hover) {
  color: var(--text-primary);
  background: var(--surface-subtle-hover);
}

.ai-md-body :deep(.md-code-pre) {
  margin: 0;
  padding: 12px;
  overflow-x: auto;
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-primary);
}

/* 流式生成末尾轻光标 */
.ai-md-body.is-streaming > :last-child::after {
  content: "";
  display: inline-block;
  width: 7px;
  height: 15px;
  margin-left: 3px;
  vertical-align: -2px;
  border-radius: 2px;
  background: var(--accent-primary);
  animation: ai-caret-blink 0.9s steps(2, start) infinite;
}

/* 等待首字三点占位 */
.ai-thinking-dots {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 2px;
}

.ai-thinking-dots span {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-muted);
  animation: ai-dot-pulse 1.2s infinite ease-in-out;
}

.ai-thinking-dots span:nth-child(2) { animation-delay: 0.18s; }
.ai-thinking-dots span:nth-child(3) { animation-delay: 0.36s; }

/* 回复底部操作条 */
.ai-turn-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-top: 2px;
}

.ai-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-muted);
  font-family: var(--font-sans);
  font-size: 12px;
  cursor: pointer;
  transition: background-color 140ms var(--ease-out), color 140ms var(--ease-out);
}

@media (hover: hover) {
  .ai-action-btn:hover {
    background: var(--tray-bg);
    color: var(--text-primary);
  }
}

/* ================= 底部多行自适应输入舱 ================= */
.ai-composer-wrap {
  flex-shrink: 0;
  padding: 12px 16px 14px;
  border-top: 1px solid var(--table-divider);
}

.ai-composer-inner {
  width: 100%;
  margin: 0 auto;
}

.ai-composer-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px 8px;
  border-radius: 14px;
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  transition: box-shadow 160ms var(--ease-out);
}

.ai-composer-box:focus-within {
  box-shadow: var(--tray-shadow), 0 0 0 2px var(--accent-primary-soft);
}

.ai-composer-box.is-no-task .ai-textarea {
  opacity: 0.55;
  cursor: not-allowed;
}

.ai-textarea {
  width: 100%;
  min-height: 24px;
  max-height: 144px;
  border: 0;
  padding: 0;
  resize: none;
  background: transparent;
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 14px;
  line-height: 1.55;
  outline: none;
  box-sizing: border-box;
}

.ai-textarea::placeholder {
  color: var(--text-muted);
}

.ai-composer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ai-composer-controls {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex: 1;
  flex-wrap: wrap;
}

.ai-model-select {
  min-width: 155px;
  max-width: 260px;
  flex: 1 1 165px;
}

.ai-effort-select {
  width: 112px;
  flex: 0 0 auto;
}

.ai-refresh-models-btn {
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-muted);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex: 0 0 auto;
  transition: background-color 140ms var(--ease-out), color 140ms var(--ease-out);
}

.ai-refresh-models-btn:hover:not(:disabled) {
  background: var(--surface-subtle-hover);
  color: var(--text-primary);
}

.ai-refresh-models-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.ai-refresh-models-btn .is-spinning {
  animation: ai-spin 0.8s linear infinite;
}

@keyframes ai-spin {
  to {
    transform: rotate(360deg);
  }
}

.ai-turn-model {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--tray-bg);
  color: var(--text-muted);
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 1.5;
}

.ai-send-btn {
  width: 32px;
  height: 32px;
  border: 0;
  border-radius: 10px;
  background: var(--pill-active-bg);
  color: var(--pill-active-text);
  box-shadow: var(--pill-active-shadow);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: transform 140ms var(--ease-out), opacity 140ms var(--ease-out);
}

.ai-send-btn:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.ai-send-btn:not(:disabled):active {
  transform: scale(0.94);
}

.ai-stop-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 11px;
  border: 0;
  border-radius: 9px;
  background: var(--accent-danger-soft);
  color: var(--accent-danger);
  font-family: var(--font-sans);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: transform 140ms var(--ease-out), opacity 140ms var(--ease-out);
}

.ai-stop-btn:active {
  transform: scale(0.95);
}

/* ================= 进出场动画 ================= */
.ai-scrim-fade-enter-active,
.ai-scrim-fade-leave-active {
  transition: opacity 200ms var(--ease-out);
}
.ai-scrim-fade-enter-from,
.ai-scrim-fade-leave-to {
  opacity: 0;
}

.ai-panel-slide-enter-active {
  transition:
    opacity 220ms var(--ease-out),
    transform 240ms cubic-bezier(0.2, 0, 0, 1);
}
.ai-panel-slide-leave-active {
  transition:
    opacity 150ms var(--ease-out),
    transform 160ms var(--ease-out);
}
.ai-panel-slide-enter-from,
.ai-panel-slide-leave-to {
  opacity: 0;
  transform: translateX(24px);
}

.ai-studio.is-focus.ai-panel-slide-enter-from,
.ai-studio.is-focus.ai-panel-slide-leave-to {
  transform: translate(-50%, -48%) scale(0.98);
}

@keyframes ai-dot-pulse {
  0%, 100% { opacity: 0.35; transform: scale(0.88); }
  50% { opacity: 1; transform: scale(1.08); }
}

@keyframes ai-caret-blink {
  0%, 100% { opacity: 1; }
  50% { opacity: 0; }
}

@media (prefers-reduced-motion: reduce) {
  .ai-studio,
  .ai-panel-slide-enter-active,
  .ai-panel-slide-leave-active,
  .ai-turn-dot.is-streaming,
  .ai-md-body.is-streaming > :last-child::after,
  .ai-thinking-dots span {
    animation: none !important;
    transition-duration: 0.01ms !important;
  }
}
</style>
