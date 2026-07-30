<template>
  <n-card class="modern-card sandbox-card" size="large" :bordered="false">
    <template #header>
      <div class="sandbox-header">
        <span class="sandbox-icon-box">
          <n-icon :size="24"><Aperture /></n-icon>
        </span>
        <span class="sandbox-heading-copy">
          <small>SCORING LABORATORY</small>
          <strong>去物理化评分引擎演示沙盒</strong>
          <span>拖动模拟指标，观察基础得分、刚性网关与算法结算如何联动</span>
        </span>
      </div>
    </template>
    <template #header-extra>
      <div class="algo-selector">
        <span class="algo-selector-label">结算策略</span>
        <n-radio-group
          v-model:value="selectedAlgo"
          size="small"
          type="button"
          class="algo-switch"
        >
          <n-radio-button value="GA">GA / PSO · 断崖</n-radio-button>
          <n-radio-button value="BO">BO · 平滑</n-radio-button>
        </n-radio-group>
      </div>
    </template>

    <div class="sandbox-body">
      <section class="stage-panel metric-stage">
        <header class="stage-heading">
          <span class="stage-index">01</span>
          <span class="stage-heading-copy">
            <small>INPUT &amp; CONSTRAINTS</small>
            <b>指标与规则设定</b>
            <span>三个演示指标彼此独立计分，调整数值即可查看流水线即时变化。</span>
          </span>
        </header>

        <div class="metric-grid">
          <article
            v-for="(metric, index) in metrics"
            :key="index"
            class="metric-card"
            :class="metric.mode"
          >
            <header class="metric-header">
              <span>
                <small>METRIC {{ String(index + 1).padStart(2, "0") }}</small>
                <b>{{ metric.name }}</b>
              </span>
              <span class="mode-badge">{{ metric.mode }}</span>
            </header>

            <div class="metric-controls">
              <div class="control-row value-control">
                <span class="label">模拟输出</span>
                <n-slider
                  v-model:value="metric.val"
                  :min="metric.sliderMin"
                  :max="metric.sliderMax"
                  :step="metric.step"
                />
                <n-input-number
                  v-model:value="metric.val"
                  size="small"
                  :step="metric.step"
                  :show-button="false"
                />
              </div>

              <div class="control-row rule-control" v-if="metric.mode === 'maximize'">
                <span class="label">下限死区</span>
                <n-input-number
                  v-model:value="metric.min_val"
                  size="small"
                  :step="metric.step"
                />
              </div>

              <template v-if="metric.mode === 'target'">
                <div class="target-rule-grid">
                  <label>
                    <span>靶心频点</span>
                    <n-input-number
                      v-model:value="metric.target_val"
                      size="small"
                      :step="metric.step"
                    />
                  </label>
                  <label>
                    <span>完美容差</span>
                    <n-input-number
                      v-model:value="metric.tolerance"
                      size="small"
                      :step="0.01"
                    />
                  </label>
                  <label>
                    <span>最大偏离差</span>
                    <n-input-number
                      v-model:value="metric.max_diff"
                      size="small"
                      :step="0.01"
                    />
                  </label>
                </div>
              </template>
            </div>
          </article>
        </div>
      </section>

      <section class="stage-panel flow-stage">
        <header class="stage-heading">
          <span class="stage-index">02</span>
          <span class="stage-heading-copy">
            <small>EVALUATION PIPELINE</small>
            <b>评判流水线 · {{ selectedAlgo === "BO" ? "连续惩罚" : "刚性淘汰" }}</b>
            <span>每个目标先计算基础适应度，再通过约束网关，最后交给当前算法策略结算。</span>
          </span>
        </header>

        <div class="flow-container">
          <article
            v-for="(res, index) in evaluationResults.details"
            :key="index"
            class="flow-row"
            :class="{ 'is-dead': res.isDead }"
          >
            <header class="flow-row-heading">
              <small>CHANNEL {{ String(index + 1).padStart(2, "0") }}</small>
              <b>{{ metrics[index].name }}</b>
            </header>

            <div class="flow-track">
              <div class="flow-node input-node">
                <div class="node-title">基础适应度</div>
                <div class="node-val">
                  {{ (res.baseScore > 0 ? "+" : "") + res.baseScore.toFixed(2) }}
                </div>
              </div>

              <div class="flow-connector" :class="{ 'connector-dead': res.isDead }">
                <div class="flow-beam"></div>
              </div>

              <div
                class="flow-node filter-node"
                :class="{ 'node-dead': res.isDead, 'node-pass': !res.isDead }"
              >
                <div class="node-title">刚性网关</div>
                <div class="node-status" v-if="!res.isDead">
                  <n-icon :size="16"><CheckCircle2 /></n-icon>
                  <span>安全区内</span>
                </div>
                <div class="node-status status-error" v-else>
                  <n-icon :size="16"><XCircle /></n-icon>
                  <span>越界 · Depth {{ res.depth.toFixed(2) }}</span>
                </div>
              </div>

              <div class="flow-connector" :class="{ 'connector-dead': res.isDead }">
                <div class="flow-beam"></div>
              </div>

              <div
                class="flow-node calc-node"
                :class="{ 'node-dead-dim': res.isDead && selectedAlgo !== 'BO' }"
              >
                <div class="node-title">
                  {{
                    res.isDead && selectedAlgo === "BO"
                      ? "连续惩罚结算"
                      : "单项最终得分"
                  }}
                </div>
                <div
                  class="node-score"
                  :class="{
                    'text-positive': res.finalScore > 0 && !res.isDead,
                    'text-red': res.finalScore < 0,
                  }"
                >
                  {{ (res.finalScore >= 0 ? "+" : "") + res.finalScore.toFixed(2) }}
                </div>
              </div>
            </div>
          </article>
        </div>
      </section>

      <section class="stage-panel result-stage">
        <header class="stage-heading">
          <span class="stage-index">03</span>
          <span class="stage-heading-copy">
            <small>FINAL SETTLEMENT</small>
            <b>综合适应度</b>
            <span>所有单项目标完成结算后求和，并统一放大 100 倍。</span>
          </span>
        </header>

        <div class="result-layout">
          <div
            class="final-score-box"
            :class="{
              'score-dead': evaluationResults.totalScore < -100,
              'score-good': evaluationResults.totalScore >= 0,
            }"
          >
            <span class="score-kicker">TOTAL FITNESS</span>
            <div class="score-value-wrapper">
              <n-number-animation
                ref="numberAnimationInstRef"
                :from="lastScore"
                :to="evaluationResults.totalScore"
                :precision="1"
              />
            </div>
            <span class="score-scale">统一结算倍率 × 100</span>
          </div>

          <div
            class="status-card"
            :class="{ 'status-card-dead': evaluationResults.totalScore < -100 }"
          >
            <span class="status-card-icon">
              <n-icon :size="22">
                <AlertTriangle v-if="evaluationResults.totalScore < -100" />
                <Activity v-else />
              </n-icon>
            </span>
            <div>
              <template v-if="selectedAlgo === 'BO' && evaluationResults.anyDead">
                <small>BO CONTINUOUS PENALTY</small>
                <b>越界后保留连续梯度</b>
                <p>继承基础得分并按 Depth 叠加线性惩罚，使边界保持 C⁰ 连续，便于高斯过程继续拟合。</p>
              </template>
              <template v-else-if="evaluationResults.anyDead">
                <small>GA / PSO HARD GATE</small>
                <b>触发一票否决</b>
                <p>任一目标越过刚性边界，总分直接锁定为 −10,000,000，该个体不再参与优胜竞争。</p>
              </template>
              <template v-else>
                <small>ALL CONSTRAINTS PASSED</small>
                <b>当前组合位于安全区</b>
                <p>所有演示指标均通过刚性网关，综合得分按照各目标权重与参考尺度正常结算。</p>
              </template>
            </div>
          </div>
        </div>
      </section>
    </div>
  </n-card>
</template>

<script setup>
import { ref, computed, watch } from "vue";
import {
  Aperture,
  CheckCircle2,
  XCircle,
  AlertTriangle,
  Activity,
} from "lucide-vue-next";

const selectedAlgo = ref("GA");

const metrics = ref([
  {
    name: "输出功率 (GW)",
    val: 1.8,
    sliderMin: 0.0,
    sliderMax: 3.5,
    step: 0.01,
    mode: "maximize",
    min_val: 1.5,
    scale: 1.0,
    weight: 1.0,
  },
  {
    name: "起振频点 (GHz)",
    val: 3.02,
    sliderMin: 2.5,
    sliderMax: 3.5,
    step: 0.01,
    mode: "target",
    target_val: 3.0,
    tolerance: 0.05,
    max_diff: 0.3,
    scale: 0.1,
    weight: 10.0,
  },
  {
    name: "运行效率 (%)",
    val: 65.0,
    sliderMin: 0.0,
    sliderMax: 100.0,
    step: 0.5,
    mode: "maximize",
    min_val: 30.0,
    scale: 100.0,
    weight: 5.0,
  },
]);

const lastScore = ref(0);

const evaluationResults = computed(() => {
  let totalScore = 0;
  const details = [];
  let anyDead = false;

  for (const m of metrics.value) {
    let isDead = false;
    let depth = 0;
    let baseScore = 0;
    let finalScore = 0;

    // 1. 无论死活，先计算基础得分（保证边界连续性的基础）
    if (m.mode === "maximize") {
      baseScore = (m.val / (m.scale + 1e-9)) * m.weight;
    } else if (m.mode === "target") {
      const diff = Math.abs(m.val - m.target_val);
      if (diff <= m.tolerance) {
        baseScore = 1.0 * m.weight;
      } else {
        baseScore = (1.0 - (diff - m.tolerance) / (m.scale + 1e-9)) * m.weight;
      }
    }

    // 2. 检查死区并计算偏离深度
    if (m.mode === "maximize") {
      if (m.val < m.min_val) {
        isDead = true;
        depth = (m.min_val - m.val) / (Math.abs(m.min_val) + 1e-6);
      }
    } else if (m.mode === "target") {
      const diff = Math.abs(m.val - m.target_val);
      if (m.max_diff && diff > m.max_diff) {
        isDead = true;
        depth = (diff - m.max_diff) / (m.max_diff + 1e-6);
      }
    }

    // 3. 策略分发结算
    if (isDead) {
      anyDead = true;
      if (selectedAlgo.value === "BO") {
        const smoothPenalty = 500.0 * depth;
        finalScore = baseScore - smoothPenalty;
      } else {
        finalScore = -10000;
      }
    } else {
      finalScore = baseScore;
    }

    totalScore += finalScore;
    details.push({
      val: m.val,
      baseScore,
      depth,
      isDead,
      weight: m.weight,
      finalScore,
    });
  }

  // 最终结算：统一放大 100 倍，拉开方差，激活 GP
  let finalTotal = totalScore * 100.0;
  if (selectedAlgo.value === "GA" && anyDead) finalTotal = -10000000.0;

  return { totalScore: finalTotal, details, anyDead };
});

watch(
  () => evaluationResults.value.totalScore,
  (newVal, oldVal) => {
    lastScore.value = oldVal;
  },
);
</script>

<style scoped>
.sandbox-card {
  position: relative;
  overflow: hidden;
  border: 1px solid rgba(148, 163, 184, 0.16) !important;
  border-radius: 22px !important;
  background:
    radial-gradient(circle at 8% 4%, rgba(59, 130, 246, 0.095), transparent 28%),
    radial-gradient(circle at 92% 30%, rgba(139, 92, 246, 0.07), transparent 32%),
    rgba(255, 255, 255, 0.022) !important;
  box-shadow:
    0 20px 54px rgba(0, 0, 0, 0.18),
    inset 0 1px 0 rgba(255, 255, 255, 0.055) !important;
  backdrop-filter: blur(24px) saturate(175%);
  -webkit-backdrop-filter: blur(24px) saturate(175%);
}
.sandbox-card::before {
  content: "";
  position: absolute;
  inset: 0 0 auto;
  height: 1px;
  pointer-events: none;
  background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.18), transparent);
}
.sandbox-card :deep(.n-card-header) {
  padding: 22px 24px 16px;
  border-bottom: 0 !important;
  background: transparent !important;
}
.sandbox-card :deep(.n-card__content) {
  padding: 10px 22px 24px;
}
.sandbox-header {
  display: flex;
  align-items: center;
  gap: 14px;
}
.sandbox-icon-box {
  display: grid;
  place-items: center;
  width: 46px;
  height: 46px;
  flex: 0 0 46px;
  color: #f59e0b;
  border: 1px solid rgba(245, 158, 11, 0.23);
  border-radius: 14px;
  background: linear-gradient(145deg, rgba(245, 158, 11, 0.13), rgba(255, 255, 255, 0.025));
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08), 0 10px 25px rgba(0, 0, 0, 0.14);
}
.sandbox-heading-copy {
  display: grid;
  gap: 2px;
}
.sandbox-heading-copy small,
.stage-heading-copy small,
.metric-header small,
.flow-row-heading small,
.status-card small {
  color: var(--n-text-color-3);
  font-size: 10px;
  font-weight: 820;
  letter-spacing: 1.35px;
}
.sandbox-heading-copy small {
  color: #f59e0b;
}
.sandbox-heading-copy strong {
  color: var(--n-text-color);
  font-size: 19px;
  font-weight: 850;
}
.sandbox-heading-copy > span {
  color: var(--n-text-color-3);
  font-size: 12px;
  font-weight: 550;
}
.algo-selector {
  display: flex;
  align-items: center;
  gap: 10px;
}
.algo-selector-label {
  color: var(--n-text-color-3);
  font-size: 11px;
  font-weight: 700;
}
.algo-switch {
  padding: 3px;
  border: 1px solid rgba(148, 163, 184, 0.14);
  border-radius: 12px;
  background: rgba(148, 163, 184, 0.045);
}
.algo-switch :deep(.n-radio-button) {
  min-height: 32px;
  border: 0 !important;
  border-radius: 9px !important;
  background: transparent !important;
  box-shadow: none !important;
}
.algo-switch :deep(.n-radio-button__state-border) {
  border-color: transparent !important;
  box-shadow: none !important;
}
.algo-switch :deep(.n-radio-button--checked) {
  color: #f8fafc !important;
  background: linear-gradient(135deg, rgba(245, 158, 11, 0.17), rgba(139, 92, 246, 0.12)) !important;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08) !important;
}
.algo-switch :deep(.n-radio-button--checked .n-radio-button__state-border) {
  border-color: rgba(245, 158, 11, 0.38) !important;
}
.sandbox-body {
  display: grid;
  gap: 16px;
}
.stage-panel {
  padding: 20px;
  border: 1px solid rgba(148, 163, 184, 0.135);
  border-radius: 19px;
  background: rgba(255, 255, 255, 0.024);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.04), 0 12px 30px rgba(0, 0, 0, 0.09);
  backdrop-filter: blur(20px) saturate(165%);
}
.stage-heading {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 17px;
}
.stage-index {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  flex: 0 0 40px;
  color: #22d3ee;
  font-size: 12px;
  font-weight: 900;
  border: 1px solid rgba(34, 211, 238, 0.22);
  border-radius: 12px;
  background: rgba(34, 211, 238, 0.07);
}
.stage-heading-copy {
  display: grid;
  gap: 1px;
}
.stage-heading-copy b {
  color: var(--n-text-color);
  font-size: 17px;
  font-weight: 830;
}
.stage-heading-copy > span {
  color: var(--n-text-color-3);
  font-size: 12px;
}
.metric-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
.metric-card {
  --metric-accent: #5cadff;
  padding: 17px;
  border: 1px solid rgba(148, 163, 184, 0.12);
  border-top: 2px solid var(--metric-accent);
  border-radius: 15px;
  background: linear-gradient(145deg, color-mix(in srgb, var(--metric-accent) 5.5%, transparent), rgba(255, 255, 255, 0.018));
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.035);
}
.metric-card.target {
  --metric-accent: #a78bfa;
}
.metric-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}
.metric-header > span:first-child {
  display: grid;
  gap: 3px;
}
.metric-header b {
  color: var(--n-text-color);
  font-size: 15px;
  font-weight: 800;
}
.mode-badge {
  padding: 5px 8px;
  color: var(--metric-accent);
  font-size: 10px;
  font-weight: 820;
  letter-spacing: 0.35px;
  border: 1px solid color-mix(in srgb, var(--metric-accent) 22%, transparent);
  border-radius: 999px;
  background: color-mix(in srgb, var(--metric-accent) 7%, transparent);
}
.metric-controls {
  display: grid;
  gap: 12px;
}
.control-row {
  display: grid;
  align-items: center;
  gap: 10px;
}
.value-control {
  grid-template-columns: 68px minmax(60px, 1fr) 80px;
}
.rule-control {
  grid-template-columns: 1fr 112px;
  padding-top: 11px;
  border-top: 1px solid rgba(148, 163, 184, 0.09);
}
.control-row .label,
.target-rule-grid label > span {
  color: var(--n-text-color-3);
  font-size: 12px;
  font-weight: 650;
}
.target-rule-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  padding-top: 11px;
  border-top: 1px solid rgba(148, 163, 184, 0.09);
}
.target-rule-grid label {
  display: grid;
  gap: 6px;
}
.metric-card :deep(.n-input) {
  border-radius: 9px;
}
.metric-card :deep(.n-input__input-el) {
  font-family: "Outfit", "MiSans", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}
.metric-card :deep(.n-slider-rail__fill) {
  background: var(--metric-accent) !important;
}
.metric-card :deep(.n-slider-handle-indicator) {
  border-color: var(--metric-accent) !important;
}
.flow-stage {
  background: radial-gradient(circle at 50% 0%, rgba(34, 211, 238, 0.045), transparent 38%), rgba(255, 255, 255, 0.022);
}
.flow-container {
  display: grid;
  gap: 11px;
}
.flow-row {
  display: grid;
  grid-template-columns: 178px minmax(0, 1fr);
  align-items: center;
  gap: 14px;
  padding: 12px;
  border: 1px solid rgba(148, 163, 184, 0.105);
  border-radius: 15px;
  background: rgba(148, 163, 184, 0.024);
}
.flow-row.is-dead {
  border-color: rgba(239, 68, 68, 0.2);
  background: rgba(239, 68, 68, 0.028);
}
.flow-row-heading {
  display: grid;
  gap: 4px;
  padding-left: 5px;
}
.flow-row-heading b {
  color: var(--n-text-color);
  font-size: 13px;
  font-weight: 760;
}
.flow-track {
  display: grid;
  grid-template-columns: minmax(132px, 1fr) 54px minmax(150px, 1.1fr) 54px minmax(140px, 1fr);
  align-items: center;
}
.flow-node {
  display: grid;
  place-items: center;
  min-height: 72px;
  padding: 10px 12px;
  text-align: center;
  border: 1px solid rgba(148, 163, 184, 0.13);
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.028);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.035);
}
.node-title {
  color: var(--n-text-color-3);
  font-size: 11px;
  font-weight: 700;
}
.node-val,
.node-score {
  color: var(--n-text-color);
  font-family: "Outfit", "MiSans", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  font-size: 20px;
  font-weight: 850;
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
}
.node-status {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  color: #22d3ee;
  font-size: 13px;
  font-weight: 750;
}
.status-error,
.text-red {
  color: #ef4444;
}
.text-positive {
  color: #22d3ee;
}
.node-dead-dim {
  opacity: 0.34;
  filter: grayscale(0.9);
  border-style: dashed;
}
.flow-connector {
  position: relative;
  height: 2px;
  overflow: hidden;
  background: rgba(148, 163, 184, 0.14);
}
.flow-beam {
  position: absolute;
  inset: 0;
  background: linear-gradient(90deg, transparent, #22d3ee, transparent);
  background-size: 200% 100%;
  animation: data-flow 2.8s linear infinite;
}
.connector-dead {
  background: rgba(239, 68, 68, 0.22);
}
.connector-dead .flow-beam {
  animation: none;
  background: #ef4444;
  opacity: 0.72;
}
.result-stage {
  background: radial-gradient(circle at 12% 50%, rgba(245, 158, 11, 0.04), transparent 34%), rgba(255, 255, 255, 0.022);
}
.result-layout {
  display: grid;
  grid-template-columns: minmax(300px, 0.82fr) minmax(0, 1.18fr);
  gap: 12px;
}
.final-score-box,
.status-card {
  min-height: 150px;
  border: 1px solid rgba(148, 163, 184, 0.13);
  border-radius: 16px;
  background: rgba(148, 163, 184, 0.027);
}
.final-score-box {
  display: grid;
  place-items: center;
  align-content: center;
  gap: 7px;
  padding: 20px;
  text-align: center;
}
.score-kicker,
.score-scale {
  color: var(--n-text-color-3);
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 1.25px;
}
.score-value-wrapper {
  color: #22d3ee;
  font-family: "Outfit", "MiSans", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  font-size: 46px;
  font-weight: 900;
  font-variant-numeric: tabular-nums;
  letter-spacing: -1px;
  line-height: 1.05;
  text-shadow: 0 0 28px rgba(34, 211, 238, 0.16);
}
.score-value-wrapper :deep(span) {
  font: inherit !important;
  color: inherit !important;
}
.score-good {
  border-color: rgba(34, 211, 238, 0.18);
  background: radial-gradient(circle, rgba(34, 211, 238, 0.075), transparent 72%);
}
.score-dead {
  border-color: rgba(239, 68, 68, 0.24);
  background: radial-gradient(circle, rgba(239, 68, 68, 0.075), transparent 72%);
}
.score-dead .score-value-wrapper {
  color: #ef4444;
  text-shadow: 0 0 28px rgba(239, 68, 68, 0.16);
}
.status-card {
  display: grid;
  grid-template-columns: 46px 1fr;
  align-items: center;
  gap: 14px;
  padding: 20px;
}
.status-card-icon {
  display: grid;
  place-items: center;
  width: 46px;
  height: 46px;
  color: #22d3ee;
  border: 1px solid rgba(34, 211, 238, 0.2);
  border-radius: 14px;
  background: rgba(34, 211, 238, 0.065);
}
.status-card > div {
  display: grid;
  gap: 4px;
}
.status-card small {
  color: #22d3ee;
}
.status-card b {
  color: var(--n-text-color);
  font-size: 16px;
  font-weight: 820;
}
.status-card p {
  margin: 0;
  color: var(--n-text-color-2);
  font-size: 13px;
  line-height: 1.65;
}
.status-card-dead .status-card-icon,
.status-card-dead small {
  color: #ef4444;
}
.status-card-dead .status-card-icon {
  border-color: rgba(239, 68, 68, 0.22);
  background: rgba(239, 68, 68, 0.065);
}

:global(.light-mode) .sandbox-card {
  border-color: rgba(15, 23, 42, 0.08) !important;
  background: radial-gradient(circle at 8% 4%, rgba(59, 130, 246, 0.08), transparent 28%), rgba(255, 255, 255, 0.62) !important;
  box-shadow: 0 18px 48px rgba(15, 23, 42, 0.09), inset 0 1px 0 rgba(255, 255, 255, 0.75) !important;
}
:global(.light-mode) .stage-panel,
:global(.light-mode) .metric-card,
:global(.light-mode) .flow-row,
:global(.light-mode) .flow-node,
:global(.light-mode) .final-score-box,
:global(.light-mode) .status-card {
  background-color: rgba(255, 255, 255, 0.46);
  border-color: rgba(15, 23, 42, 0.075);
}

@keyframes data-flow {
  from { background-position: 100% 0; }
  to { background-position: -100% 0; }
}
@media (prefers-reduced-motion: reduce) {
  .flow-beam { animation: none; }
}
</style>
