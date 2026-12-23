const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { parse, compileScript } = require("vue/compiler-sfc");

const filename = path.join(__dirname, "../src/views/NeuralNet.vue");
const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
const declarations = compileScript(descriptor, { id: "nn-portability" }).scriptSetupAst.flatMap(n => n.declarations || []);
const ref = value => ({ value });
const model = (opts = {}) => ({
  model_id: "other-tube", input_features: ["x", "y"].map(cst_name => ({ cst_name, min: 0, max: 2 })),
  outputs: [{ name: "Frequency", display: "频率(MHz)", model_index: 1 },
            { name: "Power", display: "功率(MW)", model_index: 0, needs_inverse: false, scale_factor: 1 }],
  ...opts,
});

function view() {
  const page = vm.createContext({
    currentModelConfig: ref(), currentModelMeta: ref({}), currentParams: ref([]),
    config: { algo: {}, online: {} }, scanX: ref(), scanY: ref(), scanZ: ref(), API_BASE: "/api",
    modelSwitching: ref(false), isPageUnmounting: false, isModelLoaded: ref(false),
    computed: fn => ({ get value() { return fn(); } }), getTooltipStyle() { return {}; },
    message: { success() {}, loading() {}, error(text) { throw Error(text); } },
    surfaceChart: { setOption: option => { page.rendered = option; } },
    fetch: async (_, options) => {
      page.sent = JSON.parse(options.body);
      return { ok: true, json: async () => ({ surface_data: [[0, 0, 4.5]] }) };
    },
  });
  for (const name of ["applyModelConfig", "optimizableTargets", "outputOptions", "frequencyUnit", "generate3DScan", "formatPower"]) {
    const { start, end } = declarations.find(d => d.id.name === name).init;
    page[name] = vm.runInContext("(" + descriptor.scriptSetup.content.slice(start, end) + ")", page);
  }
  return page;
}

test("扫描与功率显示保留模型原始通道和显式单位", async () => {
  const page = view();
  page.applyModelConfig(model());
  page.scanZ.value = "Power";
  await page.generate3DScan();
  assert.equal(page.sent.model_id, "other-tube");
  assert.equal(page.sent.target_index, 0);
  assert.equal(page.sent.needs_inverse, false);
  assert.equal(page.rendered.series[0].data[0][2], 4.5);
  assert.equal(page.rendered.zAxis3D.name, "功率(MW)");
  assert.equal(page.formatPower(4.5), "4.50 MW");
  page.scanZ.value = "Frequency";
  await page.generate3DScan();
  assert.equal(page.sent.target_index, 1);
  assert.equal(page.frequencyUnit.value, "MHz");
});

test("换模型时不保留前一个模型的目标频率，也不代填其他管子的频率", () => {
  const page = view();
  page.applyModelConfig(model({ meta: { target_freq: 4810 } }));
  assert.equal(page.config.algo.targetFreq, 4810);
  assert.equal(page.config.online.targetsList[0].target_val, 4810);
  page.applyModelConfig(model());
  assert.equal(page.config.algo.targetFreq, null);
  assert.equal(page.config.online.targetsList[0].target_val, null);
  assert.equal(page.currentModelMeta.value.targetFreq, null);
});

test("旧模型的迟到响应不能覆盖新模型图表", async () => {
  const page = view();
  page.applyModelConfig(model());
  page.config.online.cstPath = "old-project.cst";
  const pending = page.generate3DScan();
  page.applyModelConfig(model({ model_id: "new" }));
  await pending;
  assert.equal(page.rendered, undefined);
  assert.equal(page.config.online.cstPath, "");
});

test("已换算的演化结果与原始扫描结果只换算一次", async () => {
  const page = view();
  const bundle = model();
  bundle.outputs[1].scale_factor = 1e-6;
  page.applyModelConfig(bundle);
  page.config.online.targetsList[1].multiplier = 1e-6;
  assert.equal(page.formatPower(4.5), "4.50 MW");
  assert.equal(page.outputOptions.value[1].chartScale, 1);
  page.scanZ.value = "Power";
  await page.generate3DScan();
  assert.equal(page.rendered.series[0].data[0][2], 4.5e-6);
});

test("旧效率模型只为标有百分号且未指定倍率的输出推断换算", () => {
  const page = view();
  const efficiency = { name: "Efficiency", display: "效率(%)" };
  page.applyModelConfig(model({ outputs: [{ ...efficiency, display: "Output" }] }));
  assert.equal(page.config.online.targetsList[0].multiplier, 1);
  assert.equal(page.outputOptions.value[0].chartScale, 1);
  page.applyModelConfig(model({ outputs: [efficiency] }));
  assert.equal(page.config.online.targetsList[0].multiplier, 100);
  page.applyModelConfig(model({ outputs: [{ ...efficiency, scale_factor: 1 }] }));
  assert.equal(page.config.online.targetsList[0].multiplier, 1);
});
