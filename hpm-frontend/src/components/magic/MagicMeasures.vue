<template>
  <details v-if="review?.metrics?.length" class="mw-fold">
    <summary>{{ preview ? "计划观测与比较口径" : "观测与比较口径" }} · 哪些结果能与 CST 对照</summary>
    <div class="mw-measures">
      <div v-for="m in review.metrics" :key="m.label">
        <strong>{{ m.label }}</strong>
        <span :class="{ unavailable: !m.keys.length || m.missing?.length }">{{ m.status }}</span>
        <code v-if="m.keys.length">{{ m.keys.join(' · ') }}</code>
        <p>{{ m.note }}<span v-if="m.missing?.length" class="unavailable"> 未核实的通道为 {{ m.missing.join('、') }}。</span></p>
      </div>
    </div>
  </details>
</template>

<script setup>
defineProps({ review: Object, preview: Boolean });
</script>

<style scoped>
.mw-measures > div { padding: 10px 0; border-bottom: 1px solid var(--border-default); }
.mw-measures > div:last-child { border-bottom: none; }
.mw-measures span, code { margin-left: 12px; font-size: 12px; }
.mw-measures p { margin: 4px 0 0; font-size: 13px; line-height: 1.6; }
.unavailable { color: var(--text-warning, #bc7012); font-weight: 600; }
</style>
