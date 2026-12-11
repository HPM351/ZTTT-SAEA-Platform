<template>
  <!-- 提示词里“已评估的点”（一行一个点的列表）排成表：表头和前两列冻结，长的在自己里面滚 -->
  <div class="pt-wrap" :class="{ 'is-long': block.rows.length > 12, 'is-score': isScore }">
    <table class="pt-table">
      <thead>
        <tr v-if="isScore">
          <th class="pt-col-num">点</th>
          <th>来源</th>
          <th>预期（频率 / 效率 / 功率）</th>
          <th>实测</th>
          <th>结果</th>
          <th class="pt-col-notes">差</th>
        </tr>
        <tr v-else>
          <th class="pt-col-num">点</th>
          <th class="pt-col-status">结果</th>
          <th v-for="key in block.columns" :key="key">{{ key }}</th>
          <th class="pt-col-notes">备注</th>
        </tr>
      </thead>
      <tbody>
        <template v-if="isScore">
          <tr v-for="row in block.rows" :key="row.num" :class="rowClass(scoreKind(row))">
            <td class="pt-col-num">{{ row.num }}</td>
            <td>{{ row.source }}</td>
            <td class="pt-num">{{ row.expected }}</td>
            <td class="pt-num">{{ row.measured || "—" }}</td>
            <td>
              <span class="pt-status" :class="`is-${scoreKind(row)}`">{{ row.result }}</span>
            </td>
            <td class="pt-col-notes pt-notes">{{ row.notes }}</td>
          </tr>
        </template>
        <template v-else>
          <tr
            v-for="row in block.rows"
            :key="row.num"
            :class="rowClass(pointKind(row.status))"
          >
            <td class="pt-col-num">{{ row.num }}</td>
            <td class="pt-col-status">
              <span class="pt-status" :class="`is-${pointKind(row.status)}`" :title="row.status">
                {{ pointStatusText(row.status) }}
              </span>
            </td>
            <td v-for="key in block.columns" :key="key" class="pt-num">
              {{ cellText(row.values[key]) }}
            </td>
            <td class="pt-col-notes pt-notes">{{ row.notes.join("；") }}</td>
          </tr>
        </template>
      </tbody>
    </table>
  </div>
</template>

<script setup>
import { computed } from "vue";

const props = defineProps({
  // splitDocument 切出来的 points（已评估的点）或 scorecard（成绩单）
  block: { type: Object, required: true },
});

const isScore = computed(() => props.block.type === "scorecard");

// None 是后端没算出来（没起振的点没有主目标），显示成空
const cellText = (value) => (value === undefined || value === "None" ? "—" : value);

function pointKind(status) {
  const text = String(status || "").toLowerCase();
  if (text === "feasible") return "ok";
  if (text.includes("error")) return "err";
  return "no";
}

const pointStatusText = (status) =>
  ({ feasible: "可行", infeasible: "不可行", solve_error: "求解出错" })[String(status || "").trim()] || status;

const scoreKind = (row) => (row.result === "可行" ? "ok" : row.result === "不可行" ? "no" : "dead");

// 可行的整行字色稍重，扫的时候容易挑出来；其余不上色
const rowClass = (kind) => ({ ok: "is-ok", err: "is-err" })[kind] || "";
</script>

<style scoped>
.pt-wrap {
  margin: 8px 0 12px;
  overflow-x: auto;
  border-radius: 10px;
  background: var(--surface-card);
  box-shadow: var(--ctl-shadow);
}

.pt-wrap.is-long {
  max-height: 420px;
  overflow: auto;
}

.pt-table {
  border-collapse: separate;
  border-spacing: 0;
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  color: var(--text-primary);
}

.pt-table th,
.pt-table td {
  padding: 6px 10px;
  border-bottom: 1px solid var(--table-divider);
  white-space: nowrap;
  text-align: left;
  background: var(--surface-card);
}

.pt-table th {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--table-head-bg);
  color: var(--text-secondary);
  font-weight: 600;
}

.pt-table tbody tr:last-child td {
  border-bottom: 0;
}

.pt-table tbody tr:hover td {
  background: var(--surface-subtle);
}

.pt-col-num,
.pt-col-status {
  position: sticky;
  z-index: 1;
}

.pt-col-num {
  left: 0;
  min-width: 44px;
  text-align: center;
}

.pt-col-status {
  left: 44px;
}

.is-score .pt-col-status {
  position: static;
}

.pt-table th.pt-col-num,
.pt-table th.pt-col-status {
  z-index: 3;
  background: var(--table-head-bg);
}

.pt-num {
  text-align: right;
}

.pt-col-notes {
  min-width: 120px;
  white-space: normal;
  color: var(--text-secondary);
  line-height: 1.5;
}

.pt-table tr.is-ok .pt-col-num {
  font-weight: 600;
}

.pt-table tr.is-err td {
  color: var(--text-muted);
}

.pt-status {
  display: inline-block;
  padding: 0 8px;
  border-radius: var(--radius-pill);
  line-height: 20px;
  font-size: 12px;
  background: var(--surface-subtle);
  color: var(--text-muted);
}

.pt-status.is-ok {
  background: var(--accent-success-soft);
  color: var(--accent-success);
}

.pt-status.is-err {
  background: var(--accent-danger-soft);
  color: var(--accent-danger);
}
</style>
