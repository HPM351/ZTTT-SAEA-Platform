<template>
  <section>
    <div class="mw-row mw-tabs" role="group" aria-label="原始结果与联合对比">
      <button :class="{ on: mode==='native' }" :aria-pressed="mode==='native'" @click="mode='native'">MAGIC 原始结果</button>
      <button :disabled="!linked" :title="linked ? '' : '独立数据集没有关联的 CST 原始点'"
        :class="{ on: mode==='cst' }" :aria-pressed="mode==='cst'" @click="mode='cst'">CST 原始结果</button>
      <button :class="{ on: mode==='compare' }" :aria-pressed="mode==='compare'" @click="mode='compare'">联合对比</button>
    </div>
    <template v-if="mode==='compare'">
      <div class="mw-row mw-reference">
        <label class="mw-grow">对照记录
          <select class="mw-input" v-model="refId" aria-label="对照记录">
            <option v-if="linked" value="cst">原始 CST #{{ run.source_no }} · {{ run.name }}</option>
            <option v-for="r in refs" :key="r.id" :value="r.id">{{ runLabel(r) }} · {{ relation(r) }}</option>
          </select>
        </label>
      </div>
      <div v-if="!refId" class="mw-note">独立记录没有关联的 CST 点。再导入一份 MAGIC 结果后可比较相同观测。</div>
      <div v-else-if="refId==='cst'" class="mw-note">
        {{ run.origin === "external" ? "手动关联，未核实模型一致性。" : "" }}
        两边保留各自的观测对象、算法和单位。全截面净功率与指定模式功率、局部谱峰与模式频率分别报告，不自动判定通过。
      </div>
      <div v-else class="mw-note">仅当观测对象、单位、处理方式与频谱时间窗匹配时叠图。请独立核实两个输入模型和测量位置。</div>
    </template>
    <div :class="{ 'mw-pair': paired }">
      <section v-if="mode==='cst' || paired" class="mw-metric-panel">
        <div class="mw-row"><h3>CST #{{ run.source_no }}</h3>
          <span v-if="original" class="mw-pill">{{ original.feasible ? "满足原约束" : "未达原约束" }}</span>
        </div>
        <div v-if="cstError" class="mw-note warning">{{ cstError }}</div>
        <p v-else-if="!original">正在读取原始点…</p>
        <template v-else>
          <small v-if="run.candidate?.recorded_window_start_ns != null">
            CST 历史读数 · 起振设置 {{ fmt(run.candidate.recorded_window_start_ns, 8) }} ns，仅供对照。
          </small>
          <div class="mw-facts">
            <div v-for="t in original.targets" :key="t.name" :title="t.path">
              <small>{{ t.name }}</small><strong>{{ fmt(t.value, 7) }}</strong>
            </div>
          </div>
          <label v-if="cstKeys.length">原始曲线
            <select class="mw-input" v-model="cstKey" aria-label="CST 原始曲线">
              <option v-for="k in cstKeys" :key="k" :value="k">{{ k.replace(/_curve$/, "") }}</option>
            </select>
          </label>
          <template v-if="cst?.x?.length">
            <MagicPlot :series="[{ ...cst, name: cstKey }]" :unit="cst.yName" :axis="cst.xName" :compact="paired" />
            <small class="mw-path">{{ cstTarget?.path }} · {{ cstTarget?.extractMethod }}</small>
          </template>
          <p v-else>原任务没有保留这条曲线，以上为数据库中已有的实测指标。</p>
          <details class="mw-fold">
            <summary>原始参数与结果路径</summary>
            <p v-for="(v,k) in original.params" :key="k" class="mw-mono">{{ k }} = {{ v }}</p>
            <p v-for="t in original.targets" :key="t.name" class="mw-path">{{ t.name }} · {{ t.path }}</p>
          </details>
        </template>
      </section>
      <section v-if="mode!=='cst'" class="mw-metric-panel">
        <h3 v-if="paired">MAGIC #{{ run.display_no }}</h3>
        <div class="mw-row mw-groups" role="group" aria-label="选择观测类别">
          <button v-for="g in groups" :key="g.name" :class="{ on: group===g.name }" :aria-pressed="group===g.name" @click="changeGroup(g.name)">
            {{ g.name }} <span>{{ num(g.count) }}</span>
          </button>
        </div>
        <MagicFrames v-if="frames.length" :key="run.id+group" :run="run.id" :sequences="frames" />
        <template v-else-if="channel">
          <div class="mw-row mw-channel">
            <label class="mw-grow">
              <select class="mw-input" aria-label="MAGIC 观测通道" v-model="key">
                <option v-for="c in choices" :key="c.id" :value="c.id">{{ c.label }}{{ c.label !== c.key ? " · "+c.key : "" }} ({{ c.unit }})</option>
              </select>
            </label>
            <span class="mw-pill">{{ channel.mode }}</span>
            <button class="mw-btn" @click="exportTrace" :disabled="downloading" title="导出该通道的全部原始采样">
              <Download :size="15" /> {{ downloading ? "导出中…" : "CSV" }}
            </button>
          </div>
          <div class="mw-row mw-caption mw-source">
            <span class="mw-mono">{{ channel.observable }}</span>
            <span v-if="primary?.grd_location || channel.grd_location">GRD 位置标注 · {{ primary?.grd_location || channel.grd_location }}</span>
            <span v-if="channel.window">频谱时间窗 · {{ windowText(channel) }}</span>
            <span>{{ num(channel.count) }} 点</span>
          </div>
          <div v-if="curveError" class="mw-note warning">{{ curveError }}</div>
          <div v-else-if="busy" class="mw-chart-loading">读取观测曲线…</div>
          <template v-else-if="primary">
            <MagicTime v-if="channel.axis==='ns'" ref="timePanel" :key="channel.id"
              v-model:start="windowStart" v-model:end="windowEnd"
              :series="plotted" :item="channel" :run="run" :compact="paired" :other="other" :matched="matched" />
            <template v-else>
              <MagicPlot :series="plotted" :unit="channel.unit" :axis="axisName(channel)" :compact="paired" />
              <div class="mw-row mw-caption">
                <span>{{ fmt(primary.xmin, 7) }}–{{ fmt(primary.xmax, 7) }} {{ channel.axis }}</span>
                <span>最小 {{ fmt(primary.min / scale.factor) }}</span><span>最大 {{ fmt(primary.max / scale.factor) }}</span>
                <b v-if="primary.peak_ghz!=null">峰值谱线 {{ fmt(primary.peak_ghz, 7) }} GHz{{ primary.edge_peak ? "（端点）" : "" }}</b>
              </div>
              <small>MAGIC 原生频谱沿用文件内的时间窗。不同测点的峰值不一定对应同一模式。</small>
            </template>
            <small v-if="primary.x.length < primary.count">曲线显示分段极值，CSV 保留全部 {{ num(primary.count) }} 个原始采样。</small>
            <div v-if="other && !matched" class="mw-note warning">
              对照记录没有可直接叠加的通道。{{ closest ? '测点位置、时间窗或处理方式未核实一致，已分图列出。' : '未把缺测值补成 0。' }}
            </div>
            <template v-if="other && secondary && !matched && closest">
              <div class="mw-row mw-caption">
                <b>{{ runLabel(other) }}</b>{{ closest.key }} · {{ closest.mode }} {{ windowText(closest) }}
                <span v-if="secondary.grd_location || closest.grd_location">GRD 位置标注 · {{ secondary.grd_location || closest.grd_location }}</span>
              </div>
              <MagicPlot :series="[{...secondary, name: closest.label}]" :unit="closest.unit" :axis="axisName(closest)" compact />
            </template>
            <details class="mw-fold">
              <summary>原始观测与处理方式</summary>
              <p class="mw-path">{{ channel.source || 'GRD' }}{{ channel.corroborated ? ' · 已与 TXT 核对' : '' }} · {{ channel.title }} · {{ channel.raw_unit }}</p>
              <p v-if="channel.command" class="mw-path">{{ channel.command }}</p>
              <p v-if="primary.grd_location || channel.grd_location">位置取自原生记录头，存在舍入。网格中不同场分量的标注可能不同，请勿直接当作 CST 的精确测点。</p>
              <p v-if="matched" class="mw-path">对照 · {{ matched.command || matched.title }}</p>
            </details>
          </template>
          <div v-if="group==='动态阻抗'" class="mw-note">请同时查看阻抗有效标志。标志为 0 的区间不宜将阻抗读数解释为实际负载。</div>
        </template>
        <div v-if="run.catalog.warnings.length" class="mw-hints">
          <small v-for="s in run.catalog.warnings" :key="s">{{ s }}</small>
        </div>
      </section>
    </div>
  </section>
</template>

<script setup>
import { computed, ref, shallowRef, watch } from "vue";
import { Download } from "lucide-vue-next";
import axios from "axios";
import { waveformSeries } from "../../utils/waveformSeries";
import { base, download, explain, fmt, num, runLabel, relation, pickChannel, matchChannel, metricScale, cstWaveKeys } from "../../utils/magicReview";
import MagicPlot from "./MagicPlot.vue";
import MagicFrames from "./MagicFrames.vue";
import MagicTime from "./MagicTime.vue";

const props = defineProps({ run: Object, runs: Array });
// MagicWorkbench keys this component by run and attempt. Only the user's endpoints
// survive channel changes. Results and in-flight calculations belong to MagicTime.
const windowStart = ref(""), windowEnd = ref("");
const timePanel = ref(null);
defineExpose({ reportWindow: computed(() => timePanel.value?.reportWindow ?? null) });
const linked = computed(() => !!props.run.task_id && !!props.run.source_index);
const mode = ref("native"), refId = ref("");
const refs = computed(() => props.runs.filter(r => r.id !== props.run.id && r.has_results));
const paired = computed(() => mode.value === "compare" && refId.value === "cst" && linked.value);
const original = shallowRef(null), cstKey = ref(""), cstError = ref("");
const cstKeys = computed(() => cstWaveKeys(original.value?.waves));
const cstTarget = computed(() => original.value?.targets.find(t => t.name === cstKey.value.replace(/_curve$/, "")));
const cst = computed(() => cstKey.value && waveformSeries(original.value.waves[cstKey.value], cstTarget.value, cstKey.value));
const cat = props.run.catalog;
const first = pickChannel(cat);
const key = ref(first?.id || ""), group = ref(first?.group || "");
const groups = computed(() => {
  const ordered = ["功率与效率", "电压与电流", "动态阻抗", "腔体电场", "模式分析", "探针电场", "探针磁场", "频谱", "频谱输入", "其他观测"];
  const list = ordered.map(name => ({ name, count: cat.channels.filter(c => c.group === name).length })).filter(g => g.count);
  if (mode.value === "native") {
    if (cat.counts.field) list.push({name: "电磁场分布", count: cat.sequences.filter(s => s.kind === "field").length});
    if (cat.counts.particles) list.push({name: "粒子相空间", count: cat.sequences.filter(s => s.kind === "particles").length});
  }
  return list;
});
const choices = computed(() => cat.channels.filter(c => c.group === group.value));
const channel = computed(() => choices.value.find(c => c.id === key.value));
const frames = computed(() => cat.sequences.filter(s => s.kind === (group.value === "电磁场分布" ? "field" : group.value === "粒子相空间" ? "particles" : "")));
function changeGroup(name) {
  group.value = name; key.value = (name === first?.group ? first : choices.value[0])?.id || "";
}
const primary = shallowRef(null), secondary = shallowRef(null), other = shallowRef(null);
const busy = ref(false), downloading = ref(false), curveError = ref("");
const axisName = c => c.axis === "ns" ? "时间 (ns)" : "频率 (GHz)";
const windowText = c => c.window_ns ? c.window_ns.map(v => fmt(v, 7)).join("–") + " ns" : c.window;
function withLocation(item, trace) {
  return trace?.grd_location && trace.id === item?.id ? { ...item, grd_location: trace.grd_location } : item;
}
const matched = computed(() => other.value && matchChannel(withLocation(channel.value, primary.value),
  other.value.catalog.channels.filter(c => !secondary.value || c.id === secondary.value.id)
    .map(c => withLocation(c, secondary.value))));
const closest = computed(() => other.value?.catalog.channels.find(c => c.observable === channel.value?.observable && c.axis === channel.value?.axis && c.unit === channel.value?.unit));
const plotted = computed(() => {
  const rows = [{ ...primary.value, name: matched.value ? "A · " + runLabel(props.run) : channel.value?.label }];
  if (secondary.value && matched.value) rows.push({ ...secondary.value, name: "B · " + runLabel(other.value) });
  return rows;
});
const scale = computed(() => metricScale(channel.value?.unit, plotted.value));
watch(mode, value => {
  if (value === "compare") {
    if (!refId.value) refId.value = linked.value ? "cst" : refs.value[0]?.id || "";
    if (frames.value.length) changeGroup(first?.group || "");
  }
});
watch(() => mode.value === "cst" || paired.value, async (need, _, cleanup) => {
  if (!need || original.value) return;
  const controller = new AbortController(); cleanup(() => controller.abort());
  cstError.value = "";
  try {
    const { data } = await axios.get(base + "/tasks/" + encodeURIComponent(props.run.task_id) + "/cst/" + props.run.source_index, { signal: controller.signal });
    if (controller.signal.aborted) return;
    original.value = data; cstKey.value = cstKeys.value[0] || "";
  } catch (e) { if (!axios.isCancel(e)) cstError.value = await explain(e); }
});
watch([key, mode, refId], async (_, prev, cleanup) => {
  const ctrl = new AbortController(); cleanup(() => ctrl.abort());
  const get = async url => (await axios.get(base + "/runs/" + url, { signal: ctrl.signal })).data;
  const c = channel.value;
  primary.value = secondary.value = other.value = null;
  curveError.value = "";
  if (!c || mode.value === "cst") { busy.value = false; return; }
  busy.value = true;
  try {
    const ref = mode.value === "compare" && refId.value && refId.value !== "cst" ? refId.value : "";
    const [trace, meta] = await Promise.all([get(props.run.id + "/curve/" + c.id), ref ? get(ref) : null]);
    if (ctrl.signal.aborted) return;
    other.value = meta; primary.value = trace;
    const counterpart = matched.value || closest.value;
    if (counterpart) {
      const data = await get(ref + "/curve/" + counterpart.id);
      if (!ctrl.signal.aborted) secondary.value = data;
    }
  } catch (e) { if (!axios.isCancel(e)) curveError.value = await explain(e); }
  finally { if (!ctrl.signal.aborted) busy.value = false; }
}, { immediate: true });
async function exportTrace() {
  downloading.value = true;
  try {
    await download("/runs/" + props.run.id + "/export/" + key.value,
      "MAGIC-" + channel.value.key.replace(/[^\w.-]/g, "_") + ".csv");
  } catch (e) { curveError.value = await explain(e); }
  finally { downloading.value = false; }
}
</script>
<style scoped>
.mw-metric-panel { min-width: 0; }
.mw-pair { display: grid; gap: 18px; grid-template-columns: repeat(2,minmax(0,1fr)); }
.mw-pair .mw-metric-panel { padding: 14px; border: 1px solid var(--border-default); border-radius: 12px; }
.mw-pair .mw-metric-panel h3 { margin: 0 0 8px; }
.mw-reference { margin: 12px 0; }
.mw-channel { margin: 10px 0 6px; }
.mw-source { justify-content: space-between; overflow-wrap: anywhere; }
.mw-chart-loading { min-height: 265px; display: grid; place-items: center; color: var(--text-muted); }
.mw-hints { margin-top: 12px; display: grid; gap: 5px; }
@media(max-width: 1250px) { .mw-pair { grid-template-columns: minmax(0,1fr); } }
</style>
