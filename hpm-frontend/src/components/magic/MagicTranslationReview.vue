<template>
  <section class="mt-review">
    <div v-if="loading" class="mw-note">正在读取归档输入与核对单…</div>
    <div v-else-if="error" class="mw-note warning" role="alert">
      {{ error }} <button class="mw-btn" @click="read">重新检查</button>
    </div>
    <template v-else-if="preview">
      <div class="mw-facts">
        <div><small>工程类型</small><strong>{{ familyName(preview.family) }}</strong></div>
        <div><small>目标电压</small><strong>{{ fmt(preview.voltage / 1000,7) }} kV</strong></div>
        <div><small>轴向静磁场</small><strong>{{ fmt(preview.field,7) }} T</strong></div>
        <div><small>仿真时长</small><strong>{{ fmt(preview.duration,7) }} ns</strong></div>
      </div>
      <div class="mw-path mt-source">{{ run.uploaded ? "归档快照" : "源工程" }}　{{ run.source_path }}</div>
      <div class="mw-path mt-source">输入文件　{{ run.archive }}{{ run.archive.includes("\\") ? "\\" : "/" }}{{ run.deck }}</div>
      <div class="mw-tabs" aria-label="转译核对内容">
        <button v-for="t in tabs" :key="t.id" @click="tab=t.id" :class="{on:t.id===tab}" :aria-pressed="tab===t.id">{{ t.label }}</button>
      </div>
      <MagicInputReview v-if="tab==='check'" :review="preview" hide-sections />
      <iframe v-else-if="tab==='sections'" title="转译后的几何截面" sandbox="allow-scripts" :srcdoc="preview.sections" />
      <div v-else-if="tab==='params'" class="mw-table-scroll mt-content">
        <table class="mw-table">
          <thead><tr><th scope="col">参数名</th><th scope="col">原始表达式</th><th scope="col">工程值</th><th scope="col">转译引用</th></tr></thead>
          <tbody><tr v-for="v in preview.parameters" :key="v.name">
            <td>{{ v.name }}</td><td>{{ v.expression }}</td><td>{{ v.value }}</td><td>{{ v.used_in_conversion ? "已引用" : "未直接引用" }}</td>
          </tr></tbody>
        </table>
      </div>
      <div v-else>
        <div class="mw-row">
          <small class="mw-grow mw-path">verify.m3d · SHA-256　{{ preview.digest }}</small>
          <button class="mw-btn" @click="$emit('export')"><FileDown :size="15" /> 导出 M3D</button>
        </div>
        <pre class="mt-content">{{ preview.deck }}</pre>
      </div>
      <div v-if="run.status==='ready'" class="mt-confirm">
        <div class="mw-row">
          <b class="mw-grow">是否在本机运行这份输入？</b>
          <button class="mw-btn" :disabled="busy" @click="$emit('settings')"><Settings :size="15"/> 求解与归档设置</button>
        </div>
        <p v-if="solver?.available" class="mw-path">求解器　{{ solver.path }}</p>
        <p v-else class="mw-note warning">{{ solver?.message || "请先选择本机 MAGIC3D 求解器" }}。仍可检查并导出输入。</p>
        <p>本次只运行一个 MAGIC 进程，结果保存在当前记录中。静态核对通过不代表物理等价。关闭后可从「独立转译」继续。</p>
        <div class="mw-row mt-run">
          <label class="mw-row mw-grow"><input type="checkbox" v-model="confirmed"
            :disabled="busy || !solver?.available || !run.inputs_current" />我已检查这份输入，确认运行一次仿真</label>
          <button class="mw-btn primary" :disabled="busy || !confirmed || !solver?.available || !run.inputs_current" @click="start">
            <Play :size="16"/>{{ busy ? "正在核对并提交…" : "运行一次 MAGIC" }}
          </button>
        </div>
        <p v-if="failure" class="mw-note warning" role="alert">{{ failure }}</p>
      </div>
    </template>
  </section>
</template>
<script setup>
import { ref, shallowRef, watch } from "vue";
import axios from "axios";
import { FileDown, Play, Settings } from "lucide-vue-next";
import { base, explain, familyName, fmt } from "../../utils/magicReview";
import MagicInputReview from "./MagicInputReview.vue";

const props = defineProps({run:Object,solver:Object});
const emit = defineEmits(["busy","submitted","settings","export"]);
const tabs = [{id:"check",label:"输入核对"}, {id:"sections",label:"几何截面"},
              {id:"params",label:"工程参数"}, {id:"deck",label:"M3D 原文"}];
const tab = ref("check"), preview = shallowRef(null), loading = ref(false), error = ref("");
const busy = ref(false), confirmed = ref(false), failure = ref("");
let version = 0;
async function read() {
  const current = ++version;
  preview.value = null; confirmed.value = false; loading.value = true; error.value = "";
  try {
    const {data} = await axios.get(base + "/runs/" + props.run.id + "/translation");
    if (current === version) preview.value = data;
  } catch (e) { if (current === version) error.value = await explain(e); }
  finally { if (current === version) loading.value = false; }
}
watch(() => props.run.id, read, {immediate:true});
watch(() => props.solver?.path, () => { confirmed.value = false; });
async function start() {
  if (!confirmed.value || busy.value || props.run.status !== "ready" || !preview.value?.receipt) return;
  busy.value = true; emit("busy",true); failure.value = "";
  try {
    await axios.post(base + "/runs/" + props.run.id + "/start", {receipt:preview.value.receipt, confirmed:true});
    emit("submitted");
  } catch (e) { failure.value = await explain(e); }
  finally { busy.value = false; confirmed.value = false; emit("busy",false); }
}
</script>
<style scoped>
.mt-review { margin-top: 14px; }
.mt-source { margin: 5px 0; color: var(--text-secondary); font-size: 13px; }
.mt-review iframe { display: block; width: 100%; height: min(710px,68vh); border-radius: 12px;
  border: 1px solid var(--border-default); background: white; }
.mt-content { overflow: auto; max-height: 46vh; }
.mt-content th { position: sticky; top: 0; }
pre.mt-content { background: var(--surface-subtle); border-radius: 12px; box-shadow: var(--tray-shadow); padding: 16px;
  font: 12px/1.7 var(--font-mono); user-select: text; }
.mt-confirm { margin-top: 20px; border: 1px solid var(--border-default); border-radius: 14px; padding: 16px; }
.mt-confirm p { margin-top: 6px; }
.mt-run { margin-top: 12px; }
.mt-run input { width: 17px; height: 17px; accent-color: var(--accent-primary-solid); }
.mt-run label { cursor: pointer; }
</style>
