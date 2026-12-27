<template>
  <section v-if="rows.length" class="mr-strip" :class="{ 'mr-library': !taskId, 'mr-compact': compact }"
    :aria-label="taskId ? '本任务 MAGIC 复核记录' : '最近的 MAGIC 记录'">
    <div class="mr-top">
      <Activity :size="16" aria-hidden="true"/>
      <strong>{{ taskId ? 'MAGIC 复核' : '最近的 MAGIC 记录' }}</strong>
      <span v-if="taskId && !compact">仅供对照，不参与 BO 排名与训练</span>
      <button class="mr-all" type="button" @click="emit('open', '')">查看全部 {{ rows.length }} 条 <ChevronRight :size="14" /></button>
    </div>
    <div class="mr-list">
      <button type="button" v-for="r in recent" :key="r.id" class="mr-item" @click="emit('open', r.id)"
        :title="runLabel(r) + ' · ' + relation(r) + ' · ' + labels[r.status]">
        <span class="mr-name">{{ taskId ? '#' + r.display_no : runLabel(r) }}</span>
        <small>{{ relation(r) }}</small>
        <small v-if="!taskId && r.counts">{{ r.counts.time }} 时序 · {{ r.counts.frequency }} 频谱 · {{ num(r.counts.field) }} 场帧 · {{ num(r.counts.particles) }} 粒子帧</small>
        <small :class="isActive(r) || r.status === 'ready' ? 'pending' : r.status === 'completed' ? 'done' : 'issue'">
          {{ r.cancel && isActive(r) ? '正在取消' : labels[r.status] }}
          {{ isActive(r) && r.progress?.percent != null ? Math.round(r.progress.percent) + '%' : '' }}
        </small>
      </button>
    </div>
  </section>
</template>
<script setup>
import { computed, onMounted, onBeforeUnmount, shallowRef, watch } from "vue";
import { Activity, ChevronRight } from "lucide-vue-next";
import axios from "axios";
import { base, labels, isActive, num, relation, runLabel } from "../../utils/magicReview";
const props = defineProps({ taskId: String, compact: Boolean, revision: Number });
const emit = defineEmits(["open"]);
const rows = shallowRef([]);
const recent = computed(() => props.taskId ? rows.value.slice(-5) : rows.value.slice(0, 4));
let serial = 0, timer;
async function refresh(reset = false) {
  const ticket = ++serial;
  clearTimeout(timer);
  if (reset === true) rows.value = [];
  try {
    const { data } = await axios.get(base + "/runs", { params: { task_id: props.taskId || undefined } });
    if (ticket === serial) rows.value = data.runs;
  } catch {
    // The full workbench shows connection problems. Keep the main task usable.
  } finally {
    if (ticket === serial && rows.value.some(isActive)) timer = setTimeout(refresh, 4000);
  }
}
function changeWorkspace() { refresh(true); }
watch(() => props.taskId, changeWorkspace);
watch(() => props.revision, () => refresh());
onMounted(() => {
  window.addEventListener("hpm-workspace-changed", changeWorkspace);
  refresh();
});
onBeforeUnmount(() => {
  ++serial;
  clearTimeout(timer);
  window.removeEventListener("hpm-workspace-changed", changeWorkspace);
});
</script>
<style scoped>
.mr-strip { min-width:0; margin:0 0 16px; padding:12px 16px; border-radius:14px; color:var(--text-primary); background:var(--surface-card); box-shadow:var(--shadow-card); }
.mr-library { width:min(650px, 88%); box-shadow:none; background:transparent; padding:0; }
.mr-compact { box-shadow:none; background:transparent; margin:0; flex:none; padding:2px 16px 8px; }
.mr-top, .mr-all, .mr-item { display:flex; align-items:center; gap:8px; }
.mr-top { margin-bottom:8px; font-size:14px; flex-wrap:wrap; }
.mr-top svg, .mr-all { color:var(--accent-primary); }
.mr-top span, .mr-item small { font-size:12px; color:var(--text-secondary); }
.mr-strip button { cursor:pointer; font:inherit; border:1px solid transparent; background:transparent; box-shadow:none; }
.mr-strip .mr-all { font-size:12px; margin-left:auto; padding:4px 6px; border-radius:7px; gap:2px; }
.mr-list { display:flex; gap:8px; overflow-x:auto; padding:2px 2px 5px; }
.mr-strip .mr-item { color:inherit; background:color-mix(in srgb, var(--accent-primary) 5%, transparent); border-color:color-mix(in srgb, var(--accent-primary) 14%, transparent); flex:none; border-radius:10px; padding:8px 12px; font-size:13px; text-align:left; }
.mr-item .done { color:var(--accent-success); }
.mr-item .pending { color:var(--accent-primary); }
.mr-item .issue { color:var(--accent-warning, #ca802b); }
.mr-strip button:hover, .mr-strip button:focus-visible { border-color:var(--accent-primary); background:color-mix(in srgb, var(--accent-primary) 9%, transparent); }
.mr-library .mr-list { display:grid; grid-template-columns:minmax(0,1fr); }
.mr-library .mr-item { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:4px 12px; padding:12px 16px; }
.mr-library .mr-item small:nth-child(even) { text-align:right; }
.mr-name { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-weight:600; }
@media (max-width:740px) { .mr-library .mr-item { display:flex; flex-wrap:wrap; } .mr-library .mr-item .mr-name { width:100%; } }
</style>
