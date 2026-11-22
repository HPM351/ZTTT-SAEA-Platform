<template>
  <transition name="slide">
    <div v-if="visible" class="ai-panel">
      <div class="ai-header">
        <div class="ai-icon">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z"/>
          </svg>
        </div>
        <span class="ai-title">AI 助手</span>
        <span class="ai-perm-badge">{{ permLabels[permissionLevel] }}</span>
        <n-select
          v-model:value="permissionLevel"
          :options="permissionOptions"
          size="tiny"
          style="width: 100px; margin-left: auto"
        />
        <button class="collapse-btn" @click="$emit('close')" title="折叠">×</button>
      </div>

      <div class="context-bar">
        <span class="ctx-label">上下文</span>
        <span class="ctx-value">{{ contextLabel || '空闲' }}</span>
      </div>

      <div class="chat-container" ref="chatContainer">
        <!-- 空状态：可点击的示例问题 -->
        <div v-if="messages.length === 0" class="empty-state">
          <div class="es-icon">
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="color: var(--hp-accent, #58a6ff)">
              <path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z"/>
            </svg>
          </div>
          <div class="es-title">AI 优化助手</div>
          <div class="es-suggestions">
            <button v-for="q in sampleQuestions" :key="q" class="es-suggestion" @click="quickAsk(q)">
              {{ q.icon }} {{ q.text }}
              <span class="es-arrow">→</span>
            </button>
          </div>
        </div>

        <!-- 对话消息 -->
        <div v-for="(msg, i) in messages" :key="i" :class="['chat-msg', msg.role]">
          <div v-if="msg.toolCalls?.length" class="tool-calls">
            <span v-for="tc in msg.toolCalls" :key="tc" class="tool-tag">{{ tc }}</span>
          </div>
          <div class="msg-text">{{ msg.content }}</div>
        </div>

        <!-- Diff 提议卡片 -->
        <div v-if="activeProposal" class="proposal-card">
          <div class="p-title">{{ activeProposal.title }}</div>
          <div v-for="row in activeProposal.rows" :key="row.param" class="p-row">
            <span class="p-param">{{ row.param }}</span>
            <span class="p-old">{{ row.old }}</span>
            <span class="p-arrow">→</span>
            <span :class="{'p-new': row.changed, 'p-same': !row.changed}">{{ row.new }}</span>
            <span v-if="row.delta" :class="{'p-delta': row.changed}">{{ row.delta }}</span>
          </div>
          <div class="p-actions">
            <button class="p-btn primary" @click="$emit('accept-proposal')">采纳</button>
            <button class="p-btn" @click="continueDiscussion">继续讨论</button>
            <button class="p-btn ghost" @click="activeProposal = null">跳过</button>
          </div>
        </div>

        <!-- 打字指示器 -->
        <div v-if="loading" class="typing-indicator">
          <span></span><span></span><span></span>
        </div>
      </div>

      <div class="chat-input">
        <div class="input-box">
          <textarea
            ref="inputRef"
            v-model="inputText"
            placeholder="输入问题或讨论提议..."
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
    </div>
  </transition>

  <!-- 折叠后的图标栏（Cursor 式，不消失） -->
  <div v-if="!visible" class="icon-rail" @click="$emit('open')" title="打开 AI 助手">
    <div class="rail-icon">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
        <path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z"/>
      </svg>
    </div>
  </div>
</template>

<script setup>
import { ref, watch, nextTick, computed } from 'vue'

const props = defineProps({
  visible: Boolean,
  taskId: String,
  contextLabel: String,
  proposal: Object, // { title, rows: [{param, old, new, changed, delta}] }
})
const emit = defineEmits(['open', 'close', 'accept-proposal'])

const messages = ref([])
const inputText = ref('')
const loading = ref(false)
const permissionLevel = ref('report_only')
const chatContainer = ref(null)
const inputRef = ref(null)
const activeProposal = ref(null)

const permissionOptions = [
  { label: '仅报告', value: 'report_only' },
  { label: '逐条确认', value: 'confirm_each' },
  { label: '自动调整', value: 'auto_adjust' },
]
const permLabels = { report_only: '仅报告', confirm_each: '逐条确认', auto_adjust: '自动调整' }

const sampleQuestions = [
  { icon: '📊', text: '当前优化到哪个阶段了？' },
  { icon: '📻', text: '为什么频率一直进不了带？' },
  { icon: '🔬', text: '灵敏度分析显示什么？' },
]

watch(() => props.visible, async (v) => {
  if (v) {
    await nextTick()
    inputRef.value?.focus()
    if (messages.value.length === 0 && props.taskId) loadHistory()
  }
})

watch(() => props.proposal, (p) => {
  if (p) activeProposal.value = p
})

async function loadHistory() {
  try {
    const res = await fetch(`/api/llm/history/${props.taskId}`)
    const data = await res.json()
    if (data.status === 'success' && data.messages?.length) messages.value = data.messages
  } catch {}
}

function quickAsk(q) {
  inputText.value = q.text
  sendMessage()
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
      body: JSON.stringify({ task_id: props.taskId, message: text, permission: permissionLevel.value }),
    })
    const data = await res.json()
    const toolNames = (data.actions || []).map(a => a.tool)
    messages.value.push({ role: 'ai', content: data.reply || '(空回复)', toolCalls: toolNames })
  } catch (e) {
    messages.value.push({ role: 'ai', content: `请求失败: ${e.message}` })
  } finally {
    loading.value = false
    scrollToBottom()
  }
}

function continueDiscussion() {
  if (activeProposal.value) {
    inputText.value = `关于提议「${activeProposal.value.title}」，我想调整：`
    inputRef.value?.focus()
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
  width: 340px; min-width: 280px; display: flex; flex-direction: column;
  background: var(--n-color-modal, #0d0e11);
  border-left: 1px solid rgba(255,255,255,.06);
  height: 100%; overflow: hidden;
}

.ai-header {
  padding: 14px 16px 10px; display: flex; align-items: center; gap: 8px;
  border-bottom: 1px solid rgba(255,255,255,.06);
}
.ai-icon {
  width: 28px; height: 28px; border-radius: 8px;
  background: linear-gradient(135deg, #58a6ff, #8957e5);
  display: flex; align-items: center; justify-content: center; color: #fff;
}
.ai-title { font-size: 14px; font-weight: 700; color: var(--n-text-color, #e6edf3); }
.ai-perm-badge {
  font-size: 10px; padding: 2px 8px; border-radius: 10px;
  background: rgba(88,166,255,.1); color: #58a6ff; font-weight: 500;
}
.collapse-btn {
  width: 24px; height: 24px; border-radius: 4px; border: none; background: transparent;
  color: var(--n-text-color-disabled, #8b949e); cursor: pointer; font-size: 18px;
}
.collapse-btn:hover { background: rgba(255,255,255,.05); }

.context-bar {
  padding: 8px 16px; border-bottom: 1px solid rgba(255,255,255,.04);
  display: flex; align-items: center; gap: 8px;
}
.ctx-label { font-size: 10px; text-transform: uppercase; letter-spacing: .5px; color: var(--n-text-color-disabled, #484f58); }
.ctx-value { font-size: 12px; color: var(--n-text-color-2, #8b949e); }

.chat-container {
  flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 8px;
}
.chat-container::-webkit-scrollbar { width: 4px; }
.chat-container::-webkit-scrollbar-thumb { background: rgba(255,255,255,.08); border-radius: 2px; }

/* 空状态 */
.empty-state { text-align: center; padding: 32px 16px; }
.es-icon {
  width: 56px; height: 56px; margin: 0 auto 16px; border-radius: 16px;
  background: rgba(88,166,255,.08); display: flex; align-items: center; justify-content: center;
}
.es-title { font-size: 16px; font-weight: 600; color: var(--n-text-color, #e6edf3); margin-bottom: 16px; }
.es-suggestions { display: flex; flex-direction: column; gap: 6px; }
.es-suggestion {
  padding: 10px 14px; border-radius: 8px; text-align: left;
  background: rgba(255,255,255,.03); border: 1px solid rgba(255,255,255,.06);
  font-size: 13px; color: var(--n-text-color-2, #8b949e); cursor: pointer;
  transition: all .15s; display: flex; align-items: center; gap: 8px;
  font-family: inherit;
}
.es-suggestion:hover {
  background: rgba(88,166,255,.08); border-color: rgba(88,166,255,.25); color: var(--n-text-color, #e6edf3);
}
.es-arrow { margin-left: auto; color: var(--n-text-color-disabled, #484f58); }

/* 对话消息 */
.chat-msg {
  max-width: 92%; padding: 10px 14px; border-radius: 8px; font-size: 13px; line-height: 1.6;
  animation: msg-in .2s ease;
}
.chat-msg.user {
  align-self: flex-end; background: #58a6ff; color: #fff;
  border-radius: 8px 8px 4px 8px;
}
.chat-msg.ai {
  align-self: flex-start; background: rgba(255,255,255,.03);
  border: 1px solid rgba(255,255,255,.06);
  border-radius: 8px 8px 8px 4px;
  color: var(--n-text-color, #c9d1d9);
}
.tool-calls { margin-bottom: 4px; display: flex; gap: 4px; flex-wrap: wrap; }
.tool-tag {
  padding: 2px 6px; border-radius: 4px;
  background: rgba(88,166,255,.1); color: #58a6ff;
  font-size: 10px; font-family: 'SF Mono', Consolas, monospace;
}
.msg-text { white-space: pre-wrap; }

/* Diff 提议卡片 */
.proposal-card {
  align-self: flex-start; width: 100%;
  background: rgba(255,255,255,.03); border: 1px solid rgba(88,166,255,.25);
  border-radius: 8px; padding: 12px 14px; margin: 4px 0;
}
.p-title { font-size: 11px; color: #58a6ff; font-weight: 600; margin-bottom: 8px; }
.p-row {
  display: flex; align-items: center; gap: 8px; padding: 4px 0;
  font-family: 'SF Mono', Consolas, monospace; font-size: 12px;
  border-bottom: 1px solid rgba(255,255,255,.04);
}
.p-row:last-of-type { border-bottom: none; }
.p-param { width: 100px; color: var(--n-text-color-2, #8b949e); flex-shrink: 0; }
.p-old { color: var(--n-text-color-disabled, #484f58); text-decoration: line-through; }
.p-arrow { color: var(--n-text-color-disabled, #484f58); }
.p-new { color: #58a6ff; font-weight: 600; }
.p-same { color: var(--n-text-color-2, #8b949e); }
.p-delta { font-size: 10px; color: #e3b341; margin-left: auto; }
.p-actions { display: flex; gap: 6px; margin-top: 8px; }
.p-btn {
  padding: 4px 14px; border-radius: 6px; font-size: 11px; cursor: pointer;
  border: 1px solid rgba(255,255,255,.06); background: rgba(255,255,255,.05);
  color: var(--n-text-color, #c9d1d9); font-family: inherit;
  transition: all .15s;
}
.p-btn.primary { background: #58a6ff; border-color: #58a6ff; color: #fff; }
.p-btn.primary:hover { filter: brightness(1.15); }
.p-btn.ghost { background: transparent; border-color: transparent; color: var(--n-text-color-disabled, #484f58); }
.p-btn:not(.primary):not(.ghost):hover { background: rgba(255,255,255,.08); }

/* 打字指示器 */
.typing-indicator { display: flex; gap: 3px; padding: 8px 0; align-self: flex-start; }
.typing-indicator span {
  width: 5px; height: 5px; border-radius: 50%;
  background: var(--n-text-color-disabled, #484f58); animation: blink 1.4s infinite;
}
.typing-indicator span:nth-child(2) { animation-delay: .2s; }
.typing-indicator span:nth-child(3) { animation-delay: .4s; }

/* 输入区 */
.chat-input { padding: 10px 12px; border-top: 1px solid rgba(255,255,255,.06); }
.input-box {
  display: flex; gap: 8px; align-items: center;
  padding: 8px 12px; border-radius: 8px;
  border: 1px solid rgba(255,255,255,.06); background: rgba(255,255,255,.03);
  transition: border-color .15s, box-shadow .15s;
}
.input-box:focus-within { border-color: #58a6ff; box-shadow: 0 0 0 2px rgba(88,166,255,.15); }
.input-box textarea {
  flex: 1; background: transparent; border: none; outline: none; resize: none; height: 36px;
  color: var(--n-text-color, #e6edf3); font-size: 13px; font-family: inherit;
}
.input-box textarea::placeholder { color: var(--n-text-color-disabled, #484f58); }
.input-box textarea:focus { border: none; box-shadow: none; }
.send-btn {
  width: 32px; height: 32px; border-radius: 8px; border: none; cursor: pointer;
  background: #58a6ff; color: #fff; display: flex; align-items: center; justify-content: center; flex-shrink: 0;
}
.send-btn:disabled { background: rgba(255,255,255,.08); color: var(--n-text-color-disabled, #484f58); }
.send-btn:not(:disabled):hover { filter: brightness(1.15); }

/* 折叠图标栏（Cursor 式） */
.icon-rail {
  position: fixed; right: 0; top: 50%; transform: translateY(-50%);
  width: 48px; height: 80px; cursor: pointer; z-index: 100;
  background: var(--n-color-modal, #0d0e11);
  border: 1px solid rgba(255,255,255,.06); border-right: none;
  border-radius: 8px 0 0 8px;
  display: flex; align-items: center; justify-content: center;
  transition: background .15s;
}
.icon-rail:hover { background: rgba(255,255,255,.05); }
.rail-icon { color: #58a6ff; }

@keyframes msg-in { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: translateY(0); } }
@keyframes blink { 0%, 80%, 100% { opacity: .3; } 40% { opacity: 1; } }

.slide-enter-active, .slide-leave-active { transition: transform .25s ease, opacity .25s; }
.slide-enter-from, .slide-leave-to { transform: translateX(100%); opacity: 0; }
</style>
