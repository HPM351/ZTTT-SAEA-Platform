<template>
  <div class="mw-power">
    <b>功率区间统计</b>
    <div v-if="stats.rows.length" class="mw-facts">
      <div v-for="r in mainRows" :key="r.id" :title="r.name">
        <small>{{ r.label }} · 时间均值</small>
        <strong>{{ r.covered ? watts(r.mean) : "窗口不足" }}</strong>
      </div>
      <div v-if="stats.port_ratio">
        <small>区间端口能量比</small><strong>{{ fmt(stats.port_ratio.percent, 6) }} %</strong>
      </div>
    </div>
    <div v-if="stats.port_ratio" class="mw-caption">
      端口能量比取自 {{ fmt(stats.port_ratio.start_ns, 8) }}–{{ fmt(stats.port_ratio.end_ns, 8) }} ns 的
      {{ num(stats.port_ratio.samples) }} 对采样点，按输出与输入功率积分之比计算，与 CST 指定模式效率的定义不同。
    </div>
    <small v-else>没有同窗且可核对的输入、输出端口功率对，不计算能量比。</small>
    <details v-if="stats.rows.length" class="mw-fold">
      <summary>查看所有功率通道和实际取样区间</summary>
      <div class="mw-table-scroll">
        <table class="mw-table">
          <thead><tr><th>观测</th><th>时间均值</th><th>最大偏差</th><th>相对波动</th><th>起止时间 (ns)</th><th>样本数</th></tr></thead>
          <tbody><tr v-for="r in stats.rows" :key="r.id">
            <td>{{ r.name }}</td><td>{{ r.covered ? watts(r.mean) : "窗口不足" }}</td>
            <td>{{ r.fluc_abs != null ? watts(r.fluc_abs) : "—" }}</td>
            <td>{{ r.fluc_rel != null ? fmt(100 * r.fluc_rel) + " %" : "—" }}</td>
            <td>{{ fmt(r.xmin, 7) }} – {{ fmt(r.xmax, 7) }}</td><td>{{ num(r.count) }}</td>
          </tr></tbody>
        </table>
      </div>
      <small>相对波动按各采样值偏离算术平均值的最大绝对偏差除以均值绝对值计算。均值为零、区间不完整或不足 11 点时不报相对值。这里的波动不参与优化评分。</small>
    </details>
  </div>
</template>
<script setup>
import { computed } from "vue";
import { fmt, num } from "../../utils/magicReview";
const props = defineProps({ stats: { type: Object, required: true } });
const mainRows = computed(() => {
  const all = props.stats.rows;
  const names = ["outputpower", "inputpower", "modeplanepowermean", "netflux", "sourcework"];
  const rows = names.map(k => all.find(r => r.name.toLowerCase() === k)).filter(Boolean);
  return rows.length ? rows : all.slice(0, 3);
});
const watts = v => Math.abs(v) >= 1e9 ? fmt(v / 1e9, 6) + " GW" : Math.abs(v) >= 1e6 ? fmt(v/1e6, 6) + " MW" : fmt(v, 6) + " W";
</script>
<style scoped>
.mw-power { margin-top: 20px; padding-top: 18px; border-top: 1px solid var(--border-default); }
</style>
