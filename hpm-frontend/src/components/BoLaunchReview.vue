<template>
  <div class="launch">
    <div class="job"><b>{{config.taskName}}</b><span :title="config.cstPath">{{config.cstPath}}</span></div>
    <div class="numbers">
      <div><b>{{b.upper_bound}} 次</b><span>本次预计最多</span></div>
      <div><b>{{active.length}} 项</b><span>可调参数 · 固定 {{config.paramsList.length-active.length}}</span></div>
      <div><b>{{historyText}}</b><span>{{verified ? '可复用 · 达标 '+history.feasible+' 点' : '历史复用'}}</span></div>
    </div>
    <div class="details">
      <div><span>主目标</span><b>{{primary?.mode==='minimize'?'最小化':'最大化'}}{{report.objective}}</b></div>
      <div v-for="r in constraints" :key="r.name"><span>{{r.name}}</span><b>{{r.text}}</b></div>
      <div><span>统计起点</span><b>{{config.env.stableTime}}（工程时间单位）</b></div>
      <div v-for="r in roleRows" :key="r.role"><span>{{r.role}}</span><b>{{r.name}} · {{r.source}}</b></div>
      <div><span>优化变量</span><b>{{active.map(p=>p.name).join('、')}}</b></div>
      <div><span>仿真分配</span><b>开局 {{b.opening}} · 搜索 {{b.search}} · 历史复验 {{b.verify_used}}</b></div>
      <div v-if="b.limit != null"><span>总仿真次数上限</span><b>{{b.limit}} 次</b></div>
      <div><span>内置大模型</span><b>{{config.algo.bo.llmAssist.enabled?'开启，可能产生模型费用':'关闭'}}</b></div>
      <div v-if="report.results?.runs_checked"><span>已有结果</span><b>已抽查 Run {{report.results.sample_run_id}} · {{report.results.checked}} 条路径</b></div>
    </div>
    <div class="duration" v-if="duration">{{duration}}</div>
    <div class="note">CST 搜索结束即停止。可在任务历史中手动选择 MAGIC 复核点，不占本次预算。</div>
    <div class="note" v-if="warnings.length">
      <strong>{{report.needs_baseline_check?'待首次仿真验证':'请留意'}}</strong>
      <div v-for="w in warnings" :key="w">{{w}}</div>
    </div>
  </div>
</template>
<script setup>
import {computed} from "vue";
import {solveTimeHint} from "../utils/boDraft";
const props=defineProps({config:Object,report:Object,idle:Object,rescue:String});
const b=props.report.budget, history=props.report.history;
const verified=["ok","empty"].includes(history.status);
const historyText=verified ? history.usable+" 点" : history.status==="disabled" ? "已关闭" : "待核对";
const duration=solveTimeHint(props.report.duration);
const active=props.config.paramsList.filter(p=>p.opt);
const primary=props.config.targetsList.find(t=>t.name===props.report.objective);
const constraints=props.config.targetsList.filter(t=>t.path?.trim()).map(t=>{
  const c=t.constraints?.enable ? t.constraints : {};
  const pieces=[];
  const unit = t.outputUnit || t.unit;
  const suffix = unit && unit !== "1" && !t.name.includes(unit) ? (unit === "%" ? "%" : " " + unit) : "";
  if(t.mode==="target") {
    pieces.push(t.target_val + " ± " + t.tolerance + suffix);
    if(c.max_diff!=null)pieces.push("最大偏离 ≤ "+c.max_diff+suffix);
  }
  if(c.min!=null)pieces.push("下限 "+c.min+suffix);
  if(c.max!=null)pieces.push("上限 "+c.max+suffix);
  if(c.max_fluc!=null)pieces.push("波动 ≤ "+c.max_fluc+(c.fluc_type==="absolute"?suffix+"（绝对值）":"%"));
  if(c.max_side_ratio!=null)pieces.push("旁峰比 ≤ "+c.max_side_ratio+"%");
  return {name:t.name,text:pieces.join(" · ")};
}).filter(r=>r.text);
const roleLabels = {voltage:"电压", cathode_radius:"阴极半径", anode_inner_radius:"阳极内半径", magnetic_field:"磁场",
  cavity_radius:"谐振腔半径", slot_angle:"槽口角"};
const roles = props.report.project?.roles || {};
const strategy = props.config.algo.bo;
const roleRows = Object.entries(roleLabels).map(([key, role]) => ({
  role, name: roles[key] || "未映射",
  source: !roles[key] ? "待确认" : strategy.roles?.[key] === roles[key] ? "配置指定" :
    strategy.roleMode === "project" ? "工程已确认" : "工程或默认映射",
})).filter(r=>r.name!=="未映射" || ["电压","阴极半径"].includes(r.role));
const warnings=computed(()=>{
  const labels={band:"进带",lock:"锁频",anchor:"锚点",workingRatio:"工作比"};
  const notes=[...props.report.warnings];
  if (props.report.project?.idle_modules) {
    return [...new Set([...notes, ...props.report.project.idle_modules.map(s=>"按当前工程预检 · "+s)])];
  }
  for(const [key,label] of Object.entries(labels)){
    if(props.idle[key]) notes.push(label+" · "+props.idle[key]);
  }
  if(props.config.algo.bo.band.enabled && props.rescue) notes.push("起振修复 · "+props.rescue);
  return [...new Set(notes)];
});
</script>
<style scoped>
.launch{display:grid;gap:14px;max-height:65vh;overflow:auto;line-height:1.55;color:var(--text-primary);font-size:14px;padding:2px 6px 4px 1px}
.job{display:grid;gap:3px;min-width:0;overflow-wrap:anywhere}
.job span,.details span,.numbers span{color:var(--text-secondary);font-size:13px}
.numbers{display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:10px}
.numbers>div{background:var(--surface-subtle);display:grid;gap:3px;border-radius:12px;padding:12px}
.numbers b{font-size:20px;line-height:1.35}
.details>div{display:grid;grid-template-columns:minmax(100px,29%) 1fr;gap:12px;padding:7px 0;overflow-wrap:anywhere;border-bottom:1px solid var(--table-divider)}
.details b{font-weight:500}
.duration,.note{padding:11px 14px;border-radius:10px;background:rgba(41,127,238,.09);overflow-wrap:anywhere}
.note{background:rgba(224,152,22,.1);display:grid;gap:4px}
</style>
