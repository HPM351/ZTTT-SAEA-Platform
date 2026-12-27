<template>
  <div class="mg-settings">
    <div class="mg-row mg-between">
      <div>
        <h2>MAGIC 求解与归档</h2>
        <p>转译和导入只读本机文件。运行仿真时才需要 MAGIC3D 求解器。</p>
      </div>
      <div class="mg-row">
        <n-button v-if="returnRecord" type="primary" secondary size="small" :disabled="saving || localSave"
          :title="returnRecord.name" @click="viewRecord(returnRecord.id)">返回转译核对</n-button>
        <n-button secondary size="small" :loading="loading" @click="loadLocations">
          <template #icon><RefreshCw :size="14" /></template>刷新位置
        </n-button>
      </div>
    </div>
    <div class="mg-block">
      <div class="mg-row mg-between">
        <label for="mg-solver">MAGIC3D 可执行文件</label>
        <div class="mg-row">
          <n-button size="small" secondary :loading="scanning" :disabled="locked" @click="scan">
            <template #icon><Search :size="14" /></template>自动扫描 MAGIC
          </n-button>
          <n-button size="small" type="primary" secondary :disabled="locked || !form.magic_exe_path?.trim()"
            :loading="verifying" @click="verify">验证识别</n-button>
        </div>
      </div>
      <div class="mg-row">
        <n-input v-model:value="form.magic_exe_path" :input-props="{id:'mg-solver'}" class="mg-grow" clearable
          :disabled="locked" placeholder="选择 magic3d_Dbl.exe 或输入 MAGIC 安装目录" />
        <n-button secondary :disabled="locked" @click="$emit('pick-file','magic_exe_path','选择 MAGIC3D 可执行文件',['exe'])">
          <template #icon><FolderOpen :size="15" /></template>浏览
        </n-button>
      </div>
      <div v-if="choices.length" class="mg-list" aria-label="扫描到的 MAGIC3D">
        <button v-for="item in choices" :key="item.path" class="mg-choice" type="button" :disabled="locked"
          :aria-pressed="item.path === form.magic_exe_path" @click="selectSolver(item)">
          <span>{{ item.precision }}</span><code>{{ item.path }}</code>
          <CheckCircle2 v-if="item.path === form.magic_exe_path" :size="16" />
        </button>
      </div>
      <p v-if="solverError" class="mg-warn" role="alert">{{ solverError }}</p>
      <p v-else-if="solver?.available" class="mg-ok" role="status">已识别 {{ solver.precision }} · {{ solver.path }}
        {{ form.magic_exe_path !== saved.exe ? "（待保存）" : "" }}</p>
      <p v-else>{{ solver?.detail || "选择后可验证文件，优先使用双精度版本。" }}</p>
      <p v-if="choices.length || verified">扫描只检查文件位置、名称和程序头。请选择可信的本机安装，许可证需在实际运行时验证。</p>
    </div>
    <div class="mg-block">
      <div class="mg-row mg-between">
        <label for="mg-root">MAGIC 归档目录</label>
        <div class="mg-row">
          <n-button v-if="info?.suggestion" secondary size="small" :disabled="locked" @click="suggest"
            :title="info.suggestion.path">使用推荐目录 {{ info.suggestion.path.slice(0,2) }} · {{ bytes(info.suggestion.free) }} 可用</n-button>
          <n-button secondary size="small" :disabled="locked" :loading="checking" @click="check">检查目录</n-button>
        </div>
      </div>
      <div class="mg-row">
        <n-input v-model:value="form.magic_runs_dir" :input-props="{id:'mg-root'}" clearable class="mg-grow"
          :disabled="locked" :placeholder="runtime.magic_default_dir || '留空使用用户数据目录下的 magic_runs'" />
        <n-button secondary :disabled="locked" @click="$emit('pick-dir','magic_runs_dir','选择 MAGIC 专用归档文件夹')">
          <template #icon><FolderOpen :size="15" /></template>浏览
        </n-button>
      </div>
      <p>所选文件夹直接作为归档目录。输入、求解临时文件、原始结果、报告及外部导入副本均保存在这里。清空后恢复默认路径。</p>
      <p v-if="info?.system_drive && info?.suggestion" class="mg-warn">当前归档位于系统盘。原始场与粒子结果可能占用较多空间，可选择其他磁盘。</p>
      <p v-if="info?.active" class="mg-warn">已有 MAGIC 任务在排队或运行。结束后刷新位置，即可修改求解器及目录。</p>
      <p v-if="plan" class="mg-ok">目标可用 {{ bytes(plan.free) }} · {{ plan.target }}
        <template v-if="plan.changed"> · {{ plan.records }} 条记录，需复制 {{ bytes(plan.copy_bytes) }}。保存时核验，原目录保留。</template>
      </p>
      <p v-if="planError" class="mg-warn" role="alert">{{ planError }}</p>
      <div v-if="info" class="mg-state">
        <span>当前可用 <strong :class="{'mg-warn':info.free != null && info.free < 2*1024**3}">{{ bytes(info.free) }}</strong></span>
        <span>归档记录 <strong>{{ info.records.length }}</strong></span>
        <span v-if="missing" class="mg-warn">{{ missing }} 条输入文件未找到</span>
        <span v-else>{{ info.exists ? "已建立目录" : "尚未生成归档" }}</span>
      </div>
    </div>
    <details class="mg-legacy">
      <summary>旧版模板目录（仅供兼容旧脚本）</summary>
      <div class="mg-row">
        <n-input v-model:value="form.magic_template_dir" class="mg-grow" clearable placeholder="从 CST 转译时无需填写" />
        <n-button secondary @click="$emit('pick-dir','magic_template_dir','选择旧版 MAGIC 模板目录')">浏览</n-button>
      </div>
    </details>
    <div class="mg-row mg-between">
      <p>仅保存本栏不会改动 CST、数据库或用户数据根目录。</p>
      <n-button type="primary" size="small" :disabled="!changed || saving || !initialized"
        :loading="localSave" @click="save">仅保存 MAGIC 设置</n-button>
    </div>
    <p v-if="problem" role="alert" class="mg-warn">{{ problem }}</p>
    <div class="mg-locations">
      <div class="mg-row mg-between"><h3>当前文件位置</h3><p>以下均为已生效路径</p></div>
      <div v-for="entry in locations" :key="entry.id" class="mg-location">
        <span>{{ entry.label }}</span>
        <code>{{ entry.path }}</code>
        <div class="mg-row">
          <n-button size="tiny" secondary :aria-label="'复制'+entry.label" @click="copy(entry.path)">复制</n-button>
          <n-button size="tiny" secondary :aria-label="'打开'+entry.label" @click="open(entry.id)">打开</n-button>
        </div>
      </div>
      <p>每条记录按「记录 ID / attempt-次数」存放。submitted 保存提交原件，tmp 存放求解缓存，浏览器拖入的 CST 快照存放在首次记录的 source 目录中。BO 工程快照跟随原任务保存在 magic_review 目录中。</p>
    </div>
    <details v-if="info?.previous?.length" class="mg-inventory mg-previous">
      <summary>历史归档目录 · {{ info.previous.length }} 处</summary>
      <p>切换目录时保留了原文件。下列位置只用于追溯，之后手动移动或删除的文件不会同步更新。</p>
      <div v-for="old in info.previous" :key="old.path" class="mg-row">
        <small>{{ old.switched?.replace("T", " ") }}</small><code class="mg-grow">{{ old.path }}</code>
        <n-button size="tiny" secondary @click="copy(old.path)">复制旧路径</n-button>
      </div>
    </details>
    <details class="mg-inventory mg-details" @toggle="toggleFiles">
      <summary>按记录查看文件与来源</summary>
      <div class="mg-row">
        <n-select v-model:value="selected" class="mg-grow" filterable :options="options" placeholder="搜索工程名或编号" />
        <n-select v-if="record" v-model:value="attempt" style="width: 134px" :options="attempts" />
        <n-button v-if="record" size="small" secondary :disabled="saving || localSave" @click="viewRecord(record.id)">查看记录</n-button>
        <n-button size="small" secondary @click="open(record ? 'attempt' : snapshots ? 'bo' : 'exports', record?.id, attempt || undefined)">打开目录</n-button>
      </div>
      <p v-if="record?.source">来源文件　<code>{{ record.source }}</code></p>
      <p v-if="record?.pin">转译依据　<code>{{ record.pin }}</code></p>
      <p v-if="record && listing?.solver">本次求解器　<code>{{ listing.solver }}</code></p>
      <p v-if="record && !record.present" class="mg-warn">找不到当前输入。原记录路径为 {{ record.recorded || record.archive }}</p>
      <p v-if="fileError" class="mg-warn">{{ fileError }}</p>
      <p v-else-if="filesLoading">正在获取本机文件清单…</p>
      <template v-else-if="listing">
        <p><code>{{ listing.folder }}</code> · {{ listing.files.length }} 个文件，共 {{ bytes(listing.total) }}</p>
        <div v-if="listing.files.length" class="mg-files">
          <div v-for="item in listing.files" :key="item.name" class="mg-row">
            <code class="mg-grow">{{ item.name }}</code><small>{{ bytes(item.size) }}</small>
            <n-button size="tiny" secondary @click="copy(fullName(item.name))">复制路径</n-button>
          </div>
        </div>
        <p v-else-if="snapshots">当前 BO 归档目录中还没有 MAGIC 工程快照。</p>
        <p v-else-if="record">本次归档目录中没有找到文件。</p>
        <p v-else>尚未导出文件。工作台导出的 M3D、ZIP 和 CSV 会出现在这里。</p>
      </template>
    </details>
  </div>
</template>

<script setup>
import { computed, h, ref, shallowRef, watch } from "vue";
import { NButton, NInput, NSelect, useDialog, useMessage } from "naive-ui";
import { useRoute, useRouter } from "vue-router";
import { CheckCircle2, FolderOpen, RefreshCw, Search } from "lucide-vue-next";
import axios from "axios";
import { base, bytes, explain, labels, reveal } from "../../utils/magicReview";
const props = defineProps({ form: Object, runtime: Object, saving: Boolean });
defineEmits(["pick-dir", "pick-file"]);
const message = useMessage(), dialog = useDialog();
const route = useRoute(), router = useRouter();
const saved = ref({}), initialized = ref(false), info = shallowRef(null), choices = ref([]), verified = ref(null);
const loading = ref(false), scanning = ref(false), verifying = ref(false), checking = ref(false), localSave = ref(false);
const problem = ref(""), plan = ref(null), planError = ref(""), solverError = ref("");
const locked = computed(() => props.saving || localSave.value || info.value?.active || !initialized.value);
const snapshot = () => ({ exe: (props.form.magic_exe_path || "").trim(), root: (props.form.magic_runs_dir || "").trim(),
  legacy: (props.form.magic_template_dir || "").trim() });
const changed = computed(() => JSON.stringify(snapshot()) !== JSON.stringify(saved.value));
const solver = computed(() => verified.value || (props.form.magic_exe_path === saved.value.exe && info.value?.solver));
const missing = computed(() => info.value?.records.filter(r => !r.present).length || 0);
const locations = computed(() => {
  const d = info.value || {}, runtime = props.runtime;
  return [
    ["solver","求解器",d.solver?.path], ["archive","仿真与导入归档",d.root || runtime.magic_runs_dir],
    ["exports","工作台导出",d.exports || runtime.magic_exports_dir], ["bo","BO 工程快照根目录",d.bo_runs || runtime.bo_runs_dir],
    ["database","记录与索引",d.database || runtime.db_path], ["logs","应用日志",d.logs || runtime.logs_dir],
    ["settings","配置文件",d.settings || runtime.settings_file],
  ].filter(([, , path]) => path).map(([id,label,path]) => ({id,label,path}));
});
const returnRecord = computed(() => info.value?.records.find(r => r.id === route.query.record && r.mode === "translation"));
function viewRecord(id) {
  const open = () => { router.push({path:"/data-center",query:{magic:id}}); };
  if (!changed.value) return open();
  dialog.warning({title:"MAGIC 设置尚未保存", content:"离开后本栏的改动会丢失。可以先保存，再回到工作台。",
    positiveText:"放弃改动并返回", negativeText:"留在设置", onPositiveClick:open});
}
let loadingId = 0;
async function loadLocations() {
  const id = ++loadingId;
  loading.value = true; problem.value = "";
  try {
    const {data} = await axios.get(base + "/storage");
    if (id !== loadingId) return;
    info.value = data;
    if (!snapshots.value && !data.records.some(r => r.id === selected.value)) selected.value = "";
    if (expanded.value) await listFiles();
  } catch (e) { if (id === loadingId) problem.value = await explain(e); }
  finally { if (id === loadingId) loading.value = false; }
}
function refresh() {
  initialized.value = true; saved.value = snapshot(); plan.value = null; verified.value = null; choices.value = [];
  planError.value = solverError.value = "";
  return loadLocations();
}
watch(() => props.form.magic_exe_path, () => { verified.value = null; solverError.value = ""; }, {flush:"sync"});
watch(() => props.form.magic_runs_dir, () => { plan.value = null; planError.value = ""; }, {flush:"sync"});
function selectSolver(item) {
  props.form.magic_exe_path = item.path;
  verified.value = item; solverError.value = "";
}
async function scan() {
  scanning.value = true; solverError.value = "";
  const previous = props.form.magic_exe_path;
  try {
    choices.value = (await axios.get(base + "/installation/scan")).data.choices;
    if (!choices.value.length) solverError.value = "常见安装目录中未找到 MAGIC3D，请手动浏览安装目录。";
    else if (!previous && !props.form.magic_exe_path) selectSolver(choices.value[0]);
  } catch (e) { solverError.value = await explain(e); }
  finally { scanning.value = false; }
}
async function verify() {
  const path = (props.form.magic_exe_path || "").trim();
  verifying.value = true; solverError.value = ""; verified.value = null;
  try {
    const {data} = await axios.post(base + "/installation/verify", {path});
    if ((props.form.magic_exe_path || "").trim() === path) selectSolver(data);
  } catch (e) { if ((props.form.magic_exe_path || "").trim() === path) solverError.value = await explain(e); }
  finally { verifying.value = false; }
}
function suggest() { props.form.magic_runs_dir = info.value.suggestion.path; check(); }
async function check(path = (props.form.magic_runs_dir || "").trim()) {
  if (typeof path !== "string") path = (props.form.magic_runs_dir || "").trim();
  checking.value = true; planError.value = ""; plan.value = null;
  try {
    const {data} = await axios.post(base + "/storage/plan", {path});
    if ((props.form.magic_runs_dir || "").trim() === path) return (plan.value = data);
  } catch (e) { if ((props.form.magic_runs_dir || "").trim() === path) planError.value = await explain(e); }
  finally { checking.value = false; }
}
async function confirmChange(path) {
  if (path === saved.value.root) return "";
  const current = await check(path);
  if (!current) { message.error(planError.value || "目录已变化，请重新检查"); return false; }
  if (!current.changed || !(current.records || current.exports)) return "";
  return new Promise(resolve => dialog.warning({
    title: "核验并复制 MAGIC 归档？", positiveText: "复制并切换", negativeText: "取消", maskClosable: false,
    content: () => h("div", {style:"overflow-wrap:anywhere;line-height:1.8"}, [
      h("p", "原目录　" + current.source), h("p", "新目录　" + current.target),
      h("p", current.records + " 条记录、" + current.exports + " 个导出文件，需复制 " + bytes(current.copy_bytes) + "。"),
      h("p", "保留原文件，核验成功后才切换。不同内容的同名文件不会被覆盖。"),
    ]),
    onPositiveClick: () => { resolve(current.plan_id); },
    onNegativeClick: () => { resolve(false); }, onAfterLeave: () => { resolve(false); },
  }));
}
async function save() {
  localSave.value = true;
  try {
    const value = snapshot(), id = await confirmChange(value.root);
    if (id === false) return;
    const {data} = await axios.post("/api/settings", { magic_exe_path:value.exe, magic_template_dir:value.legacy,
      magic_runs_dir:value.root, magic_plan_id:id });
    message.success(data.message);
    const result = (await axios.get("/api/settings")).data;
    for (const k of ["magic_exe_path","magic_template_dir","magic_runs_dir"]) props.form[k] = result.settings[k] || "";
    for (const k of ["magic_default_dir","magic_exports_dir","magic_runs_dir"]) props.runtime[k] = result.runtime[k];
    await refresh();
  } catch (e) { message.error(await explain(e)); }
  finally { localSave.value = false; }
}
const selected = ref(""), attempt = ref(null), listing = shallowRef(null), expanded = ref(false);
const fileError = ref(""), filesLoading = ref(false);
const snapshots = computed(() => selected.value === "snapshots");
const options = computed(() => [{ label:"工作台导出文件", value:"" }, {label:"BO 工程快照", value:"snapshots"},
  ...(info.value?.records || []).map(r => ({
  value:r.id, label:[r.mode === "translation" ? "独立转译" : r.origin === "external" ? "导入" : "复核",
    r.name, labels[r.status], r.id.slice(0,8)].join(" · ") }))]);
const record = computed(() => info.value?.records.find(r => r.id === selected.value));
const attempts = computed(() => Array.from({length:record.value?.attempt||0},(_,i)=>({label:"第 " + (i+1) + " 次",value:i+1})));
watch(selected, () => { attempt.value = record.value?.attempt || null; }, { flush:"sync" });
watch([selected,attempt], () => { if (expanded.value) listFiles(); });
let fileId = 0;
async function listFiles() {
  const id = ++fileId;
  filesLoading.value = true; fileError.value = ""; listing.value = null;
  try {
    const params = snapshots.value ? {snapshots:true} : selected.value ? {run_id:selected.value, attempt:attempt.value} : {};
    const {data} = await axios.get(base + "/storage/files", {params});
    if (id === fileId) listing.value = data;
  } catch (e) { if (id === fileId) fileError.value = await explain(e); }
  finally { if (id === fileId) filesLoading.value = false; }
}
function toggleFiles(e) { expanded.value = e.target.open; if (expanded.value) listFiles(); }
function fullName(name) {
  const sep = listing.value.folder.includes("\\") ? "\\" : "/";
  return listing.value.folder + sep + name.split("/").join(sep);
}
async function copy(path) {
  try { await navigator.clipboard.writeText(path); message.success("已复制路径"); }
  catch { message.warning("剪贴板不可用，请选中路径复制"); }
}
async function open(kind,id,n) {
  try { await reveal(kind,id,n); } catch (e) { message.warning(await explain(e)); }
}
defineExpose({ refresh, confirmChange });
</script>

<style scoped>
.mg-settings { display: grid; gap: 18px; min-width: 0; color: var(--text-primary); }
.mg-settings h2, .mg-settings h3, .mg-settings p { margin: 0; }
.mg-settings h2 { font: inherit; font-size: var(--fs-title); font-weight: 600; }
.mg-settings h3 { font-size: var(--fs-body); font-weight: 600; }
.mg-settings p, .mg-settings small { font-size: var(--fs-caption); color: var(--text-secondary); line-height: 1.65; overflow-wrap: anywhere; }
.mg-settings code { font: 12px/1.6 var(--font-mono); overflow-wrap: anywhere; white-space: normal; }
.mg-settings .mg-warn { color: var(--accent-warning, #bf7620); }
.mg-settings .mg-ok { color: var(--accent-success, #169662); }
.mg-row { display: flex; align-items: center; gap: 9px; flex-wrap: wrap; min-width: 0; }
.mg-between { justify-content: space-between; }
.mg-grow { flex: 1 1 180px; min-width: 0; }
.mg-block, .mg-locations { display: grid; gap: 10px; min-width: 0; border-top: 1px solid var(--table-divider); padding-top: 16px; }
.mg-state { display: flex; gap: 8px 22px; flex-wrap: wrap; font-size: var(--fs-caption); color: var(--text-secondary);
  background: var(--surface-subtle); border-radius: var(--radius-control); box-shadow: var(--ctl-pressed); padding: 11px 14px; }
.mg-state strong { color: var(--text-primary); margin-left: 4px; font-variant-numeric: tabular-nums; }
.mg-settings summary { color: var(--text-secondary); cursor: pointer; font-size: var(--fs-caption); }
.mg-settings details[open] summary { margin-bottom: 12px; }
.mg-settings details .mg-row + p { margin-top: 10px; }
.mg-location { display: grid; grid-template-columns: 128px minmax(0,1fr) auto; align-items: center; gap: 10px;
  color: var(--text-secondary); font-size: var(--fs-caption); }
.mg-location code { color: var(--text-primary); }
.mg-list, .mg-files { display: grid; gap: 8px; padding: 6px 3px; overflow-y: auto; max-height: 240px; }
.mg-choice { display: flex; gap: 10px; border-radius: var(--radius-control); padding: 10px 14px; align-items: center;
  text-align: left; background: var(--ctl-bg); border: 1px solid var(--border-subtle); box-shadow: var(--ctl-shadow);
  color: var(--text-primary); cursor: pointer; }
.mg-choice[aria-pressed=true] { background: var(--accent-primary-soft); border-color: var(--accent-primary); color: var(--accent-primary); box-shadow: var(--ctl-pressed); }
.mg-choice span { flex-shrink: 0; }
.mg-inventory { padding: 12px 16px; border: 1px solid var(--border-subtle); border-radius: var(--radius-control); }
.mg-inventory summary { color: var(--accent-primary); font-weight: 600; }
@media(max-width: 820px) { .mg-location { grid-template-columns: 1fr auto; }
  .mg-location code { grid-row: 2; grid-column: 1 / -1; } }
</style>
