<template>
  <!-- 提示词里那张字符画剖面图（# 非真空、. 真空）画成图形，按每格的真实尺寸 dr × dz 定比例 -->
  <svg
    class="fig-svg"
    :width="width"
    :height="height"
    :viewBox="`0 0 ${width} ${height}`"
    role="img"
    :aria-label="ariaLabel"
  >
    <rect class="fig-void" :x="margin.left" :y="margin.top" :width="plotWidth" :height="plotHeight" />
    <rect
      v-for="(run, idx) in runs"
      :key="idx"
      class="fig-solid"
      :x="run.x"
      :y="run.y"
      :width="run.w"
      :height="run.h"
    />
    <g class="fig-axis">
      <line :x1="margin.left" :y1="margin.top" :x2="margin.left" :y2="axisY" />
      <line :x1="margin.left" :y1="axisY" :x2="margin.left + plotWidth" :y2="axisY" />
      <g v-for="tick in zTicks" :key="`z${tick.value}`">
        <template v-if="horizontal">
          <line :x1="tick.pos" :y1="axisY" :x2="tick.pos" :y2="axisY + 4" />
          <text :x="tick.pos" :y="axisY + 17" text-anchor="middle">{{ tick.value }}</text>
        </template>
        <template v-else>
          <line :x1="margin.left - 4" :y1="tick.pos" :x2="margin.left" :y2="tick.pos" />
          <text :x="margin.left - 7" :y="tick.pos + 4" text-anchor="end">{{ tick.value }}</text>
        </template>
      </g>
      <g v-for="tick in rTicks" :key="`r${tick.value}`">
        <template v-if="horizontal">
          <line :x1="margin.left - 4" :y1="tick.pos" :x2="margin.left" :y2="tick.pos" />
          <text :x="margin.left - 7" :y="tick.pos + 4" text-anchor="end">{{ tick.value }}</text>
        </template>
        <template v-else>
          <line :x1="tick.pos" :y1="axisY" :x2="tick.pos" :y2="axisY + 4" />
          <text :x="tick.pos" :y="axisY + 17" text-anchor="middle">{{ tick.value }}</text>
        </template>
      </g>
      <text :x="margin.left - 7" :y="margin.top - 8" text-anchor="end">
        {{ horizontal ? "r / mm" : "z / mm" }}
      </text>
      <text :x="margin.left + plotWidth" :y="axisY + 31" text-anchor="end">
        {{ horizontal ? "z / mm" : "r / mm" }}
      </text>
    </g>
  </svg>
</template>

<script setup>
import { computed } from "vue";

const props = defineProps({
  figure: { type: Object, required: true },
  // 横放：管轴水平、半径朝上，读的方向同字符画从上往下（左端是 z 最大的一端）；竖放：同字符画
  layout: { type: String, default: "horizontal" },
  // 一格的像素：横放是沿 z 的一格，竖放是沿半径的一格
  cell: { type: Number, default: 4 },
});

const margin = { left: 44, top: 14, bottom: 40 };
const horizontal = computed(() => props.layout === "horizontal");
const cols = computed(() => Math.max(1, ...props.figure.rows.map((row) => row.length)));
const rows = computed(() => props.figure.rows.length);
// 轴向一格 / 半径向一格的真实比例（dz / dr）；标题行里没写尺寸的按方格画
const ratio = computed(() => {
  const { dr, dz } = props.figure;
  return Math.min(6, Math.max(0.25, dr > 0 && dz > 0 ? dz / dr : 1));
});
const cellZ = computed(() => (horizontal.value ? props.cell : props.cell * ratio.value));
const cellR = computed(() => (horizontal.value ? props.cell / ratio.value : props.cell));
const plotWidth = computed(() => (horizontal.value ? rows.value * cellZ.value : cols.value * cellR.value));
const plotHeight = computed(() => (horizontal.value ? cols.value * cellR.value : rows.value * cellZ.value));
const width = computed(() => margin.left + plotWidth.value + 8);
const height = computed(() => margin.top + plotHeight.value + margin.bottom);
const axisY = computed(() => margin.top + plotHeight.value);

const xZ = (j) => margin.left + j * cellZ.value;
const xR = (i) => margin.left + i * cellR.value;
const yZ = (j) => margin.top + j * cellZ.value;
// 横放时半径朝上
const yR = (i) => margin.top + (cols.value - 1 - i) * cellR.value;

// 连续的 # 合成一块，页面上的元素数少一个量级
const runs = computed(() => {
  const out = [];
  const table = props.figure.rows;
  // 多出一点，免得格与格之间露出细缝
  const pad = (thin) => Math.min(0.5, thin / 4);
  const push = (x, y, w, h) => out.push({ x, y, w, h: h + pad(h) });
  if (horizontal.value) {
    for (let i = 0; i < cols.value; i++) {
      let start = -1;
      for (let j = 0; j <= table.length; j++) {
        const solid = j < table.length && table[j][i] !== "." && table[j][i] !== undefined;
        if (solid && start < 0) start = j;
        if (!solid && start >= 0) {
          push(xZ(start), yR(i), (j - start) * cellZ.value, cellR.value);
          start = -1;
        }
      }
    }
  } else {
    table.forEach((row, j) => {
      let start = -1;
      for (let i = 0; i <= row.length; i++) {
        const solid = i < row.length && row[i] !== ".";
        if (solid && start < 0) start = i;
        if (!solid && start >= 0) {
          push(xR(start), yZ(j), (i - start) * cellR.value, cellZ.value);
          start = -1;
        }
      }
    });
  }
  return out;
});

function ticks(from, to, step, pos) {
  const out = [];
  const low = Math.min(from, to);
  const high = Math.max(from, to);
  for (let value = Math.ceil(low / step) * step; value <= high + 1e-9; value += step) {
    out.push({ value: Number(value.toFixed(6)), pos: pos(value) });
  }
  return out;
}

// 刻度够稀才标得开：不超过 9 个、相邻两个在图上不小于 minPx 像素。候选项从大到小排，
// 取满足的最小一个（刻度最多）；一个都不满足就用最大的
function pickStep(span, unit, cellPx, minPx, candidates) {
  const fits = (step) => span / step <= 9 && (step / unit) * cellPx >= minPx;
  for (let idx = candidates.length - 1; idx > 0; idx--) {
    if (fits(candidates[idx])) return candidates[idx];
  }
  return candidates[0];
}

const zTicks = computed(() => {
  const { zTop, zBottom } = props.figure;
  const dz = props.figure.dz > 0 ? props.figure.dz : 1;
  const step = pickStep(Math.abs(zTop - zBottom), dz, cellZ.value, horizontal.value ? 30 : 16, [1000, 500, 200, 100, 50, 20, 10, 5]);
  // 位置按“z 大的一端”起算：竖放在上、横放在左
  return ticks(zBottom, zTop, step, (value) =>
    horizontal.value ? xZ((zTop - value) / dz) : yZ((zTop - value) / dz),
  );
});

const rTicks = computed(() => {
  const { r0, r1 } = props.figure;
  const dr = props.figure.dr > 0 ? props.figure.dr : 1;
  const end = r1 ?? r0 + cols.value * dr;
  const step = pickStep(end - r0, dr, cellR.value, horizontal.value ? 16 : 30, [100, 50, 20, 10, 5, 2, 1, 0.5]);
  return ticks(r0, end, step, (value) =>
    horizontal.value ? axisY.value - ((value - r0) / dr) * cellR.value : xR((value - r0) / dr),
  );
});

const ariaLabel = computed(
  () => `${props.figure.label} r–z 剖面，φ=${props.figure.phi}°；深色是非真空，浅色是真空`,
);
</script>

<style scoped>
.fig-svg {
  display: block;
  max-width: none;
  flex: none;
}

.fig-void {
  fill: var(--fig-void);
}

.fig-solid {
  fill: var(--fig-solid);
}

.fig-axis line {
  stroke: var(--text-muted);
  stroke-width: 1;
}

.fig-axis text {
  fill: var(--text-muted);
  font-size: 11px;
  font-family: var(--font-sans);
}
</style>
