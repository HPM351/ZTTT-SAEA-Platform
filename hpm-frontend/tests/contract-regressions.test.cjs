const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { parse, compileScript } = require("vue/compiler-sfc");

const unexpectedError = text => { throw new Error(text); };

// Execute the view's actual setup declarations with in-memory HTTP replies.
function handlers(view, names, bindings) {
  const filename = path.join(__dirname, "../src/views", view + ".vue");
  const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
  const declarations = compileScript(descriptor, { id: view }).scriptSetupAst.flatMap(n => n.declarations || []);
  const scope = vm.createContext({ API_BASE: "/api", message: { success() {}, loading() {}, warning() {}, error: unexpectedError }, ...bindings });
  for (const name of names) {
    const { start, end } = declarations.find(d => d.id.name === name).init;
    scope[name] = vm.runInContext("(" + descriptor.scriptSetup.content.slice(start, end) + ")", scope);
  }
  return scope;
}

const ref = value => ({ value });
const copy = value => JSON.parse(JSON.stringify(value));
function optimization(post) {
  const page = handlers("CstOpt", [
    "DEFAULT_ROLES", "boRoleValue", "setBoRole", "defaultBo", "sanitizeBo", "normalizeBo", "applySavedAlgo", "buildConfigPayload",
    "saveConfig", "tryLoadConfig", "applyPrecheckRoles", "precheckBeforeStart", "errorText", "startOptimization",
  ], {
    config: { cstPath: "A.cst", algo: { type: "BO-COLD" }, paramsList: [{ id: "x", name: "x", opt: true, max: 5 }],
      targetsList: [{ name: "value" }] },
    axios: { post }, route: { query: {} }, configRequest: 0, isPageUnmounting: false, sortVariables() {},
    isColdBo: ref(true), prechecking: ref(false), isResuming: ref(false), isRunning: ref(false),
    logs: ref([]), scrollToBottom() {}, pauseState: ref("none"), islandState: null, currentGen: ref(0),
    runtimeTotal: ref(0), bestMetrics: {}, trendAxisData: [], trendSeriesData: {}, scatterDataArrayRaw: [],
    allDataPool: {}, telemetryData: {}, autoTrackLatest: ref(true), inspectGen: ref(1), inspectInd: ref(1),
    setDefaultScatterAxes() {}, initCharts() {}, inspectorChart: null, currentTaskId: ref(null),
    displayedTaskId: ref(null), connectWebSocket() {},
  });
  page.config.algo.bo = page.defaultBo();
  return page;
}

async function delayedPrecheck(edit) {
  let finish;
  const requests = [];
  const page = optimization(async (url, data) => {
    requests.push({ url, data: copy(data) });
    if (url === "/api/precheck") return new Promise(resolve => { finish = resolve; });
    return { data: { status: "success", task_id: "sim_fixture" } };
  });
  page.config.algo.bo.llmAssist.enabled = true;
  const pending = page.startOptimization();
  assert.equal(requests[0].url, "/api/precheck");
  edit(page.config);
  finish({ data: { precheck: { state: "passed", precheckId: "a".repeat(32), roles: [{ role: "voltage", name: "x" }] } } });
  await pending;
  assert.equal(page.prechecking.value, false);
  return { requests, config: page.config };
}

test("预检通过且配置未变时，提交同一工程和确认过的映射", async () => {
  const { requests } = await delayedPrecheck(() => {});
  assert.deepEqual(requests.map(r => r.url), ["/api/precheck", "/api/start_optimization"]);
  const submitted = requests[1].data;
  assert.equal(submitted.cstPath, "A.cst");
  assert.equal(submitted.algo.bo.precheckDecision, "passed");
  assert.equal(submitted.algo.bo.precheckId, "a".repeat(32));
  assert.equal(submitted.algo.bo.roles.voltage, "x");
});

for (const [change, edit] of [
  ["切换到 B 工程", config => { config.cstPath = "B.cst"; }],
  ["修改同一工程的变量上限", config => { config.paramsList[0].max = 7; }],
]) {
  test("预检期间" + change + "应丢弃过期响应", async () => {
    const { requests, config } = await delayedPrecheck(edit);
    assert.deepEqual(requests.map(r => r.url), ["/api/precheck"]);
    assert.equal(config.algo.bo.roles.voltage, undefined);
  });
}

async function roundTrip(precision) {
  let saved;
  const page = optimization(async (url, payload) => {
    if (url === "/api/save_config") saved = copy(payload);
    else assert.equal(url, "/api/load_config");
    return { data: { status: "success", config: saved } };
  });
  page.config.algo.bo.parameterDecimals = precision;
  await page.saveConfig();
  page.config.algo.bo.parameterDecimals = precision === 2 ? null : 2;
  await page.tryLoadConfig(page.config.cstPath);
  assert.equal(page.config.algo.bo.parameterDecimals, precision);
  assert.equal(page.buildConfigPayload().algo.bo.parameterDecimals, precision);
}
test("保留两位小数的设置能保存、重载和再次提交", () => roundTrip(2));
test("关闭两位小数后重载仍保持关闭", () => roundTrip(null));

test("手动选回默认角色后，提交的映射应与界面一致", () => {
  const page = optimization();
  const name = page.DEFAULT_ROLES.voltage;
  page.config.paramsList.push({ name, opt: true });
  page.setBoRole("voltage", "x");
  page.setBoRole("voltage", name);
  assert.equal(page.boRoleValue("voltage"), name);
  assert.equal(page.buildConfigPayload().algo.bo.roles?.voltage, name);
});

function waveAxis(name, extractMethod, key = name + "_curve") {
  let options;
  const page = handlers("DataCenter", ["renderSelectedWave"], {
    selectedTask: ref({ config_json: { targetsList: [{ name, extractMethod }] } }),
    fetchedWaves: ref({ [key]: { x: [1, 2], y: [3, 4] } }),
    waveformChart: { clear() {}, setOption: value => { options = value; } },
    echarts: { graphic: { LinearGradient: class {} } },
    getChartTextColor() {}, getChartGridColor() {}, getTooltipStyle() {},
  });
  page.renderSelectedWave(key);
  return options.xAxis.name;
}
test("数据库波形区分英文频谱与时域曲线的横轴单位", () => {
  assert.match(waveAxis("FFT", "freq_peak"), /GHz/);
  assert.match(waveAxis("信号", "time_mean"), /ns/);
});
test("数据库中频域曲线按任务配置判断，兼容扫参键和旧记录", () => {
  assert.match(waveAxis("频率", "freq_peak"), /GHz/);
  assert.match(waveAxis("频率 (GHz)", "time_fft"), /GHz/);
  assert.match(waveAxis("mainmode", "freq_peak", "mainmode"), /GHz/);
  assert.match(waveAxis("fft_signal", "time_mean"), /ns/);
  assert.match(waveAxis("频谱", undefined), /GHz/);
});

test("扫参缺失和失败项不画成零，数值零正常显示", () => {
  let chart;
  const row = (value, is_valid = true) => ({ metrics: { value }, params: { x: 0 }, is_valid });
  const page = handlers("CstSweep", ["refreshScatterChart"], {
    allDataPool: { 1: row(null), 2: row(4, false), 3: row(0), 4: row(undefined), 5: row("bad") },
    scatterConfig: { xAxis: "x", yAxis: "value", color: "value" }, axisOptions: ref([]),
    getThemeColor() {}, getGridColor() {}, scatterChart: { setOption: value => { chart = value; } },
  });
  page.refreshScatterChart();
  assert.deepEqual(copy(chart.series[0].data.map(d => [d.id, ...d.value])), [["3", 0, 0, 0]]);
});

async function probabilities(pc, pm) {
  let payload;
  const page = handlers("NeuralNet", ["startOptimization"], {
    currentModelConfig: ref({ model_id: "pair" }),
    torchAddonAvailable: ref(true), isModelLoaded: ref(true), currentParams: ref([{ cstName: "x", min: 0, max: 1 }]),
    config: { online: { enable: false, targetsList: [] }, algo: { pc, pm, useAdaptiveMut: false } },
    historyRequest: null, isRunning: ref(false), currentGen: ref(0), replayNotice: ref(""), onlineLossData: {},
    bestGlobalMetrics: ref({}), parallelData: [], paretoData: [], boxplotData: [], boxplotChart: null,
    onlineLogs: ref([]), currentTaskId: ref(null), islandState: null, connectWebSocket() {},
    fetch: async (url, options) => {
      assert.equal(url, "/api/nn/start_evolve");
      payload = JSON.parse(options.body);
      return { ok: true, json: async () => ({ status: "success", task_id: "nn_fixture" }) };
    },
  });
  await page.startOptimization();
  assert.equal(payload.use_adaptive_mut, false);
  return [payload.pc, payload.pm];
}
test("神经网络演化保留非零概率且空值使用默认值", async () => {
  assert.deepEqual(await probabilities(1, .4), [1, .4]);
  assert.deepEqual(await probabilities(null, null), [.7, .2]);
});
test("神经网络演化提交明确输入的零概率", async () => {
  assert.deepEqual(await probabilities(0, 0), [0, 0]);
});

async function replay(modelId, legacy = false) {
  const model = (model_id, inputs, outputs) => ({
    model_id, meta: {}, outputs: outputs.map(name => ({ name })),
    input_features: inputs.map(cst_name => ({ cst_name, min: 0, max: 10 })),
  });
  const models = { A: model("A", ["x", "y"], ["result", "cost"]), B: model("B", ["u", "v"], ["gain", "loss"]) };
  const sample = { gen_index: 1, params_json: { x: 2, y: 3 }, metrics_json: { result: 7, cost: 4 } };
  const warnings = [], plotted = [];
  const page = handlers("NeuralNet", ["applyModelConfig", "optimizableTargets", "restoreHistoryTask"], {
    historyTasks: ref([{ id: "nn_A", config_json: legacy ? {} : { model_id: "A" } }]),
    AbortController, historyRequest: null, selectedHistoryTaskId: ref("nn_A"), replayNotice: ref(""),
    config: { algo: {}, online: {} }, currentModelConfig: ref(null), currentModelMeta: ref({}),
    currentParams: ref([]), isModelLoaded: ref(false), scanX: ref(), scanY: ref(), scanZ: ref(),
    computed: get => ({ get value() { return get(); } }), currentGen: ref(0),
    parallelData: [], paretoData: [], boxplotData: [], clearAllData() {}, updateScatterChart() {}, updateBoxplotChart() {},
    parallelChart: { setOption: options => plotted.push(...copy(options.series[0].data)) },
    message: { loading: () => ({ destroy() {} }), success() {}, warning: text => warnings.push(text), error: unexpectedError },
    fetch: async url => url.endsWith("/nn_logs") ? { ok: false, status: 404 }
      : { ok: true, json: async () => ({ individuals: [sample] }) },
  });
  page.applyModelConfig(models[modelId]);
  await page.restoreHistoryTask();
  return { plotted, warned: Boolean(warnings.length || page.replayNotice.value) };
}

test("历史回放按匹配模型的输入和输出顺序绘图", async () => {
  assert.deepEqual(await replay("A"), { plotted: [[2, 3, 4, 7]], warned: false });
});
test("跨模型回放应提示字段不匹配且不绘制伪零值", async () => {
  const { plotted, warned } = await replay("B");
  const allZero = plotted.some(row => row.length && row.every(value => value === 0));
  assert.deepEqual({ warned, allZero }, { warned: true, allZero: false });
});

test("无模型编号的历史按字段匹配，缺失时提示并跳过", async () => {
  assert.deepEqual(await replay("A", true), { plotted: [[2, 3, 4, 7]], warned: false });
  assert.deepEqual(await replay("B", true), { plotted: [], warned: true });
});
