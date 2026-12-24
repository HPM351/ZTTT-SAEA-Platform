<template>
  <div class="agent-access">
    <div class="scope">
      <p>接入后，客户端可按路径读取本机任一 CST 工程的参数和结果信息。请只接入可信客户端，使用云端 Agent 前确认信息可共享。</p>
      <n-checkbox v-model:checked="history" :disabled="busy">允许只读查询同工程的历史记录</n-checkbox>
      <p>开启后，Agent 可随时查询接入时所选数据库中该工程最新的已提交记录。更换数据库路径或调整此权限后，请重新生成并更新客户端配置。</p>
    </div>
    <div class="line wrap">
      <n-button type="primary" :loading="action==='generate'" :disabled="busy" @click="run('generate')">生成接入配置</n-button>
      <n-button :loading="action==='probe'" :disabled="busy" @click="run('probe')">测试连接</n-button>
      <n-button secondary :loading="action==='skill'" :disabled="busy" @click="skill">导出 Skill</n-button>
    </div>
    <n-alert v-if="error" type="error" :bordered="false" role="alert">{{error}}</n-alert>
    <div v-if="result" class="result" aria-live="polite">
      <div class="line wrap">
        <n-tag type="success" size="small" :bordered="false">MCP 连接正常</n-tag>
        <span>{{result.tools}} 个工具 · {{result.history ? '可只读查询同工程历史' : '历史查询已关闭'}}</span>
      </div>
      <p v-for="item in result.warnings" :key="item" class="warn">{{item}}</p>
      <template v-if="kit">
        <div class="line wrap">
          <span class="path">{{kit.directory}}</span>
          <n-button size="small" @click="open">打开接入目录</n-button>
        </div>
        <p>将对应配置添加到客户端，加载接入目录中的 hpm-bo-optimization 技能，再开新会话。若客户端不支持 Skill，可让 Agent 读取 bo_guide。</p>
        <div class="line wrap">
          <n-button size="small" @click="copy(kit.codex)">复制 Codex 配置</n-button>
          <n-button size="small" @click="copy(kit.mcp)">复制 ZCode / MCP JSON</n-button>
          <n-button size="small" @click="copy(prompt)">复制试用指令</n-button>
        </div>
        <p>通过核验的配置文件可由 Agent 写入 exports 子目录。在联合优化页选择「导入 JSON」查看差异。</p>
      </template>
    </div>
  </div>
</template>
<script setup>
import axios from 'axios';
import { computed, ref, watch } from 'vue';
import { useMessage } from 'naive-ui';

const api='/api/settings/bo-agent';
const prompt='请用 hpm-bo-optimization 或 bo_guide 帮我拟定混合 BO 配置。如果我还没提供本机 .cst 文件的完整路径，请先向我询问。用 inspect_project 读取指定工程，有同工程参考 JSON 时一并核对。确认变量、目标和预算，参考适用案例解释策略。缺少的信息请向我确认。核验后导出完整 JSON 到 exports，不启动求解。';
const message=useMessage();
const history=ref(true);
const result=ref(null),kit=ref(null),error=ref(''),action=ref('');
const busy=computed(()=>!!action.value);
watch(history,()=>{result.value=kit.value=null;error.value='';});

async function run(op) {
  action.value=op;error.value='';
  try {
    const {data}=await axios.post(api+'/'+op,{history:history.value});
    result.value=data;
    if(op==='generate') kit.value=data;
  } catch(e){error.value=e.response?.data?.detail || e.message; result.value=null;}
  finally{action.value='';}
}
async function copy(text) {
  try {await navigator.clipboard.writeText(text);message.success('已复制');}
  catch {message.warning('剪贴板不可用，请打开接入目录查看配置。');}
}
async function open() {
  try {await axios.post(api+'/open/'+kit.value.id);}
  catch(e){message.warning(e.response?.data?.detail || e.message);}
}
async function skill() {
  action.value='skill';error.value='';
  try {
    const {data}=await axios.post(api+'/skill',{}, {responseType:'blob'});
    const file=document.createElement('a');
    file.href=URL.createObjectURL(data);
    file.download='hpm-bo-optimization.zip';
    file.click();
    setTimeout(()=>URL.revokeObjectURL(file.href),4000);
  } catch(e) {
    error.value='Skill 导出失败，请检查接入组件。';
    try {error.value=JSON.parse(await e.response.data.text()).detail || error.value;}catch{/* 非 JSON 错误 */}
  } finally{action.value='';}
}
</script>
<style scoped>
.agent-access,.result,.scope{display:grid;min-width:0;gap:9px}
.agent-access{gap:16px;color:var(--text-primary);font-size:var(--fs-label)}
.line{display:flex;gap:10px;align-items:center;min-width:0}
.wrap{flex-wrap:wrap}
.result{padding:16px;border-radius:var(--radius-control);background:var(--surface-subtle);gap:13px}
.path{flex:1;overflow-wrap:anywhere;min-width:min(240px,100%);user-select:text}
p{margin:0;color:var(--text-secondary);font-size:var(--fs-caption);line-height:1.65;overflow-wrap:anywhere}
.warn{color:var(--warning-color,var(--text-secondary))}
</style>
