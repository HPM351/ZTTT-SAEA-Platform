<template>
  <n-modal :show="show" :mask-closable="!busy" :close-on-esc="!busy" @update:show="v => !v && close()">
    <div class="magic-wb" @dragover.prevent @drop.prevent="drop" role="dialog" aria-modal="true" aria-label="MAGIC 工作台" :class="{ 'mw-dark': dark }">
      <header class="mw-head">
        <div class="mw-logo"><Activity :size="23" /></div>
        <div class="mw-grow"><h2>MAGIC 工作台</h2><small>工程转译、复核与原始观测</small></div>
        <button class="mw-btn mw-icon" title="刷新" aria-label="刷新复核记录" @click="refresh(true)" :disabled="busy"><RefreshCw :size="17" /></button>
        <button class="mw-btn" @click="setPage('translate')" :disabled="busy"><FileOutput :size="16" /> CST 转 MAGIC</button>
        <button class="mw-btn" @click="setPage('import')" :disabled="busy"><FolderInput :size="16" /> 导入结果</button>
        <button class="mw-btn primary" @click="setPage('new')" :disabled="busy"><Plus :size="16" /> 新建复核</button>
        <button class="mw-btn mw-icon mw-close" title="关闭" aria-label="关闭工作台" :disabled="busy" @click="close"><X :size="19" /></button>
      </header>
      <div class="mw-body">
        <aside class="mw-side">
          <div class="mw-side-head">
            <div class="mw-row">
              <b class="mw-grow">结果记录</b><span v-if="active" class="mw-pill">{{ active }} 项进行中</span>
              <small v-else>{{ filtered.length }} 项</small>
            </div>
            <select class="mw-input" aria-label="记录范围" :disabled="busy" v-model="scope" @change="switchScope">
              <option value="">全部 MAGIC 记录</option>
              <option value="translation">独立转译</option>
              <option value="external">独立导入</option>
              <option v-if="runs.some(r => inLibrary(r,'detached'))" value="detached">已保留的复核</option>
              <option v-for="t in tasks" :key="t.id" :value="t.id">{{ t.name }}</option>
            </select>
            <div v-if="isTaskScope(scope)" class="mw-caption">按提交顺序 · CST 与 MAGIC</div>
          </div>
          <div class="mw-records" ref="records">
            <button v-for="r in filtered" :key="r.id" class="mw-record" :disabled="busy"
              :aria-current="page==='view' && selected === r.id"
              :class="{ chosen: page==='view' && selected === r.id, 'is-cst': r.cst }" @click="openRecord(r)">
              <template v-if="r.cst">
                <div class="mw-row"><b>CST #{{ r.no }}</b>
                  <span class="mw-dot" :class="{ ok: r.feasible }">{{ r.best ? '最优可行' : r.feasible ? '可行' : r.selectable ? '未达约束' : '历史点' }}</span>
                </div>
                <small v-if="r.objective">{{ r.objective }} · {{ fmt(r.value, 6) }}</small>
              </template>
              <template v-else>
                <div class="mw-row">
                  <b>{{ isTranslation(r) ? '独立转译' : r.display_no ? 'MAGIC #' + r.display_no : 'MAGIC' }}</b>
                  <span class="mw-dot" :class="{ok:r.status==='completed',active:isActive(r)||r.status==='ready',fail:!isActive(r)&&!['completed','ready'].includes(r.status)}">{{ r.cancel && isActive(r) ? "正在取消" : labels[r.status] }}</span>
                </div>
                <div class="mw-ellipsis" :title="r.name">{{ isTaskScope(scope) ? relation(r) : r.name }}</div>
                <small class="mw-ellipsis">{{ !scope && r.task_id ? relation(r) + ' · ' : '' }}{{ date(r.created_at) }}</small>
                <progress v-if="isActive(r) && r.progress?.percent != null" :value="r.progress.percent" max="100"></progress>
              </template>
            </button>
            <div v-if="!filtered.length && !loading" class="mw-empty">这个范围中还没有结果</div>
          </div>
        </aside>
        <main class="mw-main" ref="main">
          <div v-if="held && detail?.id !== held.id" class="mw-note warning">发现结果归属冲突，后续启动已暂停。
            <button class="mw-btn" @click="scope='';openRecord(held)">检查隔离记录</button>
          </div>
          <div v-if="error" class="mw-note warning" role="alert">{{ error }}</div>
          <div v-if="lastExport" class="mw-note mw-row" role="status">
            <div class="mw-grow mw-path">已导出 {{ bytes(lastExport.size) }} · {{ lastExport.path }}</div>
            <button class="mw-btn" @click="openFolder('exports')">打开导出目录</button>
            <button class="mw-btn mw-icon" aria-label="关闭导出提示" @click="lastExport=null"><X :size="15"/></button>
          </div>
          <MagicTranslate v-if="page==='translate'" :root="root" :dropped="dropped" @open="created" @busy="v => busy=v" />
          <MagicSelection v-else-if="page==='new'" :tasks="tasks" :task="task" :options="options" :runs="runs"
            :initial-index="initialIndex" @exported="showExport" @task="chooseTask" @open="created" @busy="v => busy=v" />
          <MagicImport v-else-if="page==='import'" :tasks="tasks" :task="task" :options="options"
            @task="chooseTask" @open="created" @busy="v => busy=v" />
          <template v-else-if="cstRow">
            <div class="mw-row"><div class="mw-grow"><div class="mw-kicker">CST / 原始设计点</div>
              <h2>CST #{{ cstRow.no }} · {{ options?.name }}</h2></div>
              <button v-if="cstRow.selectable" class="mw-btn primary" @click="initialIndex=cstRow.index;page='new'">复核此点</button>
            </div>
            <div v-if="cstResult" class="mw-cst-detail">
              <div class="mw-facts">
                <div v-for="t in cstResult.targets" :key="t.name" :title="t.path"><small>{{ t.name }}</small><strong>{{ fmt(t.value, 7) }}</strong></div>
              </div>
              <template v-if="trace?.x?.length">
                <select v-model="traceKey" class="mw-input" aria-label="原设计点波形">
                  <option v-for="k in traceKeys" :key="k" :value="k">{{ k.replace(/_curve$/, "") }}</option>
                </select>
                <MagicPlot :series="[{ ...trace, name: traceKey }]" :axis="trace.xName" :unit="trace.yName" />
              </template>
              <p v-else>没有已保存的 CST 波形。</p>
              <h3>原始参数</h3>
              <div class="mw-row"><span class="mw-pill" v-for="(v,k) in cstResult.params" :key="k">{{ k }} = {{ v }}</span></div>
              <h3 v-if="related.length">对应复核记录</h3>
              <div class="mw-row"><button class="mw-btn" v-for="r in related" :key="r.id" @click="openRecord(r)">MAGIC #{{ r.display_no }} · {{ labels[r.status] }}</button></div>
            </div>
          </template>
          <template v-else-if="detail">
            <div class="mw-row mw-title">
              <div class="mw-grow">
                <div class="mw-kicker">{{ isTranslation(detail) ? "CST 转 MAGIC · 工程存档参数" :
                  (detail.origin === "external" ? "外部结果" : "本机复核") + " · " + relation(detail) }}</div>
                <h2>{{ runLabel(detail) }}</h2>
              </div>
              <button v-if="detail.task_id && !scope" class="mw-btn" @click="scope=detail.task_id;chooseTask(scope)">任务时间线</button>
              <button v-if="detail.archive" class="mw-btn" @click="openFolder('attempt',detail.id)"><FolderOpen :size="16" /> 打开归档</button>
              <button v-if="detail.inputs" class="mw-btn" :disabled="saving" @click="save(true)"><FileDown :size="16" /> 导出输入包</button>
              <button v-if="detail.catalog" class="mw-btn" :disabled="saving"
                :title="reportWindow ? '按当前已计算的选区生成本记录的 HTML 和 JSON 报告' : '基础报告，未包含 MAGIC 时域统计'" @click="report">
                <FileDown :size="16" /> {{ reportWindow ? "导出区间报告" : "导出报告" }}
              </button>
              <button v-if="!isActive(detail) && detail.status!=='ready'" class="mw-btn" :disabled="saving" @click="save(false)"><Download :size="16" /> {{ saving ? "准备中…" : "导出归档" }}</button>
              <button v-if="isActive(detail)" class="mw-btn danger" :disabled="acting || detail.cancel" @click="action('cancel')">取消此点</button>
              <button v-else-if="detail.status==='quarantined'" class="mw-btn danger" :disabled="acting"
                @click="action('acknowledge')">已核对，继续其余排队项</button>
              <button v-else-if="canRetry(detail)" class="mw-btn" :disabled="acting" @click="action('retry')"><RotateCcw :size="15" /> 重试此点</button>
            </div>
            <div v-if="detail.status==='ready'" class="mw-note"><strong>待确认</strong>　{{ detail.message }}</div>
            <div v-else-if="!detail.catalog || detail.status!=='completed'" class="mw-state" :class="{ 'mw-note warning': !isActive(detail) }">
              <div class="mw-row"><b>{{ labels[detail.status] }}</b> {{ detail.message }} <small>第 {{ detail.attempt }} 次尝试</small></div>
              <div v-if="isActive(detail)" class="mw-row">
                <progress class="mw-grow" max="100" :value="detail.progress?.percent ?? undefined"></progress>
                <span v-if="detail.progress?.time_ns != null">最近写出 {{ fmt(detail.progress.time_ns) }} / {{ fmt(detail.requested_ns) }} ns</span>
                <span v-else>等待下一次写出</span>
              </div>
            </div>
            <div v-if="detail.origin === 'generated' && detail.inputs_current === false" class="mw-note warning">
              旧版输入缺少当前的入口电壁与驱动功核对。原始结果仍可查看，如需重跑请重新生成并预览。
            </div>
            <MagicTranslationReview v-if="detail.status==='ready' && isTranslation(detail)"
              :key="detail.id" :run="detail" :solver="solver" @busy="v => busy=v" @submitted="started"
              @settings="settings" @export="saveM3d" />
            <details v-else-if="isTranslation(detail)" class="mw-fold" :key="'input-'+detail.id"
              @toggle="viewTranslation=$event.target.open">
              <summary>查看原始转译与 M3D 输入</summary>
              <MagicTranslationReview v-if="viewTranslation" :key="detail.id" :run="detail" :solver="solver" @export="saveM3d" />
            </details>
            <div v-if="detail.catalog" class="mw-summary">
              <span><b>{{ fmt(detail.log?.em_run_ns, 7) }}</b> ns</span>
              <span><b>{{ num(detail.counts.time) }}</b> 时序</span>
              <span><b>{{ num(detail.counts.frequency) }}</b> 频谱</span>
              <span><b>{{ num(detail.counts.field) }}</b> 场帧</span>
              <span><b>{{ num(detail.counts.particles) }}</b> 粒子帧</span>
              <span class="mw-dot" :class="{ok: detail.status==='completed'}">{{ labels[detail.status] }}</span>
            </div>
            <MagicMeasures v-if="detail.catalog && detail.origin === 'generated'" :review="detail.review" :key="'measures:' + detail.id" />
            <MagicWaves v-if="detail.catalog" @exported="showExport" ref="waves" :key="detail.id + ':' + detail.attempt" :run="detail" :runs="runs" />
            <details class="mw-fold" :key="detail.id">
              <summary>归档文件与复核依据</summary>
              <p class="mw-path">{{ detail.deck }} · {{ bytes(detail.size) }} · {{ date(detail.created_at) }}</p>
              <p class="mw-path">归档目录　{{ detail.archive }}</p>
              <p v-if="detail.source_path" class="mw-path">{{ detail.uploaded ? "工程快照" : "来源文件" }}　{{ detail.source_path }}</p>
              <p v-if="detail.solver_path" class="mw-path">求解器　{{ detail.solver_path }}</p>
              <p v-if="detail.revision" class="mw-path">CST SHA-256 · {{ detail.revision }}</p>
              <p v-if="detail.origin==='external'">结果来自外部文件，未核实与 CST 的物理一致性，未参与 BO 训练。</p>
              <p v-else>固定程序生成并静态反读，仅报告观测差异，未验证物理等价。输入包中含截面图、几何与电参数核对单。</p>
              <div v-for="(v,k) in detail.hashes" :key="k" class="mw-path mw-mono">{{ k }} · {{ v }}</div>
              <button class="mw-btn" v-for="a in detail.attempts" :key="a.attempt" @click="save(false, a.attempt)">第 {{ a.attempt }} 次 · {{ labels[a.status] }} · 导出</button>
            </details>
          </template>
          <div v-else class="mw-empty">
            <Activity :size="36" />
            <h3>{{ loading ? "正在读取…" : "选择一份结果，查看波形和原始观测" }}</h3>
            <p>可直接转译一个 CST 工程，从已完成的 BO 任务选点复核，或导入本机已有结果。</p>
          </div>
        </main>
      </div>
    </div>
  </n-modal>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, ref, shallowRef, watch, nextTick } from "vue";
import { NModal, useMessage } from "naive-ui";
import { useRouter } from "vue-router";
import { Activity, RefreshCw, Plus, X, FolderInput, Download, FileDown, FileOutput, FolderOpen, RotateCcw } from "lucide-vue-next";
import axios from "axios";
import { base, bytes, reveal, saveLocal, isTranslation, isTaskScope, inLibrary, explain, fmt, num, labels, isActive, canRetry, relation, runLabel, cstWaveKeys } from "../../utils/magicReview";
import MagicMeasures from "./MagicMeasures.vue";
import { waveformSeries } from "../../utils/waveformSeries";
import MagicTranslate from "./MagicTranslate.vue";
import MagicTranslationReview from "./MagicTranslationReview.vue";
import MagicSelection from "./MagicSelection.vue";
import MagicImport from "./MagicImport.vue";
import MagicWaves from "./MagicWaves.vue";
import MagicPlot from "./MagicPlot.vue";
import "../../styles/magic.css";
const props = defineProps({ show: Boolean, taskId: String, runId: String, initialPage: String, initialDrop:[String,Object] });
const emit = defineEmits(["update:show", "changed"]);
const dark = inject("globalTheme", ref(false));
const task = ref(""), page = ref("view"), scope = ref(""), selected = ref(""), error = ref("");
const busy = ref(false), acting = ref(false), saving = ref(false), loading = ref(false);
const router = useRouter(), message = useMessage();
const dropped = shallowRef(props.initialDrop), viewTranslation = ref(false), root = ref("");
const solver = shallowRef(null), lastExport = shallowRef(null);
const waves = ref(null);
const reportWindow = computed(() => waves.value?.reportWindow ?? null);
const options = shallowRef(null), runs = shallowRef([]), tasks = shallowRef([]), detail = shallowRef(null);
const main = ref(null), records = ref(null);
const cstRow = ref(null), cstResult = shallowRef(null), traceKey = ref(""), initialIndex = ref(null);
const held = computed(() => runs.value.find(r => r.status === "quarantined"));
const active = computed(() => runs.value.filter(isActive).length);
const traceKeys = computed(() => cstWaveKeys(cstResult.value?.waves));
const trace = computed(() => traceKey.value && cstResult.value ? waveformSeries(cstResult.value.waves[traceKey.value],
  cstResult.value.targets.find(t => t.name === traceKey.value.replace(/_curve$/, "")), traceKey.value) : null);
const related = computed(() => runs.value.filter(r => r.task_id === scope.value && r.source_index === cstRow.value?.index));
const filtered = computed(() => {
  if (!scope.value) return runs.value;
  if (!isTaskScope(scope.value)) return runs.value.filter(r => inLibrary(r,scope.value));
  const points = options.value?.task_id === scope.value ? options.value.candidates : [];
  return [...points.map(c => ({ ...c, cst: true, id: "cst-" + c.index, display_no: c.no })),
    ...runs.value.filter(r => r.task_id === scope.value)].sort((a,b) => a.display_no - b.display_no);
});
const date = s => s?.replace("T", " ").slice(0,16) || "";
// Loading the CST timeline can move the same selected run past the visible records.
// Ignore refreshes that leave its identity and position unchanged.
watch([selected, () => filtered.value.findIndex(row => row.id === selected.value)], () => {
  records.value?.querySelector(".chosen")?.scrollIntoView({ block: "nearest", inline: "nearest" });
}, { flush: "post" });
let session = 0, version = 0, tasksVersion = 0, timer, pollVersion = 0;
function resetPage() {
  error.value = ""; lastExport.value = null; viewTranslation.value = false;
  nextTick(() => { if (main.value) main.value.scrollTop = 0; });
}
function setPage(value, file = "") {
  dropped.value = file;
  initialIndex.value = null;
  page.value = value; resetPage();
  if (value === "translate") { scope.value = "translation"; task.value = ""; options.value = null; ++tasksVersion; return; }
  if (value === "new" && task.value) scope.value = task.value;
  if (value !== "view" && !task.value && tasks.value.length) chooseTask(tasks.value[0].id);
}
async function chooseTask(id) {
  const current = ++tasksVersion;
  task.value = id; options.value = null; error.value = "";
  if (!id) return;
  if (page.value === "new" || (isTaskScope(scope.value))) scope.value = id;
  try {
    const r = await axios.get(base + "/tasks/" + encodeURIComponent(id));
    if (current === tasksVersion) options.value = r.data;
  } catch (e) { if (current === tasksVersion) error.value = await explain(e); }
}
async function switchScope() {
  if (isTaskScope(scope.value)) await chooseTask(scope.value);
  if (page.value === "view") {
    const next = filtered.value.find(r => !r.cst) || filtered.value.find(r => r.best) || filtered.value[0];
    if (next) openRecord(next);
    else { ++version; detail.value = cstRow.value = null; selected.value = ""; }
  }
}
async function openRecord(r, quiet = false) {
  if (!r) return;
  const current = ++version;
  if (!quiet) {
    dropped.value = "";
    page.value = "view"; resetPage(); detail.value = null; cstResult.value = null; traceKey.value = "";
    selected.value = r.id; cstRow.value = r.cst ? r : null;
  }
  try {
    if (r.cst) {
      const { data } = await axios.get(base + "/tasks/" + encodeURIComponent(scope.value) + "/cst/" + r.index);
      if (current === version) { cstResult.value = data; traceKey.value = traceKeys.value[0] || ""; }
    } else {
      const { data } = await axios.get(base + "/runs/" + r.id);
      if (current === version) detail.value = data;
    }
  } catch (e) { if (current === version) error.value = await explain(e); }
}
async function refresh(force = false) {
  const current = ++pollVersion;
  clearTimeout(timer);
  try {
    if (force) error.value = "";
    const { data } = await axios.get(base + "/runs");
    if (current !== pollVersion) return;
    runs.value = data.runs; solver.value = data.solver; root.value = data.archive_root;
    if (force && task.value) {
      const requested = task.value;
      const { data: latest } = await axios.get(base + "/tasks/" + encodeURIComponent(requested));
      if (current !== pollVersion || task.value !== requested) return;
      if (latest.view_id !== options.value?.view_id && page.value !== "view") {
        initialIndex.value = null;
        options.value = null;
        await nextTick();
      }
      options.value = latest;
    }
    const row = runs.value.find(r => r.id === selected.value);
    if (page.value === "view" && row && (force || isActive(detail.value) || row.status !== detail.value?.status)) await openRecord(row, true);
  } catch (e) { if (current === pollVersion) error.value = await explain(e); }
  finally {
    if (current === pollVersion && props.show && active.value) timer = setTimeout(() => refresh(), 2500);
  }
}
async function created(id) {
  await refresh(true);
  const row = runs.value.find(r => r.id === id);
  if (!row) return;
  scope.value = row.task_id || (isTranslation(row) ? "translation" : "external");
  if (row.task_id && row.task_id !== task.value) await chooseTask(row.task_id);
  await openRecord(row);
  emit("changed");
}
async function action(kind) {
  acting.value = true;
  try { await axios.post(base + "/runs/" + detail.value.id + "/" + kind); await refresh(true); emit("changed"); }
  catch (e) { error.value = await explain(e); }
  finally { acting.value = false; }
}
function nativeDrop(event) {
  if (!props.show || !event.detail?.path) return;
  event.stopImmediatePropagation();
  if (!busy.value) setPage("translate",event.detail.path);
}
function drop(event) {
  if (busy.value) return;
  const files = event.dataTransfer?.files;
  if (files?.length === 1 && /\.cst$/i.test(files[0].name)) setPage("translate",files[0]);
  else message.warning("请一次拖入一个 CST 工程文件");
}
async function started() {
  resetPage();
  await refresh(true);
  emit("changed");
}
function settings() {
  const record = detail.value?.id;
  close();
  router.push({name:"Settings", query:{section:"magic", record}});
}
async function openFolder(kind, id) {
  try { await reveal(kind, id); } catch (e) { message.warning(await explain(e)); }
}
function showExport(value) {
  lastExport.value = value;
  message.success("文件已保存到 MAGIC 导出目录");
  nextTick(() => { if (main.value) main.value.scrollTop = 0; });
}
async function output(body) {
  if (saving.value) return;
  saving.value = true;
  try {
    showExport(await saveLocal("/runs/" + detail.value.id, body));
  } catch (e) { message.error(await explain(e)); }
  finally { saving.value = false; }
}
function report() {
  const range = reportWindow.value;
  return output({kind:"report", ...(range ? { left:range.left, right:range.right } : {})});
}
function saveM3d() { return output({kind:"m3d"}); }
function save(inputs, attempt) { return output({kind: inputs ? "inputs" : "archive", attempt}); }
function close() { if (!busy.value) emit("update:show", false); }
function dispose() { ++session; ++version; ++tasksVersion; ++pollVersion; clearTimeout(timer); }
watch(() => props.show, async val => {
  dispose();
  if (!val) return;
  const current = session;
  task.value = scope.value = props.taskId || "";
  if (props.initialPage === "translate") scope.value = "translation";
  selected.value = ""; initialIndex.value = null; page.value = props.initialPage || "view";
  detail.value = options.value = cstRow.value = cstResult.value = null;
  loading.value = true; error.value = "";
  try {
    const [response] = await Promise.all([axios.get(base + "/tasks"), refresh()]);
    if (session !== current) return;
    tasks.value = response.data;
    if (page.value !== "translate" && (props.taskId || page.value !== "view")) await chooseTask(props.taskId || tasks.value[0]?.id);
    if (session !== current || page.value !== "view") return;
    const first = props.runId ? runs.value.find(r => r.id === props.runId)
      : filtered.value.find(r => !r.cst) || filtered.value[0];
    if (first) {
      if (props.runId && isTranslation(first)) scope.value = "translation";
      await openRecord(first);
    } else if (props.runId) error.value = "当前数据库中找不到指定记录，请核对数据库或选择其他记录。";
  } catch(e) { if (current === session) error.value = await explain(e); }
  finally { if (current === session) loading.value = false; }
}, { immediate: true });
function workspaceChanged() { dispose(); emit("update:show", false); }
window.addEventListener("hpm-workspace-changed", workspaceChanged);
window.addEventListener("hpm-cst-dropped", nativeDrop, true);
onBeforeUnmount(() => {
  dispose();
  window.removeEventListener("hpm-workspace-changed", workspaceChanged);
  window.removeEventListener("hpm-cst-dropped", nativeDrop, true);
});
</script>
