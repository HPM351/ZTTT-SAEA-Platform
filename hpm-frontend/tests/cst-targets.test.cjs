const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { parse, compileScript } = require("vue/compiler-sfc");
const helpers = import("../src/utils/cstTargets.js");

test("扫参按实际提取规则校验路径、非零倍率、扫描点数和使用中的数值", async () => {
  const { sweepInputError, sweepPointCount } = await helpers;
  const check = (p, t, fixed = 0) => sweepInputError({
    paramsList: [{ name: "x", isSweep: true, min: 0, ...p }, { name: "offset", val: fixed }],
    targetsList: [{ name: "x", path: "synthetic", ...t }],
  });
  assert.equal(check(), "");
  assert.equal(check({ points: "2", max: "-1" }, { multiplier: -1 }), "");
  assert.equal(sweepPointCount(), 1);
  for (const points of [null, true, "", 0, -1, 2.5, Infinity]) {
    assert.match(check({ points }), /扫描点数/);
    assert.equal(sweepPointCount(points), 0);
  }
  assert.match(check({ min: null }), /起点/);
  assert.match(check({ points: 2 }), /终点/);
  assert.match(check({}, {}, null), /固定值/);
  assert.match(check({}, { path: "  " }), /结果树路径/);
  for (const multiplier of [0, null, true, Infinity, "nan"]) {
    assert.match(check({}, { multiplier }), /量纲系数/);
  }
  for (const extractMethod of ["time_fft", "freq_peak"]) {
    assert.match(check({}, { extractMethod, multiplier: -1 }), /正数/);
  }
});
const freq = {
  quantity: "frequency", sourceUnit: "MHz", outputUnit: "GHz", extractMethod: "freq_peak",
  path: "  Results/Beam/Spectrum  ", target_val: 3.7, tolerance: .015,
};

test("功率、效率、频率按各自单位换算，禁止混合不同量纲", async () => {
  const { unitMultiplier, unitOptions } = await helpers;
  for (const [quantity, sourceUnit, outputUnit, factor] of [
    ["power", "GW", "MW", 1000], ["power", "W", "MW", 1e-6], ["power", "kW", "kW", 1],
    ["efficiency", "1", "%", 100], ["efficiency", "%", "1", .01],
    ["frequency", "Hz", "GHz", 1e-9], ["frequency", "GHz", "MHz", 1000],
    ["power", "Hz", "MW", null], ["frequency", null, "MHz", null],
  ]) assert.equal(unitMultiplier({ quantity, sourceUnit, outputUnit }), factor);
  assert.equal(unitOptions("frequency", true).find(o => o.value === "MHz").label, "μs → MHz");
});

test("优化定频按结果单位填写，扫参仅监控且不套用频带，未声明本管信息时拒绝提交", async () => {
  const { createCstTarget } = await helpers;
  const optimize = { targets: [] };
  const carrier = createCstTarget(freq, optimize);
  assert.equal(carrier.name, "频率 (GHz)");
  assert.equal(carrier.path, "Results/Beam/Spectrum");
  assert.equal(carrier.multiplier, .001);
  assert.equal(carrier.sourceFrequencyUnit, "MHz");
  assert.equal(carrier.mode, "target");
  assert.equal(carrier.target_val, 3.7);
  assert.equal(carrier.tolerance, .015);
  const sweep = createCstTarget({ ...freq, target_val: null, tolerance: null, extractMethod: "time_fft" },
    { sweep: true, targets: [] });
  assert.equal(sweep.display, carrier.name);
  assert.equal(sweep.sourceFrequencyUnit, "MHz");
  for (const key of ["target_val", "tolerance", "mode", "reference_scale"]) assert.ok(!(key in sweep));
  for (const changes of [{ path: " " }, { extractMethod: "time_mean" }, { sourceUnit: "W" },
    { target_val: null }, { tolerance: 0 }, { tolerance: NaN }]) {
    assert.throws(() => createCstTarget({ ...freq, ...changes }, optimize));
  }
  assert.throws(() => createCstTarget(freq, { targets: [carrier] }), /同名/);
  assert.throws(() => createCstTarget(freq, { targets: [], scored: true }), /基准尺/);
  assert.equal(createCstTarget({ ...freq, reference_scale: 2 }, { targets: [], scored: true }).reference_scale, 2);
});

test("编辑手动倍率或频谱来源后撤销失效的单位声明", async () => {
  const { createCstTarget, editMeasurement } = await helpers;
  for (const [key, value] of [["sourceFrequencyUnit", "Hz"], ["extractMethod", "time_fft"], ["multiplier", 1]]) {
    const target = createCstTarget(freq, { targets: [] });
    editMeasurement(target, key, value);
    assert.equal(target[key], value);
    for (const k of ["quantity", "sourceUnit", "outputUnit"]) assert.ok(!(k in target));
  }
});

function handlers(name, keys, env) {
  const filename = path.join(__dirname, "../src", name + ".vue");
  const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
  const declarations = compileScript(descriptor, { id: name }).scriptSetupAst.flatMap(n => n.declarations || []);
  const scope = vm.createContext(env);
  for (const key of keys) {
    const { start, end } = declarations.find(d => d.id.name === key).init;
    scope[key] = vm.runInContext("(" + descriptor.scriptSetup.content.slice(start, end) + ")", scope);
  }
  return scope;
}

test("新增前更换结果单位，同时换算已填的频率、容差和评分尺度", async () => {
  const page = handlers("components/CstTargetBuilder", ["choose", "setOutput", "setMethod", "add"], {
    ...await helpers, draft: { value: null }, props: { targets: [], scored: true },
    message: { warning: assert.fail }, emit(_, t) { page.added = t; },
  });
  page.choose("frequency");
  assert.equal(page.draft.value.sourceUnit, null);
  assert.equal(page.draft.value.target_val, null);
  Object.assign(page.draft.value, freq, { reference_scale: .013 });
  page.setOutput("MHz");
  page.setMethod("time_fft");
  assert.equal(page.draft.value.sourceUnit, null);
  page.draft.value.sourceUnit = "GHz";
  page.add();
  assert.equal(page.added.multiplier, 1000);
  assert.equal(page.added.target_val, 3700);
  assert.equal(page.added.tolerance, 15);
  assert.equal(page.added.reference_scale, 13);
  assert.equal(page.draft.value, null);
});

for (const sweep of [false, true]) {
  test((sweep ? "扫参" : "优化") + "新增目标保留原手填内容并在保存回读时保留单位", async () => {
    const { createCstTarget } = await helpers;
    const old = { name: "Custom", mode: "maximize", path: "Result/A", multiplier: .75, extractMethod: "time_mean" };
    const config = { targetsList: [{ ...old }], algo: { bo: { physics: {} } } };
    const page = handlers(sweep ? "views/CstSweep" : "views/CstOpt",
      sweep ? ["addTarget", "sweepPayload", "blankSweep", "applySweepConfig"] :
        ["addTarget", "buildConfigPayload", "editorFor", "applyProjectConfig"], {
        importBackup: { value: null },
        config, sweepPathKey: s => s, resetSweepAxes() {}, projectPathKey: s => s, activeWaveTab: {},
        isColdBo: { value: false }, generateId: () => "new", applySavedAlgo() {},
        blankOptimization: () => ({ algo: {} }),
      });
    const target = createCstTarget({ quantity: "power", sourceUnit: "W", outputUnit: "MW",
      extractMethod: "time_mean", path: "Result/B" }, { sweep, targets: config.targetsList });
    page.addTarget(target);
    assert.deepEqual(config.targetsList[0], old);
    if (!sweep) config.targetsList[0].require_extremum = true;
    const sent = sweep ? page.sweepPayload() : page.buildConfigPayload();
    if (!sweep) {
      assert.equal(sent.targetsList[0].require_extremum, undefined);
      assert.equal(config.targetsList[0].require_extremum, true);
    }
    (sweep ? page.applySweepConfig : page.applyProjectConfig)(sent, "tube.cst");
    assert.equal(config.targetsList[0].multiplier, .75);
    assert.equal(config.targetsList[1].name, "功率 (MW)");
    for (const [key, value] of Object.entries(target)) assert.equal(config.targetsList[1][key], value);
    page.addTarget();
    assert.equal(config.targetsList[2].path, "");
    assert.ok(!config.targetsList[2].quantity);
  });
}
