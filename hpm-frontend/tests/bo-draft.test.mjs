import test from "node:test";
import assert from "node:assert/strict";
import { batchConfigIssue, parseBoDraft, compareDraft, phaseBudget, requestedSearch, compactPlan, loadMode, saveMode, solveTimeHint } from "../src/utils/boDraft.js";

test("按代算法只检查启用的目标限制和实际支持的基因注入", () => {
  const doc = config();
  const t = doc.targetsList[1];
  doc.algo.type = "PSO";
  t.constraints = { enable:true, max_diff:0.05 };
  assert.match(batchConfigIssue(doc), /最大偏离/);
  t.constraints.enable = false;
  for (const injectJson of ['{"a":"2"}', '{"a":4}', '{"b":2}', '[1]', '{}', '{']) {
    doc.algo.injectJson = injectJson;
    assert.ok(batchConfigIssue(doc));
  }
  for (const injectJson of ["", '{"a":1}', '{"a":3}']) {
    doc.algo.injectJson = injectJson;
    assert.equal(batchConfigIssue(doc), "");
  }
  doc.algo.type = "BO";
  doc.algo.injectJson = "{";
  assert.equal(batchConfigIssue(doc), "");
  doc.targetsList.forEach(target => { target.mode = "display_only"; });
  assert.match(batchConfigIssue(doc), /计分/);
});

function config() {
  return { taskName:"A", cstPath:"D:/demo/A.cst", projectRevision:"a".repeat(64),
    env:{stableTime:0, useStableTime:true},
    paramsList:[{name:"a", min:1, max:3, val:2, opt:true}],
    targetsList:[{name:"效率",path:"1D/Eff",mode:"maximize",extractMethod:"time_mean",multiplier:100},
      {name:"频率",path:"1D/FFT", mode:"target",target_val:3,tolerance:0.1,extractMethod:"freq_peak",sourceFrequencyUnit:"GHz"}],
    algo:{type:"BO-COLD",nGen:1,nPop:10,bo:{objective:"效率",maxCalls:3,hybridRandom:1,confirmationCount:0,
      jointPerturbation:false,reuse:{enabled:true,verify:0},llmAssist:{enabled:false}}}};
}
const parse = data => parseBoDraft(JSON.stringify(data));

test("首次待验文件只允许缺少结果，不能借此绕过历史、预算或错误检查",()=>{
  const cfg=config();
  const report={status:"review", needs_baseline_check:true, warnings:["尚无结果"],errors:[],
    project:{revision:cfg.projectRevision},results:{status:"missing"},history:{status:"ok",usable:5},
    budget:{limit:3,upper_bound:3,reserved_total:3,search:1}};
  const file={status:"pending_baseline",config:cfg,report};
  assert.deepEqual(parse(file),parse(cfg));
  for(const change of [{status:"ready_for_review"},{report:undefined},{draft_id:"bad"}])
    assert.throws(()=>parse({...file,...change}));
  for(const change of [{needs_baseline_check:false},{errors:["错误"]},{warnings:["未确认","无结果"]},
    {results:{status:"unverified"}},{history:{status:"empty"}},{budget:{limit:4,search:1}},
    {budget:{limit:3,search:1,upper_bound:3}},{budget:{limit:3,search:1,reserved_total:3}}])
    assert.throws(()=>parse({...file,report:{...report,...change}}));
});

test("没有可信样本时不提示耗时，有历史时向上取整并提示至少预留",()=>{
  for (const t of [undefined,{}, {samples:0,seconds:60,median_seconds:15}])assert.equal(solveTimeHint(t),"");
  assert.match(solveTimeHint({samples:3,seconds:432,median_seconds:143.828,calls:3}),/至少预留 8 分钟/);
  assert.match(solveTimeHint({samples:2,seconds:7200,median_seconds:180,calls:40}),/至少预留 2 小时。/);
});

test("正式 MCP 导出和直接 JSON 均可导入，去除旧体检和运行状态", () => {
  const cfg=config();
  Object.assign(cfg.algo.bo,{precheckId:"a".repeat(32),precheckDecision:"passed"});
  cfg.bo_reuse_plan={candidates:[{}]};
  cfg.algo.type="BO-ONLINE";
  const result=parse({status:"ready_for_review",config:cfg});
  assert.deepEqual(parse(cfg),result);
  assert.equal(result.algo.type,"BO-COLD");
  assert.equal(result.env.stableTime,0);
  assert.equal(result.algo.bo.confirmationCount,0);
  assert.ok(!("precheckId" in result.algo.bo) && !("precheckDecision" in result.algo.bo));
  assert.ok(!("bo_reuse_plan" in result));
});

test("拒绝草稿、密钥、缺失摘要及无效工程数值，不能静默套用默认值", () => {
  for (const status of ["draft","review","blocked"]) assert.throws(()=>parse({config:config(),status}));
  for (const patch of [{projectRevision:"old"},{cstPath:"../../test.cst"},{env:{stableTime:-1}},{env:{stableTime:2,useStableTime:false}},
    {env:{stableTime:0,pollInterval:"15"}},{env:{stableTime:0,solverTimeout:0}},{env:{stableTime:0,useStableTime:null}},
    {password:"example"},{paramsList:[]},{paramsList:[...config().paramsList,...config().paramsList]}]) {
    assert.throws(()=>parse({...config(),...patch}));
  }
  for (const patch of [{maxCalls:0},{confirmationCount:4},{jointPerturbation:1},{hybridRandom:0},{seed:-1},{llmAssist:{enabled:"false"}},
    {parameterDecimals:3},{cavities:5},{gpAlpha:0},{roleMode:"other"},{unknownKey:1}]) {
    const cfg=config();
    Object.assign(cfg.algo.bo,patch);
    assert.throws(()=>parse(cfg));
  }
  assert.throws(()=>parseBoDraft('{"__proto__":{}}'), /不允许/);
  assert.throws(()=>parseBoDraft('{"value":1e400}'), /不允许/);
});

test("MCP 核验结果与工程和预算一致才可导入，未用足复验名额时允许预计次数小于上限", () => {
  const cfg=config();
  cfg.algo.bo.maxCalls=5;
  cfg.algo.bo.reuse.verify=2;
  const budget={limit:5,search:1,upper_bound:4,reserved_total:5};
  const report={status:"ok",errors:[],project:{revision:cfg.projectRevision},budget,
    results:{status:"ok",missing:[]},history:{status:"ok",usable:1}};
  const packet={status:"ready_for_review",config:cfg,report};
  assert.deepEqual(parse(packet),parse(cfg));
  for (const patch of [{status:"review"},{status:"blocked"},{errors:["缺少结果"]},{results:{status:"missing"}},
    {history:{status:"disabled",usable:0}},{warnings:["等待确认"]},{questions:["待回复"]},
    {project:{revision:"b".repeat(64)}},{budget:{...budget,limit:4}},{budget:{...budget,search:2}},
    {budget:{...budget,upper_bound:6}},{budget:{...budget,reserved_total:6}},{budget:{...budget,upper_bound:"4"}}]) {
    assert.throws(()=>parse({...packet,report:{...report,...patch}}),/核验报告/);
  }
  for (const invalid of [{config:cfg,draft_id:"a"},{...packet,config:{...cfg,status:"draft"}},
    {...packet,errors:["失败"]},{...packet,algo:cfg.algo}]) assert.throws(()=>parse(invalid));
});

test("布尔字符串、非法嵌套选项和相互矛盾的策略不会被编辑器静默覆盖", () => {
  const cfg=config();
  const withBo=patch=>({...cfg,algo:{...cfg.algo,bo:{...cfg.algo.bo,...patch}}});
  for (const patch of [{band:{pullIn:"false"}},{band:{rescue:1}},{lock:{soft:"false"}},{lock:{restartFree:0}},
    {trust:{challengers:"false"}},{trust:{steps:0}},{physics:{workingRatio:{throughout:"false"}}},
    {physics:{quota:{count:5,every:1}}},{llmAssist:{enabled:true,precheck:"false"}},
    {llmAssist:{warmStart:{archive:"false"}}},{llmAssist:{enabled:true,warmStart:{count:2}}},
    {reuse:{enabled:false,verify:1}},{band:{sigma:[0.85,"3.83"]}},{anchor:{radius:"0.12"}}]) {
    assert.throws(()=>parse(withBo(patch)));
  }
  const valid=withBo({llmAssist:{enabled:true,report:false,warmStart:{count:1,archive:false,afterSpread:true}},
    physics:{workingRatio:false,quota:{count:5,every:5}},lock:{enabled:true,soft:0},trust:{margin:0}});
  assert.deepEqual(parse(valid).algo.bo,valid.algo.bo);
  for(const bad of [{enable:"false"},{enable:true,max_fluc:"10"},{enable:true,max_fluc:-1}]) {
    cfg.targetsList[0].constraints=bad;
    assert.throws(()=>parse(cfg));
  }
});

test("历史复核字段不占用新任务 CST 预算，三点方案仍有一次搜索", () => {
  const bo={hybridRandom:12, confirmationMode:"magic", reuse:{enabled:true,verify:0}};
  assert.equal(requestedSearch(44,phaseBudget(bo,13,30)),31);
  assert.equal(requestedSearch(44,phaseBudget({...bo,confirmationMode:"off"},13,30)),31);
  assert.deepEqual(compactPlan(3,bo),{hybridRandom:1,confirmationMode:"off",confirmationCount:0,jointPerturbation:false});
  assert.deepEqual(compactPlan(4,bo),{hybridRandom:1,confirmationMode:"off",confirmationCount:0,jointPerturbation:false});
});

test("预算压缩保留用户复验名额，复用关闭后不预留", () => {
  const bo={hybridRandom:10, reuse:{enabled:true,verify:2}, jointPerturbation:true};
  assert.equal(compactPlan(4,bo),null);
  assert.deepEqual(compactPlan(5,bo),{hybridRandom:1,confirmationMode:"off",confirmationCount:0,jointPerturbation:false});
  assert.equal(requestedSearch(8,phaseBudget(bo,2,12)),4);
  bo.reuse.enabled=false;
  assert.equal(requestedSearch(8,phaseBudget(bo,2,12)),6);
  assert.equal(requestedSearch(null,phaseBudget(bo,2,12)),12);
  assert.equal(bo.hybridRandom,10);
});

test("差异先呈现频率和上限，忽略 ID 和关闭的模型附属设置", () => {
  const a=config(),b=config();
  b.algo.bo.maxCalls=8;
  b.targetsList[1].tolerance=0.2;
  b.paramsList[0].id="fresh";
  b.algo.bo.llmAssist.warmStart={count:8};
  const diff=compareDraft(a,b).filter(d=>d.changed);
  assert.deepEqual(diff.map(d=>d.label),["总仿真次数上限","指标 · 频率"]);
  assert.match(diff[1].after,/3 ± 0.2.*GHz/);
});

test("重新导入保留只检查波动的用途，核对时显示共用的百分数", () => {
  const cfg=config();
  const constraints={enable:true,fluc_type:"relative",max_fluc:10};
  cfg.targetsList[0].constraints=constraints;
  cfg.targetsList.push({name:"功率",path:"1D/Power",mode:"constraint_only",extractMethod:"time_mean",
    multiplier:1,quantity:"power",constraints});
  const parsed=parse(cfg);
  assert.equal(parsed.targetsList.at(-1).mode,"constraint_only");
  const row=compareDraft(config(),parsed).find(r=>r.label==="指标 · 功率");
  assert.match(row.after,/只检查波动.*相对波动 ≤ 10%/);
  parsed.targetsList.at(-1).constraints.max_fluc=9;
  assert.throws(()=>parse(parsed),/同一相对波动上限/);
  parsed.targetsList.at(-1).constraints.max_fluc=10;
  parsed.targetsList.at(-1).path="1D\\EFF";
  assert.throws(()=>parse(parsed),/不同曲线/);
});

test("编辑模式只存显示偏好，未知值退回简易模式", () => {
  const store=new Map();
  globalThis.localStorage={getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v)};
  try{
    assert.equal(loadMode(),"simple");
    saveMode("full");
    assert.equal(loadMode(),"full");
    saveMode("unknown");
    assert.equal(loadMode(),"simple");
  }finally{delete globalThis.localStorage;}
});
