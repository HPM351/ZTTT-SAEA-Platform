<template>
  <div class="agent-access">
    <div class="scope">
      <n-checkbox v-model:checked="history" :disabled="busy" :aria-disabled="busy">允许只读查询同工程的历史记录</n-checkbox>
      <p>接入后，客户端可按路径读取本机任一 CST 工程的参数和结果信息。{{ history ? '还可查询当前数据库中该工程最新的已提交记录。' : '不会通过 MCP 查询历史数据库。' }}请只接入可信客户端，使用云端 Agent 前确认信息可共享。</p>
      <n-checkbox v-model:checked="allowImport" :disabled="busy || !history" :aria-disabled="busy || !history">允许经逐次确认后导入 CST 数据集</n-checkbox>
      <p v-if="!history">如需让 Agent 申请导入，请先开启历史查询。关闭时仍可预览工程中已有的 CST 结果。</p>
      <p v-else-if="allowImport">Agent 可在预览后申请导入。请逐次在本机弹窗中核对工程、目标数据库和数据集。确认后才会写入。</p>
      <p v-else>默认只预览已有的 CST 结果，不写数据库。已接入的客户端需要更新配置才能获得导入权限。</p>
      <p v-if="history && databasePath">新接入包绑定当前生效库 <code>{{databasePath}}</code>。切换数据库后，请在客户端更新配置并重载 MCP。</p>
      <p v-if="changed">工作区或权限调整只对新配置生效。{{kit ? '请让 Agent 更新客户端配置并重载 MCP 服务。' : '请重新生成接入提示词，并更新客户端配置。'}}</p>
    </div>

    <section class="guide" aria-label="使用提示词接入">
      <div class="step">
        <span class="number">1</span>
        <div class="stack">
          <strong>把接入提示词发给本机 Agent</strong>
          <p>一键生成本机配置和提示词。将提示词粘贴到 Codex 或 ZCode 对话中，授权 Agent 读写客户端配置，以便导入 MCP 工具和配套的 BO 策略 Skill。</p>
          <div class="line">
            <n-button type="primary" :loading="action==='install'" :disabled="busy" @click="run('install')">生成并复制 Agent 接入提示词</n-button>
            <n-button :loading="action==='probe'" :disabled="busy" @click="run('probe')">测试连接</n-button>
          </div>
          <p v-if="action==='install'" role="status">正在检测本机 MCP 服务并准备提示词…</p>
          <p v-else-if="copiedInstall" class="success" role="status">接入提示词已复制。请发给本机 Agent，按客户端提示确认权限。</p>
        </div>
      </div>
      <div class="step">
        <span class="number">2</span>
        <div class="stack">
          <strong>导入后开启新对话</strong>
          <p>按需重载客户端，让 Agent 调用 check_connection 核对版本和权限。这里的「测试连接」只检测本机服务，无法确认客户端是否已接入。</p>
          <div class="line">
            <n-button size="small" :disabled="busy" @click="copy(trialPrompt,'试用指令')">复制试用指令</n-button>
            <p>接入成功后使用，按提示提供工程路径和目标。</p>
          </div>
        </div>
      </div>
    </section>

    <n-alert v-if="error" type="error" :bordered="false" role="alert">{{error}}</n-alert>
    <div v-if="manualCopy" class="stack" role="status">
      <strong>未能自动复制，请手动复制{{manualCopy.label}}</strong>
      <textarea ref="copyField" readonly rows="7" :aria-label="manualCopy.label" :value="manualCopy.text" @focus="$event.target.select()"></textarea>
      <p>点击文本框，按 Ctrl+A 全选，再按 Ctrl+C 复制。</p>
    </div>

    <div v-if="result" class="stack" aria-live="polite">
      <div class="line">
        <n-tag type="success" size="small" :bordered="false">本机 MCP 连接正常</n-tag>
        <span>{{result.tools}} 个工具 · {{result.history ? '可只读查询同工程历史' : '历史查询已关闭'}} · {{result.dataset_import_enabled ? '导入需逐次确认' : '数据集仅预览'}}</span>
      </div>
      <p v-if="result.skill_version">本机服务 · {{ result.service_mode === 'source' ? '源码版' : '软件' }} {{result.app_version || '未知'}} · 接口 {{result.api_version}} · Skill {{result.skill_version}}（{{result.skill_sha256?.slice(0,12)}}）</p>
      <p v-for="item in result.warnings" :key="item" class="warn">{{item}}</p>
      <template v-if="kit">
        <div class="line">
          <span class="path">{{kit.directory}}</span>
          <n-button size="small" @click="open">打开接入目录</n-button>
        </div>
        <p>可让 Agent 保存草稿，新对话中给出原工程路径即可查找、比较和接着修改。草稿保存在本机 exports 下的专用目录。重新生成接入配置后，导出目录可能不同。</p>
        <p>核验后可在接入目录的 exports 子目录生成 JSON 和方案说明。到「联合优化 → 导入 JSON」核对并填入。更换数据库路径后，请重新生成接入配置并更新客户端。</p>
      </template>
    </div>

    <details class="manual">
      <summary>手动接入 Codex、ZCode 或其他客户端</summary>
      <div class="stack">
        <p>如果 Agent 无法修改本机配置，请自行添加服务。已有 hpm-bo-draft 时只更新这一项，保留其他设置。</p>
        <div class="line">
          <n-button secondary :loading="action==='generate'" :disabled="busy" @click="run('generate')">生成接入配置</n-button>
          <n-button secondary :loading="action==='skill'" :disabled="busy" @click="skill">导出 Skill</n-button>
        </div>
        <p><b>Codex</b>　将 codex.toml 中的服务段合并到用户目录下的 .codex/config.toml。</p>
        <p><b>ZCode</b>　打开「设置 → MCP 服务器」，在 JSON 页签粘贴 mcp.json 全文，保存、信任并启用。</p>
        <div v-if="kit" class="line">
          <n-button size="small" :disabled="busy" @click="copy(kit.codex,'Codex 配置')">复制 Codex 配置</n-button>
          <n-button size="small" :disabled="busy" @click="copy(kit.mcp,'ZCode / MCP JSON')">复制 ZCode / MCP JSON</n-button>
        </div>
        <p><b>配套 Skill</b>　加载接入目录中的整个 hpm-bo-optimization 文件夹。如果本地资料过期或无法读取，让 Agent 通过 get_guide 获取当前流程。旧服务可读取 bo_guide。完成后开启新对话验证。</p>
      </div>
    </details>
  </div>
</template>

<script setup>
import axios from 'axios';
import { computed, nextTick, ref, watch } from 'vue';
import { useMessage } from 'naive-ui';

const api='/api/settings/bo-agent';
const trialPrompt='请用 hpm-bo-optimization 帮我拟定混合 BO 配置。先用 check_connection 核对版本和权限，本地资料过期或不可读时用 get_guide 查询当前流程。如果我还没提供本机 .cst 文件的完整路径，请先向我询问。用 inspect_project 读取指定工程，有同工程参考 JSON 时一并核对。分析变量后集中确认缺失条件，包括起振时间、范围、目标和预算。核对已有读数，区分基准与扫描，按需试算历史复用，参考适用案例解释策略。需要导入 CST 结果时先用 preview_cst_dataset 预览，报告可导入和跳过的点数。经我明确同意且接入配置允许时才申请导入，由我在本机弹窗中确认。核验后导出完整 JSON 和优化方案说明到 exports，不启动求解。';
const props=defineProps({databasePath:String,dataDir:String,workspaceRevision:Number});
let scopeVersion=0;
const message=useMessage();
const history=ref(true),allowImport=ref(false),changed=ref(false);
const result=ref(null),kit=ref(null),error=ref(''),action=ref('');
const manualCopy=ref(null),copyField=ref(null),copiedInstall=ref(false);
const copying=ref(false);
const busy=computed(()=>!!action.value || copying.value);

watch([history,allowImport,()=>props.databasePath,()=>props.dataDir,()=>props.workspaceRevision],(_next,old)=>{
  scopeVersion++;
  if(!history.value) allowImport.value=false;
  if(old[2] || kit.value || old[0]!==history.value || old[1]!==allowImport.value) changed.value=true;
  result.value=kit.value=manualCopy.value=null;
  copiedInstall.value=false;
  error.value='';
},{flush:"sync"});

async function run(op) {
  if(busy.value) return;
  const version=scopeVersion;
  action.value=op;
  error.value='';
  manualCopy.value=null;
  copiedInstall.value=false;
  try {
    const install=op==='install';
    if(!install || !kit.value?.install_prompt) {
      const permissions={history:history.value};
      if(history.value && allowImport.value) permissions.allow_dataset_import=true;
      const {data}=await axios.post(api+'/'+(install ? 'generate' : op),permissions);
      if(version!==scopeVersion) return;
      if(data.history_db_path && props.databasePath && data.history_db_path!==props.databasePath) {
        throw new Error("生效数据库已变化，请刷新设置后重新生成。");
      }
      if((data.dataset_import_enabled ?? false) !== !!permissions.allow_dataset_import) {
        throw new Error('数据集导入权限与所选设置不一致，请刷新页面并检查软件版本。');
      }
      result.value=data;
      if(op!=='probe') kit.value=data;
    }
    if(install) {
      const prompt=kit.value?.install_prompt;
      if(typeof prompt!=='string' || !prompt.trim()) {
        error.value='未生成接入提示词。请检查软件版本，或展开下方的手动接入说明。';
        return;
      }
      copiedInstall.value=await copy(prompt,'Agent 接入提示词');
    }
  } catch(e){
    if(version!==scopeVersion) return;
    error.value=e.response?.data?.detail || e.message;
    result.value=kit.value=null;
  } finally {
    action.value='';
  }
}
async function copy(text,label) {
  if(copying.value || !text) return false;
  const version=scopeVersion;
  copying.value=true;
  manualCopy.value=null;
  copiedInstall.value=false;
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    if(version!==scopeVersion) return false;
    manualCopy.value={text,label};
    await nextTick();
    copyField.value?.focus();
    copyField.value?.select();
    if(copyField.value) copyField.value.scrollTop=0;
    return false;
  } finally {
    copying.value=false;
  }
  if(version!==scopeVersion) return false;
  if(action.value!=='install') message.success(label+'已复制');
  return true;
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
.agent-access,.stack,.scope,.guide{display:grid;min-width:0;grid-template-columns:minmax(0,1fr);gap:9px}
.agent-access{gap:16px;color:var(--text-primary);font-size:var(--fs-label);overflow-wrap:anywhere}
.line{display:flex;gap:10px;align-items:center;min-width:0;flex-wrap:wrap}
.guide{padding:16px;border-radius:var(--radius-control);background:var(--surface-subtle);gap:18px}
.step{display:grid;grid-template-columns:auto minmax(0,1fr);gap:10px}
.number{display:grid;place-items:center;width:22px;height:22px;border-radius:50%;background:var(--accent-primary-soft);color:var(--accent-primary);font-weight:600}
.path{flex:1;min-width:min(240px,100%);user-select:text;font:var(--fs-caption)/1.6 var(--font-mono)}
.manual{border-top:1px solid var(--border-default);padding-top:12px}
summary{cursor:pointer;font-weight:500}
.manual .stack{margin-top:12px}
p{margin:0;color:var(--text-secondary);font-size:var(--fs-caption);line-height:1.65}
b{color:var(--text-primary)}
.warn{color:var(--warning-color,var(--text-secondary))}
.success{color:var(--accent-success)}
textarea{width:100%;min-width:0;box-sizing:border-box;resize:vertical;user-select:text;color:inherit;background:var(--surface-subtle);border:1px solid var(--border-default);border-radius:var(--radius-control);padding:12px;font:var(--fs-caption)/1.6 var(--font-mono)}
textarea:focus-visible,summary:focus-visible{outline:2px solid var(--accent-primary);outline-offset:2px}
@media(max-width:580px){
  .guide{padding:12px}
  .step{grid-template-columns:minmax(0,1fr);gap:6px}
  .number{display:none}
  .line :deep(.n-button){max-width:100%;height:auto;min-height:32px;white-space:normal}
  .line :deep(.n-button__content){white-space:normal;line-height:1.5;padding-block:5px}
}
</style>
