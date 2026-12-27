<template>
  <div class="mw-time">
    <div class="mw-row mw-caption mw-extent">
      <span>采样范围 {{ fmt(trace.xmin, 8) }}–{{ fmt(trace.xmax, 8) }} ns</span>
      <span v-if="reference != null">CST 起振设置 {{ fmt(reference, 8) }} ns · 仅供对照</span>
    </div>
    <MagicPlot :series="series" :unit="item.unit" axis="时间 (ns)" :compact="compact"
      selectable :interval="selection.range" @select="brush" />
    <form class="mw-selector" @submit.prevent="calculate">
      <div class="mw-row mw-selector-title">
        <b>时域选区</b>
        <small>横向拖选或填写时间，底部滑块仅缩放。同次仿真切换通道保留选区，读数需重新计算。</small>
      </div>
      <div class="mw-row mw-window">
        <div class="mw-row mw-limits">
          <input type="number" class="mw-input" min="0" step="any" aria-label="统计起点 ns" v-model="start" placeholder="起点" required />
          <span>至</span>
          <input type="number" class="mw-input" min="0" step="any" aria-label="统计终点 ns" v-model="end" placeholder="终点" required />
          <span>ns</span>
        </div>
        <button type="button" class="mw-btn" @click="selectAll">选全程</button>
        <button type="button" class="mw-btn" :disabled="start === '' && end === ''" @click="clear">清空</button>
        <button type="submit" class="mw-btn primary" :disabled="!selection.range || busy">
          {{ busy ? '计算中…' : withFFT ? '计算区间与频谱' : '计算区间' }}
        </button>
      </div>
      <div v-if="selection.error || error" role="alert" class="mw-error">{{ selection.error || error }}</div>
      <small v-else-if="!result" role="status">{{ busy ? '读取选区内的原始采样…' : selection.range
        ? '尚未计算。计算后，区间报告将按此时间窗汇总可核对的通道。'
        : '请选择完整区间。未计算时，报告不含 MAGIC 时域统计。' }}</small>
    </form>
    <template v-if="result">
      <div class="mw-caption">当前通道 · {{ item.label }} · 按选区内的原始采样进行时间积分求均值</div>
      <div v-for="(row,i) in result.rows" :key="i" class="mw-readings">
        <b v-if="result.rows.length > 1">{{ series[i].name }}</b>
        <template v-if="hasIntervalReading(row)">
          <div class="mw-row">
            <span>最小 <b>{{ reading(row.min) }}</b></span>
            <span>最大 <b>{{ reading(row.max) }}</b></span>
            <span>时间均值 <b>{{ reading(row.mean) }}</b></span>
          </div>
          <small>实际取样 {{ fmt(row.xmin, 8) }}–{{ fmt(row.xmax, 8) }} ns · {{ num(row.count) }} 点</small>
        </template>
        <small v-else>该记录未覆盖所选区间或采样不足，未计算读数。</small>
      </div>
      <MagicPower v-if="result.power" :stats="result.power" />
      <div v-if="result.warning" class="mw-note warning">{{ result.warning }}</div>
      <MagicSpectrum v-if="result.spectrum" :data="result.spectrum" :item="item" />
    </template>
  </div>
</template>
<script setup>
import { ref, computed, shallowRef, onBeforeUnmount, watch } from "vue";
import axios from "axios";
import { base, explain, fmt, metricScale, num } from "../../utils/magicReview";
import { brushInterval, checkInterval, hasIntervalReading } from "../../utils/magicWindow";
import MagicPlot from "./MagicPlot.vue";
import MagicPower from "./MagicPower.vue";
import MagicSpectrum from "./MagicSpectrum.vue";

const props = defineProps({ run: Object, item: Object, series: Array, compact: Boolean, other: Object, matched: Object });
const trace = computed(() => props.series[0]);
const reference = computed(() => props.run.candidate?.recorded_window_start_ns);
const start = defineModel("start", { type: [Number, String], required: true });
const end = defineModel("end", { type: [Number, String], required: true });
const result = shallowRef(null), busy = ref(false), error = ref("");
const selection = computed(() => checkInterval(start.value, end.value, trace.value));
const scale = computed(() => metricScale(props.item.unit, props.series));
const reading = v => fmt(v / scale.value.factor, 7) + " " + scale.value.unit;
const withFFT = computed(() => !props.other && props.item.unit === "V/m" && props.item.mode === "原始" &&
  /^FIELD E[123] @/i.test(props.item.observable));
const withPower = computed(() => !props.other && props.item.group === "功率与效率" &&
  props.run.catalog.channels.some(c => c.axis === "ns" && c.group === props.item.group && c.unit === "W"));
const reportWindow = computed(() => result.value?.range || null);
defineExpose({ reportWindow });

let request;
function invalidate() {
  request?.abort();
  request = null;
  busy.value = false;
  result.value = null;
  error.value = "";
}
function clear() { start.value = end.value = ""; }
function selectAll() {
  start.value = Math.max(0, trace.value.xmin);
  end.value = trace.value.xmax;
}
function brush(pair) {
  [start.value, end.value] = brushInterval(pair, trace.value);
}
// A draft edit immediately removes the old numbers and the interval from the report link.
watch([start, end], invalidate, { flush: "sync" });
onBeforeUnmount(invalidate);
async function calculate() {
  const range = selection.value.range;
  if (!range || busy.value) return;
  invalidate();
  const ctrl = new AbortController();
  request = ctrl;
  busy.value = true;
  const get = async (run, path, params = range) =>
    (await axios.get(base + "/runs/" + run.id + path, { params, signal: ctrl.signal })).data;
  // The limit reduces only the returned drawing points. All readings use native samples.
  const interval = (run, item) => get(run, "/curve/" + item.id, { ...range, limit: 64 });
  try {
    const { run, item, matched, other } = props;
    const power = withPower.value ? await get(run, "/stats") : null;
    if (ctrl.signal.aborted) return;
    const first = power?.rows.find(row => row.id === item.id) || await interval(run, item);
    if (ctrl.signal.aborted) return;
    if (!hasIntervalReading(first)) throw Error("当前通道未完整覆盖选区或采样不足，请调整起止时间。");
    const output = { range, rows: [first], power };
    try {
      if (matched && other) output.rows.push(await interval(other, matched));
      else if (withFFT.value) output.spectrum = await get(run, "/spectrum/" + item.id);
    } catch (e) {
      if (ctrl.signal.aborted) return;
      output.warning = (other ? "对照记录未计算 · " : "局部频谱未计算 · ") + await explain(e);
    }
    if (!ctrl.signal.aborted) result.value = output;
  } catch (e) {
    if (!ctrl.signal.aborted) {
      const message = await explain(e);
      if (!ctrl.signal.aborted) error.value = message;
    }
  } finally {
    if (request === ctrl) { request = null; busy.value = false; }
  }
}
</script>
<style scoped>
.mw-extent { justify-content: space-between; }
.mw-selector { background: var(--surface-subtle); border-radius: 12px; padding: 12px 14px; margin: 8px 0 12px; }
.mw-selector-title { row-gap: 2px; }
.mw-window { margin: 10px 0 6px; }
.mw-window .mw-limits { flex: 1 1 265px; min-width: 0; flex-wrap: nowrap; gap: 8px; color: var(--text-secondary); }
.mw-window .mw-input { flex: 1; font-variant-numeric: tabular-nums; }
.mw-window .mw-btn { padding-inline: 11px; }
.mw-error { color: var(--mw-alert); font-size: 13px; }
.mw-readings { font-variant-numeric: tabular-nums; font-size: 13px; margin-bottom: 8px; overflow-wrap: anywhere; }
.mw-readings .mw-row { column-gap: 20px; row-gap: 4px; }
</style>
