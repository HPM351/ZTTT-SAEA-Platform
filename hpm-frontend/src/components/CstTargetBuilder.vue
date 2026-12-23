<script setup>
import { computed, ref, watch } from "vue";
import { useMessage } from "naive-ui";
import { createCstTarget, quantities, unitMultiplier, unitOptions } from "../utils/cstTargets";

const props = defineProps({
  targets: { type: Array, required: true },
  sweep: Boolean,
  scored: Boolean,
  disabled: Boolean,
});
const emit = defineEmits(["add"]);
const message = useMessage();
const draft = ref(null);
const choose = (quantity) => {
  if (draft.value?.quantity === quantity) return;
  draft.value = {
    quantity, label: quantities[quantity].label, path: "",
    extractMethod: quantities[quantity].methods[0].value,
    sourceUnit: null, outputUnit: null, target_val: null, tolerance: null, reference_scale: null,
  };
};
// 导入历史任务或切换项目时，不能把上一次尚未提交的路径带进来。
watch(() => props.targets, () => { draft.value = null; });
watch(() => props.scored, () => { draft.value = null; });
const multiplier = computed(() => draft.value && unitMultiplier(draft.value));
const setMethod = (method) => {
  const item = draft.value;
  if (item.extractMethod === method) return;
  item.extractMethod = method;
  if (item.quantity === "frequency") item.sourceUnit = null;
};
const setOutput = (unit) => {
  const item = draft.value;
  if (item.outputUnit === unit) return;
  // 切换结果单位也要换算已填写的目标和容差，保持物理值。
  if (item.outputUnit) {
    const scale = unitMultiplier({ ...item, sourceUnit: item.outputUnit, outputUnit: unit });
    for (const key of ["target_val", "tolerance", "reference_scale"]) {
      if (Number.isFinite(item[key])) item[key] = Number((item[key] * scale).toPrecision(15));
    }
  }
  item.outputUnit = unit;
};
const add = () => {
  if (props.disabled || !draft.value) return;
  try {
    const target = createCstTarget(draft.value, props);
    emit("add", target);
    draft.value = null;
  } catch (error) {
    message.warning(error.message);
  }
};
</script>

<template>
  <div class="metric-builder">
    <n-space align="center" :size="8">
      <span>按物理量添加</span>
      <n-button v-for="(spec, quantity) in quantities" :key="quantity"
        size="small" :type="draft?.quantity === quantity ? 'primary' : 'default'"
        :disabled="disabled" @click="choose(quantity)">{{ spec.label }}</n-button>
    </n-space>
    <div v-if="draft" class="metric-draft">
      <label>名称（自动附上单位）
        <n-input v-model:value="draft.label" :placeholder="quantities[draft.quantity].label" />
      </label>
      <label>提取方式
        <n-select :value="draft.extractMethod" :options="quantities[draft.quantity].methods"
          @update:value="setMethod" />
      </label>
      <label class="wide">本工程 CST 结果树路径
        <n-input-group>
          <n-input v-model:value="draft.path" placeholder="粘贴当前工程的结果路径" />
          <slot name="path-picker" :draft="draft" />
        </n-input-group>
      </label>
      <label>{{ draft.extractMethod === 'time_fft' ? '原时间轴 → FFT 频率' :
        draft.quantity === 'frequency' ? '原频谱横轴' : 'CST 原始单位' }}
        <n-select v-model:value="draft.sourceUnit" placeholder="请选择"
          :options="unitOptions(draft.quantity, draft.extractMethod === 'time_fft')" />
      </label>
      <label>结果单位
        <n-select :value="draft.outputUnit" :options="unitOptions(draft.quantity)"
          placeholder="请选择" @update:value="setOutput" />
      </label>
      <template v-if="!sweep && draft.quantity === 'frequency'">
        <label>目标频率 {{ draft.outputUnit }}
          <n-input-number v-model:value="draft.target_val" :disabled="!draft.outputUnit"
            :show-button="false" placeholder="本管目标" />
        </label>
        <label>允许偏差 ± {{ draft.outputUnit }}
          <n-input-number v-model:value="draft.tolerance" :disabled="!draft.outputUnit"
            :show-button="false" placeholder="填写正值" />
        </label>
      </template>
      <label v-if="scored" class="wide">评分基准尺 {{ draft.outputUnit }}
        <n-input-number v-model:value="draft.reference_scale" :disabled="!draft.outputUnit"
          :show-button="false" placeholder="按结果单位填写正值" />
      </label>
      <div class="wide actions">
        <span>{{ multiplier ? draft.sourceUnit + " × " + multiplier + " → " + draft.outputUnit : "选择单位后自动换算" }}</span>
        <n-button size="small" @click="draft = null">取消</n-button>
        <n-button size="small" type="primary" :disabled="disabled" @click="add">添加{{ quantities[draft.quantity].label }}</n-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.metric-builder { margin-bottom: 16px; font-size: 14px; }
.metric-draft {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 190px), 1fr));
  gap: 12px;
  margin-top: 12px;
  padding: 14px;
  background: var(--tray-bg, rgba(125, 135, 155, 0.08));
  border-radius: var(--radius-control, 8px);
}
.metric-draft label { display: grid; gap: 5px; min-width: 0; }
.wide { grid-column: 1 / -1; }
.actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.actions span { margin-right: auto; font-size: 13px; }
</style>
