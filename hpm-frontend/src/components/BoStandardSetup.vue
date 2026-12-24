<template>
  <div class="standard-bo">
    <section>
      <h3>目标与预算</h3>
      <div class="fields">
        <n-form-item label="优先优化">
          <n-select v-model:value="bo.objective" clearable :options="objectives" :placeholder="autoLabel" />
        </n-form-item>
        <n-form-item v-if="frequencies.length > 1 || bo.frequencyMetric" label="进带与锁频使用">
          <n-select v-model:value="bo.frequencyMetric" clearable :options="frequencies" />
        </n-form-item>
        <n-form-item label="总仿真次数上限">
          <n-input-number :value="bo.maxCalls ?? null" :placeholder="'按各阶段合计 · ' + plan.expected + ' 次'"
            :input-props="{ 'aria-label': '总仿真次数上限' }"
            clearable :min="1" :precision="0" @update:value="plan.setCap" />
        </n-form-item>
        <n-form-item label="开局铺开点数">
          <n-input-number v-model:value="bo.hybridRandom" :min="1" :precision="0" />
        </n-form-item>
        <n-form-item label="逐点搜索次数">
          <n-input-number :value="bo.maxCalls == null ? algo.nGen : plan.budget.search"
            :disabled="bo.maxCalls != null" :min="1" :precision="0" @update:value="v => algo.nGen = v" />
        </n-form-item>
        <n-form-item label="末尾复算次数">
          <n-input-number v-model:value="bo.confirmationCount" :min="0" :max="3" :precision="0" placeholder="默认 3 次" clearable />
        </n-form-item>
        <n-form-item v-if="bo.reuse.enabled" label="历史复验次数">
          <n-input-number v-model:value="bo.reuse.verify" :min="0" :max="12" :precision="0" placeholder="默认 0 次" />
        </n-form-item>
      </div>
      <p>总仿真次数包含开局、搜索、历史复验和末尾复算。填写上限后，剩余次数自动分给逐点搜索。留空可手动分配各阶段次数。</p>
    </section>
    <section>
      <h3>常用策略</h3>
      <div class="options">
        <label><n-switch v-model:value="bo.reuse.enabled" />复用同工程历史</label>
        <label><n-switch v-model:value="bo.jointPerturbation" />开局增加联合扰动</label>
        <label><n-switch v-model:value="bo.band.enabled" />主动进带</label>
        <label><n-switch v-model:value="bo.lock.enabled" />锁频投影</label>
        <label><n-switch :value="bo.parameterDecimals === 2" @update:value="v=>bo.parameterDecimals=v?2:null" />参数保留两位小数</label>
        <label><n-switch v-model:value="bo.llmAssist.enabled" />内置大模型辅助</label>
      </div>
      <p v-if="!frequencies.length">未配置频率定值目标，进带与锁频不会生效。</p>
      <p v-else-if="bo.band.enabled && !bo.band.pullIn && !bo.band.rescue" class="warn">当前没有启用进带方式。要让主动进带生效，请在完全模式开启「拉进带」或「起振修复」。</p>
      <p v-else>频率是否达标由目标及容差判定。关闭进带或锁频不会取消频率要求。</p>
      <div v-if="bo.llmAssist.enabled" class="assist">
        <div class="options">
          <label><n-switch v-model:value="bo.llmAssist.precheck" />开跑前体检</label>
          <label><n-switch v-model:value="bo.llmAssist.report" />收尾复盘</label>
          <n-form-item label="模型参与开局的点数">
            <n-input-number v-model:value="bo.llmAssist.warmStart.count" :min="1" :max="bo.hybridRandom" :precision="0"/>
          </n-form-item>
        </div>
        <p>启用会调用已配置的模型，可能产生费用。开局建议占用铺开名额，详细选点和模型选项见完全模式。外部 MCP 建单不需要打开此项。</p>
      </div>
    </section>
  </div>
</template>
<script setup>
import { computed } from "vue";
const props = defineProps({ algo:Object, plan:Object, objectives:Array, autoLabel:String, frequencies:Array });
const bo = computed(()=>props.algo.bo);
</script>
<style scoped>
.standard-bo{display:grid;gap:16px}
section{padding:20px;border-radius:var(--radius-card);background:var(--surface-card);box-shadow:var(--shadow-card)}
h3{font-size:15px;margin:0 0 16px;color:var(--text-primary)}
.fields,.options{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(245px,100%),1fr));gap:14px 20px}
.fields :deep(.n-input-number),.options :deep(.n-input-number){width:100%}
.fields :deep(.n-form-item),.options :deep(.n-form-item){margin-top:0!important}
.options label{display:flex;align-items:center;gap:10px;color:var(--text-primary)}
p{margin:14px 0 0;color:var(--text-secondary);font-size:13px;line-height:1.7}
.assist{margin-top:16px;border-top:1px solid var(--border-default);padding-top:12px}
.warn{color:var(--accent-amber)}
.assist p{color:var(--accent-amber)}
</style>
