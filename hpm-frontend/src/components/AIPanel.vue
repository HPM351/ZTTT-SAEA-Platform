<template>
  <transition name="slide">
    <div v-if="visible" class="ai-panel">
      <div class="ai-header">
        <div class="ai-icon">
          <n-icon size="15"><MessageSquare /></n-icon>
        </div>
        <span class="ai-title">AI 优化助手</span>
        <span class="readonly-note">任务快照 · 只读</span>
        <button type="button" class="collapse-btn" @click="$emit('close')" title="收起" aria-label="收起 AI 助手">
          <n-icon size="16"><X /></n-icon>
        </button>
      </div>

      <div class="context-bar">
        <span class="ctx-label">上下文</span>
        <span class="ctx-value">{{ contextLabel || '空闲' }}</span>
      </div>

      <div class="chat-container" ref="chatContainer">
        <div v-if="messages.length === 0" class="empty-hint">
          可询问当前任务的进度或已保存的记录。
        </div>
        <div v-for="(msg, i) in messages" :key="i" :class="['chat-msg', msg.role]">
          <div v-if="msg.toolCalls?.length" class="tool-calls">
            <n-tag v-for="tc in msg.toolCalls" :key="tc" size="small" type="info" :bordered="false">
              {{ tc }}
            </n-tag>
          </div>
          <div class="msg-text">{{ msg.content }}</div>
        </div>
        <div v-if="loading" class="typing-indicator">
          <span></span><span></span><span></span>
        </div>
      </div>

      <div class="chat-input">
        <textarea
          ref="inputRef"
          v-model="inputText"
          :placeholder="taskId ? '输入问题...' : '请先选择任务'"
          :disabled="!taskId"
          rows="1"
          @keydown.enter.exact.prevent="sendMessage"
        />
        <button
          type="button"
          class="send-btn"
          :disabled="!taskId || loading || !inputText.trim()"
          @click="sendMessage"
          aria-label="发送"
        >
          <n-icon size="15"><Send /></n-icon>
        </button>
      </div>
    </div>
  </transition>

  <!-- 折叠后的标签条 -->
  <button v-if="!visible" type="button" class="collapsed-tab" aria-label="打开 AI 助手" @click="$emit('open')">
    <n-icon size="16"><MessageSquare /></n-icon>
  </button>
</template>

<script setup>
import { ref, watch, nextTick } from 'vue'
import { MessageSquare, Send, X } from 'lucide-vue-next'

const props = defineProps({
  visible: Boolean,
  taskId: String,
  contextLabel: String,
})
defineEmits(['open', 'close'])

const messages = ref([])
const inputText = ref('')
const loading = ref(false)
let revision = 0
const chatContainer = ref(null)
const inputRef = ref(null)

watch(() => props.taskId, () => {
  revision++
  messages.value = []
  inputText.value = ''
  loading.value = false
  if (props.visible && props.taskId) loadHistory()
}, { immediate: true })

watch(() => props.visible, async (v) => {
  if (v) {
    await nextTick()
    inputRef.value?.focus()
    if (messages.value.length === 0 && props.taskId) loadHistory()
  }
})

async function loadHistory() {
  const version = ++revision
  try {
    const res = await fetch(`/api/llm/history/${encodeURIComponent(props.taskId)}`)
    const data = await res.json()
    if (version === revision && data.status === 'success' && data.messages?.length) messages.value = data.messages
  } catch {}
}

async function sendMessage() {
  const text = inputText.value.trim()
  if (!text || loading.value || !props.taskId) return
  const version = ++revision
  messages.value.push({ role: 'user', content: text })
  inputText.value = ''
  loading.value = true
  scrollToBottom()

  try {
    const res = await fetch('/api/llm/discuss', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task_id: props.taskId, message: text }),
    })
    const data = await res.json()
    if (version !== revision) return
    const toolNames = (data.actions || []).map(a => a.tool)
    messages.value.push({ role: 'ai', content: data.reply || data.detail || '(空回复)', toolCalls: toolNames })
  } catch (e) {
    if (version === revision) messages.value.push({ role: 'ai', content: `请求失败: ${e.message}` })
  } finally {
    if (version === revision) {
      loading.value = false
      scrollToBottom()
    }
  }
}

function scrollToBottom() {
  nextTick(() => {
    if (chatContainer.value) chatContainer.value.scrollTop = chatContainer.value.scrollHeight
  })
}
</script>

<style scoped>
.ai-panel {
  width: 360px;
  min-width: 280px;
  display: flex;
  flex-direction: column;
  background-color: var(--surface-card);
  box-shadow: var(--shadow-overlay);
  height: 100%;
  overflow: hidden;
  color: var(--text-primary);
}

.ai-header {
  padding: 14px 16px;
  display: flex;
  align-items: center;
  gap: 8px;
  border-bottom: 1px solid var(--table-divider);
  background-color: var(--surface-card);
}

.ai-icon {
  width: 28px;
  height: 28px;
  border-radius: var(--radius-chip);
  background-color: var(--accent-primary-soft);
  color: var(--accent-primary);
  display: flex;
  align-items: center;
  justify-content: center;
}

.ai-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.readonly-note {
  margin-left: auto;
  font-size: 13px;
  color: var(--text-muted);
}

.collapse-btn {
  width: 28px;
  height: 28px;
  border-radius: var(--radius-chip);
  border: none;
  background: transparent;
  color: var(--text-secondary);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background-color var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out);
}

.collapse-btn:hover {
  background-color: var(--surface-subtle);
  color: var(--text-primary);
}

.context-bar {
  padding: 10px 16px;
  border-bottom: 1px solid var(--table-divider);
  display: flex;
  align-items: center;
  gap: 8px;
  background-color: var(--surface-subtle);
}

.ctx-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
}

.ctx-value {
  font-size: 13px;
  color: var(--text-primary);
  font-family: var(--font-mono);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-container {
  flex: 1;
  overflow-y: auto;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.empty-hint {
  text-align: center;
  color: var(--text-muted);
  font-size: 13px;
  padding: 40px 20px;
}

.chat-msg {
  max-width: 92%;
  padding: 10px 14px;
  border-radius: var(--radius-control);
  font-size: 13px;
  line-height: 1.55;
}

.chat-msg.user {
  align-self: flex-end;
  background-color: var(--accent-primary-solid);
  color: #ffffff;
  border-bottom-right-radius: 4px;
}

.chat-msg.ai {
  align-self: flex-start;
  background-color: var(--surface-subtle);
  color: var(--text-primary);
  border-bottom-left-radius: 4px;
}

.tool-calls {
  margin-bottom: 6px;
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.msg-text {
  white-space: pre-wrap;
}

.typing-indicator {
  display: flex;
  gap: 5px;
  padding: 8px 12px;
  align-self: flex-start;
}

.typing-indicator span {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background-color: var(--text-muted);
  animation: blink 1.4s infinite;
}

.typing-indicator span:nth-child(2) {
  animation-delay: 0.2s;
}

.typing-indicator span:nth-child(3) {
  animation-delay: 0.4s;
}

.chat-input {
  padding: 12px;
  border-top: 1px solid var(--table-divider);
  display: flex;
  gap: 8px;
  align-items: flex-end;
  background-color: var(--surface-card);
}

.chat-input textarea {
  flex: 1;
  padding: 8px 12px;
  border-radius: var(--radius-control);
  resize: none;
  height: 38px;
  border: 1px solid var(--input-border);
  background-color: var(--surface-subtle);
  outline: none;
  color: var(--text-primary);
  font-size: 13px;
  font-family: inherit;
  transition: border-color var(--dur-fast) var(--ease-out);
}

.chat-input textarea:focus {
  border-color: var(--focus-ring);
}

.send-btn {
  width: 36px;
  height: 36px;
  border-radius: var(--radius-control);
  border: none;
  cursor: pointer;
  background-color: var(--accent-primary-solid);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  transition: background-color var(--dur-fast) var(--ease-out);
}

.send-btn:disabled {
  background-color: var(--surface-subtle);
  color: var(--text-muted);
  cursor: not-allowed;
}

.send-btn:not(:disabled):hover {
  background-color: var(--accent-primary-hover);
}

.collapsed-tab {
  border: none;
  position: fixed;
  right: 0;
  top: 50%;
  transform: translateY(-50%);
  padding: 12px 8px;
  background-color: var(--pill-active-bg);
  color: var(--pill-active-text);
  border-radius: var(--radius-chip) 0 0 var(--radius-chip);
  box-shadow: var(--shadow-card);
  cursor: pointer;
  z-index: 100;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background-color var(--dur-fast) var(--ease-out);
}

.collapsed-tab:hover {
  background-color: var(--pill-active-hover);
}

@keyframes blink {
  0%, 80%, 100% { opacity: 0.3; }
  40% { opacity: 1; }
}

.slide-enter-active,
.slide-leave-active {
  transition: transform var(--dur-base) var(--ease-out), opacity var(--dur-base) var(--ease-out);
}

.slide-enter-from,
.slide-leave-to {
  transform: translateX(100%);
  opacity: 0;
}
</style>
