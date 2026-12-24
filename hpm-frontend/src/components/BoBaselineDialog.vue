<template>
  <n-modal v-model:show="visible" preset="card" title="基准已保存，请核对结果路径"
    :mask-closable="false" :closable="!busy" :close-on-esc="!busy"
    style="width:min(680px,94vw);max-height:86vh" :content-style="{overflow:'auto'}">
    <div class="review">
      <n-alert type="warning" :bordered="false">{{review.message}}</n-alert>
      <span>任务已暂停。重读已保存的基准不额外计次，所有目标均能读取后才继续剩余仿真。</span>
      <label v-for="row in targets" :key="row.name">
        <strong>{{row.name}}</strong>
        <small>{{row.reason}}</small>
        <n-select v-if="options.length" v-model:value="row.value" :options="options" filterable tag
          :disabled="busy" placeholder="选择或输入正确的结果路径" />
        <n-input v-else v-model:value="row.value" :disabled="busy" placeholder="填写完整结果路径" />
        <small v-if="row.path!==row.value">原路径　{{row.path}}</small>
      </label>
      <n-alert v-if="issue" type="error" :bordered="false">{{issue}}</n-alert>
    </div>
    <template #footer>
      <div class="actions">
        <n-button :disabled="busy" @click="visible=false">保留断点</n-button>
        <n-button type="primary" :disabled="targets.some(t=>!t.value?.trim())" :loading="busy" @click="submit">
          重读基准并继续
        </n-button>
      </div>
    </template>
  </n-modal>
</template>
<script setup>
import {ref,computed} from "vue";
const props=defineProps({busy:Boolean});
const emit=defineEmits(["submit"]);
const visible=ref(false),review=ref({}),targets=ref([]),taskId=ref(""),issue=ref("");
const options=computed(()=>(review.value.paths || []).map(v=>({label:v,value:v})));
function open(id,data) {
  taskId.value=id;
  review.value=data;
  targets.value=data.targets.map(t=>({...t,value:t.path || ""}));
  issue.value="";
  visible.value=true;
}
function submit() {
  if(props.busy)return;
  issue.value="";
  const paths=Object.fromEntries(targets.value.filter(t=>t.value.trim()!==t.path).map(t=>[t.name,t.value.trim()]));
  emit("submit",taskId.value,paths);
}
defineExpose({open,close:()=>visible.value=false,fail:msg=>issue.value=msg});
</script>
<style scoped>
.review,label{display:grid;gap:9px;overflow-wrap:anywhere;min-width:0}
.review{gap:16px;color:var(--text-primary)}
small{color:var(--text-secondary);font-size:13px;line-height:1.5}
.actions{display:flex;justify-content:flex-end;gap:10px;flex-wrap:wrap}
</style>
