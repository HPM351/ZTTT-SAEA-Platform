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
            <button
              v-if="messages.length > 0"
              type="button"
              class="ai-tool-btn"
              :disabled="loading || clearingConversation"
              title="清空当前对话"
              aria-label="清空当前对话"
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

        <!-- 工作模式和这一轮对话对着谁：两种模式共用同一个选择，一个或几个任务。没手动选过时默认对着页面当前的任务 -->
        <div class="ai-context-bar">
          <SegmentedToggle
            v-model="mode"
            :options="MODE_OPTIONS"
            size="small"
            block
            class="ai-mode-toggle"
            aria-label="助手的工作模式"
          />
          <n-select
            :value="selectedTaskIds"
            :options="taskSelectOptions"
            :filter="taskFilter"
            :render-tag="renderTaskTag"
            :loading="taskListLoading"
            :placeholder="taskPlaceholder"
            multiple
            filterable
            size="small"
            class="ai-task-select"
            aria-label="选择要对话的任务，可以多选"
            @update:show="(show) => show && loadTasks(false)"
            @update:value="onTasksPicked"
          />
        </div>

        <!-- 文档模式：上传文档、已上传的清单。存到哪里在设置页“数据与存储 → 高级设置”里定 -->
        <div v-if="mode === 'docs'" class="ai-docs-bar">
          <button type="button" class="ai-doc-btn" :disabled="uploading" @click="fileInput?.click()">
            <Upload :size="13" :stroke-width="1.9" aria-hidden="true" />
            <span>{{ uploading ? "读取中…" : "上传文档" }}</span>
          </button>
          <input
            ref="fileInput"
            type="file"
            multiple
            hidden
            :accept="DOC_ACCEPT"
            @change="onFilesPicked"
          />
          <span class="ai-doc-hint">{{ docsHint }}</span>
          <div v-if="docs.length" class="ai-doc-list">
            <span v-for="doc in docs" :key="doc.id" class="ai-doc-chip" :title="doc.name">
              <FileText :size="12" :stroke-width="1.9" aria-hidden="true" />
              <span class="ai-doc-name">{{ doc.name }}</span>
              <em>{{ docChars(doc) }}</em>
              <button type="button" class="ai-doc-remove" aria-label="移除这份文档" @click="removeDoc(doc.id)">×</button>
            </span>
          </div>
        </div>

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
              <h3 class="ai-empty-title">{{ emptyTitle }}</h3>
              <p class="ai-empty-desc">{{ emptyDesc }}</p>

              <div v-if="canChat" class="ai-quick-prompts">
                <button
                  v-for="prompt in quickPrompts"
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
                    <span>{{ factsLabel }}（{{ msg.contextFacts.length }} 项依据）</span>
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
                  <!-- 文档模式：把这条回复存成本机的 Word 或 Markdown -->
                  <button
                    v-for="format in mode === 'docs' ? docFormats : []"
                    :key="format.value"
                    type="button"
                    class="ai-action-btn"
                    :disabled="Boolean(savingDoc)"
                    @click="saveAsDocument(msg, format.value)"
                  >
                    <Save :size="13" :stroke-width="1.8" />
                    <span>{{ savingDoc === format.value ? "保存中…" : `存为${format.label}` }}</span>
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
            <div class="ai-composer-box" :class="{ 'is-no-task': !canChat }">
              <textarea
                ref="inputRef"
                v-model="inputText"
                class="ai-textarea"
                :placeholder="canChat ? '输入问题（Enter 发送，Shift+Enter 换行）…' : '先在上面的下拉框里选一个任务'"
                :disabled="!canChat"
                rows="1"
                @input="autoResizeTextarea"
                @keydown.enter.exact.prevent="sendMessage"
              />
              <div class="ai-composer-bar">
                <div class="ai-composer-controls">
                  <n-select
                    v-model:value="selectedModelKey"
                    class="ai-model-select"
                    size="small"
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
                    size="small"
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
                  :disabled="!canChat || clearingConversation || !inputText.trim()"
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
import { ref, computed, watch, nextTick, onMounted, onBeforeUnmount, h } from "vue";
import { useMessage, NTag } from "naive-ui";
import {
  ArrowUp,
  ArrowUpRight,
  Brain,
  Check,
  ChevronDown,
  Copy,
  Database,
  FileText,
  Maximize2,
  Minimize2,
  RefreshCw,
  RotateCcw,
  Save,
  Sparkles,
  Square,
  Trash2,
  Upload,
  X,
} from "lucide-vue-next";
import axios from "axios";
import { renderSafeMarkdown } from "../utils/safeMarkdown";
import SegmentedToggle from "./SegmentedToggle.vue";
import { installAuthInterceptor } from "../utils/desktopBridge";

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

// 两种工作模式（12-12 晚把全局分析并进了只读快照）：只读快照 = 对着选中的一个或几个任务问答，每个任务带概览和详细快照，
// 可以横向比较；文档模式 = 读用户上传的文档，回复可以一键存成本机的 Word 或 Markdown。两种模式共用同一个任务选择
const MODE_OPTIONS = [
  { label: "只读快照", value: "task" },
  { label: "文档模式", value: "docs" },
];
// 文档模式不属于哪个任务，用一条固定的对话记历史（和后端 task_chat 里的键一致）
const DOCS_CONVERSATION = "__docs__";
// 一次对话最多带几个任务（后端 chat_context.MAX_TASKS 也是这个数）
const MAX_SELECTED_TASKS = 6;
const DOC_ACCEPT = ".txt,.md,.markdown,.docx,.pdf,.csv,.tsv,.json,.log,.py,.m,.tex,.bib,.yaml,.yml,.xml,.ini";
// 保存位置原来记在面板里（本机存储），12-12 晚挪到了设置页：面板第一次打开时把原来选的文件夹带过去
const LEGACY_DOC_FOLDER_KEY = "hpm_ai_doc_folder";
const DEFAULT_DOC_FORMATS = [{ value: "docx", label: "Word" }, { value: "md", label: "Markdown" }];
const TASK_STATUS_LABELS = { completed: "已完成", stopped: "已停止", error: "出错", running: "运行中", paused: "已暂停", stopping: "停止中" };

const QUICK_PROMPTS = {
  task: [
    "总结当前任务的整体进展与最优解",
    "用表格对比前 3 个高分样本的参数与指标差异",
    "分析最近几步是否存在停滞或约束拦截",
    "结合现有数据，给出下一步参数范围或策略建议",
  ],
  compare: [
    "比较这几个任务的可行点数和最佳效率，做成一张表",
    "它们的最佳点分别在第几个点上、靠哪类选点找到的",
    "这几个任务的结果为什么不一样：先核对口径，再说原因",
    "综合这几个任务，下一步该怎么跑",
  ],
  docs: [
    "总结这份文档的核心结论和方法",
    "文档里有哪些做法可以用到我们的优化流程里",
    "结合所选任务的数据和文档，写一份分析报告",
  ],
};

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

// 这一轮对话对着哪些任务：没手动选过时默认对着页面当前的任务（在跑的那个，或者在历史优化里选的那个）；
// 在面板里选了就按选的来，直到页面换了任务
const mode = ref("task");
const pickedTaskIds = ref(null);
const followPageTask = ref(true);
const taskRows = ref([]);
const taskListLoading = ref(false);
const taskListLoaded = ref(false);

// 文档模式：上传的文档只留在后端内存里；存到哪里在设置页里定
const docs = ref([]);
const uploading = ref(false);
const docFormats = ref([...DEFAULT_DOC_FORMATS]);
const docLimits = ref({ docs: 6, chars: 30000, total_chars: 60000 });
const savingDoc = ref("");
const fileInput = ref(null);

const defaultTaskIds = computed(() => {
  if (!followPageTask.value) return [];
  const id = String(props.taskId || "").trim();
  return id ? [id] : [];
});
const selectedTaskIds = computed(() => pickedTaskIds.value ?? defaultTaskIds.value);
const selectedCount = computed(() => selectedTaskIds.value.length);
// 对话记在哪个键下（和后端 task_chat.conversation_key 是同一条规则，测试核对两边写得一样）：
// 文档模式是固定的一条；只读快照对着一个任务就是那个任务自己的对话，对着几个任务按任务组合记一条
const conversationKeyFor = (ids) => {
  const unique = [...new Set(ids.map((id) => String(id || "").trim()).filter(Boolean))].sort();
  if (!unique.length) return "";
  return unique.length === 1 ? unique[0] : `multi.${unique.join(".")}`;
};
const conversationKey = computed(() => (mode.value === "docs" ? DOCS_CONVERSATION : conversationKeyFor(selectedTaskIds.value)));
const canChat = computed(() => mode.value === "docs" || selectedCount.value > 0);
const quickPrompts = computed(() => (
  mode.value === "docs" ? QUICK_PROMPTS.docs : selectedCount.value > 1 ? QUICK_PROMPTS.compare : QUICK_PROMPTS.task
));
const factsLabel = computed(() => (mode.value === "docs" ? "已查阅资料" : "已查阅任务快照"));
const emptyTitle = computed(() => {
  if (mode.value === "docs") return "读文档、写文档";
  if (!selectedCount.value) return "尚未选定任务";
  return selectedCount.value === 1 ? "基于当前任务快照进行深度分析" : `对比选中的 ${selectedCount.value} 个任务`;
});
const emptyDesc = computed(() => {
  if (mode.value === "docs") {
    return selectedCount.value
      ? "上传文档后可以就文档内容提问；助手同时读得到所选任务的数据。让它写报告、总结时，回复下面的按钮能把它存成 Word 或 Markdown。"
      : "上传文档后可以就文档内容提问；让助手写报告、总结时，回复下面的按钮能把它存成 Word 或 Markdown。在上面选了任务的话，它也读得到那些任务的数据。";
  }
  if (!selectedCount.value) return "在上面的下拉框里选一个或几个历史任务，或者先在工作台启动任务，就可以开始对话分析。";
  return selectedCount.value === 1
    ? "助手会自动读取当前任务的样本数、可行点与最佳点、最近评估轨迹及配置边界，支持 Markdown 对比表格与实时流式输出。"
    : "助手会读取这几个任务各自的概览（管子、算法、可行点数、最佳点）和详细快照，可以横向比较；比较之前它会先核对口径。";
});

// 下拉框里一行任务：名称 · 几个点 · 状态 · 日期
const taskOptionLabel = (row) => [
  row.name || row.id,
  Number.isFinite(row.points) ? `${row.points} 点` : "",
  TASK_STATUS_LABELS[row.status] || "",
  row.created_at ? String(row.created_at).slice(5, 16) : "",
].filter(Boolean).join(" · ");
// 下拉框里按名称、编号、管子都搜得到（过滤不认 value，所以另存一个 search 字段）
const taskSearchText = (row) => `${row.id || ""} ${row.name || ""} ${row.tube || ""}`.toLowerCase();
const taskFilter = (pattern, option) => String(option.search || option.label || "")
  .includes(String(pattern || "").trim().toLowerCase());
// 页面当前的任务不在清单里时（刚开跑还没有点，或者清单没读到）也列进去：默认对着它，得看得到它是哪个
// tag 是选中以后框里那一小块写的字：只写任务名，几个任务才排得开；重名的任务带上日期分得清
const taskTagLabel = (row, rows = []) => {
  const name = row.name || row.id;
  const sameName = rows.filter((other) => (other.name || other.id) === name).length > 1;
  return sameName && row.created_at ? `${name} · ${String(row.created_at).slice(5, 16)}` : name;
};
const taskSelectOptions = computed(() => {
  const options = taskRows.value.map((row) => ({
    value: row.id, label: taskOptionLabel(row), tag: taskTagLabel(row, taskRows.value), search: taskSearchText(row),
  }));
  const current = defaultTaskIds.value[0];
  if (current && !taskRows.value.some((row) => row.id === current)) {
    const label = String(props.contextLabel || "").trim();
    options.unshift({
      value: current, label: label && label !== current ? `${current} · ${label}` : current, tag: label || current,
      search: `${current} ${label}`.toLowerCase(),
    });
  }
  return options;
});
// 选中的任务在框里全部列出来，不折叠成“+N”；鼠标停在那一块上能看到下拉清单里的那一长串
const renderTaskTag = ({ option, handleClose }) => h(NTag, {
  size: "small",
  closable: true,
  bordered: false,
  title: option.label,
  internalCloseIsButtonTag: false,
  internalCloseFocusable: false,
  onClose: handleClose,
}, { default: () => option.tag || option.label });
const taskPlaceholder = computed(() => {
  if (taskListLoaded.value && !taskRows.value.length && !defaultTaskIds.value.length) return "任务库里还没有任务";
  return mode.value === "docs" ? "选任务（可选，可多选）：把任务的数据也带给助手" : "选择要对话的任务，可以多选";
});
// 在下拉框里选了就记成面板自己的选择；超过上限的那一下不收（下拉框的值是受控的，不收就还是原样）
const onTasksPicked = (ids) => {
  const next = [...new Set((Array.isArray(ids) ? ids : []).filter(Boolean))];
  if (next.length > MAX_SELECTED_TASKS) {
    toast.warning(`一次最多对着 ${MAX_SELECTED_TASKS} 个任务`);
    return;
  }
  pickedTaskIds.value = next;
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
const clearingConversation = computed(() => clearingTasks.value.has(conversationKey.value));
const copiedIndex = ref(-1);
const stickToBottom = ref(true);

const panelRef = ref(null);
const chatContainer = ref(null);
const inputRef = ref(null);

let revision = 0;
let activeAbortController = null;
let workspaceRequests = new AbortController();
let copyResetTimer = null;
let msgSeq = 0;

const nextMsgId = () => `m_${++msgSeq}_${Date.now()}`;

const displayContext = computed(() => {
  // 页面给的名称只对页面自己那个任务有效；别的任务用清单里的名称
  const nameOf = (id) => {
    const pageLabel = id === defaultTaskIds.value[0] ? String(props.contextLabel || "").trim() : "";
    if (pageLabel && pageLabel !== id) return pageLabel;
    const row = taskRows.value.find((item) => item.id === id);
    return row && row.name && row.name !== row.id ? row.name : id;
  };
  const ids = selectedTaskIds.value;
  const names = ids.map(nameOf);
  if (mode.value === "docs") return names.length ? `文档 + ${names.length} 个任务：${names.join("、")}` : "文档模式 · 未选任务";
  if (!names.length) return "未绑定任务";
  return names.length === 1 && names[0] !== ids[0] ? `${names[0]} · ${ids[0]}` : `${names.length} 个任务：${names.join("、")}`;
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
// 面板里的下拉菜单开着时，Esc 只收菜单（控件自己收），不收面板。
// 这个监听挂在捕获阶段：下拉控件处理完 Esc 会当场收起菜单，等按键冒泡到 window 就认不出它了。
// “开着”要同时满足两条：菜单画在页面上（收起后它还留着，只是不显示），按下拉控件自己也还认为菜单开着
// （可搜索的下拉只要输入框有焦点就一直算激活，所以光看激活标记不行；菜单淡出的那零点几秒里它已经不算了）
// 页面上不止一个下拉（页面自己的历史任务下拉开过一次，关着的菜单就排在最前面），所以是“有没有哪个菜单画着”
const escapeBelongsToDropdown = (event) => {
  const menuDrawn = [...document.querySelectorAll(".n-base-select-menu")]
    .some((menu) => menu.getBoundingClientRect().height > 0);
  if (!menuDrawn) return false;
  return !!event.target?.closest?.(".ai-studio .n-base-selection--active");
};

const onGlobalKeydown = (event) => {
  if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "j") {
    event.preventDefault();
    if (props.visible) emit("close");
    else emit("open");
    return;
  }
  if (event.key === "Escape" && props.visible) {
    if (escapeBelongsToDropdown(event)) return;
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

const onWorkspaceChanged = () => {
  revision++;
  taskRequest++;
  stopStreaming();
  workspaceRequests.abort();
  workspaceRequests = new AbortController();
  // 页面可能还显示旧任务。同名 ID 也要等新工作区明确选中后才绑定。
  followPageTask.value = false;
  pickedTaskIds.value = null;
  taskRows.value = [];
  taskListLoaded.value = taskListLoading.value = false;
  messages.value = [];
  clearingTasks.value.clear();
  inputText.value = "";
  docs.value = [];
  uploading.value = false;
  savingDoc.value = "";
  if (fileInput.value) fileInput.value.value = "";
  mode.value = "task";
  emit("close");
};

onMounted(() => {
  window.addEventListener("keydown", onGlobalKeydown, true);
  window.addEventListener("hpm-llm-settings-updated", onSettingsUpdated);
  window.addEventListener("hpm-workspace-changed", onWorkspaceChanged);
  loadChatOptions();
  carryOverLegacyDocFolder();
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onGlobalKeydown, true);
  window.removeEventListener("hpm-llm-settings-updated", onSettingsUpdated);
  window.removeEventListener("hpm-workspace-changed", onWorkspaceChanged);
  workspaceRequests.abort();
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
    content: raw.status === "interrupted" ? String(raw.content || "") + "\n\n> 回答中断，内容不完整，请重试。"
      : raw.status === "empty" ? "模型未返回正文，请重试。" : String(raw.content || ""),
    reasoning: String(raw.reasoning || ""),
    contextFacts: facts,
    streaming: false,
    error: Boolean(raw.error || ["interrupted", "empty"].includes(raw.status)),
  };
};

// 页面换了任务（新任务开跑，或者在历史优化里选了别的）就以页面的为准，面板里另选的作废
watch(() => props.taskId, () => {
  pickedTaskIds.value = null;
  followPageTask.value = true;
});

// 换了对话对象（换了任务、换了模式）就从头加载那条对话
watch(
  conversationKey,
  () => {
    stopStreaming();
    revision++;
    messages.value = [];
    inputText.value = "";
    loading.value = false;
    nextTick(autoResizeTextarea);
    if (props.visible && conversationKey.value) loadHistory();
  },
  { immediate: true },
);

watch(
  () => props.visible,
  async (v) => {
    if (v) {
      loadChatOptions();
      loadTasks();
      if (mode.value === "docs") loadDocs();
      await nextTick();
      autoResizeTextarea();
      inputRef.value?.focus();
      if (messages.value.length === 0 && conversationKey.value) loadHistory();
      scrollToBottom(true);
    }
  },
);

watch(mode, (value) => {
  if (!props.visible) return;
  loadTasks();
  if (value === "docs") loadDocs();
});

// 任务清单：存了点的任务。面板打开和换模式时取一次；展开下拉框时没有取到过就再试
let taskRequest = 0;
async function loadTasks(force = false) {
  if (taskListLoading.value || (!force && taskListLoaded.value)) return;
  const request = ++taskRequest;
  taskListLoading.value = true;
  try {
    const res = await fetch("/api/llm/chat_tasks", { signal: workspaceRequests.signal });
    if (!res.ok) throw Object.assign(new Error(`HTTP ${res.status}`), { status: res.status });
    const data = await res.json();
    if (request !== taskRequest) return;
    if (data.status !== "success" || !Array.isArray(data.tasks)) {
      throw new Error(data.message || `HTTP ${res.status}`);
    }
    taskRows.value = data.tasks;
    taskListLoaded.value = true;
  } catch (err) {
    if (request !== taskRequest) return;
    // 404 是后端还是改动前的进程（没重启）：说清楚该怎么办。页面当前有任务时不用清单也能对话，默认就对着它
    if (err?.status === 404) toast.error("后端还没有这个接口：重启后端后再试", { duration: 6000 });
    else toast.error("任务清单读取失败，展开下拉框可以重试");
  } finally {
    if (request === taskRequest) taskListLoading.value = false;
  }
}

async function loadHistory() {
  const key = conversationKey.value;
  if (!key) return;
  const version = ++revision;
  try {
    const res = await fetch(`/api/llm/history/${encodeURIComponent(key)}`, { signal: workspaceRequests.signal });
    const data = await res.json();
    if (version === revision && data.status === "success" && Array.isArray(data.messages)) {
      messages.value = data.messages.map(normalizeStoredMessage);
      scrollToBottom(true);
    }
  } catch {}
}

async function clearConversation() {
  const key = conversationKey.value;
  if (!key || loading.value || clearingConversation.value) return;
  const { signal } = workspaceRequests;
  clearingTasks.value.add(key);
  try {
    const res = await fetch(`/api/llm/history/${encodeURIComponent(key)}`, { method: "DELETE", signal });
    const result = await res.json();
    if (signal.aborted) return;
    if (!res.ok || result.status !== "success") throw new Error(result.message || `HTTP ${res.status}`);
    if (conversationKey.value === key) {
      revision++;
      messages.value = [];
    }
  } catch (err) {
    if (!signal.aborted && conversationKey.value === key) toast.error(`清空对话失败：${err.message}`);
  } finally {
    if (!signal.aborted) clearingTasks.value.delete(key);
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
  if (!canChat.value || loading.value) return;
  inputText.value = text;
  sendMessage();
};

const regenerateLast = () => {
  if (loading.value || !canChat.value) return;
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

// 发给后端的一问：记在哪个对话键下、哪种模式、对着哪些任务（后端按这份名单取快照，也按它定对话键）
const chatRequestBody = (text, thinkingEffort, selection = {}) => ({
  task_id: conversationKey.value,
  task_ids: [...selectedTaskIds.value],
  message: text,
  thinking_effort: thinkingEffort,
  mode: mode.value,
  ...(selection.provider_id ? { provider_id: selection.provider_id } : {}),
  ...(selection.model ? { model: selection.model } : {}),
});

async function sendMessage() {
  const text = inputText.value.trim();
  if (!text || loading.value || clearingConversation.value || !canChat.value) return;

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
    const reqBody = chatRequestBody(text, thinking_effort, { provider_id, model });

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
        reactiveAiMsg.error = true;
        reactiveAiMsg.content = "模型未返回正文，请重试。";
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

// ================= 文档模式：上传、移除、选保存位置、把回复存成文档 =================
const docChars = (doc) => `${doc.chars}${doc.truncated ? "+" : ""} 字`;

const docsHint = computed(() => {
  if (uploading.value) return "正在读取…";
  if (!docs.value.length) {
    return `支持文本、Markdown、Word、PDF；每份最多读入前 ${Math.round(docLimits.value.chars / 1000) / 10} 万字，后端重启后要重新上传`;
  }
  const total = docs.value.reduce((sum, doc) => sum + (Number(doc.chars) || 0), 0);
  return `已上传 ${docs.value.length} 份，共 ${total} 字`;
});

// 后端拒绝时把原因带出来（FastAPI 的 HTTPException 放在 detail 里）
const apiErrorText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" && detail ? detail : err?.message || fallback;
};

async function loadDocs() {
  const { signal } = workspaceRequests;
  try {
    const res = await fetch(`/api/llm/docs/${encodeURIComponent(DOCS_CONVERSATION)}`, { signal });
    const data = await res.json();
    if (signal.aborted) return;
    if (!res.ok || data.status !== "success") throw new Error(data.message || `HTTP ${res.status}`);
    docs.value = Array.isArray(data.docs) ? data.docs : [];
    if (Array.isArray(data.formats) && data.formats.length) docFormats.value = data.formats;
    if (data.limits) docLimits.value = data.limits;
  } catch {}
}

function onFilesPicked(event) {
  const files = Array.from(event.target.files || []);
  event.target.value = "";                       // 同一份文件再选一次也要触发 change
  if (files.length) uploadDocs(files);
}

async function uploadDocs(files) {
  if (uploading.value) return;
  const { signal } = workspaceRequests;
  const form = new FormData();
  form.append("conversation", DOCS_CONVERSATION);
  files.forEach((file) => form.append("files", file));
  uploading.value = true;
  installAuthInterceptor();                      // 这几个接口要会话令牌，拦截器会带上
  try {
    const res = await axios.post("/api/desktop/chat_docs/upload", form, { signal });
    if (signal.aborted) return;
    const data = res.data || {};
    if (data.status !== "success") throw new Error(data.message || "上传失败");
    docs.value = Array.isArray(data.docs) ? data.docs : docs.value;
    const errors = Array.isArray(data.errors) ? data.errors : [];
    const added = files.length - errors.length;
    if (added > 0) toast.success(`已读入 ${added} 份文档`);
    errors.forEach((text) => toast.warning(text, { duration: 6000 }));
  } catch (err) {
    if (!signal.aborted) toast.error(`上传失败：${apiErrorText(err, "未知错误")}`);
  } finally {
    if (!signal.aborted) uploading.value = false;
  }
}

async function removeDoc(docId) {
  const { signal } = workspaceRequests;
  installAuthInterceptor();
  try {
    const res = await axios.post("/api/desktop/chat_docs/remove", { conversation: DOCS_CONVERSATION, doc_id: docId }, { signal });
    if (signal.aborted) return;
    docs.value = Array.isArray(res.data?.docs) ? res.data.docs : docs.value.filter((doc) => doc.id !== docId);
  } catch (err) {
    if (!signal.aborted) toast.error(`移除失败：${apiErrorText(err, "未知错误")}`);
  }
}

// 保存位置原先记在本机存储里（在面板里改的那个）。现在以设置页为准：第一次打开时把原来选的文件夹带过去，带成功了就把旧的删掉
async function carryOverLegacyDocFolder() {
  let folder = "";
  try {
    folder = String(localStorage.getItem(LEGACY_DOC_FOLDER_KEY) || "").trim();
  } catch {
    return;
  }
  if (!folder) return;
  installAuthInterceptor();
  try {
    await axios.post("/api/settings", { assistant_docs_dir: folder });
    localStorage.removeItem(LEGACY_DOC_FOLDER_KEY);
  } catch {}                                      // 带不过去就算了：以后存到设置里的位置
}

// 存成文档时的文件名：取回复的第一个标题，没有就按日期时间；路径符和特殊字符由后端换成下划线
const documentStem = (content, now = new Date()) => {
  const heading = String(content || "").split("\n").find((line) => /^#{1,6}\s+\S/.test(line));
  if (heading) return heading.replace(/^#{1,6}\s+/, "").slice(0, 60);
  const pad = (value) => String(value).padStart(2, "0");
  return `AI助手文档_${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}`;
};

// 存到哪里不在这里给：后端只认设置页里定的那个位置
async function saveAsDocument(msg, format) {
  if (savingDoc.value || !msg?.content) return;
  const { signal } = workspaceRequests;
  savingDoc.value = format;
  installAuthInterceptor();
  try {
    const res = await axios.post("/api/desktop/chat_docs/save", {
      content: msg.content,
      filename: documentStem(msg.content),
      format,
    }, { signal });
    if (signal.aborted) return;
    toast.success(res.data?.path ? `已保存：${res.data.path}` : "已保存", { duration: 6000 });
  } catch (err) {
    if (!signal.aborted) toast.error(`保存失败：${apiErrorText(err, "未知错误")}`);
  } finally {
    if (!signal.aborted) savingDoc.value = "";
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

/* ================= 工作模式与对话对象 ================= */
/* 模式开关一行、对着谁一行：面板不宽，挤在一行时多选的标签只剩几个字 */
.ai-context-bar {
  flex-shrink: 0;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
  padding: 10px 16px 10px 18px;
  border-bottom: 1px solid var(--table-divider);
}

.ai-mode-toggle {
  min-width: 0;
}

.ai-task-select {
  width: 100%;
  min-width: 0;
}

/* 选中的任务名字有长有短：一块标签最宽占满一行，再长就省略，停上去看全称 */
.ai-task-select :deep(.n-tag) {
  max-width: 100%;
}

.ai-task-select :deep(.n-tag__content) {
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 文档模式：上传、已上传的文档（同一行放不下就另起一行，清单整体在第二行） */
.ai-docs-bar {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
  padding: 8px 16px 10px 18px;
  border-bottom: 1px solid var(--table-divider);
}

.ai-doc-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 26px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--radius-pill);
  background-color: var(--ctl-bg);
  box-shadow: var(--ctl-shadow);
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color 140ms var(--ease-out),
    transform 140ms var(--ease-out),
    box-shadow 140ms var(--ease-out);
}

.ai-doc-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

@media (hover: hover) {
  .ai-doc-btn:not(:disabled):hover {
    color: var(--text-primary);
  }
}

.ai-doc-btn:not(:disabled):active {
  transform: scale(0.96);
  box-shadow: var(--ctl-pressed);
}

.ai-doc-hint {
  font-size: 12px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ai-doc-list {
  flex-basis: 100%;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.ai-doc-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 3px 6px 3px 9px;
  border-radius: var(--radius-pill);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  color: var(--text-secondary);
  font-size: 12px;
}

.ai-doc-chip em {
  font-style: normal;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--text-muted);
}

.ai-doc-name {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ai-doc-remove {
  width: 18px;
  height: 18px;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--text-muted);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
}

@media (hover: hover) {
  .ai-doc-remove:hover {
    background-color: var(--accent-primary-soft);
    color: var(--text-primary);
  }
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
  width: 28px;
  height: 28px;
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
