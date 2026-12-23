<script setup>
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from "vue";
import { useRouter } from "vue-router";
import { useMessage } from "naive-ui";
import axios from "axios";

const props = defineProps({
  config: { type: Object, required: true },
  buildPayload: { type: Function, required: true },
  errorText: { type: Function, required: true },
  disabled: Boolean,
});
const emit = defineEmits(["configure", "imported"]);
const router = useRouter();
const message = useMessage();
const visible = ref(false);
const reading = ref(false);
const saving = ref(false);
const preview = shallowRef(null);
const snapshot = shallowRef(null);
const saved = shallowRef(null);
const name = ref("");
const error = ref("");
const datasetId = computed(() => saved.value?.task_id || preview.value?.existing_id);
const canSave = computed(() => !props.disabled && !reading.value && !saving.value &&
  !datasetId.value && preview.value?.accepted > 0 && !!preview.value.fingerprint && !!name.value.trim());
let request;

const close = () => {
  request?.abort();
  visible.value = false;
};
onBeforeUnmount(close);
onMounted(() => window.addEventListener("hpm-workspace-changed", close));
onBeforeUnmount(() => window.removeEventListener("hpm-workspace-changed", close));

const open = async () => {
  if (visible.value || props.disabled) return;
  const { cstPath, paramsList, targetsList, env } = props.config;
  if (!cstPath?.trim()) return message.warning("请先选择 CST 源工程，并保留它的配套结果目录。");
  if (!paramsList.some(p => p.opt)) {
    message.warning("请先读取工程变量，并勾选至少一个参与优化的参数。");
    return emit("configure", "variables");
  }
  if (!Number.isFinite(env.stableTime) || env.stableTime < 0 || env.useStableTime === false) {
    message.warning("请在「目标与环境」填写起振时间，允许填 0。");
    return emit("configure", "targets");
  }
  if (!targetsList.some(t => t.path?.trim() && t.mode !== "display_only")) {
    message.warning("请先配置优化目标、CST 结果路径和单位。");
    return emit("configure", "targets");
  }
  try {
    snapshot.value = props.buildPayload();
  } catch (e) {
    return message.error(e.message);
  }
  name.value = error.value = "";
  preview.value = saved.value = null;
  visible.value = reading.value = true;
  request = new AbortController();
  const { signal } = request;
  try {
    const { data } = await axios.post("/api/cst_datasets/preview", { config: snapshot.value }, { signal });
    if (signal.aborted) return;
    if (data?.status !== "success" || !Array.isArray(data.rows))
      throw new Error(data?.message || "读取 CST 数据集预览失败");
    preview.value = data;
    name.value = data.name || "CST 数据集";
  } catch (e) {
    if (!signal.aborted) error.value = props.errorText(e, e.message);
  } finally {
    if (!signal.aborted) reading.value = false;
  }
};
defineExpose({ open });

const save = async () => {
  if (!canSave.value || !visible.value) return;
  saving.value = true;
  error.value = "";
  const { signal } = request;
  try {
    // 拖入另一份工程等操作可能在弹窗外发生。只允许提交刚才预览的工程和配置。
    if (JSON.stringify(props.buildPayload()) !== JSON.stringify(snapshot.value)) {
      preview.value = null;
      throw new Error("工程或配置已变化，请关闭后重新预览。");
    }
    const { data } = await axios.post("/api/cst_datasets/import", {
      config: snapshot.value, name: name.value.trim(), fingerprint: preview.value.fingerprint,
    }, { signal });
    if (signal.aborted) return;
    if (data?.status !== "success" || !data.task_id)
      throw new Error(data?.message || "后台未确认写入，请在数据库核对。");
    saved.value = data;
    emit("imported");
  } catch (e) {
    if (!signal.aborted) error.value = props.errorText(e, e.message);
  } finally {
    if (!signal.aborted) saving.value = false;
  }
};
const describe = obj => Object.entries(obj || {}).map(([key, val]) =>
  key + " = " + (typeof val === "number" ? Number(val.toPrecision(8)) : val ?? "—")).join("　") || "—";
</script>

<template>
  <n-modal :show="visible" preset="card" title="导入 CST 数据集" style="width: min(920px, 94vw)"
    :closable="!saving" :mask-closable="!saving" :close-on-esc="!saving" :bordered="false" @update:show="close">
    <div v-if="snapshot" class="dataset-body">
      <div>
        <b>{{ snapshot.cstPath }}</b>
        <div><n-text depth="3">统计起点 {{ snapshot.env.stableTime }}（原时间轴单位） · 只读提取已有结果，不启动求解</n-text></div>
      </div>
      <n-text v-if="reading" role="status">正在核对每个 CST 运行编号对应的参数与结果曲线…</n-text>
      <n-alert v-if="error" type="error" role="alert">{{ error }}</n-alert>
      <n-alert v-if="datasetId" type="success" role="status">
        <template v-if="saved && !saved.duplicate">已将 {{ saved.count }} 个样本写入数据库「{{ saved.name }}」。</template>
        <template v-else>这份数据集已存在，未重复写入。</template>
        在数据库中可以查看波形，或带入配置新建 BO 任务。
      </n-alert>
      <template v-if="preview">
        <n-space align="center">
          <b>发现 {{ preview.total }} 次运行</b>
          <n-tag size="small" type="success">可导入 {{ preview.accepted }}</n-tag>
          <n-tag size="small" :type="preview.skipped ? 'warning' : 'default'">跳过 {{ preview.skipped }}</n-tag>
        </n-space>
        <n-alert v-for="(item, i) in preview.warnings" :key="i" type="warning">{{ item }}</n-alert>
        <div v-if="preview.rows.length" class="preview-rows">
          <n-table size="small" striped :single-line="false">
            <thead><tr><th>Run ID</th><th>运行参数</th><th>提取结果</th><th>处理</th></tr></thead>
            <tbody>
              <tr v-for="(row, i) in preview.rows" :key="i">
                <td>{{ row.run_id ?? '—' }}</td>
                <td>{{ describe(row.params) }}</td>
                <td>{{ describe(row.metrics) }}</td>
                <td>
                  <n-text v-if="row.reason" type="warning">跳过 · {{ row.reason }}</n-text>
                  <n-text v-else type="success">导入{{ row.feasible === false ? ' · 未达约束' : '' }}</n-text>
                </td>
              </tr>
            </tbody>
          </n-table>
        </div>
        <div v-if="!datasetId && preview.accepted">
          <n-input-group>
            <n-input-group-label>数据集名称</n-input-group-label>
            <n-input v-model:value="name" :disabled="saving" :maxlength="160" placeholder="填写数据集名称" />
          </n-input-group>
        </div>
        <n-text v-if="!preview.accepted && !datasetId" type="warning">没有可导入的结果，请核对工程、变量和目标路径。</n-text>
        <n-text v-else-if="config.algo.bo.reuse.enabled" depth="2">
          BO 启动时会从同一工程的数据集中筛选兼容样本。未满足全部约束的样本也可能提供有效观测。
        </n-text>
        <n-text v-else type="warning">当前配置已关闭历史复用。要使用这些样本，请在「算法与超参数」打开复用开关。</n-text>
      </template>
    </div>
    <template #footer>
      <n-space justify="end">
        <n-button :disabled="saving" @click="close">{{ datasetId ? "返回配置" : "取消" }}</n-button>
        <n-button v-if="datasetId" type="primary" @click="router.push({ name: 'DataCenter', query: { taskId: datasetId } })">
          查看数据集
        </n-button>
        <n-button v-else-if="preview?.accepted" type="primary" :loading="saving" :disabled="!canSave" @click="save">
          确认导入 {{ preview.accepted }} 个样本
        </n-button>
      </n-space>
    </template>
  </n-modal>
</template>

<style scoped>
.dataset-body { display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; overflow-wrap: anywhere; max-height: 66vh; overflow: auto; }
.preview-rows { max-height: 34vh; overflow: auto; }
.preview-rows table { min-width: 620px; font-size: 13px; }
.preview-rows th { position: sticky; top: 0; white-space: nowrap; }
.preview-rows td { min-width: 8em; vertical-align: top; }
.preview-rows td:first-child { min-width: 4em; }
</style>
