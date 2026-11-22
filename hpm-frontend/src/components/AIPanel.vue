<template>
  <transition name="slide">
    <div v-if="visible" class="ai-panel">
      <div class="ai-header">
        <div class="ai-icon">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z"/>
          </svg>
        </div>
        <span class="ai-title">AI 优化助手</span>
        <n-select
          v-model:value="permissionLevel"
          :options="permissionOptions"
          size="tiny"
          style="width: 110px; margin-left: auto"
        />
        <button class="collapse-btn" @click="$emit('close')" title="折叠">×</button>
      </div>

      <div class="context-bar">
        <span class="ctx-label">上下文</span>
        <span class="ctx-value">{{ contextLabel || '空闲' }}</span>
      </div>

      <div class="chat-container" ref="chatContainer">
        <div v-if="messages.length === 0" class="empty-hint">
          向 AI 助手提问当前优化状态，或讨论任何提议
        </div>
        <div v-for="(msg, i) in messages" :key="i" :class="['chat-msg', msg.role]">
          <div v-if="msg.toolCalls?.length" class="tool-calls">
            <n-tag v-for="tc in msg.toolCalls" :key="tc" size="tiny" type="info" :bordered="false">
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
          placeholder="输入问题..."
          rows="1"
          @keydown.enter.exact.prevent="sendMessage"
        />
        <button class="send-btn" :disabled="loading || !inputText.trim()" @click="sendMessage">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/>
          </svg>
        </button>
      </div>
    </div>
  </transition>

  <!-- 折叠后的标签条 -->
  <div v-if="!visible" class="collapsed-tab" @click="$emit('open')">
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z"/>
    </svg>
  </div>
</template>

<script setup>
import { ref, watch, nextTick, computed } from 'vue'

const props = defineProps({
  visible: Boolean,
  taskId: String,
  contextLabel: String,
})
const emit = defineEmits(['open', 'close'])

const messages = ref([])
const inputText = ref('')
const loading = ref(false)
const permissionLevel = ref('report_only')
const chatContainer = ref(null)
const inputRef = ref(null)

const permissionOptions = [
  { label: '仅报告', value: 'report_only' },
  { label: '逐条确认', value: 'confirm_each' },
  { label: '自动调整', value: 'auto_adjust' },
]

watch(() => props.visible, async (v) => {
  if (v) {
    await nextTick()
    inputRef.value?.focus()
    if (messages.value.length === 0 && props.taskId) {
      loadHistory()
    }
  }
})

async function loadHistory() {
  try {
    const res = await fetch(`/api/llm/history/${props.taskId}`)
    const data = await res.json()
    if (data.status === 'success' && data.messages?.length) {
      messages.value = data.messages
    }
  } catch {}
}

async function sendMessage() {
  const text = inputText.value.trim()
  if (!text || loading.value || !props.taskId) return
  messages.value.push({ role: 'user', content: text })
  inputText.value = ''
  loading.value = true
  scrollToBottom()

  try {
    const res = await fetch('/api/llm/discuss', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        task_id: props.taskId,
        message: text,
        permission: permissionLevel.value,
      }),
    })
    const data = await res.json()
    const toolNames = (data.actions || []).map(a => a.tool)
    messages.value.push({
      role: 'ai',
      content: data.reply || data.detail || '(空回复)',
      toolCalls: toolNames,
    })
  } catch (e) {
    messages.value.push({ role: 'ai', content: `请求失败: ${e.message}` })
  } finally {
    loading.value = false
    scrollToBottom()
  }
}

function scrollToBottom() {
  nextTick(() => {
    if (chatContainer.value) {
      chatContainer.value.scrollTop = chatContainer.value.scrollHeight
    }
  })
}
</script>

<style scoped>
.ai-panel {
  width: 360px; min-width: 280px; display: flex; flex-direction: column;
  background: var(--n-color-modal, #111620); border-left: 1px solid rgba(128,128,128,.15);
  height: 100%; overflow: hidden;
}

.ai-header {
  padding: 12px 16px; display: flex; align-items: center; gap: 8px;
  border-bottom: 1px solid rgba(128,128,128,.12);
  background: rgba(128,128,128,.05);
}
.ai-icon {
  width: 26px; height: 26px; border-radius: 6px;
  background: linear-gradient(135deg, #1f6feb, #8957e5);
  display: flex; align-items: center; justify-content: center; color: #fff;
}
.ai-title { font-size: 14px; font-weight: 600; color: var(--n-text-color, #e6edf3); }
.collapse-btn {
  width: 24px; height: 24px; border-radius: 4px; border: none; background: transparent;
  color: var(--n-text-color-disabled, #8b949e); cursor: pointer; font-size: 18px;
}
.collapse-btn:hover { background: rgba(128,128,128,.1); }

.context-bar {
  padding: 8px 16px; border-bottom: 1px solid rgba(128,128,128,.08);
  display: flex; align-items: center; gap: 8px;
}
.ctx-label { font-size: 10px; text-transform: uppercase; letter-spacing: .5px; color: var(--n-text-color-disabled, #8b949e); }
.ctx-value { font-size: 12px; color: var(--n-text-color, #c9d1d9); }

.chat-container {
  flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 8px;
}
.empty-hint {
  text-align: center; color: var(--n-text-color-disabled, #8b949e); font-size: 13px;
  padding: 40px 20px;
}

.chat-msg {
  max-width: 92%; padding: 8px 12px; border-radius: 8px; font-size: 12.5px; line-height: 1.5;
  animation: msg-in .2s ease;
}
.chat-msg.user {
  align-self: flex-end; background: var(--n-color-primary, #1f6feb); color: #fff;
  border-radius: 8px 8px 2px 8px;
}
.chat-msg.ai {
  align-self: flex-start; background: rgba(128,128,128,.08); color: var(--n-text-color, #c9d1d9);
  border: 1px solid rgba(128,128,128,.1); border-radius: 8px 8px 8px 2px;
}
.tool-calls { margin-bottom: 4px; display: flex; gap: 4px; flex-wrap: wrap; }
.msg-text { white-space: pre-wrap; }

.typing-indicator {
  display: flex; gap: 4px; padding: 8px 12px; align-self: flex-start;
}
.typing-indicator span {
  width: 6px; height: 6px; border-radius: 50%; background: var(--n-text-color-disabled, #484f58);
  animation: blink 1.4s infinite;
}
.typing-indicator span:nth-child(2) { animation-delay: .2s; }
.typing-indicator span:nth-child(3) { animation-delay: .4s; }

.chat-input {
  padding: 10px 12px; border-top: 1px solid rgba(128,128,128,.12);
  display: flex; gap: 8px; align-items: flex-end;
  background: rgba(128,128,128,.03);
}
.chat-input textarea {
  flex: 1; padding: 8px 12px; border-radius: 8px; resize: none; height: 38px;
  border: 1px solid rgba(128,128,128,.2); background: transparent; outline: none;
  color: var(--n-text-color, #e6edf3); font-size: 13px; font-family: inherit;
}
.chat-input textarea:focus { border-color: var(--n-color-primary, #1f6feb); }
.send-btn {
  width: 34px; height: 34px; border-radius: 8px; border: none; cursor: pointer;
  background: var(--n-color-primary, #1f6feb); color: #fff;
  display: flex; align-items: center; justify-content: center; flex-shrink: 0;
}
.send-btn:disabled { background: rgba(128,128,128,.15); color: var(--n-text-color-disabled, #484f58); }
.send-btn:not(:disabled):hover { filter: brightness(1.2); }

.collapsed-tab {
  position: fixed; right: 0; top: 50%; transform: translateY(-50%);
  padding: 12px 6px; background: var(--n-color-primary, #1f6feb); color: #fff;
  border-radius: 6px 0 0 6px; cursor: pointer; z-index: 100;
  writing-mode: vertical-rl; font-size: 11px; letter-spacing: 2px;
  display: flex; align-items: center; gap: 4px;
}
.collapsed-tab:hover { filter: brightness(1.2); }

@keyframes msg-in { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: translateY(0); } }
@keyframes blink { 0%, 80%, 100% { opacity: .3; } 40% { opacity: 1; } }

.slide-enter-active, .slide-leave-active { transition: transform .25s ease, opacity .25s; }
.slide-enter-from, .slide-leave-to { transform: translateX(100%); opacity: 0; }
</style>
