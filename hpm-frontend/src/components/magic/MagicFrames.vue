<template>
  <section class="mw-frame">
    <div class="mw-row">
      <label class="mw-grow mw-plane">截面与分量
        <select v-model="key" class="mw-input" aria-label="截面与分量" @change="choose">
          <option v-for="s in sequences" :key="s.id" :value="s.id">{{ title(s) }} · {{ num(s.count) }} 帧</option>
        </select>
      </label>
      <label>画面范围
        <select class="mw-input" v-model.number="zoom" @change="draw" aria-label="画面范围">
          <option :value="1">完整截面</option>
          <option :value="2">中心 2×</option>
          <option :value="4">中心 4×</option>
        </select>
      </label>
      <label v-if="field">色标范围
        <select class="mw-input" :value="scale ? 'fixed' : 'auto'" aria-label="色标范围"
          @change="scale = $event.target.value === 'fixed' ? magnitude() : 0; draw()">
          <option value="auto">随帧变化</option><option value="fixed">锁定当前色标</option>
        </select>
      </label>
      <div v-if="field" class="mw-segment mw-field-mode" role="group" aria-label="场分布显示方式">
        <button type="button" :class="{ on: !smooth }" :aria-pressed="!smooth" @click="smooth = false; draw()">原始网格</button>
        <button type="button" :class="{ on: smooth }" :aria-pressed="smooth" @click="smooth = true; draw()">平滑插值</button>
      </div>
    </div>
    <div class="mw-frame-canvas">
      <canvas ref="plot" :aria-label="selected.title + ' · ' + fmt(data?.time_ns) + ' ns'"></canvas>
      <span v-if="error" class="mw-frame-msg">{{ error }}</span>
      <span v-else-if="!data" class="mw-frame-msg">读取当前帧…</span>
      <span v-else-if="!data.count" class="mw-frame-msg">这一帧未记录到粒子</span>
      <div v-if="data" class="mw-stamp">
        {{ fmt(data.time_ns, 7) }} ns
        <span v-if="field && smooth">平滑插值 · 仅供显示</span>
      </div>
    </div>
    <div class="mw-row mw-transport">
      <button class="mw-btn mw-icon" :disabled="pos === 0" title="上一帧" aria-label="上一帧" @click="manual(pos - 1)"><SkipBack :size="16" /></button>
      <button class="mw-btn primary" :disabled="!!error || selected.count <= 1" @click="toggle">
        <Pause v-if="playing" :size="16" /><Play v-else :size="16" />{{ playing ? "暂停" : "播放" }}
      </button>
      <button class="mw-btn mw-icon" :disabled="pos >= selected.count - 1" title="下一帧" aria-label="下一帧" @click="manual(pos + 1)"><SkipForward :size="16" /></button>
      <input type="range" class="mw-grow" aria-label="帧序号" :min="0" :max="selected.count - 1" :value="pos"
        @input="manual(Number($event.target.value))" />
      <span>{{ num(pos + 1) }} / {{ num(selected.count) }}</span>
      <select v-model.number="fps" class="mw-input" aria-label="播放帧率">
        <option v-for="n in [2, 5, 10, 20]" :key="n" :value="n">{{ n }} 帧/秒</option>
      </select>
    </div>
    <div class="mw-row mw-caption">
      <span>{{ field ? 'FLD 场分布' : 'PAR 相空间' }} · {{ selected.note || selected.plane }}</span>
      <span v-if="data && field">原始采样 {{ data.x.length }} × {{ data.y.length }} · {{ fmt(data.lo) }} 至 {{ fmt(data.hi) }} {{ selected.unit }}</span>
      <span v-else-if="data">记录 {{ num(data.count) }} 个粒子{{ data.shown < data.count ? " · 抽样显示 " + num(data.shown) + " 个" : "" }}</span>
    </div>
    <p v-if="field && smooth">仅对当前帧的画面做双线性插值，不提高仿真精度。色标、读数和导出均使用原始数据。</p>
    <small>按归档帧逐张显示。相邻帧的物理时间间隔可能不同，播放速度仅控制浏览节奏。</small>
  </section>
</template>

<script setup>
import { computed, onMounted, onBeforeUnmount, ref, shallowRef } from "vue";
import { Play, Pause, SkipBack, SkipForward } from "lucide-vue-next";
import axios from "axios";
import { base, fmt, num, explain } from "../../utils/magicReview";
import { createFieldRaster, fieldTint as tint } from "../../utils/magicFieldDisplay";

const props = defineProps({ run: String, sequences: Array });
const key = ref(props.sequences[0].id);
const selected = computed(() => props.sequences.find(s => s.id === key.value));
const field = computed(() => selected.value.kind === "field");
const smooth = ref(false);
let raster, layer, image;
const pos = ref(selected.value.count - 1), zoom = ref(1), scale = ref(0), fps = ref(5);
const plot = ref(null), playing = ref(false), data = shallowRef(null), error = ref("");
let request, timer, observer, seq = 0;
const title = s => s.title.replace(",SHADE", "").replace("FIELD ", "")
  .replace("ELECTRON AXES(X1,X2)", "电子 · X–Y").replace("ALL PARTICLES AXES(X3,X1)", "全部粒子 · Z–R");
function magnitude() { return Math.max(Math.abs(data.value?.lo || 0), Math.abs(data.value?.hi || 0)) || 1; }
function stop() { playing.value = false; clearTimeout(timer); }
function choose() {
  stop(); zoom.value = 1; scale.value = 0; data.value = null;
  requestFrame(selected.value.count - 1);
}
function manual(i) { stop(); requestFrame(i); }
function toggle() {
  if (playing.value) return stop();
  playing.value = true;
  requestFrame(pos.value === selected.value.count - 1 ? 0 : pos.value + 1);
}
async function requestFrame(i) {
  const generation = ++seq, start = performance.now(), s = selected.value;
  request?.abort();
  request = new AbortController();
  error.value = ""; pos.value = i;
  if (!playing.value) { data.value = null; draw(); }
  try {
    const r = await axios.get(base + "/runs/" + props.run + "/frame/" + s.id + "/" + i, { signal: request.signal });
    if (generation !== seq) return;
    data.value = r.data;
    draw();
    if (i >= s.count - 1) stop();
    if (playing.value) timer = setTimeout(() => requestFrame(i + 1), Math.max(0, 1000 / fps.value - performance.now() + start));
  } catch (e) {
    if (generation !== seq || axios.isCancel(e)) return;
    stop(); data.value = null; draw(); error.value = await explain(e);
  }
}
function drawSmooth(ctx, frame, max, view, left, top, w, h) {
  if (!raster?.matches(frame, view)) {
    raster = createFieldRaster(frame, view);
    layer = document.createElement("canvas");
    layer.width = view.width;
    layer.height = view.height;
    image = layer.getContext("2d").createImageData(view.width, view.height);
  }
  raster.paint(image.data, frame.z, max);
  layer.getContext("2d").putImageData(image, 0, 0);
  ctx.imageSmoothingEnabled = false;
  ctx.drawImage(layer, left, top, w, h);
}
function draw() {
  const canvas = plot.value;
  if (!canvas) return;
  const s = selected.value, frame = data.value;
  const width = canvas.clientWidth, height = canvas.clientHeight, dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = width * dpr; canvas.height = height * dpr;
  if (!frame || width < 130 || height < 140) return;
  const ctx = canvas.getContext("2d");
  ctx.scale(dpr, dpr);
  let [xl, xh] = s.x.limits, [yl, yh] = s.y.limits;
  const cx = (xl + xh) / 2, cy = (yl + yh) / 2;
  const k = Math.min((width - 106) / (xh - xl), (height - (field.value ? 118 : 81)) / (yh - yl));
  const w = (xh - xl) * k, h = (yh - yl) * k, x0 = width / 2 + 12, y0 = height / 2 - (field.value ? 26 : 4);
  const left = x0 - w / 2, top = y0 - h / 2, right = left + w, bottom = top + h;
  const X = v => x0 + (v - cx) * k * zoom.value, Y = v => y0 - (v - cy) * k * zoom.value;
  ctx.save();
  ctx.beginPath(); ctx.rect(left, top, w, h); ctx.clip();
  ctx.fillStyle = "#101b2b"; ctx.fillRect(left, top, w, h);
  ctx.strokeStyle = "#2b3a4e"; ctx.lineWidth = 1;
  for (let i = 0; i <= 8; i++) {
    ctx.beginPath();
    ctx.moveTo(left + i*w/8, top); ctx.lineTo(left + i*w/8, bottom);
    ctx.moveTo(left, top + i*h/8); ctx.lineTo(right, top + i*h/8); ctx.stroke();
  }
  const max = scale.value || magnitude();
  if (field.value) {
    const edge = (a, i) => i === 0 ? a[0] - (a[1] - a[0])/2
      : i === a.length ? a[i-1] + (a[i-1] - a[i-2])/2 : (a[i-1] + a[i])/2;
    const xs = frame.x, ys = frame.y;
    if (xs.length < 2 || ys.length < 2) { ctx.restore(); error.value = "此记录缺少二维网格"; return; }
    if (smooth.value) {
      // Bound the display cache on high-DPI monitors without touching the FLD array.
      const density = Math.min(dpr, Math.sqrt(1e6 / (w*h)));
      drawSmooth(ctx, frame, max, {
        width: Math.ceil(w*density), height: Math.ceil(h*density),
        xmin: cx+(xl-cx)/zoom.value, xmax: cx+(xh-cx)/zoom.value,
        ymin: cy+(yl-cy)/zoom.value, ymax: cy+(yh-cy)/zoom.value,
        radius: Math.max(Math.abs(xl), Math.abs(xh)),
      }, left, top, w, h);
    } else for (let j = 0; j < ys.length; j++) {
      const a = edge(ys, j), b = edge(ys, j+1);
      for (let i = 0; i < xs.length; i++) {
        const l = edge(xs, i), r = edge(xs, i+1);
        ctx.fillStyle = tint(frame.z[j*xs.length+i]/max);
        if (frame.polar) {
          // X1 is radius, X2 is azimuth. Clip the periodic ghost endpoint to one revolution.
          const angle0 = Math.max(a, ys[0]), angle1 = Math.min(b, ys[0]+2*Math.PI);
          if (angle0 >= angle1) continue;
          const inner = Math.max(0, l)*k*zoom.value;
          const outer = Math.min(r, Math.max(Math.abs(xl), Math.abs(xh)))*k*zoom.value;
          if (outer <= inner) continue;
          ctx.beginPath(); ctx.arc(X(0), Y(0), outer, -angle1, -angle0);
          ctx.arc(X(0), Y(0), inner, -angle0, -angle1, true);
          ctx.closePath(); ctx.fill(); ctx.lineWidth = .45; ctx.strokeStyle = ctx.fillStyle; ctx.stroke();
        } else ctx.fillRect(X(l), Y(b), X(r) - X(l) + .35, Y(a) - Y(b) + .35);
      }
    }
  } else {
    ctx.fillStyle = "rgba(94,234,212,.72)";
    for (let i = 0; i < frame.x.length; i++) ctx.fillRect(X(frame.x[i])-.7, Y(frame.y[i])-.7, 1.4, 1.4);
  }
  ctx.restore();
  ctx.font = "12px Consolas, monospace"; ctx.fillStyle = "#dce9fa";
  for (let i = 0; i <= 4; i++) {
    ctx.textAlign = "center";
    ctx.fillText(fmt(cx + (i/4-.5)*(xh-xl)/zoom.value, 3), left + w*i/4, bottom+17);
    ctx.textAlign = "right";
    if (h > 82 || i % 2 === 0) ctx.fillText(fmt(cy + (i/4-.5)*(yh-yl)/zoom.value, 3), left - 7, bottom-h*i/4+4);
  }
  ctx.textAlign = "center";
  ctx.fillText(s.x.label, x0, bottom+34); ctx.fillText(s.y.label, left, top-12);
  if (field.value) {
    const len = Math.min(width-148, 250), bar = ctx.createLinearGradient(x0-len/2, 0, x0+len/2, 0);
    bar.addColorStop(0, tint(-1)); bar.addColorStop(.5, tint(0)); bar.addColorStop(1, tint(1));
    ctx.fillStyle = bar; ctx.fillRect(x0-len/2, height-29, len, 7);
    ctx.fillStyle = "#dce9fa";
    ctx.fillText(fmt(-max, 4), x0-len/2, height-7); ctx.fillText(fmt(max, 4), x0+len/2, height-7);
    ctx.fillText("0 " + s.unit, x0, height-7);
  }
}
onMounted(() => { observer = new ResizeObserver(draw); observer.observe(plot.value); requestFrame(pos.value); });
onBeforeUnmount(() => { ++seq; stop(); request?.abort(); observer?.disconnect(); });
</script>
<style scoped>
.mw-frame-canvas { position: relative; overflow: hidden; background: #0b1422; border-radius: 12px; margin: 14px 0; }
.mw-frame .mw-plane { min-width: min(250px, 100%); }
.mw-field-mode { align-self: flex-end; white-space: nowrap; }
.mw-frame-canvas canvas { width: 100%; height: clamp(315px, 45vh, 590px); display: block; }
.mw-frame-msg { position: absolute; inset: 44% auto auto 50%; transform: translateX(-50%); color: #eff6ff; background: #172437ed; padding: 8px 14px; border-radius: 10px; }
.mw-stamp { position: absolute; top: 12px; right: 16px; color: #d9eeff; font: 13px var(--font-mono); }
.mw-stamp span { display: block; background: #0b1422dc; border-radius: 5px; padding: 3px 6px; margin-top: 4px; font: 12px var(--font-sans); }
.mw-transport { font-variant-numeric: tabular-nums; margin-bottom: 12px; }
.mw-transport input[type=range] { min-width: 90px; accent-color: var(--accent-primary-solid); }
.mw-transport .mw-input { width: auto; }
</style>
