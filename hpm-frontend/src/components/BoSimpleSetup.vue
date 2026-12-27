<script setup>
import { computed, reactive, ref, watch } from "vue";
import { coldBoObjective } from "../utils/boScore.js";
import { quantities, unitMultiplier, unitOptions } from "../utils/cstTargets.js";
import {
  frequencyResultUnit, newSimpleTarget, resultChoices, variableIssue, defaultPath, emptyBand,
  simpleBandState, isFiltered, toggleFluctuation, hasOtherLimits, objectiveDraft,
  simpleQuantity, isCompanion, pairedQuantity, syncCompanion,
} from "../utils/boSimpleSetup.js";

const props = defineProps({
  config: { type: Object, required: true },
  apiBase: String,
  busy: Boolean,
  paths: { type: Array, default: () => [] },
  maxCalls: Number,
  budget: Object,
  llmUnavailable: Boolean,
});
const emit = defineEmits(["update:maxCalls", "import-params", "mode"]);
const bo = computed(() => props.config.algo.bo);
const plannedCalls = computed(() => {
  const b = props.budget;
  if (!b) return null;
  const parts = [b.opening, b.search, b.confirmation, b.verify_requested];
  if (!parts.every(n => Number.isSafeInteger(n) && n >= 0)) return null;
  const total = parts.reduce((a, n) => a + n, 0);
  return total > 0 && Number.isSafeInteger(total) ? total : null;
});
const targets = computed(() => props.config.targetsList);
const objective = computed(() => coldBoObjective(props.config));
const objectiveChoices = computed(() => targets.value.filter(t => ["maximize", "minimize"].includes(t.mode))
  .map(t => ({ value: t.name, label: (t.mode === "maximize" ? "提高 " : "降低 ") + t.name })));
const bands = computed(() => targets.value.filter(t => t.mode === "target" &&
  ["freq_peak", "time_fft"].includes(t.extractMethod)));
const band = computed(() => bands.value.find(t => t.name === bo.value.frequencyMetric) || bands.value[0]);
const editableObjective = computed(() => objectiveChoices.value.length === 1 &&
  objective.value?.mode === "maximize" && !hasOtherLimits(objective.value.constraints));
const rawUnits = (t) => {
  const src = t.sourceUnit || t.sourceFrequencyUnit;
  const dst = t.outputUnit || frequencyResultUnit(t);
  if (!src || !dst) return "原结果 × " + (t.multiplier ?? 1) + "，请核对单位";
  return (t.extractMethod === "time_fft" ? "FFT " : "") + src + " → " + dst;
};
const methodLabel = t => Object.values(quantities).flatMap(q => q.methods)
  .find(m => m.value === t.extractMethod)?.label || t.extractMethod;
const makeId = () => Math.random().toString(36).slice(2);
const candidatePaths = computed(() => props.paths.length ? props.paths
  : targets.value.map(t => t.path?.trim()).filter(Boolean));
const options = (quantity, value) => {
  const query = value?.trim() || "";
  const paths = candidatePaths.value;
  return resultChoices(paths, quantity, paths.includes(query) || query === defaultPath(quantity, paths) ? "" : query);
};
const missing = path => !!(props.paths.length && path && !props.paths.includes(path));
const draft = ref(null);
const companion = computed(() => targets.value.find(isCompanion));
const editingPath = ref(false);
watch(companion, () => { editingPath.value = false; });
const canPair = computed(() => objectiveChoices.value.length <= 1);
const pairFor = t => canPair.value && t === (draft.value || objective.value) && pairedQuantity(t);
const companionIssue = computed(() => {
  const t = companion.value;
  if (!t) return "";
  const label = quantities[simpleQuantity(t)]?.label || t.name;
  if (!t.path?.trim() || missing(t.path)) return "未找到" + label + "曲线，请指定对应的时域结果路径。";
  const pathKey = v => v?.trim().replaceAll("/", "\\").toLowerCase();
  if (pathKey(t.path) === pathKey(objective.value?.path))
    return "功率和效率必须使用不同的时域结果路径。";
  return "";
});
const draftError = ref("");
const multiplier = computed(() => draft.value && unitMultiplier(draft.value));
const initialDraft = ref("");
let manualDraftPath = false;
function setDraftPath(value) {
  manualDraftPath = true;
  draft.value.path = value || "";
}
const beginTarget = (quantity) => {
  if (props.busy || draft.value) return;
  draftError.value = "";
  const next = objectiveDraft(quantity, props.paths);
  const old = objective.value;
  const other = companion.value;
  if (other?.quantity === quantity) {
    Object.assign(next, { path: other.path, sourceUnit: other.sourceUnit || next.sourceUnit,
      outputUnit: other.outputUnit || next.outputUnit, constraints: { ...other.constraints } });
  }
  // 早期配置可能只保存倍率。已知同一物理量时保留原路径和筛选，不能因重新打开而改成默认 5%。
  const same = old && (old.quantity === quantity ||
    (!old.quantity && old.name === quantities[quantity].label + " (" + next.outputUnit + ")" &&
      old.multiplier === unitMultiplier(next)));
  if (same && editableObjective.value) {
    Object.assign(next, { path: old.path, sourceUnit: old.sourceUnit ?? next.sourceUnit,
      outputUnit: old.outputUnit ?? next.outputUnit, extractMethod: old.extractMethod,
      constraints: { ...next.constraints, enable: false, max_fluc: null, ...old.constraints } });
  }
  manualDraftPath = !!old || !!other;
  initialDraft.value = JSON.stringify(next);
  draft.value = next;
};
const cancelTarget = () => { draft.value = null; draftError.value = ""; limitIssue.value = ""; };
const filterTargets = computed(() => {
  const list = targets.value.filter(t => !isCompanion(t) && t.mode !== "display_only" && t.extractMethod === "time_mean" &&
    (!draft.value || t !== objective.value));
  return draft.value?.extractMethod === "time_mean" ? [draft.value, ...list] : list;
});
const filterName = t => t.name || quantities[t.quantity]?.label || "未命名指标";
const filterUnit = t => {
  if (t.constraints?.fluc_type !== "absolute") return "%";
  if (t.outputUnit === "%" || (!t.outputUnit && t.name?.endsWith("(%)"))) return "个百分点";
  return t.outputUnit || "结果单位";
};
const limitIssue = ref("");
function updatePair(t, previous) {
  if (t !== objective.value || !canPair.value) return;
  const paired = syncCompanion(targets.value, t, quantity => {
    const d = objectiveDraft(quantity, props.paths);
    if (simpleQuantity(previous) === quantity && previous.extractMethod === "time_mean") {
      d.path = previous.path || d.path;
      d.sourceUnit = previous.sourceUnit || d.sourceUnit;
      d.outputUnit = previous.outputUnit || d.outputUnit;
    }
    const peer = newSimpleTarget(d, [], makeId());
    while (targets.value.some(item => item.name === peer.name)) peer.name += "（波动）";
    return peer;
  });
  if (paired) {
    bo.value.objective = t.name;
    if (paired.path === defaultPath(paired.quantity) && !props.paths.length && !previous)
      autoPaths.set(paired, paired.quantity);
  }
}
function setLimitType(t, type) {
  t.constraints.fluc_type = type;
  updatePair(t);
}
function setCompanionPath(value) {
  autoPaths.delete(companion.value);
  companion.value.path = value || "";
}
function setLimit(t, value) {
  if (Number.isFinite(value) && value >= 0) {
    t.constraints.max_fluc = value;
    updatePair(t);
    limitIssue.value = "";
  } else limitIssue.value = "波动上限须为非负数，已保留原值。如需取消限制，请关闭波动筛选。";
}
function switchLimit(t, enabled) {
  toggleFluctuation(t, enabled);
  updatePair(t);
  limitIssue.value = "";
}
const bandState = computed(() => reactive(simpleBandState(targets.value)));
const bandOn = computed(() => !!band.value || (!targets.value.length && !bandState.value.off));
const bandForm = computed(() => band.value || emptyBand(props.paths, makeId()));
const bandUnit = computed(() => frequencyResultUnit(bandForm.value));
const editableBand = computed(() => bands.value.length <= 1 && !band.value?.constraints?.enable && !!bandUnit.value);
const extraTargets = computed(() => targets.value.filter(t =>
  (t !== objective.value && t !== band.value && !isCompanion(t)) || (t.constraints?.enable && hasOtherLimits(t.constraints))));
const autoPaths = new WeakMap();
function setBand(on) {
  if (props.busy || !editableBand.value) return;
  const state = bandState.value;
  if (!on) {
    state.off = true;
    if (!band.value) return;
    state.paused = band.value;
    state.index = targets.value.indexOf(band.value);
    state.selected = bo.value.frequencyMetric === band.value.name;
    if (state.selected) bo.value.frequencyMetric = null;
    targets.value.splice(state.index, 1);
  } else if (!band.value) {
    const t = state.paused || bandForm.value;
    if (targets.value.some(item => item.name === t.name)) {
      draftError.value = "已有同名频率指标，请在标准模式核对。";
      return;
    }
    targets.value.splice(state.index ?? targets.value.length, 0, t);
    if (!state.paused) autoPaths.set(band.value, "frequency");
    if (state.selected && !bo.value.frequencyMetric) bo.value.frequencyMetric = t.name;
    state.paused = null;
    state.off = false;
    state.index = null;
    state.selected = false;
  }
}
function setBandField(field, value) {
  if (props.busy || !editableBand.value) return;
  if (!band.value) setBand(true);
  if (!band.value) return;
  if (field === "path") autoPaths.delete(band.value);
  band.value[field] = field === "path" ? (value || "") : value;
}
// 仅自动补全新建时提供的默认路径，不能修改用户已经填写或从文件导入的路径。
watch(() => props.paths, paths => {
  if (!paths?.length) return;
  const d = draft.value;
  if (d && !manualDraftPath && d.path === defaultPath(d.quantity) && !objective.value) {
    const unchanged = JSON.stringify(d) === initialDraft.value;
    d.path = defaultPath(d.quantity, paths);
    if (unchanged) initialDraft.value = JSON.stringify(d);
  }
  for (const t of targets.value) {
    const q = autoPaths.get(t);
    if (q && t.path === defaultPath(q)) t.path = defaultPath(q, paths);
  }
});
function applyTarget() {
  if (props.busy || !draft.value) return;
  const old = objective.value;
  try {
    if (old && !editableObjective.value) throw new Error("此主目标包含额外设置，请在标准模式编辑。");
    const d = draft.value;
    const target = newSimpleTarget(d, targets.value.filter(t => t !== old && !isCompanion(t)), old?.id || makeId());
    const addBand = bandOn.value && !band.value;
    // 旧数据集的提取身份可能没有单位元数据。只改阈值时不得生成不同的提取身份。
    const unchanged = old && ["name","path","extractMethod","multiplier","mode"].every(k => old[k] === target[k])
      && ["quantity","sourceUnit","outputUnit"].every(k => old[k] == null || old[k] === target[k]);
    if (unchanged) old.constraints = target.constraints;
    else if (old) targets.value.splice(targets.value.indexOf(old), 1, target);
    else targets.value.unshift(target);
    bo.value.objective = target.name;
    updatePair(objective.value, old);
    autoPaths.delete(objective.value);
    if (addBand) setBand(true);
    cancelTarget();
  } catch (error) { draftError.value = error.message; }
}

const variableSearch = ref("");
const showFixed = ref(false);
const selected = computed(() => props.config.paramsList.filter(p => p.opt));
const fixed = computed(() => props.config.paramsList.filter(p => !p.opt));
const matches = computed(() => fixed.value.filter(p =>
  p.name.toLowerCase().includes(variableSearch.value.trim().toLowerCase())));
const rangeFields = [
  { key: "min", label: "下限" }, { key: "val", label: "基准值" }, { key: "max", label: "上限" },
];
const pending = computed(() => !!draft.value && JSON.stringify(draft.value) !== initialDraft.value);
const discardPending = () => { cancelTarget(); limitIssue.value = ""; };
watch([() => props.config.cstPath, () => props.config.projectRevision, targets], ([path, revision, list], [oldPath, oldRevision, oldList]) => {
  // 第一次读取同一工程的摘要时保留未提交的输入。
  if (path === oldPath && !oldRevision && revision && list === oldList) return;
  discardPending();
  variableSearch.value = "";
  showFixed.value = false;
});
const validate = () => {
  if (draft.value) return "请先应用或取消正在编辑的主目标。";
  if (bandOn.value && !bandForm.value.path?.trim()) return "请填写频率结果路径或关闭频带要求。";
  if (!objective.value?.path?.trim()) return "请先选择主目标并核对结果路径。";
  if (companionIssue.value) return companionIssue.value;
  if (bandOn.value && editableBand.value && !(Number.isFinite(bandForm.value.target_val) && bandForm.value.target_val > 0
    && Number.isFinite(bandForm.value.tolerance) && bandForm.value.tolerance > 0)) {
    return "请填写大于 0 的中心频率和允许偏差。";
  }
  if (!Number.isFinite(props.config.env.stableTime) || props.config.env.stableTime < 0) {
    return "请填写非负的统计起点，允许填 0。";
  }
  if (!selected.value.length) return "请选择至少一个可调整的变量。";
  const invalid = props.config.paramsList.find(p => variableIssue(p));
  if (invalid) return invalid.name + " 的设置有误，" + variableIssue(invalid);
  if (!Number.isSafeInteger(props.maxCalls) || props.maxCalls <= 0) return "请填写总仿真次数上限，使用正整数。";
  return "";
};
defineExpose({ pending, discardPending, validate });
</script>

<template>
  <div class="bo-simple" data-testid="bo-simple-setup">
    <section>
      <header>
        <span class="step">01</span><h3>确定优化目标</h3>
        <n-button text type="primary" size="small" :disabled="busy" @click="emit('mode', 'standard', 'targets')">
          自定义目标及约束 →
        </n-button>
      </header>
      <div class="row">
        <strong>主目标</strong>
        <n-select v-if="objectiveChoices.length > 1" class="grow" :disabled="busy"
          :value="objective?.name" :options="objectiveChoices" @update:value="bo.objective = $event" />
        <span v-else-if="objective && !draft" class="grow">{{ objective.mode === "minimize" ? "降低" : "提高" }} {{ objective.name }}</span>
        <template v-if="!draft && (!objective || editableObjective)">
          <n-button v-for="q in ['efficiency','power']" :key="q" size="small" :disabled="busy"
            :type="objective ? 'default' : 'primary'" :secondary="!objective" @click="beginTarget(q)">
            {{ objective ? "设置" : "提高" }}{{ quantities[q].label }}
          </n-button>
        </template>
        <b v-if="draft">提高{{ quantities[draft.quantity].label }}</b>
      </div>
      <div v-if="objective && !draft" class="source">
        <code>{{ objective.path }}</code>
        <span>{{ methodLabel(objective) }} · {{ rawUnits(objective) }}</span>
      </div>
      <div v-if="draft" class="editor">
        <label>CST 结果树路径
          <n-auto-complete :value="draft.path" @update:value="setDraftPath" :options="options(draft.quantity, draft.path)" :disabled="busy"
            :input-props="{ 'aria-label': 'CST 结果树路径' }" placeholder="选择或粘贴结果路径" clearable blur-after-select />
        </label>
        <p v-if="missing(draft.path)" class="warn">当前工程的结果树中未找到这条路径。请选取实际曲线并核对单位。</p>
        <p v-else>请核对结果路径与曲线原始单位，尤其是功率量级和效率是否已经是百分数。</p>
        <div class="columns">
          <label>提取方式
            <n-select v-model:value="draft.extractMethod" :options="quantities[draft.quantity].methods" :disabled="busy" />
          </label>
          <label>CST 原始单位
            <n-select v-model:value="draft.sourceUnit" :options="unitOptions(draft.quantity)" :disabled="busy" />
          </label>
          <label>显示单位
            <n-select v-model:value="draft.outputUnit" :options="unitOptions(draft.quantity)" :disabled="busy" />
          </label>
        </div>
      </div>
      <div v-for="t in filterTargets" :key="t.id || 'draft'" class="limits">
        <div class="row">
          <strong>波动筛选</strong>
          <n-switch :value="isFiltered(t)" :aria-label="'波动筛选 ' + filterName(t)"
            :disabled="busy || (!t.constraints?.enable && hasOtherLimits(t.constraints))"
            @update:value="switchLimit(t, $event)" />
          <span class="grow">{{ pairFor(t) && (draft || companion) ? "功率和效率共用上限" : filterName(t) }}</span>
          <template v-if="isFiltered(t)">
            <n-radio-group :value="t.constraints.fluc_type" @update:value="setLimitType(t,$event)" :disabled="busy" size="small" aria-label="波动类型">
              <n-radio-button value="relative">相对</n-radio-button>
              <n-radio-button value="absolute">绝对</n-radio-button>
            </n-radio-group>
            <n-input-number class="limit-box" :value="t.constraints.max_fluc" :show-button="false" :disabled="busy"
              :input-props="{ 'aria-label': '波动上限' }" @update:value="setLimit(t, $event)">
              <template #prefix>上限</template>
              <template #suffix>{{ filterUnit(t) }}</template>
            </n-input-number>
          </template>
        </div>
        <p v-if="pairFor(t) && (draft || companion)">功率和效率分别按各自均值计算，任一超限或缺测均不通过。{{ quantities[pairFor(t)].label }}只检查波动，不参与优化。</p>
        <p v-else-if="pairFor(t)">此配置只检查{{ filterName(t) }}。修改上限将同步检查{{ quantities[pairFor(t)].label }}。
          <n-button text type="primary" :disabled="busy" @click="updatePair(t)">使用同一上限</n-button>
        </p>
        <p v-else-if="isFiltered(t)">{{ t.constraints.fluc_type === 'absolute'
          ? '绝对波动按当前指标的显示单位筛选。功率和效率单位不同，共用上限请选择相对波动。'
          : '统计起点后，最大绝对偏差除以均值的绝对值。填 5 表示最多偏离均值 5%。' }}</p>
        <p v-else-if="hasOtherLimits(t.constraints) && !t.constraints.enable">此指标还有未启用的约束，请到标准模式分别核对。</p>
        <p v-else>当前只计算波动，不按波动大小筛选。</p>
      </div>
      <div v-if="!draft && companion" class="row source">
        <span>{{ quantities[simpleQuantity(companion)]?.label }}波动路径</span>
        <template v-if="editingPath || companionIssue">
          <n-auto-complete class="grow" :value="companion.path" :disabled="busy"
            :options="options(simpleQuantity(companion),companion.path)" :input-props="{ 'aria-label': '波动检查结果路径' }"
            @update:value="setCompanionPath" @focus="editingPath = true"
            placeholder="选择对应的时域曲线" clearable blur-after-select />
          <n-button v-if="!companionIssue" text type="primary" size="small" @click="editingPath = false">完成</n-button>
        </template>
        <template v-else>
          <code class="grow">{{ companion.path }}</code>
          <n-button text type="primary" size="small" :disabled="busy" @click="editingPath = true">更换路径</n-button>
        </template>
      </div>
      <p v-if="!draft && companionIssue" class="warn" role="alert">{{ companionIssue }}</p>
      <p v-if="(draft || objective)?.extractMethod === '0d_scalar'">零维标量没有时域样本，不能筛选波动。需要波动约束时请选择时域均值。</p>
      <p v-if="limitIssue" class="warn" role="alert">{{ limitIssue }}</p>
      <p v-if="draftError" class="warn" role="alert">{{ draftError }}</p>
      <div class="row end" v-if="draft">
        <span class="grow" v-if="multiplier">原始值 × {{ multiplier }} → {{ draft.outputUnit }}</span>
        <n-button size="small" :disabled="busy" @click="cancelTarget">取消</n-button>
        <n-button size="small" type="primary" :disabled="busy || missing(draft.path)" @click="applyTarget">
          {{ objective ? "替换主目标" : "应用主目标" }}
        </n-button>
      </div>
      <div class="band">
        <div class="row">
          <strong>频带要求</strong>
          <n-switch :value="bandOn" :disabled="busy || !editableBand" aria-label="频带要求" @update:value="setBand" />
          <span v-if="!bandOn">不限制工作频率</span>
          <span v-else-if="!editableBand">有多项频率要求、附加约束或特殊单位，请在标准模式核对。</span>
          <span v-else-if="bandForm.target_val > 0 && bandForm.tolerance > 0">
            允许范围 {{ Number((bandForm.target_val - bandForm.tolerance).toPrecision(12)) }} 至 {{ Number((Number(bandForm.target_val) + Number(bandForm.tolerance)).toPrecision(12)) }} {{ bandUnit }}
          </span>
        </div>
        <template v-if="bandOn && editableBand">
          <div class="columns frequency">
            <label>频率结果路径
              <n-auto-complete :value="bandForm.path" :options="options('frequency', bandForm.path)" :disabled="busy"
                :input-props="{ 'aria-label': '频率结果路径' }" @update:value="setBandField('path',$event)" clearable blur-after-select />
            </label>
            <label>中心频率（{{ bandUnit }}）
              <n-input-number :value="bandForm.target_val" :disabled="busy" :show-button="false" placeholder="必填"
                :input-props="{ 'aria-label': '中心频率' }" @update:value="setBandField('target_val',$event)" />
            </label>
            <label>允许偏差 ±（{{ bandUnit }}）
              <n-input-number :value="bandForm.tolerance" :disabled="busy" :show-button="false" placeholder="必填"
                :input-props="{ 'aria-label': '允许偏差' }" @update:value="setBandField('tolerance',$event)" />
            </label>
          </div>
          <p v-if="missing(bandForm.path)" class="warn">当前结果树中未找到这条频率路径，请核对。</p>
          <p>{{ methodLabel(bandForm) }} · {{ rawUnits(bandForm) }}。需要更换单位或提取方式时，请转到标准模式。</p>
        </template>
        <p v-else-if="band">{{ band.name }} · {{ band.target_val }} ± {{ band.tolerance }} {{ bandUnit }} · {{ band.path }}</p>
      </div>
      <p v-if="extraTargets.length" class="warn">已保留其他指标或附加约束，包括{{ extraTargets.map(t => t.name).join("、") }}。</p>
    </section>

    <section>
      <header><span class="step">02</span><h3>设定统计起点</h3></header>
      <div class="time-row">
        <label>起振时间（必填）
          <n-input-number v-model:value="config.env.stableTime" :disabled="busy" :show-button="false"
            :status="config.env.stableTime < 0 ? 'error' : undefined"
            :input-props="{ 'aria-label': '起振时间（统计起点）', 'aria-required': 'true' }"
            placeholder="填写正整数" />
        </label>
        <p>按 CST 原时间轴单位填写，可填 0 或非负小数。只统计指定时刻后的样本，慢起振时请留足稳态时间。</p>
      </div>
    </section>
    <section>
      <header>
        <span class="step">03</span><h3>选择可调整的变量</h3>
        <span v-if="config.paramsList.length">{{ selected.length }} / {{ config.paramsList.length }} 项</span>
        <n-button size="small" :disabled="busy || !config.cstPath"
          @click="emit('import-params')">从 CST 导入</n-button>
      </header>
      <p v-if="!config.paramsList.length">选好工程后导入数值变量。未选中的变量沿用固定值。</p>
      <template v-else>
        <p>新导入的范围按当前数值估算，请核对结构与工况允许的上下限。</p>
        <div v-if="selected.length" class="variables">
          <div class="var-grid var-heading">
            <span>变量</span><span v-for="field in rangeFields" :key="field.key">{{ field.label }}</span>
          </div>
          <div v-for="item in selected" :key="item.id || item.name" class="var-grid">
            <n-checkbox v-model:checked="item.opt" :disabled="busy">{{ item.name }}</n-checkbox>
            <label v-for="field in rangeFields" :key="field.key">
              <span>{{ field.label }}</span>
              <n-input-number v-model:value="item[field.key]" size="small" :disabled="busy"
                :show-button="false" :input-props="{ 'aria-label': item.name + ' ' + field.label }" />
            </label>
            <small class="warn" v-if="variableIssue(item)">{{ variableIssue(item) }}</small>
          </div>
        </div>
        <div v-if="fixed.length" class="fixed">
          <n-button v-if="selected.length" block quaternary size="small" :disabled="busy"
            :aria-expanded="showFixed" @click="showFixed = !showFixed">
            {{ showFixed ? "收起固定变量" : "从 " + fixed.length + " 个固定变量中添加" }}
          </n-button>
          <template v-if="showFixed || !selected.length">
            <n-input v-model:value="variableSearch" size="small" clearable placeholder="按变量名查找，勾选后调整范围"
              :input-props="{ 'aria-label': '查找固定变量' }" :disabled="busy" />
            <div class="fixed-list">
              <n-checkbox v-for="item in matches" :key="item.id || item.name" :disabled="busy"
                :checked="item.opt" @update:checked="item.opt = $event; showFixed = true">
                <b>{{ item.name }}</b><span>{{ item.val }}</span>
              </n-checkbox>
              <p v-if="!matches.length">未找到匹配的固定变量。</p>
            </div>
          </template>
        </div>
      </template>
    </section>
    <section>
      <header><span class="step">04</span><h3>安排仿真预算</h3></header>
      <div class="row">
        <strong class="grow">复用同一工程的历史设计</strong>
        <n-switch v-model:value="bo.reuse.enabled" :disabled="busy" aria-label="复用同一工程的历史设计" />
      </div>
      <p>利用已有数据提升仿真效率。</p>
      <div class="row">
        <strong class="grow">LLM 助手</strong>
        <n-switch v-model:value="bo.llmAssist.enabled" :disabled="busy" aria-label="LLM 助手" />
      </div>
      <p v-if="bo.llmAssist.enabled && llmUnavailable" class="warn">尚未配置可用的大模型，请先在设置中配置。</p>
      <p v-else>使用大模型辅助优化。</p>
      <div class="time-row">
        <label>总仿真次数上限
          <n-input-number :value="maxCalls" :disabled="busy" :show-button="false" placeholder="填写正整数"
            :input-props="{ 'aria-label': '总仿真次数上限' }" @update:value="emit('update:maxCalls', $event)">
            <template #suffix>次</template>
          </n-input-number>
        </label>
        <div v-if="maxCalls == null">
          <p>含开局、搜索和历史复验。读取已有数据不占次数。</p>
          <n-button v-if="plannedCalls" text type="primary" size="small" :disabled="busy"
            @click="emit('update:maxCalls', plannedCalls)">按当前计划锁定 {{ plannedCalls }} 次</n-button>
        </div>
        <p v-else-if="!Number.isSafeInteger(maxCalls) || maxCalls <= 0" class="warn">仿真上限须为正整数。</p>
        <p v-else-if="maxCalls != null && maxCalls < 3" class="warn">混合 BO 至少需要 1 个基准点、1 个铺开点和 1 次逐点选点。</p>
        <p v-else-if="budget?.search === 1">只有 1 次逐点选点，适合验证流程，尚不足以判断收敛。</p>
        <p v-else>上限包含开局、逐点选点和历史复验。启动前请核对本次分配。</p>
      </div>
      <n-button text type="primary" size="small" :disabled="busy" @click="emit('mode', 'full')">
        自行配置选点策略 · 转到完全模式
      </n-button>
    </section>
  </div>
</template>

<style scoped>
.bo-simple {
  container-type: inline-size;
  padding: 18px 20px;
  background: var(--surface-card);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-card);
  color: var(--text-primary);
  font-size: var(--fs-label, 14px);
  line-height: 1.6;
  font-variant-numeric: tabular-nums;
}
section, .band, .editor, .fixed, .variables, label, .source {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
  min-width: 0;
}
section { padding: 18px 0; }
section:first-child { padding-top: 0; }
section:last-child { padding-bottom: 0; }
section + section { border-top: 1px solid var(--border-default); }
section > .n-button { justify-self: start; }
header, .row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; }
header { margin-bottom: 2px; }
header h3 { margin: 0; font-weight: 600; font-size: 16px; flex: 1; min-width: max-content; }
.step {
  display: inline-grid;
  place-items: center;
  width: 28px;
  height: 26px;
  border-radius: 8px;
  font: 600 13px var(--font-mono);
  background: var(--accent-primary-soft);
  color: var(--accent-primary);
}
.grow { flex: 1 1 136px; min-width: 0; overflow-wrap: anywhere; }
.end { justify-content: flex-end; }
label { gap: 4px; color: var(--text-secondary); }
strong, b { color: var(--text-primary); font-weight: 600; }
header > span:not(.step), .row span, p, .source, .var-heading, .var-grid label span {
  margin: 0;
  font-size: var(--fs-caption, 13px);
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.source { display: flex; flex-wrap: wrap; gap: 4px 14px; justify-content: space-between; }
.source code { font: inherit; font-family: var(--font-mono); }
.warn { color: var(--accent-amber); font-size: var(--fs-caption, 13px); }
.editor, .fixed {
  padding: 12px;
  border-radius: var(--radius-control);
  background: var(--surface-subtle);
}
.limits { display: grid; gap: 5px; }
.limits :deep(.limit-box.n-input-number) { width: 182px; max-width: 100%; }
.limits :deep(.n-input__prefix), .limits :deep(.n-input__suffix) { font-size: 13px; color: var(--text-secondary); }
@container (min-width: 640px) {
  .columns.frequency { grid-template-columns: minmax(0, 1.7fr) repeat(2, minmax(0,1fr)); }
}
.band { padding-top: 10px; border-top: 1px solid var(--border-subtle); }
.two-col, .columns, .time-row, .var-grid, .fixed-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
}
.columns { grid-template-columns: repeat(auto-fit, minmax(min(100%, 142px), 1fr)); }
.time-row { grid-template-columns: minmax(160px, 1fr) 2fr; align-items: center; gap: 8px 18px; }
.variables { gap: 8px; }
.var-grid { grid-template-columns: minmax(0, 1.4fr) repeat(3, minmax(0, 1fr)); align-items: center; gap: 6px 10px; }
.var-grid label span { display: none; }
.var-grid .warn { grid-column: 1 / -1; }
.fixed { padding: 8px 10px; }
.fixed-list { grid-template-columns: repeat(auto-fit, minmax(min(100%, 195px), 1fr)); max-height: 202px; overflow-y: auto; padding: 2px; }
.fixed-list span { display: inline-block; color: var(--text-secondary); margin-left: 8px; font-size: 13px; }
.bo-simple :deep(.n-checkbox__label) { min-width: 0; overflow-wrap: anywhere; }
.bo-simple :deep(.n-input-number), .bo-simple :deep(.n-select) { min-width: 0; width: 100%; }
@container (max-width: 550px) {
  .time-row { grid-template-columns: 1fr; }
  .var-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .var-grid .n-checkbox { grid-column: 1 / -1; }
  .var-heading { display: none; }
  .var-grid label span { display: inline; }
  .var-grid + .var-grid { border-top: 1px solid var(--border-subtle); padding-top: 8px; }
}
@container (max-width: 330px) {
  .two-col, .var-grid { grid-template-columns: 1fr; }
  header h3 { min-width: unset; }
  .row { gap: 8px; }
}
</style>
