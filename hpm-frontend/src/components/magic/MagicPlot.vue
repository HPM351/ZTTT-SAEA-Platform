<template>
  <div ref="host" class="mw-plot" :class="{ compact }" role="img" :aria-label="caption"></div>
</template>
<script setup>
import { computed, inject, onBeforeUnmount, onMounted, ref, watch, nextTick } from "vue";
import * as echarts from "echarts";
import { fmt, metricScale } from "../../utils/magicReview";

const props = defineProps({
  series: { type: Array, required: true }, axis: String, unit: String, compact: Boolean,
  selectable: Boolean, interval: Object,
});
const emit = defineEmits(["select"]);
const caption = computed(() => props.series.map(v => v.name).join("、") + " · " + props.axis + " · " + props.unit);
const host = ref(null);
const dark = inject("globalTheme", ref(false));
let chart, observer;
function syncInterval() {
  if (!chart || !props.selectable) return;
  const range = props.interval;
  chart.dispatchAction({
    type: "brush",
    areas: range ? [{ brushType: "lineX", xAxisIndex: 0, coordRange: [range.left, range.right] }] : [],
  }, { silent: true });
}
function draw() {
  if (!chart || !host.value) return;
  const css = getComputedStyle(host.value);
  const fg = css.getPropertyValue("--text-secondary").trim() || "#536079";
  const grid = css.getPropertyValue("--border-default").trim() || "#dfe3eb";
  const color = dark.value ? ["#69bcff", "#ffb269", "#58d4b6", "#c4abff"] : ["#1557cd", "#c05621", "#047560", "#7446b8"];
  const scale = metricScale(props.unit, props.series);
  chart.setOption({
    color, animation: false, backgroundColor: "transparent", textStyle: { fontFamily: css.fontFamily, color: fg },
    tooltip: { trigger: "axis", renderMode: "richText", confine: true, axisPointer: { type: "cross" },
      valueFormatter: v => fmt(v, 7) + " " + scale.unit },
    legend: { show: props.series.length > 1, type: "scroll", top: 0, textStyle: { color: fg } },
    grid: { left: 16, right: 24, bottom: 50, top: props.series.length > 1 ? 62 : 39, containLabel: true },
    xAxis: { type: "value", name: props.axis, nameLocation: "middle", nameGap: 27, boundaryGap: [0, 0],
      min: "dataMin", max: "dataMax", scale: true, splitNumber: props.compact ? 4 : 8,
      axisLabel: { color: fg, hideOverlap: true, formatter: v => fmt(v, 5) },
      axisLine: { lineStyle: { color: grid }, onZero: false }, nameTextStyle: { color: fg },
      splitLine: { show: false } },
    yAxis: { type: "value", name: scale.unit, scale: true, nameLocation: "end", nameGap: 16,
      nameTextStyle: { color: fg, align: "left", padding: [0, 0, 0, -25] },
      axisLabel: { color: fg, formatter: v => fmt(v, 4) }, splitLine: { lineStyle: { color: grid, type: "dashed" } } },
    // ECharts adds rectangle/polygon selection tools when no brush toolbox is specified.
    // Only one horizontal time interval is meaningful here.
    toolbox: { show: false },
    brush: props.selectable ? {
      toolbox: ["lineX"], xAxisIndex: 0, seriesIndex: [], brushType: "lineX", removeOnClick: false,
      brushStyle: { color: dark.value ? "rgba(105,188,255,.16)" : "rgba(21,87,205,.10)", borderColor: color[0], borderWidth: 1 },
    } : [],
    dataZoom: [{ type: "inside", filterMode: "none", moveOnMouseMove: !props.selectable },
      { type: "slider", height: 16, bottom: 3, borderColor: "transparent",
        showDetail: false, filterMode: "none", brushSelect: false, textStyle: { color: fg } }],
    series: props.series.map((s, i) => ({ name: s.name, type: "line", showSymbol: false, smooth: false,
      connectNulls: false, clip: true, lineStyle: { width: i ? 1.6 : 1.9, type: i ? "dashed" : "solid" },
      data: s.x.map((x, j) => [x, Number.isFinite(s.y[j]) ? s.y[j] / scale.factor : null]) })),
  }, true);
  if (props.selectable) {
    chart.dispatchAction({ type: "takeGlobalCursor", key: "brush", brushOption: { brushType: "lineX", brushMode: "single" } });
    syncInterval();
  }
}
onMounted(() => {
  chart = echarts.init(host.value, null, { renderer: "canvas" });
  // Deliberately separate the bottom zoom slider from the statistics interval.
  chart.on("brushend", event => {
    const pair = event.areas?.[0]?.coordRange;
    if (props.selectable && pair?.length === 2 && pair.every(Number.isFinite)) emit("select", pair);
  });
  observer = new ResizeObserver(() => chart?.resize());
  observer.observe(host.value);
  draw();
});
watch([() => props.series, () => props.unit, () => props.axis, dark], () => nextTick(draw));
watch(() => props.interval, syncInterval);
onBeforeUnmount(() => { observer?.disconnect(); chart?.dispose(); chart = null; });
</script>
<style scoped>
.mw-plot { width: 100%; height: clamp(255px, 34vh, 440px); min-width: 0; }
.mw-plot.compact { height: clamp(208px, 26vh, 340px); }
</style>
