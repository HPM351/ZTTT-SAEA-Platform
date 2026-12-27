<template>
  <section class="mw-form mt-form">
    <div class="mw-kicker">独立转译</div>
    <h2>CST 转 MAGIC</h2>
    <p>使用工程文件中已保存的参数生成一份 MAGIC3D 输入。无需优化记录，不运行 CST。</p>
    <div class="mt-steps">
      <span class="current">1　选择工程</span><span>2　核对输入</span><span>3　按需仿真</span>
    </div>
    <div class="mt-drop" :class="{over}" @dragover.prevent="over=true" @dragleave="over=false" @drop.prevent.stop="drop">
      <FileBox :size="32" :stroke-width="1.5" />
      <h3>{{ project || file ? "已选择工程" : "拖入一个 .cst 工程文件" }}</h3>
      <div class="mw-row">
        <input v-if="!file" v-model="project" class="mw-input mw-grow" aria-label="待转译 CST 工程路径"
          placeholder="也可以粘贴本机 .cst 文件的完整路径" :disabled="busy" @keyup.enter="translate" />
        <div v-else class="mt-file mw-grow">{{ file.name }} · {{ bytes(file.size) }}</div>
        <button v-if="file || project" class="mw-btn" :disabled="busy" @click="load('')">清空</button>
        <button class="mw-btn" :disabled="busy" @click="browse"><FolderOpen :size="16" /> 浏览工程</button>
      </div>
      <p v-if="file">浏览器无法读取原路径。将保存一份本机快照，仅检查包内信息。如需同时核对展开目录，请用「浏览工程」。</p>
      <p v-else>按本机路径读取，不改动源文件。运行前请保持原工程可访问且内容不变。</p>
    </div>
    <label>记录名称（可选）
      <input class="mw-input" v-model.trim="name" maxlength="160" placeholder="默认使用工程文件名" :disabled="busy" />
    </label>
    <div class="mw-note">
      <strong>适配范围</strong>
      <p>目前支持已核验建模历史的 A8、CTX12 工程。结构或源设置无法识别时会给出原因，不会按文件名套用模板。</p>
      <p v-if="root" class="mw-path">归档位置　{{ root }}</p>
    </div>
    <div class="mw-note warning" role="alert" v-if="error">{{ error }}</div>
    <div class="mw-row mw-actions">
      <button class="mw-btn primary" :disabled="busy || (!path && !file)" @click="translate">
        <FileOutput :size="16" />{{ busy ? "正在转译并核对…" : "仅转译，检查输入" }}
      </button>
      <small>保存到「独立转译」，不会自动启动 MAGIC。</small>
    </div>
  </section>
</template>

<script setup>
import { computed, ref, shallowRef, watch } from "vue";
import axios from "axios";
import { FileBox, FileOutput, FolderOpen } from "lucide-vue-next";
import { base, bytes, explain, requestKey } from "../../utils/magicReview";
import { browseFile } from "../../utils/desktopBridge";

const props = defineProps({root:String, dropped:[String, Object]});
const emit = defineEmits(["open","busy"]);
const project = ref(""), file = shallowRef(null), name = ref(""), error = ref(""), busy = ref(false), over = ref(false);
const path = computed(() => project.value.trim().replace(/^"(.*)"$/, "$1"));
let batch;
watch([project,file,name], () => { batch = null; error.value = ""; }, {flush:"sync"});
function load(value) {
  if (busy.value) return;
  if (typeof value === "string") {
    project.value = value; file.value = null;
  } else {
    if (!value || !/\.cst$/i.test(value.name)) { error.value = "请拖入一个 .cst 工程文件"; return; }
    if (value.size > 512 * 1024 ** 2) { error.value = "文件超过 512 MiB，请使用浏览工程选择本机路径"; return; }
    file.value = value; project.value = "";
  }
  error.value = "";
}
watch(() => props.dropped, v => { if (v) load(v); }, {immediate:true});
function drop(event) {
  over.value = false;
  if (event.dataTransfer?.files.length !== 1) { error.value = "一次只能转译一个 CST 工程"; return; }
  load(event.dataTransfer.files[0]);
}
async function browse() {
  try {
    const {path} = await browseFile({title:"选择待转译的 CST 工程",extensions:["cst"]});
    if (path) load(path);
  } catch (e) { error.value = await explain(e); }
}
async function translate() {
  if (busy.value || (!path.value && !file.value)) return;
  if (!file.value && !/\.cst$/i.test(path.value)) { error.value = "请选择 .cst 工程文件"; return; }
  busy.value = true; emit("busy",true); error.value = ""; batch ||= requestKey();
  try {
    const {data} = file.value
      ? await axios.post(base + "/translations/file", file.value, {
          params:{filename:file.value.name, batch, name:name.value}, headers:{"Content-Type":"application/octet-stream"} })
      : await axios.post(base + "/translations", {path:path.value, batch, name:name.value});
    emit("open",data.id);
  } catch (e) { error.value = await explain(e); }
  finally { busy.value = false; emit("busy",false); }
}
</script>

<style scoped>
.mt-form { padding: 12px 6px; }
.mt-form h2 { margin: 4px 0 6px; }
.mt-steps { display: flex; flex-wrap: wrap; gap: 18px; margin: 22px 0 16px; color: var(--text-muted); font-size: 13px; }
.mt-steps .current { color: var(--accent-primary); font-weight: 600; }
.mt-drop { padding: 30px clamp(16px,4vw,52px); border-radius: 18px; text-align: center;
  border: 1px dashed var(--border-default); background: var(--surface-subtle); box-shadow: var(--tray-shadow); }
.mt-drop.over { background: var(--accent-primary-soft); border-color: var(--accent-primary); }
.mt-drop > svg { color: var(--accent-primary); pointer-events: none; }
.mt-drop h3 { margin: 6px 0 16px; }
.mt-drop p { margin-top: 14px; }
.mt-file { background: var(--surface-card); border-radius: 10px; overflow-wrap: anywhere; padding: 8px 12px; }
.mt-drop .mw-input, .mt-file { flex-basis: 240px; }
.mt-form .mw-note p { margin-top: 5px; }
</style>
