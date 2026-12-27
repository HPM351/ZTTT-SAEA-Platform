<template>
  <div ref="panel" class="wechat-panel">
    <div class="connection">
      <div class="section-row">
        <h3>微信连接</h3>
        <n-tag :type="badge[1]" size="small" :bordered="false" round>{{ badge[0] }}</n-tag>
      </div>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <p v-if="status?.message" :class="{ error: phase === 'error' }" role="status">{{ status.message }}</p>
      <n-button v-if="error" size="small" secondary :disabled="!!busy" @click="refreshStatus">
        重新读取状态
      </n-button>

      <template v-if="status">
        <div v-if="!status.bound && !status.saved && !running" class="options">
          <p class="notice">
            <AlertTriangle :size="16" aria-hidden="true" />
            <span>扫码可能替换已有的 ClawBot 绑定。如需保留其他助手，请勿扫码。</span>
          </p>
          <n-checkbox v-if="status.can_save !== false" v-model:checked="remember" :disabled="!!busy">
            用 Windows 加密保存本机会话
          </n-checkbox>
          <n-checkbox v-if="remember && status.can_save !== false" v-model:checked="autoStart" :disabled="!!busy">
            启动 HPM-OPT Lab 时自动连接
          </n-checkbox>
          <p class="small" v-if="remember && status.can_save !== false">
            绑定跟随本机 Windows 用户。重启、升级或更换数据目录后可继续使用，微信撤销授权后需要重新扫码。
          </p>
          <p class="small" v-else>仅本次运行有效。退出程序后需要重新扫码。</p>
        </div>
        <template v-if="phase === 'qr' && status.qr">
          <n-qr-code
            class="binding-code"
            :value="status.qr"
            :size="180"
            :padding="20"
            role="img"
            aria-label="微信绑定二维码"
          />
          <p class="small">仅限本人扫码。确认后可能替换其他助手，请勿分享二维码。</p>
        </template>
        <form v-if="phase === 'pin'" class="pin-row" @submit.prevent="submitPin">
          <n-input
            v-model:value="pin"
            type="password"
            show-password-on="click"
            placeholder="微信显示的数字验证码"
            :input-props="{ inputmode: 'numeric', autocomplete: 'off', 'aria-label': '微信验证码' }"
            :allow-input="digitsOnly"
            :maxlength="12"
            :disabled="!!busy"
          />
          <n-button type="primary" attr-type="submit" :loading="busy === 'pin'" :disabled="!pin || !!busy">
            确认
          </n-button>
        </form>

        <template v-if="status.bound">
          <p class="small">
            {{ status.saved ? "会话已在本机加密保存" : "退出程序后需要重新扫码" }}
            <template v-if="status.reply_count"> · 已提交 {{ status.reply_count }} 条回复</template>
          </p>
          <p v-if="status.last_reply_at" class="small">上次回复 {{ status.last_reply_at.replace("T", " ") }}</p>
          <n-checkbox
            v-if="status.saved"
            :checked="status.auto_start"
            :disabled="!!busy"
            @update:checked="value => change('preferences', { auto_start: value })"
          >
            启动 HPM-OPT Lab 时自动连接
          </n-checkbox>
          <n-button
            v-else-if="status.can_save"
            size="small"
            secondary
            :disabled="!!busy"
            @click="change('preferences', { auto_start: true })"
          >
            加密保存并开启自动连接
          </n-button>
          <p v-if="running && status.auto_start" class="small">停止接收后将保留会话并关闭自动连接。</p>
        </template>
        <p v-else-if="status.saved" class="small">清除无法读取的本机会话后，可重新扫码绑定。</p>

        <div class="actions">
          <n-button
            v-if="running"
            secondary
            :loading="busy === 'stop'"
            :disabled="!!busy"
            @click="change('stop')"
          >
            {{ status.bound ? "停止接收" : "取消绑定" }}
          </n-button>
          <n-button
            v-else-if="status.bound"
            type="primary"
            :loading="busy === 'start'"
            :disabled="!!busy"
            @click="change('start')"
          >
            恢复接收
          </n-button>
          <n-button v-else-if="!status.saved" type="primary" :loading="busy === 'pair'" :disabled="!!busy" @click="pair">
            <template #icon><QrCode :size="16" /></template>
            生成微信绑定码
          </n-button>
          <n-popconfirm
            v-if="status.bound || status.saved"
            positive-text="清除"
            negative-text="取消"
            :disabled="!!busy"
            @positive-click="change('forget')"
          >
            <template #trigger>
              <n-button quaternary type="error" :disabled="!!busy">清除本机会话</n-button>
            </template>
            <div style="max-width: 280px">
              清除会话将停止接收并关闭自动连接。要撤销微信端授权，还需在微信中管理绑定。
            </div>
          </n-popconfirm>
        </div>
      </template>
      <p class="small">电脑需联网并保持程序运行。回复经微信发送，切换数据目录后可查询新工作区。发送「新对话」可清除对话上下文。</p>
    </div>

    <div class="preview">
      <div class="section-row">
        <h3>本机试问</h3>
        <n-tag size="small" :bordered="false" round>BO 顾问 · 默认思考</n-tag>
      </div>
      <p class="small">
        无需扫码，试问不会发到微信。两端的自然语言提问都会把问题、近期对话和所需项目摘要发给已配置的 BO 顾问服务。未配置时只展示本机查询结果。
      </p>
      <div v-if="trial.length || asking" class="trial-results" role="log" aria-label="试问记录">
        <div v-for="(turn, i) in trial" :key="i">
          <p class="small">{{ turn.question }}</p>
          <p>{{ turn.answer }}</p>
        </div>
        <p v-if="asking" role="status">正在查阅项目…</p>
      </div>
      <n-input
        v-model:value="question"
        type="textarea"
        :autosize="{ minRows: 2, maxRows: 4 }"
        :maxlength="1200"
        :disabled="asking"
        placeholder="例如，这轮最好的结果比基准提高了多少？"
        @keydown.ctrl.enter.prevent="ask"
      />
      <div class="section-row">
        <n-button size="small" quaternary :disabled="!asking && !trial.length" @click="resetTrial">
          {{ asking ? "取消并清空" : "新对话" }}
        </n-button>
        <n-button size="small" type="primary" :loading="asking" :disabled="!question.trim() || asking" @click="ask">
          {{ trial.length ? "继续追问" : "试问" }}
        </n-button>
      </div>
      <div class="divider"></div>
      <div class="section-row">
        <h3>快捷查询预览</h3>
        <n-button size="tiny" quaternary :disabled="!selected || previewLoading" @click="preview(selected.id)">
          <template #icon><RefreshCw :size="13" /></template>
          刷新预览
        </n-button>
      </div>
      <div class="choices" role="group" aria-label="选择预览内容">
        <button
          v-for="cmd in status?.commands"
          :key="cmd.id"
          type="button"
          :aria-pressed="command === cmd.id"
          @click="preview(cmd.id)"
        >
          {{ cmd.label }}
        </button>
      </div>
      <n-select
        v-if="numbered.has(command)"
        size="small"
        aria-label="预览任务"
        :value="taskIndex"
        :options="taskOptions"
        @update:value="index => preview(command, index)"
      />
      <p v-if="selected" class="small">微信发送「{{ example }}」 · {{ selected.description }}</p>
      <div class="reply" :aria-busy="previewLoading" role="status">{{ previewLoading ? "正在查询…" : reply }}</div>
      <p v-if="numbered.has(command)" class="small">
        在微信发送「最近任务」后，再发「{{ selected?.label }} 2」可查询刚才列表中的第 2 项。
      </p>
      <p class="small">快捷查询直接读取本机数据，不调用模型。这里按当前列表预览，不会发送微信消息。</p>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useDocumentVisibility, useElementVisibility } from "@vueuse/core";
import axios from "axios";
import { AlertTriangle, QrCode, RefreshCw } from "lucide-vue-next";

const panel = ref(null);
const inView = useElementVisibility(panel);
const visibility = useDocumentVisibility();
const visible = computed(() => inView.value && visibility.value === "visible");
const status = ref(null);
const phase = computed(() => status.value?.state);
const running = computed(() => ["connecting", "qr", "scanned", "pin", "online", "retry"].includes(phase.value));
const labels = {
  idle: ["未连接", "default"],
  connecting: ["连接中", "info"],
  qr: ["待扫码", "info"],
  scanned: ["待确认", "info"],
  pin: ["待验证", "info"],
  online: ["已连接", "success"],
  retry: ["重连中", "warning"],
  error: ["连接异常", "error"],
};
const badge = computed(() => {
  if (error.value) return ["待刷新", "warning"];
  if (phase.value === "idle" && status.value.bound) return ["已停止", "default"];
  return labels[phase.value] || ["读取中", "default"];
});
const busy = ref("");
const error = ref("");
const remember = ref(true);
const autoStart = ref(true);
const pin = ref("");
const digitsOnly = value => /^\d*$/.test(value);
const command = ref("");
const numbered = new Set(["progress", "best", "params", "trend", "time"]);
const taskIndex = ref(0);
const taskOptions = [
  { label: "当前或最近任务", value: 0 },
  ...[1, 2, 3, 4, 5].map(value => ({ label: "最近任务 · 第 " + value + " 项", value })),
];
const selected = computed(() => status.value?.commands.find(item => item.id === command.value));
const example = computed(() => numbered.has(command.value) && taskIndex.value
  ? selected.value?.label + " " + taskIndex.value : selected.value?.example);
const previewLoading = ref(false);
const reply = ref("");
const api = "/api/wechat/";
let timer, stateRequest, previewRequest;
let disposed = false;
const question = ref("");
const asking = ref(false);
const trial = ref([]);
let conversation, trialRequest;

function resetTrial() {
  trialRequest?.abort();
  asking.value = false;
  question.value = "";
  trial.value = [];
  conversation = null;
}

async function ask() {
  const text = question.value.trim();
  if (disposed || !visible.value || asking.value || !text) return;
  const request = trialRequest = new AbortController();
  conversation ||= globalThis.crypto?.randomUUID?.() || "trial-" + Date.now() + "-" + Math.random().toString(36).slice(2);
  asking.value = true;
  question.value = "";
  let answer;
  try {
    const res = await axios.post(api + "ask", { text, conversation }, { timeout: 46000, signal: request.signal });
    answer = res.data.text;
  } catch (err) {
    const detail = err.response?.data?.detail;
    answer = typeof detail === "string" ? detail : "暂时没有收到回答，请稍后重试。";
  } finally {
    if (!request.signal.aborted) {
      trial.value = [...trial.value.slice(-2), { question: text, answer }];
      asking.value = false;
    }
  }
}

async function preview(id, index = taskIndex.value) {
  if (!visible.value || disposed) return;
  previewRequest?.abort();
  const request = previewRequest = new AbortController();
  command.value = id;
  if (numbered.has(id)) taskIndex.value = index;
  previewLoading.value = true;
  reply.value = "";
  try {
    const { data } = await axios.get(api + "preview", {
      params: { query: id, index: numbered.has(id) ? index : 0 }, signal: request.signal, timeout: 10000,
    });
    if (!request.signal.aborted) reply.value = data.text;
  } catch {
    if (!request.signal.aborted) reply.value = "暂时无法读取回复，请刷新预览。";
  } finally {
    if (!request.signal.aborted) previewLoading.value = false;
  }
}

function applyStatus(data) {
  if (data.state !== "pin") pin.value = "";
  if (data.state !== "qr") data.qr = null;
  status.value = data;
  if (!selected.value && data.commands.length) preview(data.commands[0].id);
}

function schedule() {
  clearTimeout(timer);
  if (disposed || !visible.value || busy.value || !running.value) return;
  const delay = phase.value === "online" || error.value ? 6000 : 1500;
  timer = setTimeout(refreshStatus, delay);
}

function stopPolling() {
  clearTimeout(timer);
  stateRequest?.abort();
  if (status.value?.qr) status.value.qr = null;
}

async function refreshStatus() {
  if (!visible.value || disposed || busy.value) return;
  clearTimeout(timer);
  stateRequest?.abort();
  const request = stateRequest = new AbortController();
  try {
    const { data } = await axios.get(api + "status", { signal: request.signal, timeout: 8000 });
    if (request.signal.aborted) return;
    error.value = "";
    applyStatus(data);
  } catch {
    if (request.signal.aborted) return;
    if (status.value?.qr) status.value.qr = null;
    error.value = "无法读取微信连接状态，请检查桌面程序。";
  } finally {
    if (!request.signal.aborted) schedule();
  }
}

async function change(action, payload = {}) {
  if (busy.value || disposed) return;
  stopPolling();
  error.value = "";
  busy.value = action;
  pin.value = "";
  try {
    const { data } = await axios.post(api + action, payload, { timeout: 20000 });
    if (visible.value && !disposed) applyStatus(data);
    if (action === "forget") {
      remember.value = autoStart.value = true;
      resetTrial();
    }
  } catch (err) {
    const detail = err.response?.data?.detail;
    error.value = typeof detail === "string" ? detail : "操作结果未确认，请重新读取状态。";
  } finally {
    busy.value = "";
    schedule();
  }
}

function pair() {
  const save = remember.value && status.value.can_save !== false;
  return change("pair", { remember: save, auto_start: save && autoStart.value });
}

function submitPin() {
  if (pin.value && digitsOnly(pin.value)) return change("pin", { pin: pin.value });
}

function hide() {
  stopPolling();
  resetTrial();
  previewRequest?.abort();
  pin.value = reply.value = command.value = "";
  taskIndex.value = 0;
  previewLoading.value = false;
}

watch(visible, shown => shown ? refreshStatus() : hide());
onBeforeUnmount(() => {
  disposed = true;
  hide();
});
</script>

<style scoped>
.wechat-panel {
  display: grid;
  grid-template-columns: minmax(238px, 0.82fr) minmax(0, 1.18fr);
  align-items: start;
  gap: 20px;
}
.connection, .preview {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 12px;
  font-size: var(--fs-body);
  color: var(--text-secondary);
}
.connection { padding-block: 8px; }
.options { display: grid; gap: 12px; }
h3, p { margin: 0; line-height: 1.6; }
h3 { font-size: var(--fs-label); font-weight: 600; color: var(--text-primary); }
.section-row, .actions, .choices, .pin-row, .notice {
  display: flex;
  align-items: center;
  gap: 8px;
}
.section-row { justify-content: space-between; }
.actions, .choices { flex-wrap: wrap; }
.notice { color: var(--accent-amber); align-items: flex-start; font-size: var(--fs-caption); }
.notice svg { flex-shrink: 0; margin-top: 2px; }
.error { color: var(--accent-danger); }
.small { color: var(--text-muted); font-size: var(--fs-caption); }
.binding-code { align-self: center; box-sizing: content-box; }
.divider { border-top: 1px solid var(--border-color, rgba(127,127,127,.22)); margin-block: 2px; }
.trial-results {
  display: flex;
  flex-direction: column;
  gap: 12px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: var(--text-primary);
}
.trial-results > div {
  padding: 10px 12px;
  border-radius: var(--radius-control);
  background: var(--surface-card);
  max-height: 16em;
  overflow: auto;
}
.trial-results .small { color: var(--accent-primary); margin-bottom: 4px; }
.preview {
  padding: 14px;
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  border-radius: var(--radius-control);
}
.choices button {
  border: 0;
  border-radius: var(--radius-control);
  font: inherit;
  color: var(--text-secondary);
  background: var(--surface-raised);
  cursor: pointer;
  padding: 6px 10px;
}
.choices button:hover { color: var(--accent-primary); }
.choices button[aria-pressed="true"] {
  color: var(--pill-active-text);
  background: var(--pill-active-bg);
  font-weight: 600;
}
.reply {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: var(--fs-body);
  line-height: 1.65;
  padding: 12px 14px;
  border-radius: var(--radius-control);
  background: var(--surface-card);
  color: var(--text-primary);
  min-height: 4.95em;
  font-variant-numeric: tabular-nums;
}
@media (max-width: 680px) {
  .wechat-panel { grid-template-columns: minmax(0, 1fr); gap: 10px; }
}
</style>
