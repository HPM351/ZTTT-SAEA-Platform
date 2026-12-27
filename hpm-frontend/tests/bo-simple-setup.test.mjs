import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { compileScript, parse } from "vue/compiler-sfc";
import { computed, nextTick, reactive, ref, watch } from "vue";
import vm from "node:vm";
import {
  defaultPath, frequencyResultUnit, variableIssue, objectiveDraft, hasOtherLimits, isFiltered, toggleFluctuation,
  newSimpleTarget, resultChoices, syncCompanion, forgetCompanion, isCompanion,
} from "../src/utils/boSimpleSetup.js";

test("效率、功率、频谱预填旧版路径，优先采用 CST 原文且不能猜选功率端口", () => {
  assert.equal(defaultPath("efficiency"), "Tables\\1D Results\\EFF");
  assert.equal(defaultPath("power"), "Tables\\1D Results\\Power");
  assert.equal(defaultPath("frequency"), "Tables\\1D Results\\FFT");
  const eff="Tables\\1D Results\\Eff";
  const paths=[eff, "Tables\\1D Results\\O1_AVG", "1D Results\\Power\\Power Outgoing all Ports"];
  assert.equal(defaultPath("efficiency",paths),eff);
  assert.equal(defaultPath("power",paths),defaultPath("power"));
  assert.equal(defaultPath("efficiency",[eff,eff.toLowerCase()]),defaultPath("efficiency"));
  assert.equal(defaultPath("efficiency",[eff,defaultPath("efficiency")]),defaultPath("efficiency"));
});

test("新建时域目标预填可编辑的相对 5%，零维标量不携带波动限制", () => {
  for (const q of ["efficiency","power"]) {
    const draft=objectiveDraft(q,[]);
    const t=newSimpleTarget(draft,[],"t");
    assert.equal(t.multiplier,q === "efficiency" ? 100 : 1e-9);
    assert.equal(t.constraints.max_fluc,5);
    assert.equal(t.constraints.fluc_type,"relative");
    assert.ok(isFiltered(t));
    t.constraints.max_fluc=0;
    assert.equal(draft.constraints.max_fluc,5);
    toggleFluctuation(t,false);
    assert.equal(t.constraints.enable,false);
    toggleFluctuation(t,true);
    assert.equal(t.constraints.max_fluc,0);
    const scalar=newSimpleTarget({...draft, extractMethod:"0d_scalar"},[],"x");
    toggleFluctuation(scalar,true);
    assert.equal(scalar.constraints.enable,false);
    assert.equal(scalar.constraints.max_fluc,null);
  }
});

test("关闭波动仅移除这项，不误启用旧记录隐藏的上下限", () => {
  const c={enable:true,min:0,max:23,max_fluc:3.5,fluc_type:"absolute"};
  const t={mode:"maximize",extractMethod:"time_mean",constraints:c};
  assert.ok(hasOtherLimits(c));
  toggleFluctuation(t,false);
  assert.deepEqual(c,{enable:true,min:0,max:23,max_fluc:null,fluc_type:"absolute"});
  toggleFluctuation(t,true);
  assert.ok(isFiltered(t));
  assert.equal(c.max_fluc,3.5);
  c.enable=false;
  toggleFluctuation(t,true);
  assert.equal(c.enable,false);
});
test("只在来源和倍率能唯一确定结果单位时换算，不从名称推断", () => {
  const old = { name: "频率 (MHz)", sourceFrequencyUnit: "GHz", multiplier: 1 };
  assert.equal(frequencyResultUnit(old), "GHz");
  assert.equal(frequencyResultUnit({ ...old, multiplier: 1000 }), "MHz");
  assert.equal(frequencyResultUnit({ ...old, outputUnit: "MHz" }), null);
  assert.equal(frequencyResultUnit({ ...old, multiplier: 7 }), null);
  assert.equal(frequencyResultUnit({ name: "频率 (GHz)" }), null);
});

test("路径候选不裁剪，不更改原列表或已有目标", () => {
  const eff = "Tables\\1D Results\\Eff";
  const paths = [...Array.from({ length: 300 }, (_, i) => "Other\\" + i), "Tables\\FFT", eff];
  const ranked = resultChoices(paths, "efficiency");
  assert.equal(ranked.length, paths.length);
  assert.equal(ranked[0], eff);
  assert.equal(paths.at(-1), eff);
  assert.deepEqual(resultChoices(paths, "frequency", "fft"), ["Tables\\FFT"]);
  const draft = { path: eff, quantity: "efficiency", sourceUnit: "1", outputUnit: "%", extractMethod: "time_mean" };
  const t = newSimpleTarget(draft, [], "a");
  assert.equal(t.multiplier, 100);
  assert.equal(t.mode, "maximize");
  assert.equal(t.constraints.enable, false);
  assert.throws(() => newSimpleTarget(draft, [t], "b"), /同名/);
  assert.throws(() => newSimpleTarget({ ...draft, sourceUnit: null }, [], "b"), /单位/);
});

test("检查变量上下限、固定值与基准值，允许零及边界", () => {
  const p = { opt: true, min: -1, max: 0, val: 0 };
  assert.equal(variableIssue(p), "");
  assert.match(variableIssue({ ...p, min: 0 }), /下限/);
  assert.match(variableIssue({ ...p, val: 0.1 }), /基准值/);
  assert.match(variableIssue({ ...p, max: null }), /上下限/);
  assert.match(variableIssue({ opt: false, val: null }), /固定值/);
});

// Load the actual script setup in memory. No browser, HTTP or product state is needed.
const url = new URL("../src/components/BoSimpleSetup.vue", import.meta.url);
const { descriptor } = parse(readFileSync(url, "utf8"), { filename: url.pathname });
const { content } = compileScript(descriptor, { id: "simple" });
const moduleText = content.replace(/from "([^"]+)"/g, (_, src) =>
  'from "' + (src === "vue" ? import.meta.resolve("vue") : new URL(src, url).href) + '"');
const { default: component } = await import("data:text/javascript;base64," + Buffer.from(moduleText).toString("base64"));

function setup(targetsList = []) {
  const props = reactive({ busy: false, paths: [], maxCalls: 20, config: {
    cstPath: "C:/model.cst", env: { stableTime: 10 }, targetsList,
    paramsList: [{ name: "a", min: 0, val: 1, max: 2, opt: true }],
    algo: { bo: { objective: null, reuse: { enabled: true, verify: 0 } } },
  } });
  const exposed = {};
  const events = [];
  const page = component.setup(props, {
    emit: (...event) => events.push(event),
    expose: fields => Object.assign(exposed, fields),
  });
  return { props, page, events, exposed };
}

test("新建时默认打开频带，不猜用户频率，输入前不能使用草稿", () => {
  const { props, page, exposed } = setup();
  assert.equal(page.bandOn.value,true);
  assert.equal(props.config.targetsList.length,0);
  assert.equal(page.bandForm.value.path,defaultPath("frequency"));
  page.beginTarget("efficiency");
  assert.equal(page.draft.value.path,defaultPath("efficiency"));
  page.applyTarget();
  assert.equal(props.config.targetsList.length,3);
  assert.equal(page.band.value.target_val,null);
  assert.match(exposed.validate(),/中心频率/);
  page.setBandField("target_val",3);
  page.setBandField("tolerance",0.1);
  assert.equal(exposed.validate(),"");
  assert.equal(page.objective.value.constraints.max_fluc,5);
  page.setBandField("path","");
  assert.match(exposed.validate(),/路径/);
});

test("手动关闭频带后可设置功率和联动波动，重新开启后保留频率和选中指标", () => {
  const { props, page, exposed } = setup();
  page.setBand(false);
  page.beginTarget("power");
  page.applyTarget();
  assert.equal(props.config.targetsList.length,2);
  assert.equal(exposed.validate(),"");
  page.setBand(true);
  page.setBandField("target_val",3.5);
  page.setBandField("tolerance",0.2);
  page.setBandField("path","custom/fft");
  props.config.algo.bo.frequencyMetric=page.band.value.name;
  const before=JSON.stringify(props.config.targetsList);
  page.setBand(false);
  assert.equal(props.config.algo.bo.frequencyMetric,null);
  assert.equal(page.bandOn.value,false);
  assert.equal(props.config.targetsList.length,2);
  page.setBand(true);
  assert.equal(props.config.algo.bo.frequencyMetric,page.band.value.name);
  assert.equal(JSON.stringify(props.config.targetsList),before);
});

test("允许先填写频带，延时返回的结果树不覆盖已应用的路径", async () => {
  const {props,page}=setup();
  page.setBandField("target_val",3);
  page.setBandField("path","custom/fft");
  page.beginTarget("efficiency");
  page.applyTarget();
  const eff=defaultPath("efficiency").replace("EFF","Eff");
  props.paths=[eff,defaultPath("frequency")];
  await nextTick();
  assert.equal(page.objective.value.path,defaultPath("efficiency"));
  assert.equal(page.band.value.path,"custom/fft");
  assert.equal(page.band.value.target_val,3);
  assert.equal(props.config.targetsList.length,3);
});

test("无频带旧档保持关闭，已有阈值可调，关闭筛选不删除主目标", () => {
  const { props,page }=setup([{id:"a",name:"效率",mode:"maximize",extractMethod:"time_mean",path:"eff",
    constraints:{enable:true,fluc_type:"absolute",max_fluc:1.5}}]);
  assert.equal(page.bandOn.value,false);
  const t=page.filterTargets.value[0];
  assert.equal(t.constraints.max_fluc,1.5);
  page.setLimit(t,0);
  assert.equal(t.constraints.max_fluc,0);
  page.setLimit(t,null);
  assert.equal(t.constraints.max_fluc,0);
  page.switchLimit(t,false);
  assert.equal(t.constraints.max_fluc,null);
  assert.equal(props.config.targetsList.length,1);
});
test("简易模式双向联动一个相对上限，自动匹配 AVGpower，换主目标不丢阈值或路径", () => {
  const {props,page,exposed}=setup();
  const ave="Tables\\1D Results\\AVGpower", eff="Tables\\1D Results\\Eff", custom="Tables\\MyPower";
  props.paths=[defaultPath("power"),eff,ave,custom];
  page.setBand(false);
  page.beginTarget("efficiency");
  page.setLimit(page.draft.value,10);
  page.applyTarget();
  const pair=(name,path,limit)=>{
    assert.equal(page.companion.value.quantity,name);
    assert.equal(page.companion.value.path,path);
    assert.equal(page.companion.value.constraints.max_fluc,limit);
    assert.equal(page.companion.value.mode,"constraint_only");
    assert.equal(page.objectiveChoices.value.length,1);
    assert.equal(page.filterTargets.value.length,1);
    assert.equal(props.config.algo.bo.objective,page.objective.value.name);
    assert.equal(exposed.validate(),"");
  };
  pair("power",ave,10);
  page.setCompanionPath(custom);
  page.switchLimit(page.objective.value,false);
  assert.equal(props.config.targetsList.length,1);
  page.switchLimit(page.objective.value,true);
  pair("power",custom,10);
  page.beginTarget("power");
  assert.equal(page.draft.value.path,custom);
  assert.equal(page.draft.value.constraints.max_fluc,10);
  page.applyTarget();
  pair("efficiency",eff,10);
  page.setLimit(page.objective.value,0);
  pair("efficiency",eff,0);
  page.setLimitType(page.objective.value,"absolute");
  assert.equal(props.config.targetsList.length,1);
  page.setLimitType(page.objective.value,"relative");
  pair("efficiency",eff,0);
  page.beginTarget("power");
  page.draft.value.extractMethod="0d_scalar";
  page.applyTarget();
  assert.equal(props.config.targetsList.length,1);
  assert.equal(page.filterTargets.value.length,0);
});

test("配对缺曲线或选成同一路径时明确阻止，已有单项配置只在用户编辑后联动", () => {
  const {props,page,exposed}=setup([{id:"a",name:"效率 (%)",mode:"maximize",path:"raw/Eff",
    extractMethod:"time_mean",multiplier:100,constraints:{enable:true,fluc_type:"relative",max_fluc:4}}]);
  props.paths=["raw/Eff","raw/O1_AVG","raw/TotalPower"];
  assert.equal(page.companion.value,undefined);
  assert.equal(exposed.validate(),"");
  page.setLimit(page.objective.value,6);
  assert.match(exposed.validate(),/未找到功率曲线/);
  page.setCompanionPath("raw/Eff");
  assert.match(exposed.validate(),/不同/);
  page.setCompanionPath("raw/TotalPower");
  assert.equal(exposed.validate(),"");
  assert.equal(page.companion.value.constraints.max_fluc,6);
});

test("MCP 复用旧提取身份和自定义名称时，已声明的配对仍共享波动上限", () => {
  for (const [a, b] of [[null, null], ["efficiency", null], [null, "power"]]) {
    const row = (name, mode, quantity) => ({name, mode, path:"custom/" + name,
      ...(quantity ? {quantity} : {}), extractMethod:"time_mean",
      constraints:{enable:true,fluc_type:"relative",max_fluc:10}});
    const {props,page,exposed}=setup([row("Eff_PIC","maximize",a),row("Power_chan_2","constraint_only",b)]);
    const main=page.objective.value, peer=page.companion.value;
    props.config.algo.bo.objective=main.name;
    const list=props.config.targetsList;
    main.constraints.max_fluc=5;
    assert.equal(syncCompanion(list,main),peer);
    assert.equal(peer.constraints.max_fluc,5);
    page.setLimit(main,0);
    assert.equal(page.companion.value,peer);
    assert.equal(peer.constraints.max_fluc,0);
    page.switchLimit(main,false);
    assert.equal(list.length,1);
    page.switchLimit(main,true);
    assert.equal(page.companion.value,peer);
    assert.equal(peer.path,"custom/Power_chan_2");
    assert.equal(peer.quantity,b ?? undefined);
    assert.equal(main.quantity,a ?? undefined);
    assert.equal(exposed.validate(),"");
    page.setLimitType(main,"absolute");
    assert.equal(list.length,1);
    page.setLimitType(main,"relative");
    assert.equal(page.companion.value,peer);
  }
});

test("实际优化页跨算法切换后恢复同一条联动曲线，换工程后不带回", async () => {
  const { props, page } = setup();
  const config = props.config;
  config.algo.type = "BO-COLD";
  page.setBand(false);
  page.beginTarget("power");
  page.setLimit(page.draft.value, 10);
  page.applyTarget();
  const peer = page.companion.value;
  peer.path = "custom/Eff";
  const file = new URL("../src/views/CstOpt.vue", import.meta.url);
  const { descriptor } = parse(readFileSync(file, "utf8"), { filename: file.pathname });
  const body = descriptor.scriptSetup.content;
  const effect = compileScript(descriptor, { id: "pair" }).scriptSetupAst
    .map(n => body.slice(n.start, n.end)).find(s => s.startsWith("watch(") && s.includes("syncCompanion(next.list,"));
  assert.ok(effect);
  const stop = vm.runInNewContext(effect, { watch, config, isRunning: ref(false),
    isColdBo: computed(() => config.algo.type === "BO-COLD"), syncCompanion, isCompanion, forgetCompanion });
  try {
    for (const kind of ["SAEA-GA", "PSO", "BO"]) {
      config.algo.type = kind;
      await nextTick();
      assert.equal(config.targetsList.length, 1);
      config.algo.type = "BO-COLD";
      await nextTick();
      assert.equal(page.companion.value, peer);
      assert.equal(peer.path, "custom/Eff");
      assert.equal(peer.constraints.max_fluc, 10);
    }
    config.algo.type = "PSO";
    await nextTick();
    config.cstPath = "other.cst";
    await nextTick();
    config.algo.type = "BO-COLD";
    await nextTick();
    assert.equal(config.targetsList.length, 1);
  } finally { stop(); }
});

test("未声明配对时不从旧目标名、路径或另一条结果推断联动", () => {
  const row = name => ({name, mode:"maximize", path:"custom/"+name, extractMethod:"time_mean",
    constraints:{enable:true,fluc_type:"relative",max_fluc:10}});
  const primary=row("Eff_PIC"), other={...row("Power_chan_2"),mode:"display_only"};
  const list=[primary,other];
  assert.equal(syncCompanion(list,primary,()=>assert.fail("不应自动生成")),undefined);
  assert.deepEqual(list,[primary,other]);
  const peer={...row("other"),mode:"constraint_only",path:primary.path};
  list.push(peer);
  syncCompanion(list,primary);
  assert.deepEqual(list,[primary,other]);
});

test("已有配置不因展示、切换工程、取消或未提交编辑被覆盖", async () => {
  const old = { id: "a", mode: "maximize", name: "原指标", path: "old", multiplier: 1 };
  const { props, page, exposed } = setup([old]);
  const before = JSON.stringify(props.config);
  assert.equal(exposed.validate(), "");
  page.beginTarget("power");
  assert.equal(exposed.pending.value, false);
  page.draft.value.path = "other";
  assert.equal(exposed.pending.value, true);
  assert.match(exposed.validate(), /取消/);
  exposed.discardPending();
  assert.equal(JSON.stringify(props.config), before);
  page.beginTarget("power");
  page.draft.value.path = "other";
  props.config.cstPath = "C:/new.cst";
  await nextTick();
  assert.equal(exposed.pending.value, false);
  assert.equal(props.config.targetsList[0].name, old.name);
});

test("旧效率配置重新应用同一提取方式只改波动，保留已有历史的提取身份", () => {
  const old={id:"a",name:"效率 (%)",path:"custom/Eff",multiplier:100,mode:"maximize",
    reference_scale:100,extractMethod:"time_mean",constraints:{enable:false,max_fluc:null,fluc_type:"relative"}};
  const {props,page}=setup([old]);
  page.beginTarget("efficiency");
  assert.equal(page.draft.value.path,old.path);
  assert.equal(isFiltered(page.draft.value),false);
  page.switchLimit(page.draft.value,true);
  page.applyTarget();
  const result=props.config.targetsList[0];
  assert.equal(result.constraints.max_fluc,5);
  assert.equal(result.reference_scale,100);
  assert.equal("quantity" in result,false);
  assert.equal("sourceUnit" in result,false);
});

test("复杂频率条件只能去标准模式改，简易模式不会误删", () => {
  const target={name:"频率A",mode:"target",sourceFrequencyUnit:"GHz",multiplier:1,extractMethod:"freq_peak",target_val:2.8,tolerance:0.01};
  for(const rows of [[target,{...target,name:"B"}],[{...target,constraints:{enable:true,max_diff:0.005}}]]) {
    const {props,page}=setup(rows);
    const before=JSON.stringify(props.config.targetsList);
    assert.equal(page.editableBand.value,false);
    page.setBand(false);
    page.setBandField("target_val",3);
    assert.equal(JSON.stringify(props.config.targetsList),before);
  }
});

test("旧档预算以含预留复验的计划数提示，未锁定时不可当作已确认上限", () => {
  const { props, page, exposed, events } = setup([{ mode: "maximize", name: "效率", path: "eff" }]);
  props.maxCalls = null;
  props.budget = { opening: 8, search: 11, confirmation: 2, verify_requested: 3, verify_used: 1 };
  assert.equal(page.plannedCalls.value, 24);
  assert.match(exposed.validate(), /上限/);
  assert.equal(events.length, 0);
  props.budget.opening = null;
  assert.equal(page.plannedCalls.value, null);
});

test("暂无结果树时提供当前配置路径，读取同一工程首份摘要不丢草稿", async () => {
  const { props, page, exposed } = setup([{ mode: "maximize", name: "功率", path: "Tables\\Power" }]);
  page.beginTarget("power");
  assert.deepEqual(page.options("power", page.draft.value.path), ["Tables\\Power"]);
  page.draft.value.path = "Tables";
  props.config.projectRevision = "revision1";
  await nextTick();
  assert.equal(exposed.pending.value, true);
  props.paths = ["Tables\\Pout"];
  assert.deepEqual(page.options("power", page.draft.value.path), ["Tables\\Pout"]);
  props.config.projectRevision = "revision2";
  await nextTick();
  assert.equal(exposed.pending.value, false);
});
