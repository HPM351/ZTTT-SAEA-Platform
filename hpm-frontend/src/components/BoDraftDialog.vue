<template>
  <n-modal v-model:show="visible" preset="card" title="导入混合 BO 配置单"
    style="width:min(810px,94vw);max-height:90vh" :content-style="{ overflow:'auto' }" :mask-closable="false">
    <div class="draft">
      <p>可导入工作台导出的整单 JSON 或外部 Agent 的配置。核验只读，新值先填入页面，保存和启动需要单独操作。</p>
      <div class="file-row">
        <input ref="file" type="file" accept=".json,application/json" aria-label="选择配置文件" @change="readFile">
        <n-button size="small" :disabled="reading" @click="file.click()">选择 JSON 文件</n-button>
        <span>{{ name || '也可直接粘贴' }}</span>
      </div>
      <n-input v-model:value="raw" type="textarea" :rows="candidate ? 3 : 7"
        placeholder="粘贴完整配置或 MCP 返回的含 config 对象的 JSON" @update:value="edited" />
      <n-alert v-if="error" type="error" :bordered="false">{{ error }}</n-alert>
      <template v-if="candidate">
        <n-alert v-if="report?.warnings?.length || report?.status === 'review'" type="warning" :bordered="false">
          <b v-if="report.needs_baseline_check">待首次仿真验证　</b>
          {{ report.warnings?.join(' · ') || '部分结果尚未核验，请确认。' }}
        </n-alert>
        <div class="plan">
          <b>预计最多 {{ report.budget.upper_bound }} 次</b>
          <span>开局 {{ report.budget.opening }} · 逐点 {{ report.budget.search }} · {{ report.budget.magic ? 'MAGIC 复核 1' : '末尾复算 ' + report.budget.confirmation }} · 复验 {{ report.budget.verify_used ?? report.budget.verify_requested }}</span>
          <span v-if="['ok','empty'].includes(report.history?.status)">可复用 {{ report.history.usable }} 点</span>
          <span v-else-if="report.history?.status === 'disabled'">历史复用已关闭</span>
        </div>
        <table>
          <thead><tr><th>核对项</th><th>当前页面</th><th>导入后</th></tr></thead>
          <tbody><tr v-for="(r,i) in differences" :key="i">
            <td>{{ r.label }}</td>
            <td v-for="k in ['before','after']" :key="k" :class="{diff:r.changed && k==='after'}">
              <details v-if="r[k].length>135"><summary>{{ r[k].slice(0,54) }}…</summary>{{ r[k] }}</details>
              <template v-else>{{ r[k] }}</template>
            </td>
          </tr></tbody>
        </table>
        <n-checkbox v-if="needsAck" v-model:checked="ack">已了解待核对事项{{ candidate.algo.bo.llmAssist?.enabled ? '和内置模型调用费用' : '' }}</n-checkbox>
      </template>
    </div>
    <template #footer>
      <div class="actions">
        <n-button @click="visible=false">取消</n-button>
        <n-button :disabled="!raw.trim() || busy || reading" :loading="loading" :type="candidate?'default':'primary'" @click="inspect">核验并比较</n-button>
        <n-button v-if="candidate" type="primary" :disabled="busy || loading || (needsAck && !ack)" @click="apply">填入页面</n-button>
      </div>
    </template>
  </n-modal>
</template>
<script setup>
import {ref,computed,shallowRef,watch} from "vue";
import axios from "axios";
import {compareDraft, parseBoDraft} from "../utils/boDraft";
const props=defineProps({config:Object, busy:Boolean, decode:Function, errorText:Function});
const emit=defineEmits(["apply"]);
const visible=ref(false),file=ref(null),raw=ref(""),name=ref(""),error=ref("");
const loading=ref(false),reading=ref(false),ack=ref(false);
const candidate=shallowRef(null),report=shallowRef(null),differences=shallowRef([]);
const needsAck=computed(()=>report.value?.status==="review" || report.value?.warnings?.length || candidate.value?.algo.bo.llmAssist?.enabled);
let seq=0, snapshot="";
function reset(){
  ++seq;
  candidate.value=report.value=null;
  error.value="";
  loading.value=reading.value=ack.value=false;
}
function edited(){reset();name.value=""}
function open(){
  edited();
  raw.value="";
  visible.value=true;
}
watch(visible,v=>{if(!v)reset()});
async function readFile(event) {
  const source=event.target.files?.[0];
  event.target.value="";
  if (!source) return;
  reset();
  raw.value="";
  name.value=source.name;
  const n=seq;
  if (source.size>2*1024*1024) {error.value="请选择不超过 2 MB 的配置单。";return}
  reading.value=true;
  try {
    const value=await source.text();
    if(n===seq) raw.value=value;
  } catch {
    if(n===seq) error.value="配置文件读取失败。";
  } finally { if(n===seq)reading.value=false; }
}
async function inspect(){
  reset();
  const n=seq;
  loading.value=true;
  snapshot=JSON.stringify(props.config);
  try{
    const source=parseBoDraft(raw.value);
    const {editor,payload}=props.decode(source);
    const {data}=await axios.post("/api/bo/preview",{config:payload,maxCalls:payload.algo.bo.maxCalls??null,sampleResult:true});
    if(n!==seq)return;
    if(!["ok","review"].includes(data.status) || !data.budget || data.errors?.length)
      throw new Error(data.errors?.join(" · ") || "未通过核验，请检查配置。");
    if (data.project?.revision!==source.projectRevision) throw new Error("工程已更换，须重新生成本工程的配置。");
    if (payload.algo.bo.maxCalls!=null) editor.algo.nGen=data.budget.search;
    differences.value=compareDraft(props.config,editor);
    report.value=data;
    candidate.value=editor;
  }catch(e){
    if(n===seq)error.value=props.errorText(e,e.message || "读取失败");
  }finally{if(n===seq)loading.value=false}
}
function apply(){
  if (!candidate.value || props.busy || (needsAck.value && !ack.value))return;
  if(JSON.stringify(props.config)!==snapshot){reset();error.value="页面已更新，请重新核验和比较。";return}
  emit("apply",candidate.value);
  visible.value=false;
}
defineExpose({open});
</script>
<style scoped>
.draft{display:grid;gap:14px;min-width:0}
p{margin:0;color:var(--text-secondary);line-height:1.7}
.file-row,.actions,.plan{display:flex;align-items:center;flex-wrap:wrap;gap:10px}
.file-row input{display:none}
.file-row span{overflow-wrap:anywhere}
.actions{justify-content:flex-end}
.plan{background:var(--accent-primary-soft);color:var(--text-primary);padding:12px;border-radius:10px}
table{width:100%;table-layout:fixed;border-collapse:collapse;font-size:13px}
th,td{text-align:left;vertical-align:top;padding:8px;overflow-wrap:anywhere;border-bottom:1px solid var(--border-default)}
th:first-child{width:23%}
th{color:var(--text-secondary)}
.diff{color:var(--accent-primary)}
summary{cursor:pointer}
</style>
