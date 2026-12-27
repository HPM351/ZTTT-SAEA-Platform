<template>
  <section class="mw-form">
    <div class="mw-kicker">CST / MAGIC3D</div>
    <h2>选择复核设计点</h2>
    <p>可以只下载输入包，也可以在核对后启动本机 MAGIC。复核不改变原任务评分和搜索预算。</p>
    <div class="mw-note mw-scope" role="note">
      <strong>实验性转换</strong>
      <span>仅支持已适配的 A8、CTX12 建模历史。请核对截面和电参数，预览通过不代表两种求解器物理等价。</span>
    </div>
    <label>已完成的 BO 任务
      <select class="mw-input" aria-label="已完成的 BO 任务" :value="task" :disabled="!!busy" @change="$emit('task', $event.target.value)">
        <option value="" disabled>请选择优化记录</option>
        <option v-for="t in tasks" :key="t.id" :value="t.id">{{ t.name }} · {{ t.id }}</option>
      </select>
    </label>
    <div v-if="!tasks.length" class="mw-empty">当前库中没有已完成的 BO 任务。已有 MAGIC 结果可以直接导入。</div>
    <template v-else-if="options && task === options.task_id">
      <div class="mw-path">{{ options.source }}</div>
      <div v-if="options.issue" class="mw-note warning">{{ options.issue }}</div>
      <template v-else>
        <div class="mw-row mw-section-bar">
          <div class="mw-segment" role="group" aria-label="复核选点方式">
            <button :class="{ on: auto }" :aria-pressed="auto" @click="auto = true" :disabled="!options.best || !!busy">最优可行点</button>
            <button :class="{ on: !auto }" :aria-pressed="!auto" @click="auto = false" :disabled="!!busy">手动选点</button>
          </div>
          <span v-if="!auto">已选 {{ chosen.length }} / 5</span>
          <span v-if="!options.best" class="mw-caption">暂无可行点，可手选已完成的对照点。</span>
        </div>
        <div class="mw-candidates">
          <table class="mw-table">
            <thead><tr><th>顺序</th><th>原始点</th><th>判定</th><th>{{ objective }}</th><th v-for="t in secondary" :key="t">{{ t }}</th>
              <th v-for="t in fluctuations" :key="t">{{ t }} 波动</th><th>优化变量</th></tr></thead>
            <tbody>
              <tr v-for="p in candidates" :key="p.index" :class="{ selected: pending.includes(p.index), muted: !allowed(p) }"
                  @click="pick(p)">
                <td><button class="mw-order" :aria-label="'选择 CST 第 ' + p.no + ' 点'" :disabled="auto || !allowed(p)"
                  :aria-pressed="pending.includes(p.index)" @click.stop="pick(p)">{{ pending.includes(p.index) ? pending.indexOf(p.index)+1 : p.selectable ? '+' : '–' }}</button></td>
                <td class="mw-nowrap">CST #{{ p.no }} <small v-if="p.best" class="mw-highlight">最优</small></td>
                <td>{{ !p.selectable ? blocked(p) : p.feasible ? "可行" : "未达约束" }}</td>
                <td>{{ fmt(p.value, 7) }}</td>
                <td v-for="t in secondary" :key="t">{{ fmt(p.readings[t],6) }}</td>
                <td v-for="t in fluctuations" :key="t">{{ p.readings[t+'_fluc_rel'] == null ? '—' : fmt(p.readings[t+'_fluc_rel']*100,4)+'%' }}</td>
                <td class="mw-params" :title="params(p.params, true)">{{ params(p.params) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="!pending.length" class="mw-note">按点击顺序选择 1 到 5 个实测点。再次点击取消，重新选择会排到最后。</div>
        <div v-else class="mw-row mw-preview">
          <span v-for="(idx, n) in pending" :key="idx" class="mw-pill">
            CST #{{ byIndex(idx)?.no }} <ArrowRight :size="13" /> MAGIC #{{ options.next_no + n }}
          </span>
          <small>仅在提交运行时编号</small>
        </div>
        <details class="mw-fold">
          <summary>{{ options.pinned ? "已保存原工程快照" : "按任务记录核对工程版本" }} · 更换原文件路径</summary>
          <p class="mw-path">SHA-256 · {{ options.revision }}</p>
          <div class="mw-row">
            <input class="mw-input mw-grow" aria-label="原始 CST 文件" v-model.trim="project" :disabled="!!busy"
              placeholder="工程已移动时，提供相同版本的 .cst 文件" />
            <button class="mw-btn" @click="browse" :disabled="!!busy"><FolderOpen :size="16" /> 浏览</button>
          </div>
          <small>只接受与任务摘要一致的源工程。同路径文件发生变化时不会替换原模型。</small>
        </details>
        <div class="mw-row mw-resources">
          <label class="mw-row">同时运行
            <select class="mw-input" aria-label="并行数量" v-model.number="parallel" :disabled="!!busy || pending.length <= 1">
              <option v-for="i in Math.max(pending.length, 1)" :key="i" :value="i">{{ i }} 个点</option>
            </select>
          </label>
          <span class="mw-caption">每点单独运行一个本机进程，并行越多，占用内存和磁盘越多。</span>
        </div>
        <div class="mw-note" :class="{ warning: !options.solver.available }">
          {{ options.solver.available ? "本机求解器 · " + options.solver.path : options.solver.message + "。仍可以仅生成输入。" }}
        </div>
        <div v-if="duplicate" class="mw-note warning">有重复参数，请仅保留其中一个点。</div>
        <div v-else-if="already" class="mw-note warning">所选点已有复核在进行，请等待该点结束或更换选择。</div>
        <div ref="panel" class="mw-preview-anchor"></div>
        <div v-if="attention.length" class="mw-note warning" role="status">
          <strong>本批次需要留意</strong>
          <div v-for="entry in attention" :key="entry.index">
            CST #{{ byIndex(entry.index)?.no }} · {{ entry.review.alerts.join(' ') }}
          </div>
        </div>
        <div class="mw-row mw-actions">
          <button class="mw-btn" :class="{primary: !ready}" :disabled="!!busy || !pending.length || duplicate" @click="inspect">
            <ScanLine :size="16" />{{ busy === "inspect" ? "正在反读…" : "预览截面与核对单" }}
          </button>
          <button class="mw-btn" :disabled="!!busy || !pending.length || duplicate" @click="submit(false)">
            <Download :size="16" />{{ busy === "inputs" ? "正在生成…" : "仅生成输入包" }}
          </button>
          <button class="mw-btn" :class="{primary: ready}" :disabled="!!busy || !ready || duplicate || already || !options.solver.available"
            @click="submit(true)"><Play :size="16" />{{ busy === "runs" ? "正在提交…" : "生成并运行" + (pending.length ? "（" + pending.length + " 点）" : "") }}</button>
        </div>
        <small v-if="!ready">运行前请先预览核对单。仅生成输入包可直接下载，不启动仿真。</small>
        <small v-else>本批共 {{ pending.length }} 点，最多同时启动 {{ Math.min(parallel, pending.length) }} 个进程。
          求解可能耗时较长，请先确认内存和磁盘空间。更改选点或工程后需重新预览。</small>
      </template>
    </template>
    <p v-else-if="task">正在读取任务断点…</p>
    <div v-if="error" class="mw-note warning" role="alert">{{ error }}</div>
    <div v-if="review" class="mw-check">
      <div class="mw-row">
        <h3 class="mw-grow">输入静态核对</h3>
        <select class="mw-input" v-model.number="chosenReview" aria-label="切换核对点">
          <option v-for="(r,i) in reviews" :key="r.index" :value="i">CST #{{ byIndex(r.index)?.no }}</option>
        </select>
      </div>
      <p>{{ review.family.toUpperCase() }} · {{ review.generator }} · {{ review.cells.toLocaleString() }} 个网格单元 · {{ review.comparisons.length }} 项数值反读通过</p>
      <div v-if="facts" class="mw-note mw-summary">
        <div>方向核对 {{ facts.angular_checks }} 个角区间 · 入口电壁 z = {{ fmt(facts.zmin_mm, 8) }} mm · 预计写表 {{ facts.expected_tables }} 条</div>
        <div v-if="facts.converter">锥壁{{ facts.converter.refined ? '已局部加密' : '静态核对' }} · 最薄处 {{ facts.converter.min_layers }} 格 · 相邻截层至少 {{ facts.converter.min_shared }} 格共面</div>
        <div v-if="facts.taper_estimate?.after">薄锥壁阶梯估算 · 多算和少算的体积合计约占该段金属的 {{ (facts.taper_estimate.after.relative_symmetric_diff * 100).toFixed(2) }}% · 净体积偏差 {{ (facts.taper_estimate.after.relative_net * 100).toFixed(2) }}%（仅几何）</div>
        <div v-if="facts.slot_projection?.through_z_mm">斜槽径向直通窗口 · 轴向长 {{ (facts.slot_projection.through_z_mm[1] - facts.slot_projection.through_z_mm[0]).toFixed(3) }} mm · {{ facts.slot_projection.through_layers }} 层（腔、槽和扇区重叠角度内）</div>
        <div v-if="facts.end_cut_layers?.length">两端切口斜面各至少 {{ Math.min(...facts.end_cut_layers) }} 层轴向网格</div>
        <div v-if="facts.axis_radius_mm">驱动有效半径 {{ fmt(facts.axis_radius_mm, 7) }} mm · 按 MAGIC 7.47 双精度极坐标轴线核对</div>
        <div v-if="facts.particle_sampling">发射侧面约 {{ facts.particle_sampling.side_cells.toLocaleString() }} 格 · 每 {{ facts.particle_sampling.timing }} 个粒子步加权采样一次{{ facts.particle_sampling.basis === 'a8_reference' ? '（参照 A8 示例）' : '' }} · 采样收敛性待验证</div>
        <div class="mw-row">
          <span>最小网格间隔</span>
          <span class="mw-mono" v-for="a in facts.axes" :key="a.axis">{{ a.axis }} {{ fmt(a.minimum, 6) }} {{ a.unit }}</span>
        </div>
        <div>出口吸收段 {{ facts.absorber_mm }} mm，约为 {{ fmt(facts.half_wavelength_ghz, 5) }} GHz 的半个自由空间波长。仍需核对实际模式及反射。</div>
        <div v-if="facts.voltage_control?.kind === 'axial_gap_voltage_pi'">驱动电流随间隙电压偏差及其积分逐步调整。请用 {{ facts.voltage_control.trace }} 核对实际电压。</div>
        <div>此页只核对输入文件。原生网格和驱动响应需单独检查，局部频谱和出口净功率仅供对照。</div>
      </div>
      <MagicMeasures :review="facts" preview />
      <div class="mw-note warning">
        <div v-for="n in review.notes" :key="n">{{ n }}</div>
      </div>
      <details class="mw-fold">
        <summary>查看源参数与生成输入的逐项核对值</summary>
        <div class="mw-table-scroll"><table class="mw-table">
          <thead><tr><th>项目</th><th>单位</th><th>CST</th><th>MAGIC 输入</th></tr></thead>
          <tbody><tr v-for="(v,i) in review.comparisons" :key="i"><td>{{ v.label }}</td><td>{{ v.unit }}</td>
            <td :title="String(v.cst)">{{ fmt(v.cst, 10) }}</td><td :title="String(v.magic)">{{ fmt(v.magic, 10) }}</td></tr></tbody>
        </table></div>
        <small class="mw-path">M3D SHA-256 · {{ review.digest }}</small>
      </details>
      <iframe title="CST 转换后的 MAGIC 输入截面" sandbox="allow-scripts" :srcdoc="review.sections" />
    </div>
  </section>
</template>

<script setup>
import { computed, ref, watch, nextTick } from "vue";
import { ArrowRight, Download, FolderOpen, Play, ScanLine } from "lucide-vue-next";
import axios from "axios";
import { useMessage } from "naive-ui";
import { browseFile } from "../../utils/desktopBridge";
import MagicMeasures from "./MagicMeasures.vue";
import { base, checkedDeckDigests, download, explain, fmt, isActive, requestKey, togglePoint } from "../../utils/magicReview";

const props = defineProps({ tasks: Array, task: String, options: Object, runs: Array, initialIndex: Number });
const emit = defineEmits(["task", "open", "busy"]);
const message = useMessage();
const auto = ref(true), chosen = ref([]), parallel = ref(1), busy = ref(""), error = ref(""), project = ref("");
const pending = computed(() => auto.value ? (props.options?.best ? [props.options.best] : []) : chosen.value);
const candidates = computed(() => (props.options?.candidates || []).filter(p => !auto.value || p.best));
const byIndex = i => props.options?.candidates.find(p => p.index === i);
const objective = computed(() => props.options?.candidates.find(p => p.objective)?.objective || "主目标");
const already = computed(() => props.runs.some(r => r.task_id === props.task && isActive(r) && pending.value.includes(r.source_index)));
const duplicate = computed(() => new Set(pending.value.map(i => JSON.stringify(Object.entries(byIndex(i)?.params || {}).sort()))).size < pending.value.length);
const allowed = p => !busy.value && p.selectable && (pending.value.includes(p.index) || pending.value.length < 5);
const blocked = p => p.phase === "reuse" ? "历史复验" : p.phase === "confirmation" ? "旧复算" : "无有效实测";
const secondary = computed(() => (props.options?.targets || []).filter(t => t !== objective.value));
const fluctuations = computed(() => (props.options?.targets || []).filter(t =>
  props.options.candidates.some(c => c.readings[t + "_fluc_rel"] != null)));
const params = (v, all) => Object.entries(v || {}).filter(([k]) => all || props.options.variables.includes(k)).map(([k, x]) => k + " = " + (all ? x : fmt(x, 7))).join("   ");
const reviews = ref([]), chosenReview = ref(0), panel = ref(null);
const review = computed(() => reviews.value[chosenReview.value]);
const facts = computed(() => review.value?.review);
const selection = computed(() => JSON.stringify([props.task, props.options?.view_id, project.value, auto.value, pending.value]));
const digests = computed(() => checkedDeckDigests(pending.value, reviews.value));
const ready = computed(() => !!digests.value);
const attention = computed(() => reviews.value.filter(r => r.review?.alerts?.length));
watch(selection, () => { reviews.value = []; chosenReview.value = 0; error.value = ""; }, { flush: "sync" });
async function inspect() {
  busy.value = "inspect"; emit("busy", true); error.value = "";
  const snapshot = selection.value;
  reviews.value = []; chosenReview.value = 0;
  try {
    const body = { indices: auto.value ? [] : chosen.value, project: project.value || null, view_id: props.options.view_id };
    const { data } = await axios.post(base + "/tasks/" + encodeURIComponent(props.task) + "/inspect", body);
    if (snapshot !== selection.value) return;
    if (!checkedDeckDigests(pending.value, data)) throw Error("核对单与当前选点不符，请刷新页面并重新预览。");
    reviews.value = data;
    await nextTick();
    panel.value?.scrollIntoView({ block: "start", behavior: "smooth" });
  } catch (e) { error.value = await explain(e); }
  finally { busy.value = ""; emit("busy", false); }
}
let token, previous;
watch(() => props.options?.task_id, id => {
  if (!id) return;
  const start = props.initialIndex && byIndex(props.initialIndex)?.selectable ? props.initialIndex : null;
  auto.value = !start && !!props.options.best; chosen.value = start ? [start] : []; project.value = ""; error.value = "";
  token = previous = null;
}, { immediate: true });
watch(() => pending.value.length, (n, before) => {
  parallel.value = n <= 1 ? 1 : before <= 1 ? 2 : Math.min(n, parallel.value);
});
function pick(p) { if (!auto.value && allowed(p)) chosen.value = togglePoint(chosen.value, p.index); }
async function browse() {
  try { const r = await browseFile({ title: "选择原始 CST 工程", extensions: ["cst"] }); if (r.path) project.value = r.path; }
  catch (e) { error.value = await explain(e); }
}
async function submit(run) {
  if (busy.value || !pending.value.length || duplicate.value || (run && !ready.value)) return;
  busy.value = run ? "runs" : "inputs"; emit("busy", true); error.value = "";
  try {
    const body = { indices: auto.value ? [] : chosen.value, project: project.value || null, view_id: props.options.view_id };
    const path = "/tasks/" + encodeURIComponent(props.task);
    if (run) {
      body.parallel = parallel.value;
      body.digests = digests.value;
      const identity = JSON.stringify([path, body]);
      if (identity !== previous) { previous = identity; token = requestKey(); }
      const r = await axios.post(base + path + "/runs", { ...body, batch: token });
      message.success("已提交 " + r.data.runs.length + " 个复核点");
      emit("open", r.data.runs[0].id);
    } else {
      await download(path + "/inputs", "MAGIC-inputs-" + props.task + ".zip", body);
      message.success("已生成输入和核对单，未启动求解");
    }
  } catch (e) { error.value = await explain(e); }
  finally { busy.value = ""; emit("busy", false); }
}
</script>
<style scoped>
.mw-scope { display: flex; flex-wrap: wrap; gap: 4px 10px; margin-bottom: 14px; }
.mw-scope strong { color: var(--text-primary); }
.mw-scope span { flex: 1 1 260px; }
.mw-candidates { max-height: 320px; overflow: auto; border: 1px solid var(--border-default); border-radius: 12px; }
.mw-table th { position: sticky; top: 0; }
.mw-table td:first-child { width: 55px; }
.mw-table tr:not(.muted) { cursor: pointer; }
.mw-table tr.selected, .mw-table tr:not(.muted):hover { background: var(--accent-primary-soft); }
.mw-table tr.muted { color: var(--text-muted); }
.mw-order { width: 26px; height: 26px; border-radius: 8px; border: 1px solid var(--border-default); color: inherit; background: var(--ctl-bg); }
.mw-order:enabled { box-shadow: var(--ctl-shadow); }
.mw-order:enabled:hover { border-color: var(--accent-primary-solid); }
.selected .mw-order { background: var(--accent-primary-solid); color: var(--pill-active-text); border-color: transparent; }
.mw-order:enabled:active { box-shadow: var(--ctl-pressed); }
.mw-params { min-width: 190px; max-width: 380px; white-space: pre-wrap; font: 12px/1.6 var(--font-mono); }
.mw-check { margin-top: 20px; }
.mw-preview-anchor { scroll-margin-top: 16px; }
.mw-summary { display: grid; gap: 6px; }
.mw-check .mw-input { width: auto; }
.mw-check iframe { width: 100%; height: min(705px,74vh); margin-top: 14px; border: 1px solid var(--border-default); border-radius: 12px; background: white; }
.mw-preview { margin-top: 12px; }
.mw-resources { margin: 16px 0 6px; }
.mw-resources select { width: auto; }
</style>
