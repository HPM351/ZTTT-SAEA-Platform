<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useMessage } from "naive-ui";
import axios from "axios";

const props = defineProps({ path: String, disabled: Boolean, errorText: { type: Function, required: true } });
const emit = defineEmits(["select"]);
const message = useMessage();
const visible = ref(false);
const filter = ref("");
const paths = ref([]);
const loading = ref(false);
const error = ref("");
let request;
const matches = computed(() => {
  const q = filter.value.trim().toLowerCase();
  return paths.value.filter(path => path.toLowerCase().includes(q));
});

const close = () => {
  request?.abort();
  visible.value = false;
};
watch(() => [props.path, props.disabled], close);
onBeforeUnmount(close);

const browse = async () => {
  if (props.disabled || visible.value) return;
  if (!props.path?.trim()) return message.warning("请先选择配有结果目录的 CST 源工程。");
  request = new AbortController();
  const { signal } = request;
  paths.value = [];
  error.value = filter.value = "";
  loading.value = visible.value = true;
  try {
    const { data } = await axios.post("/api/cst_datasets/paths", { cstPath: props.path }, { signal });
    if (signal.aborted) return;
    if (data?.status !== "success" || !Array.isArray(data.paths))
      throw new Error(data?.message || "无法读取结果树");
    paths.value = data.paths;
  } catch (e) {
    if (!signal.aborted) error.value = props.errorText(e, e.message);
  } finally {
    if (!signal.aborted) loading.value = false;
  }
};
const select = (path) => {
  if (!visible.value || props.disabled) return;
  emit("select", path);
  close();
};
</script>

<template>
  <n-button secondary :disabled="disabled" @click="browse">选取路径</n-button>
  <n-modal :show="visible" preset="card" title="选择 CST 结果树路径" style="width: min(760px, 92vw)"
    :bordered="false" @update:show="close">
    <n-text v-if="loading" role="status">正在读取工程的结果树…</n-text>
    <n-alert v-else-if="error" type="error">{{ error }}</n-alert>
    <template v-else>
      <n-input v-model:value="filter" autofocus clearable placeholder="输入路径片段筛选，例如 Power" />
      <p><n-text depth="3">匹配 {{ matches.length }} 条{{ matches.length > 200 ? '，显示前 200 条' : '' }}。选择后请核对单位和提取规则。</n-text></p>
      <n-scrollbar style="max-height: 50vh">
        <button v-for="path in matches.slice(0, 200)" :key="path" class="result-path" type="button" @click="select(path)">
          {{ path }}
        </button>
        <n-empty v-if="!matches.length" :description="paths.length ? '请换个关键词' : '没有找到已保存的结果路径'" />
      </n-scrollbar>
    </template>
  </n-modal>
</template>

<style scoped>
.result-path {
  display: block;
  color: inherit;
  background: none;
  width: 100%;
  border: 0;
  border-radius: 6px;
  font: inherit;
  text-align: left;
  overflow-wrap: anywhere;
  padding: 9px;
  cursor: pointer;
}
.result-path:hover, .result-path:focus-visible { background: var(--accent-primary-soft, #6a9db322); }
</style>
