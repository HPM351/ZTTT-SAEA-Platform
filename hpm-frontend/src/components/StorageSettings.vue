<template>
  <div class="mg-settings">
    <div class="workspace-root">
      <div class="mg-row mg-between">
        <label for="workspace-path">HPM_Data 文件夹位置</label>
        <n-button v-if="rootChanged" size="tiny" quaternary @click="rootInput = initialRoot">撤销选择</n-button>
      </div>
      <div class="mg-row">
        <n-input v-model:value="rootInput" class="mg-grow" :disabled="saving || localSave || !initialized"
          :input-props="{ id: 'workspace-path' }" placeholder="选择 HPM_Data 或它的上级目录" />
        <n-button secondary :disabled="saving || localSave || !initialized" @click="chooseRoot">
          <template #icon><FolderOpen :size="15" /></template>选择位置
        </n-button>
      </div>
      <p v-if="rootChanged && !targetRoot" class="mg-warn">请选择 HPM_Data 的位置，或撤销选择。</p>
      <p v-else-if="rootChanged && targetRoot" class="mg-warn" role="status">
        保存并重启后使用 <code>{{ targetRoot }}</code>。原库和归档留在原处，需要复制时请使用「导入历史数据」。
      </p>
      <p v-else-if="pending" class="mg-warn" role="status">已保存新位置。重启{{ runtime.is_desktop_mode ? "桌面应用" : "后端" }}后生效，当前仍使用原目录。</p>
      <p v-else>选择磁盘或父目录，会自动添加 HPM_Data。已有目录继续沿用。数据库、工程副本、仿真归档和文档默认跟随这里。</p>
      <p v-if="overrides.length" class="override-note">单独指定的{{ overrides.join("、") }}保留原位置，可在高级设置中调整。</p>
      <p v-if="missing" class="mg-warn">{{ missing }} 条 MAGIC 记录未找到输入文件，请展开文件位置与追溯核对。</p>
      <p v-if="problem" role="alert" class="mg-warn">{{ problem }}</p>
    </div>
    <details ref="advanced" class="storage-panel" id="storage-advanced">
      <summary><Settings2 :size="16" /><strong>高级设置</strong><span>{{ overrides.length ? overrides.length + " 个单独位置" : "使用默认位置" }}</span><ChevronDown :size="15" /></summary>
      <div class="storage-body">
        <p>留空的路径跟随数据目录。单独选择数据库会切换历史记录。变更 MAGIC 归档请与切换工作区分开保存。</p>
        <slot name="advanced" />
        <div class="mg-block" id="archive-settings">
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
        <div class="mg-row mg-between" v-if="changed">
          <p>单独保存只更新 MAGIC 归档位置。</p>
          <n-button secondary type="primary" size="small" :disabled="locked || pending" :loading="localSave" @click="save">仅保存 MAGIC 归档</n-button>
        </div>
      </div>
    </details>
    <details class="storage-panel" id="storage-locations">
      <summary><FolderSearch :size="16" /><strong>文件位置与追溯</strong><span>查看路径和 MAGIC 记录</span><ChevronDown :size="15" /></summary>
      <div class="storage-body">
        <div class="mg-locations">
          <div class="mg-row mg-between">
            <p>显示当前正在使用的位置。新目录保存后需重启才会出现在这里。</p>
            <n-button secondary size="small" :loading="loading" @click="loadLocations">
              <template #icon><RefreshCw :size="14" /></template>刷新位置
            </n-button>
          </div>
          <div v-for="entry in locations" :key="entry.id" class="mg-location">
            <span>{{ entry.label }}</span>
            <code>{{ entry.path }}</code>
            <div class="mg-row">
              <n-button size="tiny" secondary :aria-label="'复制'+entry.label" @click="copy(entry.path)">复制</n-button>
              <n-button size="tiny" secondary :aria-label="'打开'+entry.label" @click="open(entry.id)">打开</n-button>
            </div>
          </div>
          <p>每条 MAGIC 记录按「记录 ID / attempt-次数」存放。submitted 保存提交原件，tmp 存放求解缓存，浏览器拖入的 CST 快照存放在首次记录的 source 目录中。BO 工程快照跟随原任务保存在 magic_review 目录中。</p>
        </div>
        <details v-if="info?.previous?.length" class="mg-inventory mg-previous">
          <summary>历史 MAGIC 归档目录 · {{ info.previous.length }} 处</summary>
          <p>切换目录时保留了原文件。下列位置只用于追溯，之后手动移动或删除的文件不会同步更新。</p>
          <div v-for="old in info.previous" :key="old.path" class="mg-row">
            <small>{{ old.switched?.replace("T", " ") }}</small><code class="mg-grow">{{ old.path }}</code>
            <n-button size="tiny" secondary @click="copy(old.path)">复制旧路径</n-button>
          </div>
        </details>
        <details class="mg-inventory mg-details" @toggle="toggleFiles">
          <summary>按记录查看 MAGIC 文件与来源</summary>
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
    </details>
    <details class="storage-panel" id="storage-import">
      <summary><FolderInput :size="16" /><strong>导入历史数据</strong><span>从旧工作区复制</span><ChevronDown :size="15" /></summary>
      <div class="storage-body">
        <p class="mg-warn" v-if="pending || rootChanged">请先完成目录切换并重启，或撤销未保存的选择，再导入历史数据。</p>
        <slot v-else name="import" />
      </div>
    </details>
  </div>
</template>

<script setup>
import { computed, h, ref, shallowRef, watch } from "vue";
import { NButton, NInput, NSelect, useDialog, useMessage } from "naive-ui";
import { useRouter } from "vue-router";
import { FolderOpen, FolderSearch, FolderInput, Settings2, ChevronDown, RefreshCw } from "lucide-vue-next";
import axios from "axios";
import { base, bytes, explain, labels, reveal } from "../utils/magicReview";
import { browseDirectory } from "../utils/desktopBridge";
import { customLocations, samePath, storageRoot } from "../utils/workspacePaths";
const props = defineProps({ form: Object, runtime: Object, saving: Boolean });
const emit = defineEmits(["pick-dir", "loaded"]);
const message = useMessage(), dialog = useDialog(), router = useRouter();
const saved = ref(""), initialized = ref(false), info = shallowRef(null);
const loading = ref(false), checking = ref(false), localSave = ref(false);
const problem = ref(""), plan = ref(null), planError = ref("");
const rootInput = ref(""), initialRoot = ref("");
const advanced = ref(null);
const targetRoot = computed(() => samePath(rootInput.value,initialRoot.value) ? initialRoot.value : storageRoot(rootInput.value));
const rootChanged = computed(() => !samePath(targetRoot.value, initialRoot.value));
const pending = computed(() => initialized.value && !samePath(initialRoot.value, props.runtime.data_dir));
const overrides = computed(() => customLocations(props.form, initialRoot.value));
const locked = computed(() => props.saving || localSave.value || info.value?.active || !initialized.value || pending.value);
const changed = computed(() => (props.form.magic_runs_dir || "").trim() !== saved.value);
const missing = computed(() => info.value?.records.filter(r => !r.present).length || 0);
const locations = computed(() => {
  const d = info.value || {}, r = props.runtime;
  return [
    ["data","用户数据目录",r.data_dir], ["database","数据库",d.database || r.db_path],
    ["bo","BO 归档与工程快照",d.bo_runs || r.bo_runs_dir],
    ["projects","工程副本",r.project_copy_mode !== "none" && r.work_dir],
    ["archive","MAGIC 归档",d.root || r.magic_runs_dir], ["exports","MAGIC 导出文件",d.exports || r.magic_exports_dir],
    ["documents","AI 助手文档",r.assistant_docs_dir], ["configs","页面配置",r.configs_dir],
    ["settings","设置文件",d.settings || r.settings_file], ["logs","日志目录",d.logs || r.logs_dir],
    ["errors","错误包",r.error_packages_dir], ["solver","MAGIC 求解器",d.solver?.path], ["program","程序目录",r.app_root],
  ].filter(([, , path]) => path).map(([id,label,path]) => ({id,label,path}));
});
async function chooseRoot() {
  try {
    const res = await browseDirectory({ title: "选择 HPM_Data 或它的上级目录", initialDir: initialRoot.value });
    if (res.status === "success" && res.path) rootInput.value = samePath(res.path,initialRoot.value) ? initialRoot.value : storageRoot(res.path);
    else if (res.status === "error") message.warning(res.message || "无法打开目录选择框");
  } catch (e) { message.warning(e.message); }
}
async function confirmWorkspace(payload) {
  if (!targetRoot.value) { message.warning("请选择 HPM_Data 的位置，或撤销选择。"); return false; }
  if (changed.value) { advanced.value.open = true; message.warning("请先单独保存 MAGIC 归档，再切换数据目录。"); return false; }
  const path = targetRoot.value;
  const ok = await new Promise(resolve => dialog.warning({
    title: "切换 HPM_Data 位置？", positiveText: "保存并在重启后切换", negativeText: "取消",
    content: () => h("div", { style: "overflow-wrap:anywhere;line-height:1.7" }, [
      h("p", "当前位置　" + props.runtime.data_dir), h("p", "重启后　" + path),
      h("p", "当前设置会同步到新位置，目标已有的设置文件会先备份。原数据库、归档和文档不会自动复制。"),
      h("p", overrides.value.includes("数据库") ? "继续使用单独指定的数据库。" : "使用目标目录下的数据库，没有时新建空库。"),
      ...(overrides.value.length ? [h("p", "保留单独指定的位置　" + overrides.value.join("、"))] : []),
    ]),
    onPositiveClick: () => { resolve(true); }, onNegativeClick: () => { resolve(false); },
    onAfterLeave: () => { resolve(false); },
  }));
  if (!ok || targetRoot.value !== path) return false;
  payload.workspace_root = path;
  return "";
}
function viewRecord(id) {
  const go = () => router.push({path:"/data-center",query:{magic:id}});
  if (!changed.value && !rootChanged.value) return go();
  dialog.warning({title:"数据目录尚未保存", content:"离开后会丢失未保存的位置修改。",
    positiveText:"放弃改动并返回", negativeText:"留在设置", onPositiveClick:go});
}
let loadingId = 0;
async function loadLocations() {
  const id = ++loadingId;
  loading.value = true; problem.value = "";
  try {
    const {data} = await axios.get(base + "/storage");
    if (id !== loadingId) return;
    info.value = data;
    emit("loaded", data);
    if (!snapshots.value && !data.records.some(r => r.id === selected.value)) selected.value = "";
    if (expanded.value) await listFiles();
  } catch (e) { if (id === loadingId) problem.value = await explain(e); }
  finally { if (id === loadingId) loading.value = false; }
}
function resetRoot() {
  initialRoot.value = props.runtime.configured_data_dir || props.form.data_dir || props.runtime.data_dir || "";
  rootInput.value = initialRoot.value;
}
function refresh() {
  initialized.value = true;
  resetRoot();
  saved.value = (props.form.magic_runs_dir || "").trim();
  plan.value = null; planError.value = "";
  return loadLocations();
}
watch(() => props.form.magic_runs_dir, () => { plan.value = null; planError.value = ""; }, {flush:"sync"});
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
async function confirmChange(path, payload) {
  if (rootChanged.value && payload) return confirmWorkspace(payload);
  if (path === saved.value) return "";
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
    const path = (props.form.magic_runs_dir || "").trim();
    const id = await confirmChange(path);
    if (id === false) return;
    const {data} = await axios.post("/api/settings", {magic_runs_dir:path, magic_plan_id:id});
    message.success(data.message);
    const result = (await axios.get("/api/settings")).data;
    saved.value = props.form.magic_runs_dir = result.settings.magic_runs_dir || "";
    for (const k of ["magic_default_dir","magic_exports_dir","magic_runs_dir"]) props.runtime[k] = result.runtime[k];
    plan.value = null;
    await loadLocations();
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
function showArchive() { advanced.value.open = true; }
const unsaved = computed(() => changed.value || rootChanged.value);
defineExpose({ refresh, resetRoot, confirmChange, loadLocations, showArchive, unsaved });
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
.mg-block { display: grid; gap: 10px; min-width: 0; border-top: 1px solid var(--table-divider); padding-top: 16px; }
.mg-state { display: flex; gap: 8px 22px; flex-wrap: wrap; font-size: var(--fs-caption); color: var(--text-secondary);
  background: var(--surface-subtle); border-radius: var(--radius-control); box-shadow: var(--ctl-pressed); padding: 11px 14px; }
.mg-state strong { color: var(--text-primary); margin-left: 4px; font-variant-numeric: tabular-nums; }
.mg-settings summary { color: var(--text-secondary); cursor: pointer; font-size: var(--fs-caption); }
.mg-settings details[open] summary { margin-bottom: 12px; }
.mg-settings details .mg-row + p { margin-top: 10px; }
.mg-location { display: grid; grid-template-columns: 128px minmax(0,1fr) auto; align-items: center; gap: 10px;
  color: var(--text-secondary); font-size: var(--fs-caption); }
.mg-location code { color: var(--text-primary); }
.mg-files { display: grid; gap: 8px; padding: 6px 3px; overflow-y: auto; max-height: 240px; }
.mg-inventory { padding: 12px 16px; border: 1px solid var(--border-subtle); border-radius: var(--radius-control); }
.mg-inventory summary { color: var(--accent-primary); font-weight: 600; }
@media(max-width: 820px) { .mg-location { grid-template-columns: 1fr auto; }
  .mg-location code { grid-row: 2; grid-column: 1 / -1; } }
.workspace-root, .mg-locations { display:grid; gap:9px; min-width:0; }
.mg-settings { gap:12px; }
.mg-settings label { font-size:var(--fs-label); font-weight:600; }
.workspace-root { margin-bottom:4px; }
.workspace-root .override-note { color:var(--accent-primary); }
.storage-panel { min-width:0; border-radius:var(--radius-control); background:var(--ctl-bg); box-shadow:var(--ctl-shadow); }
.storage-panel[open] { box-shadow:var(--tray-shadow); background:var(--tray-bg); }
.storage-panel > summary { display:flex; gap:10px; align-items:center; padding:13px 16px; list-style:none;
  border-radius:inherit; color:var(--text-primary); margin:0 !important; }
.storage-panel > summary::-webkit-details-marker { display:none; }
.storage-panel > summary:hover, .storage-panel[open] > summary { color:var(--accent-primary); }
.storage-panel > summary strong { font-size:var(--fs-body); font-weight:600; }
.storage-panel > summary span { color:var(--text-secondary); margin-left:auto; font-size:var(--fs-caption); }
.storage-panel[open] > summary svg:last-child { transform:rotate(180deg); }
.storage-body { display:grid; grid-template-columns:minmax(0,1fr); gap:16px; padding:6px 16px 18px; }
.mg-location { padding-bottom:7px; border-bottom:1px solid var(--table-divider); }
@media(max-width:620px) { .storage-panel > summary span { display:none; } .storage-panel > summary svg:last-child { margin-left:auto; } }
</style>
