<template>
  <section class="bo-summary" aria-label="仿真计划与核验">
    <div class="row">
      <div class="stats" aria-live="polite">
        <b>{{ plan.maxCalls != null ? '总仿真次数上限' : '预计最多' }} {{ plan.maxCalls ?? plan.expected }} 次</b>
        <span>开局 {{ plan.budget.opening }}</span>
        <span>搜索 {{ plan.short ? '不足' : plan.budget.search }}</span>
        <span>历史复验 {{ plan.budget.verify_requested }}</span>
      </div>
      <n-button size="small" secondary type="primary" :loading="plan.pending" :disabled="busy || !!plan.needed"
        @click="plan.run(true)">核验配置</n-button>
    </div>
    <div v-if="plan.timeHint" class="time-hint">{{plan.timeHint}}</div>
    <div class="status">
      <span v-if="plan.pending">正在只读核验工程、结果和历史数据…</span>
      <span v-else-if="plan.needed">{{ plan.needed }}，补齐后自动核验</span>
      <span v-else-if="plan.issue" class="bad">{{ plan.issue }}</span>
      <template v-else-if="plan.preview">
        <strong :class="plan.preview.status">{{ {ok:'核验通过',review:'待核对',blocked:'请修正'}[plan.preview.status] }}</strong>
        <span v-if="history?.status === 'disabled'">历史复用已关闭</span>
        <template v-else-if="['ok','empty'].includes(history?.status)">
          <span>可复用 {{ history.usable }} 点，其中 {{ history.feasible }} 点达标</span>
          <span v-if="history.usable && history.models?.length">
            预计入模 {{ history.models.map(m => m.key.replace(/^objective:/, '目标 ').replace(/^constraint:/, '约束 ').replace(/^auxiliary:/, '辅助 ') + ' ' + m.count + ' 点').join('，') }}
          </span>
          <details v-if="missed.length" class="reuse">
            <summary>查看未复用原因</summary>
            <div class="reuse-list" role="region" aria-label="历史任务未复用原因" tabindex="0">
              <div v-for="{ source, tasks } in missed" :key="source.task" class="reuse-item">
                <div class="reuse-head">
                  <b v-for="t in tasks" :key="t.task" :title="[t.task, t.created_at].filter(Boolean).join(' · ')">
                    {{ t.name || t.task }}
                  </b>
                </div>
                <ul v-if="source.reason" class="reasons">
                  <li v-for="(reason,i) in source.reason.split('；')" :key="i">{{ reason }}</li>
                </ul>
                <div v-else-if="!source.points">该任务还没有设计点记录。</div>
                <template v-else>
                  <div>共 {{ source.points }} 点，可复用 {{ source.reused }} 点，排除 {{ source.excluded }} 点</div>
                  <div v-for="group in source.exclusion_reasons" :key="group.cause">
                    {{ group.label }} {{ group.count }} 点
                    <span v-if="group.example"> · {{ group.count > 1 ? '示例 ' : '' }}{{ group.example }}</span>
                  </div>
                  <div v-if="!source.exclusion_reasons?.length">当前记录没有提供逐点排除原因。</div>
                </template>
              </div>
            </div>
          </details>
          <span v-else-if="history.status === 'empty'">{{ history.reason || '没有找到同一工程的历史任务' }}</span>
        </template>
        <span v-else>历史数据尚未核实</span>
        <span v-if="plan.budget.verify_used != null && plan.budget.verify_used < plan.budget.verify_requested">
          复验可安排 {{ plan.budget.verify_used }} 次，当前预计最多 {{ plan.budget.upper_bound }} 次
        </span>
        <details v-if="history?.models?.length">
          <summary>查看模型样本</summary>
          <div v-for="m in history.models" :key="m.key" class="model">
            {{ modelName(m.key) }}　可用 {{ m.count }} / {{ m.total }}　排除 {{ m.excluded }}
            <span v-if="m.examples?.length"> · {{ m.examples[0].reason }}</span>
          </div>
        </details>
      </template>
      <span v-else>仅读取工程与已有结果，不启动仿真或调用模型</span>
    </div>
    <div v-if="plan.short" class="bad">
      至少需要一个逐点搜索名额。请增加预算或调整分配。
      <n-button v-if="plan.compact" size="tiny" @click="plan.useCompact">
        改为铺开 {{ plan.compact.hybridRandom }} · 关闭联合扰动
      </n-button>
    </div>
    <div v-for="e in plan.preview?.errors" :key="e" class="bad">{{ e }}</div>
    <div v-for="w in plan.preview?.warnings" :key="w" class="warning">{{ w }}</div>
    <div v-if="notes.length" class="warning">当前设置　{{ notes.join(' · ') }}
      <n-button v-if="mode !== 'full'" size="tiny" text type="warning" @click="$emit('advanced')">前往完全模式核对 →</n-button>
    </div>
  </section>
</template>
<script setup>
import {computed} from "vue";
const props=defineProps({plan:Object, busy:Boolean, notes:Array, mode:String});
defineEmits(["advanced"]);
const history=computed(()=>props.plan.preview?.history);
const missed = computed(() => {
  const rows = [];
  const rejected = new Map();
  for (const source of history.value?.sources || []) {
    // 整个任务不兼容时没有逐点读取，points 为 0 并不意味着没有仿真记录。
    // 多个种子实验常有完全相同的原因，合并说明但保留每个任务的名称。
    if (source.reason) {
      const group = rejected.get(source.reason);
      if (group) {
        group.tasks.push(source);
        continue;
      }
    } else if (source.points && !source.excluded) continue;
    const row = { source, tasks: [source] };
    rows.push(row);
    if (source.reason) rejected.set(source.reason, row);
  }
  return rows;
});
const modelName=key=>String(key).replace(/^objective:/,"主目标 · ").replace(/^constraint:/,"约束 · ").replace(/^auxiliary:/,"辅助 · ");
</script>
<style scoped>
.bo-summary{background:var(--surface-card);box-shadow:var(--shadow-card);border-radius:var(--radius-card);display:grid;gap:7px;padding:14px 18px;margin-bottom:16px;overflow-wrap:anywhere;font-size:13px;color:var(--text-secondary)}
.row,.stats,.status{display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap}
.row{justify-content:space-between}
.stats{font-variant-numeric:tabular-nums}
.stats b{color:var(--text-primary);font-size:15px}
summary{color:var(--accent-primary);cursor:pointer;width:fit-content}
summary:hover{text-decoration:underline;text-underline-offset:3px}
summary:focus-visible,.reuse-list:focus-visible{outline:2px solid var(--focus-ring);outline-offset:2px}
details{min-width:0;max-width:100%}
details[open]{flex-basis:100%}
.reuse-list{margin-top:8px;max-height:min(32vh,288px);overflow:auto;overscroll-behavior:contain;padding:0 14px;background:var(--surface-subtle);border-radius:var(--radius-control);font-variant-numeric:tabular-nums;line-height:1.65}
.reuse-item{padding:10px 0}
.reasons{padding-left:1.25em;margin:0;list-style:disc}
.reasons li::marker{color:var(--text-tertiary,var(--text-secondary))}
.reuse-item+.reuse-item{border-top:1px solid var(--border-default)}
.reuse-head{display:flex;flex-wrap:wrap;gap:4px 12px;margin-bottom:4px;color:var(--text-primary)}
.reuse-head b{font-weight:600;min-width:0}
.reuse-head b:not(:only-child){font-weight:500;padding:1px 6px;border-radius:4px;background:var(--surface-card)}
.model{padding:6px 0;border-bottom:1px solid var(--border-subtle)}
.warning,.review{color:var(--accent-amber)}
.warning .n-button{margin-inline-start:6px}
.ok{color:var(--accent-success)}
.bad,.blocked{color:var(--accent-danger,#cf4141)}
</style>
