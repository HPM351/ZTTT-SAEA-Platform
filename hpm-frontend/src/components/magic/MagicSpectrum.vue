<template>
  <details open class="mw-fold mw-spectrum">
    <summary>选区内的局部电场频谱</summary>
    <div class="mw-facts">
      <div><small>局部峰值谱线</small><strong>{{ data.peak_ghz == null ? "未识别" : fmt(data.peak_ghz, 7) + " GHz" }}</strong></div>
      <div><small>谱线间隔</small><strong>{{ fmt(data.bin_ghz * 1000, 6) }} MHz</strong></div>
      <div><small>有效采样</small><strong>{{ num(data.samples) }} 点</strong></div>
    </div>
    <MagicPlot :series="[{ ...data, name: item.label }]" axis="频率 (GHz)" unit="V/m" compact />
    <small>本机计算 · {{ fmt(data.start_ns, 8) }}–{{ fmt(data.end_ns, 8) }} ns · 原始电场去均值后加 Hann 窗，计算单边幅值谱。
      幅值单位 V/m，可能与 MAGIC 原生频谱不同。局部谱峰不能单独用于判定振荡模式。</small>
  </details>
</template>
<script setup>
import { fmt, num } from "../../utils/magicReview";
import MagicPlot from "./MagicPlot.vue";
defineProps({ data: { type: Object, required: true }, item: Object });
</script>
<style scoped>
.mw-spectrum .mw-plot { margin-top: 10px; }
</style>
