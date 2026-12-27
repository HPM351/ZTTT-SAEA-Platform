<template>
  <section class="mw-form">
    <div class="mw-kicker">MAGIC3D / 本机归档</div>
    <h2>导入已有结果</h2>
    <p>选择 .m3d 输入或它所在的目录，需有同名 .log，以及 ASCII .grd 或唯一输入对应的 Observe_Table.txt。场分布和粒子帧从同名 .fld 与 .par 中读取。</p>
    <label>输入文件或结果目录
      <div class="mw-row">
        <input class="mw-input mw-grow" v-model.trim="path" placeholder="粘贴本机绝对路径" aria-label="MAGIC 输入文件或结果目录"
          :disabled="busy" @input="preview = null" @keyup.enter="check" />
        <button class="mw-btn" :disabled="busy" @click="browse(false)"><FileText :size="16" /> 选文件</button>
        <button class="mw-btn" :disabled="busy" @click="browse(true)"><FolderOpen :size="16" /> 选目录</button>
        <button class="mw-btn" :disabled="busy || !path" @click="check"><ScanLine :size="16" /> 识别结果</button>
      </div>
    </label>
    <div v-if="preview" class="mw-preview-box">
      <div class="mw-row">
        <b class="mw-grow mw-path">{{ preview.deck }}</b><b>{{ bytes(preview.size) }}</b>
        <span class="mw-pill">{{ preview.log.complete ? "日志正常结束" : "仅归档已有观测" }}</span>
      </div>
      <div class="mw-row mw-caption">
        <span>{{ preview.files.length }} 个文件</span>
        <span>{{ fmt(preview.log.em_run_ns, 7) }} ns</span>
        <span>{{ num(preview.log.steps) }} 步</span>
      </div>
      <div class="mw-row mw-files"><span v-for="f in preview.files" :title="f.name" :key="f.name">{{ f.name.split(".").pop().toUpperCase() }}</span></div>
    </div>
    <label>数据集名称
      <input class="mw-input" :disabled="busy" v-model.trim="name" maxlength="160"
        :placeholder="preview?.deck?.replace(/\.m3d$/i, '') || '留空使用输入文件名'" />
    </label>
    <label class="mw-row mw-tick">
      <input type="checkbox" v-model="link" :disabled="busy || !tasks.length" /> 手动关联到已完成的 CST 设计点
    </label>
    <div v-if="link" class="mw-row">
      <label class="mw-grow">原任务
        <select class="mw-input" aria-label="关联的 CST 任务" :value="task" :disabled="busy"
          @change="index = ''; $emit('task', $event.target.value)">
          <option value="" disabled>选择任务</option>
          <option v-for="t in tasks" :key="t.id" :value="t.id">{{ t.name }}</option>
        </select>
      </label>
      <label>原设计点
        <select class="mw-input" aria-label="关联的设计点" v-model="index" :disabled="busy || !links.length">
          <option value="" disabled>{{ links.length ? "选择 CST 点" : "没有可关联的点" }}</option>
          <option v-for="p in links" :key="p.index" :value="p.index">CST #{{ p.no }} · {{ p.feasible ? '可行' : '未达约束' }}</option>
        </select>
      </label>
    </div>
    <div class="mw-note" :class="{ warning: link }">
      {{ link ? "将按复核点顺延编号，并标明「手动关联」。软件无法验证外部模型与原 CST 的结构和电参数一致。" :
        "默认单独保存为 MAGIC 数据集。导入会复制文件并建立索引，不运行输入文件，也不写入 BO 训练样本。" }}
    </div>
    <div v-if="error" role="alert" class="mw-note warning">{{ error }}</div>
    <div class="mw-row mw-actions">
      <button class="mw-btn primary" :disabled="busy || !preview || (link && (!task || !index))" @click="save">
        <Import :size="16" /> {{ busy ? "正在处理…" : "导入并查看" }}
      </button>
    </div>
    <small v-if="busy">大型文件需要一些时间完成复制、读取和索引，请勿移动原始文件。</small>
  </section>
</template>
<script setup>
import { computed, ref, watch } from "vue";
import { FileText, FolderOpen, Import, ScanLine } from "lucide-vue-next";
import { useMessage } from "naive-ui";
import axios from "axios";
import { browseDirectory, browseFile } from "../../utils/desktopBridge";
import { base, bytes, explain, fmt, num } from "../../utils/magicReview";
const props = defineProps({ tasks: Array, task: String, options: Object });
const emit = defineEmits(["task", "open", "busy"]);
const path = ref(""), name = ref(""), index = ref(""), preview = ref(null);
const link = ref(false), busy = ref(false), error = ref("");
const message = useMessage();
watch(() => props.task, () => { index.value = ""; });
const links = computed(() => props.options?.task_id === props.task ? props.options.candidates.filter(p => p.manual_link) : []);
async function browse(dir) {
  try {
    const r = dir ? await browseDirectory({ title: "选择 MAGIC 结果目录" }) : await browseFile({ title: "选择 MAGIC 输入", extensions: ["m3d"] });
    if (r.path) { path.value = r.path; await check(); }
  } catch (e) { error.value = await explain(e); }
}
async function check() {
  if (busy.value || !path.value) return;
  preview.value = null; error.value = ""; busy.value = true;
  try {
    path.value = path.value.replace(/^"(.+)"$/, "$1");
    preview.value = (await axios.post(base + "/preview", { path: path.value })).data;
  } catch (e) { error.value = await explain(e); }
  finally { busy.value = false; }
}
async function save() {
  if (!preview.value || busy.value) return;
  busy.value = true; emit("busy", true); error.value = "";
  try {
    const body = { path: preview.value.path, name: name.value || null, preview_id: preview.value.preview_id };
    if (link.value) {
      if (!links.value.some(p => p.index === index.value)) throw Error("请重新选择可关联的 CST 实测点");
      Object.assign(body, { task_id: props.task, index: index.value, view_id: props.options.view_id });
    }
    const { data } = await axios.post(base + "/import", body);
    message.success(data.duplicate ? "已找到相同结果，打开原记录" : "已建立 MAGIC 数据集");
    emit("open", data.id);
  } catch (e) { error.value = await explain(e); }
  finally { busy.value = false; emit("busy", false); }
}
</script>
<style scoped>
.mw-preview-box { margin: 14px 0; padding: 16px; border-radius: 12px; background: var(--surface-subtle); }
.mw-files span { font: 12px var(--font-mono); background: var(--surface-card); color: var(--text-secondary); padding: 3px 8px; border-radius: 5px; }
.mw-tick { cursor: pointer; }
.mw-tick input { accent-color: var(--accent-primary-solid); width: 16px; height: 16px; }
</style>
