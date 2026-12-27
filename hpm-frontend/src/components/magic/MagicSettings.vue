<template>
  <div id="sec-magic" class="mg-settings">
    <div class="mg-block">
      <div class="mg-row mg-between">
        <label for="mg-solver">MAGIC3D 可执行文件</label>
        <div class="mg-row">
          <n-button size="tiny" secondary :loading="scanning" :disabled="locked" @click="scan">
            <template #icon><Search :size="14" /></template>自动扫描 MAGIC
          </n-button>
          <n-button size="tiny" type="primary" secondary :disabled="locked || !form.magic_exe_path?.trim()"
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
      <p v-else-if="solver?.available" class="mg-ok" role="status">已识别 {{ solver.precision }} MAGIC3D
        {{ changed ? "（待保存）" : "" }}</p>
      <p v-else>{{ solver?.detail || "选择后可验证文件，优先使用双精度版本。" }}</p>
      <p v-if="choices.length || verified">扫描只检查文件位置、名称和程序头。请选择可信的本机安装，许可证需在实际运行时验证。</p>
    </div>
    <div class="mg-row mg-between">
      <p>转译和导入无需安装求解器，手动运行时才需要。</p>
      <div class="mg-row">
        <n-button size="small" quaternary @click="$emit('archive')">归档设置</n-button>
        <n-button v-if="changed" type="primary" size="small" :disabled="locked"
          :loading="localSave" @click="save">仅保存求解器</n-button>
        <n-button v-if="returnRecord" type="primary" secondary size="small" :disabled="saving || localSave"
          :title="returnRecord.name" @click="viewRecord(returnRecord.id)">返回转译核对</n-button>
      </div>
    </div>
    <p v-if="info?.active" class="mg-warn">MAGIC 正在排队或运行，结束后才可以修改求解器。</p>
  </div>
</template>

<script setup>
import { computed, ref, watch } from "vue";
import { NButton, NInput, useDialog, useMessage } from "naive-ui";
import { useRoute, useRouter } from "vue-router";
import { CheckCircle2, FolderOpen, Search } from "lucide-vue-next";
import axios from "axios";
import { base, explain } from "../../utils/magicReview";
const props = defineProps({ form: Object, saving: Boolean, info: Object, storageChanged: Boolean });
const emit = defineEmits(["pick-file", "saved", "archive"]);
const message = useMessage(), dialog = useDialog(), route = useRoute(), router = useRouter();
const saved = ref(""), initialized = ref(false), choices = ref([]), verified = ref(null);
const scanning = ref(false), verifying = ref(false), localSave = ref(false), solverError = ref("");
const locked = computed(() => props.saving || localSave.value || props.info?.active || !initialized.value);
const changed = computed(() => props.form.magic_exe_path.trim() !== saved.value);
const solver = computed(() => verified.value || (!changed.value && props.info?.solver));
const returnRecord = computed(() => props.info?.records.find(r => r.id === route.query.record && r.mode === "translation"));
function viewRecord(id) {
  const open = () => { router.push({path:"/data-center",query:{magic:id}}); };
  if (!changed.value && !props.storageChanged) return open();
  dialog.warning({title:"设置尚未保存", content:"离开后会丢失未保存的求解器或数据目录改动。可以先保存，再回到工作台。",
    positiveText:"放弃改动并返回", negativeText:"留在设置", onPositiveClick:open});
}
function refresh() {
  initialized.value = true;
  saved.value = (props.form.magic_exe_path || "").trim();
  choices.value = []; verified.value = null; solverError.value = "";
}
watch(() => props.form.magic_exe_path, () => { verified.value = null; solverError.value = ""; }, {flush:"sync"});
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
async function save() {
  localSave.value = true;
  try {
    const {data} = await axios.post("/api/settings", {magic_exe_path:props.form.magic_exe_path.trim()});
    const result = (await axios.get("/api/settings")).data;
    props.form.magic_exe_path = result.settings.magic_exe_path || "";
    refresh();
    emit("saved");
    message.success(data.message);
  } catch (e) { message.error(await explain(e)); }
  finally { localSave.value = false; }
}
defineExpose({refresh});
</script>

<style scoped>
.mg-settings { display: grid; gap: 8px; min-width: 0; color: var(--text-primary); }
.mg-settings p { margin:0; font-size:var(--fs-caption); color:var(--text-secondary); line-height:1.6; overflow-wrap:anywhere; }
.mg-settings label { font-size:var(--fs-label); font-weight:600; }
.mg-settings code { font: 12px/1.6 var(--font-mono); overflow-wrap: anywhere; white-space: normal; }
.mg-settings .mg-warn { color: var(--accent-warning, #bf7620); }
.mg-settings .mg-ok { color: var(--accent-success, #169662); }
.mg-row { display: flex; align-items: center; gap: 9px; flex-wrap: wrap; min-width: 0; }
.mg-between { justify-content: space-between; }
.mg-grow { flex: 1 1 180px; min-width: 0; }
.mg-block { display: grid; gap: 10px; min-width: 0; border-top: 1px solid var(--table-divider); padding-top: 16px; }
.mg-list { display: grid; gap: 8px; padding: 6px 3px; overflow-y: auto; max-height: 240px; }
.mg-choice { display: flex; gap: 10px; border-radius: var(--radius-control); padding: 10px 14px; align-items: center;
  text-align: left; background: var(--ctl-bg); border: 1px solid var(--border-subtle); box-shadow: var(--ctl-shadow);
  color: var(--text-primary); cursor: pointer; }
.mg-choice[aria-pressed=true] { background: var(--accent-primary-soft); border-color: var(--accent-primary); color: var(--accent-primary); box-shadow: var(--ctl-pressed); }
.mg-choice span { flex-shrink: 0; }
</style>
