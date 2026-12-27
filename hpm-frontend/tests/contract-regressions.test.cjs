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
    "DEFAULT_ROLES", "boRoleValue", "setBoRole", "defaultBo", "sanitizeBo", "normalizeBo", "applySavedAlgo", "buildConfigPayload", "editorFor", "canUseDraft",
    "invalidateProjectRequests", "chooseOptimizer", "syncPath", "blankOptimization", "generateId", "projectPathKey", "applyProjectConfig", "isBoFrequencyTarget", "boGridIssue", "boConfigurationIssue",
    "renameTarget", "latestByAttempt", "historyInspectionPoint", "openConfigWorkspace", "checkStableTime", "saveConfig", "tryLoadConfig", "applyPrecheckRoles", "precheckBeforeStart", "errorText", "startOptimization",
  ], {
    configWorkspaceVisible: ref(false), configWorkspaceTab: ref("variables"),
    boMode: ref("standard"), importBackup: ref(null), validating: ref(false), draftBusy: ref(false), simpleForm: ref(null), pendingEdit: () => false,
    plan: { run: async () => ({ status: "ok", warnings: [], project: { revision: "a".repeat(64) } }) },
    dialog: { warning: ({ onPositiveClick }) => onPositiveClick() },
    config: { taskName: "预检测试", cstPath: "A.cst", env: { stableTime: 20 }, algo: { type: "BO-COLD" }, paramsList: [{ id: "x", name: "x", opt: true, max: 5 }],
      targetsList: [{ name: "value", path: "results", mode: "maximize" }] },
    projectLoading: ref(false), configBusy: ref(false), boundProject: "A.cst", activeWaveTab: ref(""),
    variablesLoading: ref(false), variableRequest: 0, historyRequest: 0, isLoadingHistory: ref(false),
    clearProjectResults() {}, fetchModelPreview() {},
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

test("收起简易面板后仍要确认预算，未核验通过不能启动", async () => {
  const calls = [];
  const page = optimization(async url => calls.push(url));
  page.boMode.value = "simple";
  await page.startOptimization();
  assert.equal(page.configWorkspaceVisible.value, true);
  page.plan.maxCalls = 3;
  page.plan.run = async () => ({ status: "blocked", errors: ["工程已变更"] });
  await page.startOptimization();
  assert.equal(page.validating.value, false);
  assert.deepEqual(calls, []);
});

test("有警告时取消启动或确认过程中切换工程都不能提交", async () => {
  const calls = [];
  const page = optimization(async url => calls.push(url));
  page.plan.run = async () => ({ status: "review", warnings: ["无结果树"], project: { revision: "a".repeat(64) } });
  page.dialog.warning = d => d.onAfterLeave();
  await page.startOptimization();
  page.dialog.warning = d => { page.config.cstPath = "B.cst"; d.onPositiveClick(); };
  await page.startOptimization();
  assert.deepEqual(calls, []);
});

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
  // 只读核验与费用确认都完成后才会进入原有预检。
  await new Promise(resolve => setImmediate(resolve));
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
  const submitted = page.buildConfigPayload().algo.bo;
  assert.equal(submitted.parameterDecimals, precision);
  assert.deepEqual(copy(submitted), saved.algo.bo);
}
test("保留两位小数的设置能保存、重载和再次提交", () => roundTrip(2));

test("同一位置更换 CST 文件也要清除旧管配置，提交时携带新文件版本", async () => {
  const page = optimization(async () => ({ data: {
    status: "project_changed", message: "文件变更", projectRevision: "next"
  } }));
  page.config.projectRevision = "previous";
  page.config.algo.bo.cavities = 12;
  await page.tryLoadConfig("A.cst");
  assert.equal(page.config.paramsList.length, 0);
  assert.equal(page.config.targetsList.length, 0);
  assert.ok(!page.config.algo.bo.cavities);
  assert.equal(page.buildConfigPayload().projectRevision, "next");
});

test("联合优化起振时间必填，旧版未启用的数值不能直接沿用，零和小数可用", async () => {
  const calls = [];
  const page = optimization(async url => calls.push(url));
  assert.equal(page.blankOptimization().env.stableTime, null);
  for (const stableTime of [null, undefined, "", false, -1, NaN, Infinity]) {
    page.config.env.stableTime = stableTime;
    await page.saveConfig();
    await page.startOptimization();
  }
  assert.deepEqual(calls, []);
  assert.equal(page.configWorkspaceVisible.value, true);
  assert.equal(page.configWorkspaceTab.value, "targets");
  const disabled = { env: { stableTime: 8, useStableTime: false } };
  page.applyProjectConfig(disabled, "A.cst");
  assert.equal(page.config.env.stableTime, null);
  assert.equal(disabled.env.useStableTime, false);
  for (const stableTime of [0, 0.125]) {
    page.applyProjectConfig({ env: { stableTime } }, "A.cst");
    assert.equal(page.checkStableTime(), true);
    assert.equal(page.buildConfigPayload().env.stableTime, stableTime);
    assert.equal(page.buildConfigPayload().env.useStableTime, true);
  }
});

test("单次求解的等待和轮询随新工程重置，配置提交保留自定义值，非正数在预检前拒绝", async () => {
  const calls = [];
  const page = optimization(async url => calls.push(url));
  const env = { ...page.blankOptimization().env, stableTime: 20 };
  assert.equal(env.solverTimeout, 1800);
  assert.equal(env.pollInterval, 15);
  page.config.env = { ...env, solverTimeout: 7200, pollInterval: 4 };
  assert.deepEqual(copy(page.buildConfigPayload().env), copy(page.config.env));
  for (const key of ["solverTimeout", "pollInterval"]) {
    page.config.env = { ...env, [key]: 0 };
    await page.startOptimization();
  }
  assert.deepEqual(calls, []);
});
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

async function waveAxis(name, extractMethod, key = name + "_curve") {
  const { waveformSeries } = await import("../src/utils/waveformSeries.js");
  let options;
  const page = handlers("DataCenter", ["renderSelectedWave"], { waveformSeries,
    selectedTask: ref({ config_json: { targetsList: [{ name, extractMethod }] } }),
    fetchedWaves: ref({ [key]: { x: [1, 2], y: [3, 4] } }),
    waveformChart: { clear() {}, setOption: value => { options = value; } },
    echarts: { graphic: { LinearGradient: class {} } },
    getChartTextColor() {}, getChartGridColor() {}, getTooltipStyle() {},
  });
  page.renderSelectedWave(key);
  return options.xAxis.name;
}
test("数据库波形区分英文频谱与时域曲线的横轴单位", async () => {
  assert.match(await waveAxis("FFT", "freq_peak"), /频率.*CST 原单位/);
  assert.match(await waveAxis("信号", "time_mean"), /时间.*CST 原单位/);
});
test("数据库中频域曲线按任务配置判断，兼容扫参键和旧记录", async () => {
  assert.match(await waveAxis("频率", "freq_peak"), /频率.*CST 原单位/);
  assert.match(await waveAxis("频率 (GHz)", "time_fft"), /GHz/);
  assert.match(await waveAxis("mainmode", "freq_peak", "mainmode"), /频率.*CST 原单位/);
  assert.match(await waveAxis("fft_signal", "time_mean"), /时间.*CST 原单位/);
  assert.match(await waveAxis("频谱", undefined), /频率.*CST 原单位/);
});

test("倍率仅缩放实际提取指标所在的轴，原始波形和缺失值保持不变", async () => {
  const { waveformSeries } = await import("../src/utils/waveformSeries.js");
  const raw = { x: [1, 1.01, 1.45], y: [5e6, null, 6e6] };
  for (const extractMethod of ["freq_peak", "time_fft", "bandwidth"]) {
    const shown = waveformSeries(raw, { extractMethod, multiplier: 1e3 });
    assert.deepEqual(shown.x, [1000, 1010, 1450]);
    assert.deepEqual(shown.y, raw.y);
    if (extractMethod === "time_fft") assert.match(shown.xName, /MHz/);
  }
  for (const extractMethod of ["time_mean", "freq_point"]) {
    const shown = waveformSeries(raw, { extractMethod, multiplier: 1e-6 });
    assert.deepEqual(shown.x, raw.x);
    assert.deepEqual(shown.y, [5, null, 6]);
  }
  const mhz = waveformSeries(raw, { extractMethod: "freq_peak", sourceFrequencyUnit: "MHz", multiplier: 1e-3 });
  assert.match(mhz.xName, /GHz/);
  assert.equal(mhz.x[0], 0.001);
  assert.match(waveformSeries(raw, { extractMethod: "time_fft", sourceFrequencyUnit: "MHz" }).xName, /MHz/);
  assert.deepEqual(raw, { x: [1, 1.01, 1.45], y: [5e6, null, 6e6] });
});

test("切换同名异路径工程隔离变量、旧角色、目标和迟到的配置请求", async () => {
  const delayed = {};
  const page = optimization(async (_url, { cstPath }) => new Promise(resolve => { delayed[cstPath] = resolve; }));
  page.config.algo.bo.roles.voltage = "x";
  page.config.algo.bo.cavities = 12;
  page.syncPath("D:/one/tube.cst");
  page.syncPath("D:/two/tube.cst");
  assert.equal(page.config.algo.type, "BO-COLD");
  assert.deepEqual(copy(page.config.paramsList), []);
  assert.deepEqual(copy(page.config.targetsList), []);
  assert.deepEqual(copy(page.config.algo.bo.roles), {});
  assert.equal(page.config.algo.bo.cavities, null);
  assert.equal(page.config.algo.bo.band.rescue, true);
  assert.equal(page.config.algo.bo.physics.workingRatio.enabled, true);
  delayed["D:/two/tube.cst"]({ data: { status: "success", config: { taskName: "new", cstPath: "d:/two/tube.cst" } } });
  delayed["D:/one/tube.cst"]({ data: { status: "success", config: { taskName: "stale" } } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page.config.taskName, "new");
  assert.equal(page.projectLoading.value, false);
});

test("新 BO 默认保留两位小数，细小变量不足两个网格点时拦截，关闭后保留原精度", () => {
  const page = optimization();
  const config = page.config;
  Object.assign(config.paramsList[0], { min: 0.00001, max: 0.00003, val: 0.00002 });
  assert.equal(page.buildConfigPayload().algo.bo.parameterDecimals, 2);
  assert.match(page.boConfigurationIssue(config), /不足两个网格点/);
  config.algo.bo.parameterDecimals = null;
  assert.equal(page.buildConfigPayload().algo.bo.parameterDecimals, null);
  assert.equal(page.boConfigurationIssue(config), "");
  config.algo.bo.parameterDecimals = 2;
  Object.assign(config.paramsList[0], { min: 0.28, max: 0.29 });
  assert.equal(page.boConfigurationIssue(config), "");
});

test("混合 BO 拒绝目标与派生字段重名、失效的角色或频率，以及非法倍率", () => {
  const page = optimization();
  const config = page.config;
  const extra = { mode: "display_only", path: "trace" };
  config.targetsList.push(extra);
  for (const name of ["axis", "error", "_bo", "x_curve", "value_fluc_rel", "value"]) {
    extra.name = name;
    assert.ok(page.boConfigurationIssue(config), name);
  }
  extra.name = "new";
  extra.multiplier = 0;
  assert.match(page.boConfigurationIssue(config), /倍率/);
  extra.multiplier = 1;
  config.algo.bo.roles.voltage = "old";
  assert.match(page.boConfigurationIssue(config), /old/);
  config.algo.bo.roles.voltage = "x";
  config.algo.bo.frequencyMetric = "new";
  assert.match(page.boConfigurationIssue(config), /所选频率/);
  Object.assign(extra, { mode: "target", tolerance: 20, extractMethod: "time_fft" });
  page.renameTarget(extra, "");
  page.renameTarget(extra, "fMHz");
  assert.equal(page.buildConfigPayload().algo.bo.frequencyMetric, "fMHz");
  assert.equal(page.boConfigurationIssue(config), "");
});

test("已有频率单位、调频指标与物理开关按任务导入，未声明单位兼容旧 GHz", () => {
  const page = optimization();
  const targetsList = [
    { name: "a", extractMethod: "freq_peak", sourceFrequencyUnit: "MHz", multiplier: 0.001 },
    { name: "b", extractMethod: "time_fft" },
  ];
  const saved = { targetsList, algo: { type: "BO-COLD", bo: { frequencyMetric: "a" } } };
  page.applyProjectConfig(saved, "A.cst");
  const payload = page.buildConfigPayload();
  assert.deepEqual(copy(payload.targetsList.map(t => t.sourceFrequencyUnit)), ["MHz", "GHz"]);
  assert.equal(payload.targetsList[0].multiplier, 0.001);
  assert.equal(payload.algo.bo.frequencyMetric, "a");
  assert.equal(payload.algo.bo.band.rescue, true);
  assert.equal(payload.algo.bo.physics.workingRatio.enabled, true);
  saved.algo.bo.band = { enabled: true, rescue: false, pullIn: true };
  saved.algo.bo.physics = { workingRatio: false };
  page.applyProjectConfig(saved, "A.cst");
  const bo = page.buildConfigPayload().algo.bo;
  assert.deepEqual([bo.band.rescue, bo.band.pullIn, bo.physics.workingRatio], [false, true, false]);
});

test("已有 BO 的显式档案、复算、工作比和居中参数可再次提交", () => {
  const page = optimization();
  const bo = {
    confirmationCount: 0, perturbation: 0.075, centeredSlot: true,
    slotParameters: { start: "a", end: "b", height: "c" },
    physics: { workingRatio: { rC: 4, rA: 8, n: 8, b: 0.13, f0: 4.2, multiplier: 0.15 } },
    llmAssist: { enabled: true, warmStart: { archive: false, laws: [["a", "b"]], windowTubes: ["tubeKey"] } },
    band: { rescue: false, pullIn: false }, trust: { shrink: true }, lock: { margin: 0, soft: 0 },
  };
  page.config.algo.bo = page.normalizeBo(bo);
  const sent = page.buildConfigPayload().algo.bo;
  for (const key of ["slotParameters", "confirmationCount", "perturbation"]) assert.deepEqual(copy(sent[key]), bo[key]);
  for (const [key, value] of Object.entries(bo.physics.workingRatio)) assert.equal(sent.physics.workingRatio[key], value);
  assert.deepEqual(copy(sent.llmAssist.warmStart.laws), [["a", "b"]]);
  assert.deepEqual(copy(sent.llmAssist.warmStart.windowTubes), ["tubeKey"]);
  assert.deepEqual([sent.band.rescue, sent.band.pullIn, sent.trust.shrink, sent.lock.margin, sent.lock.soft], [false, false, true, 0, 0]);
});

test("审查台按有效搜索排名定位，复算、无效点和缺波形的点不能覆盖它", () => {
  const page = optimization();
  const selected = page.historyInspectionPoint([
    { gen: 1, score: -4 },
    { gen: 2, score: -2 },
    { gen: 3, score: 1, has_waveform: false },
    { gen: 4, score: 3, is_valid: false },
    { gen: 5, score: 7, metrics: { _bo: { phase: "confirmation" } } },
  ]);
  assert.equal(selected.gen, 2);
});

test("自动噪声来源与固定值按当前工程保存，选点详情不会把稳定下限显示成零", async () => {
  const page = optimization();
  assert.equal(page.buildConfigPayload().algo.bo.gpAlpha, undefined);
  page.config.algo.bo.gpAlpha = .025;
  const saved = page.buildConfigPayload();
  page.applyProjectConfig(saved, "A.cst");
  assert.equal(page.config.algo.bo.gpAlpha, .025);
  assert.equal(page.config.algo.bo.roleMode, "project");
  page.applyProjectConfig({}, "B.cst");
  assert.equal(page.config.algo.bo.gpAlpha, null);
  const { gpTrainingRows } = await import("../src/utils/boPointAnalysis.js");
  const rows = gpTrainingRows({
    objective: { name: "x", count: 3, alpha: Math.sqrt(Number.EPSILON), noise_source: "sparse" },
    constraints: { f: { count: 12, alpha: .03, noise_source: "likelihood" } }
  });
  assert.match(rows[0].value, /1\.4901e-8.*样本不足/);
  assert.match(rows[1].value, /0\.03.*似然/);
});

test("GP 详情只显示选点时实际记录的各指标样本数、噪声和频率不确定度", async () => {
  const { gpTrainingRows } = await import("../src/utils/boPointAnalysis.js");
  assert.deepEqual(gpTrainingRows(null), []);
  const rows = gpTrainingRows({
    objective: { name: "P", count: 3, alpha: 0.01 },
    constraints: { "F (MHz)": { count: 15, alpha: 0.01 }, "A": { count: 0, alpha: null } },
    frequency: "F (MHz)", frequency_sd: 24.5,
  });
  assert.match(rows[0].value, /3 个训练样本.*α = 0.01/);
  assert.match(rows[1].value, /15 个训练样本/);
  assert.equal(rows[2].value, "0 个训练样本");
  assert.equal(rows[3].value, "24.5");
});

test("扫参缺失和失败项不画成零，数值零正常显示，参数与同名指标各取自己的值", () => {
  let chart;
  const row = (value, is_valid = true) => ({ metrics: { value, x: 42 }, params: { x: 0, value: 9 }, is_valid });
  const page = handlers("CstSweep", ["refreshScatterChart"], {
    allDataPool: { 1: row(null), 2: row(4, false), 3: row(0), 4: row(undefined), 5: row("bad") },
    scatterConfig: { xAxis: "param:x", yAxis: "metric:value", color: "metric:x" }, axisOptions: ref([]),
    getThemeColor() {}, getGridColor() {}, scatterChart: { setOption: value => { chart = value; } },
  });
  page.refreshScatterChart();
  assert.deepEqual(copy(chart.series[0].data.map(d => [d.id, ...d.value])), [["3", 0, 0, 42]]);
});

test("神经网络演化启动前拒绝无效代数、验证数量、时间及频率量纲", async () => {
  for (const [algo, online, target, reason] of [
    [{ nGen: null }, {}, {}, /正整数/],
    [{ popSize: 5.5 }, {}, {}, /正整数/],
    [{}, { kSamples: 21 }, {}, /验证样本数/],
    [{}, { stableTime: null }, {}, /时间轴/],
    [{}, {}, { multiplier: "-1" }, /乘数/],
    [{}, {}, { reference_scale: 0 }, /基准尺/],
    [{}, {}, { mode: "target", target_val: 0 }, /目标值/],
  ]) {
    const page = handlers("NeuralNet", ["startOptimization"], {
      torchAddonAvailable: ref(true), isModelLoaded: ref(true), currentParams: ref([{ min: 0, max: 1 }]),
      config: { algo: { popSize: 20, nGen: 20, ...algo }, online: { enable: true, stableTime: 0,
        kSamples: 1, targetsList: [{ name: "频率", extractMethod: "time_fft", ...target }], ...online } },
      message: { warning: note => note },
    });
    assert.match(await page.startOptimization(), reason);
  }
});

async function probabilities(pc, pm) {
  let payload;
  const page = handlers("NeuralNet", ["startOptimization"], {
    currentModelConfig: ref({ model_id: "pair" }),
    torchAddonAvailable: ref(true), isModelLoaded: ref(true), currentParams: ref([{ cstName: "x", min: 0, max: 1 }]),
    config: { online: { enable: false, targetsList: [] }, algo: { popSize: 20, nGen: 20, pc, pm, useAdaptiveMut: false } },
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
  const page = handlers("NeuralNet", ["applyModelConfig", "optimizableTargets", "outputOptions", "scaleParallelRow", "restoreHistoryTask"], {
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
