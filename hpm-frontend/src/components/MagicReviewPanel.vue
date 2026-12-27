<template>
  <section class="comparison" aria-label="CST 与 MAGIC 独立复核">
    <header>
      <h3>独立复核 <span v-if="report.cst">· 第 {{ report.cst.index }} 点</span></h3>
      <n-tag size="small" :type="tone" :bordered="false">{{ status }}</n-tag>
      <n-button v-if="canDownload" size="small" secondary :loading="busy" @click="download">
        下载复核报告与原始记录
      </n-button>
    </header>
    <div class="message" role="status">{{ report.message }}</div>
    <div v-if="report.archive_warning" class="message">{{ report.archive_warning }}</div>
    <div v-if="report.cst" class="pair">
      <article>
        <h4>CST <span>搜索阶段实测</span></h4>
        <p>本轮自主设计中的最优可行点。{{ windowText }}</p>
        <dl>
          <template v-for="target in report.cst.readouts" :key="target.name">
            <dt :title="target.path">{{ target.name }}<small v-if="target.name === report.cst.objective">主目标</small></dt>
            <dd>{{ fmt(target.value) }}{{ unitSuffix(target) }}</dd>
          </template>
        </dl>
        <details>
          <summary>查看目标来源和设计参数</summary>
          <p v-for="t in report.cst.readouts" :key="t.name">
            {{ t.name }} · {{ t.extractMethod || '工程设置' }} · 倍率 {{ t.multiplier ?? 1 }}<br>
            <code>{{ t.path }}</code>
          </p>
          <dl>
            <template v-for="(v, k) in report.cst.parameters" :key="k">
              <dt>{{ k }}</dt><dd>{{ v }} {{ report.cst.parameter_units?.[k] ?? "" }}</dd>
            </template>
          </dl>
        </details>
      </article>
      <article>
        <h4>MAGIC3D <span>{{ report.magic?.launched ? '独立求解' : (report.status === 'running' ? '求解中' : '未取得求解结果') }}</span></h4>
        <p v-if="report.magic?.log?.em_run_ns != null">
          实际仿真 {{ fmt(report.magic.log.em_run_ns) }} ns · {{ report.magic.log.steps ?? '未知' }} 步
        </p>
        <template v-if="table?.window_covered">
          <p>历史归档读数 · {{ table.actual_window_ns.map(fmt).join(' 至 ') }} ns · {{ table.samples }} 个采样点 · 有符号时间均值</p>
          <p v-if="report.status !== 'completed'">以下为已记录的部分数据，完整性尚未确认。</p>
          <dl>
            <template v-for="(v, k) in table.readings" :key="k">
              <dt>{{ v.label }}</dt><dd>{{ fmt(v.mean) }} {{ v.unit }}</dd>
              <template v-if="v.peak">
                <dt>该分量局部谱峰</dt><dd>{{ fmt(v.peak.GHz) }} GHz</dd>
              </template>
            </template>
          </dl>
        </template>
        <p v-else-if="report.status === 'running'">正在等待本次运行的日志和观测表。</p>
        <p v-else-if="report.status === 'preparing'">核对模型结构、激励和候选参数。</p>
        <p v-else>无可用的完整统计窗。缺失数据保留为空。</p>
        <p v-if="report.magic?.error && report.magic.error !== report.message">{{report.magic.error}}</p>
      </article>
    </div>
    <p>{{ report.note }}</p>
    <details v-if="input">
      <summary>输入核对与建模差异 · {{ familyName(input.source.family) }} · {{ input.checked ? '静态反读通过' : '待核对' }}</summary>
      <p>{{ input.source.file }} · {{ input.volumes }} 个几何对象 · {{ input.cells.toLocaleString() }} 个网格单元</p>
      <p>设定电压 {{ fmt(input.requested_V) }} V · 上升时间 {{ fmt(input.pulse_ns.Trise) }} ns ·
        磁场 [{{ input.magnetic_T.map(fmt).join(', ') }}] T · 仿真时长 {{ fmt(input.duration_ns) }} ns</p>
      <p>发射圆柱侧面半径 {{ fmt(input.emitter.radius_mm) }} mm · 轴向 {{ input.emitter.z_mm.map(fmt).join(' 至 ') }} mm ·
        功率出口 z = {{ fmt(input.output_plane_mm) }} mm</p>
      <p>静态核对检查了生成文件与转换规则，跨软件物理等价性尚未得到验证。</p>
      <p v-if="input.copies">源结构含 {{input.copies.cav}} 个腔、{{input.copies.slot}} 个槽。跨 0° 的几何体可拆成多段。</p>
      <table v-if="input.comparison?.length">
        <thead><tr><th>项目</th><th>CST 输入</th><th>MAGIC 反读</th><th>单位</th></tr></thead>
        <tbody>
          <tr v-for="r in input.comparison" :key="r.label">
            <td>{{r.label}}</td><td>{{fmt(r.cst)}}</td><td>{{fmt(r.magic)}}</td><td>{{r.unit}}</td>
          </tr>
        </tbody>
      </table>
      <ul><li v-for="line in input.limitations" :key="line">{{line}}</li></ul>
      <p>源工程 SHA-256<br><code>{{ input.source.sha256 }}</code></p>
      <p>MAGIC 输入 SHA-256<br><code>{{ input.deck_sha256 }}</code></p>
    </details>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from "vue";
import { useMessage } from "naive-ui";
import { familyName } from "../utils/magicReview";

const props = defineProps({ report: { type: Object, required: true } });
const message = useMessage();
const busy = ref(false);
const input = computed(() => props.report.input);
const table = computed(() => props.report.magic?.table);
const labels = { preparing: "正在核对输入", running: "MAGIC 运行中", completed: "观测记录完整",
  blocked: "未启动", skipped: "已跳过", failed: "复核失败", incomplete: "记录不完整",
  stopped: "已停止", interrupted: "复核中断" };
const status = computed(() => labels[props.report.status] ?? "待核对");
const tone = computed(() => ({ running: "info", preparing: "info", completed: "success", failed: "error" })[props.report.status] ?? "warning");
const canDownload = computed(() => !["running","preparing"].includes(props.report.status));
const windowText = computed(() => props.report.cst?.recorded_window_start_ns == null
  ? "保留工程统计设置。" : "统计起点 " + props.report.cst.recorded_window_start_ns + " ns。");
function unitSuffix(target) {
  const unit = target.outputUnit || target.unit;
  return unit && !target.name.includes("(" + unit + ")") && !target.name.includes("（" + unit + "）") ? " " + unit : "";
}
const fmt = v => Number.isFinite(v) ? String(Number(v.toPrecision(7))) : "—";
let request;
onBeforeUnmount(() => request?.abort());
async function download() {
  if (busy.value) return;
  const id = props.report.task_id;
  const signal = (request = new AbortController()).signal;
  busy.value = true;
  try {
    const res = await fetch("/api/tasks/" + encodeURIComponent(id) + "/magic-report", {signal});
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "复核报告暂不可用");
    }
    if (!res.headers.get("content-type")?.includes("application/zip")) throw new Error("未收到复核报告包");
    const blob = await res.blob();
    if (signal.aborted) return;
    const a = document.createElement("a");
    a.download = "MAGIC_" + id + "_report.zip";
    const url = a.href = URL.createObjectURL(blob);
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (e) {
    if (!signal.aborted) message.error(e.message);
  } finally {
    busy.value = false;
  }
}
</script>

<style scoped>
.comparison { min-width:0; color:var(--text-primary); background:var(--surface-card); border-radius:16px;
  border:1px solid color-mix(in srgb,currentColor 11%,transparent); padding:18px 22px; margin:0 0 18px;
  line-height:1.6; font-size:13px; overflow-wrap:anywhere }
header {display:flex;flex-wrap:wrap;gap:10px;align-items:center}
header .n-button {margin-left:auto}
h3,h4,p {margin:0}
h3 {font-size:17px}
h4 {font-size:15px}
h4 span,h3 span {font-weight:500;color:var(--text-secondary)}
h4 span {margin-left:5px;font-size:13px}
.message {margin:8px 0}
.pair {display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(295px,100%),1fr))}
article {min-width:0;background:color-mix(in srgb,currentColor 4%,transparent);border-radius:12px;padding:14px 16px}
dl {display:grid;grid-template-columns:minmax(0,1fr) minmax(0,auto);gap:4px 12px;margin:10px 0 0}
dd {margin:0;text-align:right;font-variant-numeric:tabular-nums;font-weight:600}
dt,p,li {color:var(--text-secondary)}
p,details {margin-top:8px}
summary {cursor:pointer;font-weight:600}
small {margin-left:5px;font-size:11px;color:var(--text-muted)}
ul {padding-left:20px}
table {margin-top:12px;border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;text-align:right}
td,th {padding:5px 7px;border-bottom:1px solid color-mix(in srgb,currentColor 10%,transparent)}
th:first-child,td:first-child {text-align:left}
</style>
