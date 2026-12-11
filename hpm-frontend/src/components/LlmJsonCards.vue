<template>
  <!-- 回复是 JSON 的（开局设计、名额建议）：一条建议一张卡片——角色、预期、参数、理由 -->
  <div class="jc">
    <p v-for="note in model.notes" :key="note.label" class="jc-note">
      <b>{{ note.label }}</b>{{ note.text }}
    </p>
    <div v-if="model.rest.length" class="jc-rest">
      <span v-for="item in model.rest" :key="item.label">{{ item.label }}：{{ item.value }}</span>
    </div>
    <div class="jc-list">
      <article
        v-for="(card, index) in model.items"
        :key="index"
        class="jc-card"
        :class="{ 'is-picked': isPicked(card) }"
      >
        <header class="jc-head">
          <span class="jc-title">{{ card.title }}</span>
          <span v-if="isPicked(card)" class="jc-picked">
            已采纳{{ pointIndex != null ? `，落在第 ${pointIndex} 个点` : "" }}
          </span>
        </header>
        <div v-if="card.facts.length" class="jc-facts">
          <span v-for="fact in card.facts" :key="fact.label" class="jc-fact">
            <span class="jc-fact-label">{{ fact.label }}</span>
            <b class="jc-fact-value">{{ fact.value }}</b>
          </span>
        </div>
        <div v-if="card.params.length" class="jc-params">
          <div v-for="[name, value] in card.params" :key="name" class="jc-param">
            <span class="jc-param-name">{{ name }}</span>
            <span class="jc-param-value">{{ formatParam(value) }}</span>
          </div>
        </div>
        <div v-if="card.rest.length" class="jc-params">
          <div v-for="item in card.rest" :key="item.label" class="jc-param">
            <span class="jc-param-name">{{ item.label }}</span>
            <span class="jc-param-value">{{ item.value }}</span>
          </div>
        </div>
        <p v-for="item in card.texts" :key="item.label" class="jc-reason">
          <b class="jc-text-label">{{ item.label }}</b>{{ item.value }}
        </p>
        <p v-if="card.reason" class="jc-reason">{{ card.reason }}</p>
      </article>
    </div>
  </div>
</template>

<script setup>
import { computed } from "vue";

const props = defineProps({
  // parseJsonReply 的结果
  model: { type: Object, required: true },
  // 这次采纳的是哪个角色（换片区时角色对不上卡片，要看参数）
  picked: { type: String, default: "" },
  pickedParams: { type: Object, default: null },
  pointIndex: { type: [Number, String], default: null },
});

const formatParam = (value) =>
  typeof value === "number" && Number.isInteger(value) && Math.abs(value) >= 10000
    ? value.toLocaleString("en-US")
    : String(value);

const sameParams = (a, b) =>
  Boolean(a) &&
  Boolean(b) &&
  Object.keys(a).length === Object.keys(b).length &&
  Object.keys(a).every((key) => Number(a[key]) === Number(b[key]));

const hasPicked = computed(() => Boolean(props.picked || props.pickedParams));

// 有被采纳的参数就按参数认（换片区取的是“探索”候选之一，角色和卡片上的对不上），没有就按角色认
function isPicked(card) {
  if (!hasPicked.value) return false;
  if (props.pickedParams) return sameParams(card.rawParams, props.pickedParams);
  return Boolean(card.role) && card.role === props.picked;
}
</script>

<style scoped>
.jc-note {
  margin: 0 0 10px;
  color: var(--text-primary);
  line-height: 1.7;
}

.jc-note b {
  margin-right: 8px;
  color: var(--text-secondary);
  font-weight: 600;
}

.jc-rest {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  margin-bottom: 10px;
  font-size: 12.5px;
  color: var(--text-secondary);
}

.jc-list {
  display: grid;
  gap: 10px;
}

.jc-card {
  padding: 12px 14px;
  border-radius: var(--radius-control);
  background: var(--surface-card);
  box-shadow: var(--ctl-shadow);
}

.jc-card.is-picked {
  box-shadow: 0 0 0 2px var(--accent-primary-soft), var(--ctl-shadow);
}

.jc-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 8px;
}

.jc-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
}

.jc-picked {
  padding: 0 8px;
  border-radius: var(--radius-pill);
  line-height: 20px;
  font-size: 12px;
  background: var(--accent-primary-soft);
  color: var(--accent-primary);
}

.jc-facts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}

.jc-fact {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  padding: 2px 10px;
  border-radius: var(--radius-chip);
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  font-size: 12.5px;
}

.jc-fact-label {
  color: var(--text-muted);
}

.jc-fact-value {
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}

/* 名字和值绑成一组，换行时不会把一对拆开 */
.jc-params {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(136px, 1fr));
  gap: 6px 16px;
  margin: 0 0 8px;
}

.jc-param {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.jc-param-name {
  flex: none;
  color: var(--text-muted);
  font-family: var(--font-mono);
  font-size: 12.5px;
}

.jc-param-value {
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}

.jc-reason {
  margin: 0 0 6px;
  color: var(--text-secondary);
  line-height: 1.7;
}

.jc-reason:last-child {
  margin-bottom: 0;
}

.jc-text-label {
  margin-right: 8px;
  color: var(--text-muted);
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 400;
}
</style>
