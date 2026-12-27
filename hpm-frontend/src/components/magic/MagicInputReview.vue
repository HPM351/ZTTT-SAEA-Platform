<template>
    <div class="mw-check">
      <div class="mw-row">
        <h3 class="mw-grow">输入静态核对</h3>
        <slot />
      </div>
      <p>{{ familyName(review.family) }} · {{ review.generator }} · {{ review.cells.toLocaleString() }} 个网格单元 · {{ review.comparisons.length }} 项数值反读通过</p>
      <div v-if="facts" class="mw-note mw-input-facts">
        <div>方向核对 {{ facts.angular_checks }} 个角区间 · 入口电壁 z = {{ fmt(facts.zmin_mm, 8) }} mm · 预计写表 {{ facts.expected_tables }} 条</div>
        <div v-if="facts.converter">锥壁{{ facts.converter.refined ? '已局部加密' : '静态核对' }} · 最薄处 {{ facts.converter.min_layers }} 格 · 相邻截层至少 {{ facts.converter.min_shared }} 格共面</div>
        <div v-if="facts.taper_estimate?.after">薄锥壁阶梯估算 · 多算和少算的体积合计约占该段金属的 {{ (facts.taper_estimate.after.relative_symmetric_diff * 100).toFixed(2) }}% · 净体积偏差 {{ (facts.taper_estimate.after.relative_net * 100).toFixed(2) }}%（仅几何）</div>
        <div v-if="facts.slot_projection?.through_z_mm">斜槽径向直通窗口 · 轴向长 {{ (facts.slot_projection.through_z_mm[1] - facts.slot_projection.through_z_mm[0]).toFixed(3) }} mm · {{ facts.slot_projection.through_layers }} 层（腔、槽和扇区重叠角度内）</div>
        <div v-if="facts.end_cut_layers?.length">两端切口斜面各至少 {{ Math.min(...facts.end_cut_layers) }} 层轴向网格</div>
        <div v-if="facts.axis_radius_mm">驱动有效半径 {{ fmt(facts.axis_radius_mm, 7) }} mm · 按 MAGIC 7.47 双精度极坐标轴线核对</div>
        <div v-if="facts.particle_sampling">发射侧面约 {{ facts.particle_sampling.side_cells.toLocaleString() }} 格 · 每 {{ facts.particle_sampling.timing }} 个粒子步加权采样一次{{ facts.particle_sampling.basis === 'a8_reference' ? '（参照 A8 示例）' : '' }} · 采样收敛性待验证</div>
        <div class="mw-row">
          <span>最小网格间隔</span>
          <span class="mw-mono" v-for="a in facts.axes" :key="a.axis">{{ a.axis }} {{ fmt(a.minimum, 6) }} {{ a.unit }}</span>
        </div>
        <div>出口吸收段 {{ facts.absorber_mm }} mm，约为 {{ fmt(facts.half_wavelength_ghz, 5) }} GHz 的半个自由空间波长。仍需核对实际模式及反射。</div>
        <div v-if="facts.voltage_control?.kind === 'axial_gap_voltage_pi'">驱动电流随间隙电压偏差及其积分逐步调整。请用 {{ facts.voltage_control.trace }} 核对实际电压。</div>
        <div>此页只核对输入文件。原生网格和驱动响应需单独检查，局部频谱和出口净功率仅供对照。</div>
      </div>
      <MagicMeasures :review="facts" preview />
      <div class="mw-note warning">
        <div v-for="n in review.notes" :key="n">{{ n }}</div>
      </div>
      <details class="mw-fold">
        <summary>查看源参数与生成输入的逐项核对值</summary>
        <div class="mw-table-scroll"><table class="mw-table">
          <thead><tr><th>项目</th><th>单位</th><th>CST</th><th>MAGIC 输入</th></tr></thead>
          <tbody><tr v-for="(v,i) in review.comparisons" :key="i"><td>{{ v.label }}</td><td>{{ v.unit }}</td>
            <td :title="String(v.cst)">{{ fmt(v.cst, 10) }}</td><td :title="String(v.magic)">{{ fmt(v.magic, 10) }}</td></tr></tbody>
        </table></div>
        <small class="mw-path">M3D SHA-256 · {{ review.digest }}</small>
      </details>
      <iframe v-if="!hideSections" title="CST 转换后的 MAGIC 输入截面" sandbox="allow-scripts" :srcdoc="review.sections" />
    </div>
</template>
<script setup>
import { computed } from "vue";
import MagicMeasures from "./MagicMeasures.vue";
import { familyName, fmt } from "../../utils/magicReview";
const props = defineProps({review: {type: Object, required: true}, hideSections: Boolean});
const facts = computed(() => props.review.review);
</script>
<style scoped>
.mw-check { margin-top: 20px; }
.mw-check .mw-input-facts { display: grid; gap: 6px; color: var(--text-secondary); background: var(--surface-subtle); }
.mw-check :slotted(.mw-input) { width: auto; }
.mw-check iframe { width: 100%; height: min(705px,74vh); margin-top: 14px; border: 1px solid var(--border-default); border-radius: 12px; background: white; }
</style>
