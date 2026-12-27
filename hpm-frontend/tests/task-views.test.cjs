const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { pathToFileURL } = require("node:url");
const { parse, compileScript } = require("vue/compiler-sfc");

// The shared helpers that say what a task's "score" is (the pages import them; the loader below needs them as bindings).
const boScore = () => import(pathToFileURL(path.join(__dirname, "../src/utils/boScore.js")).href);
// The shared point helpers (the page imports them; the loader below needs them as bindings).
const boPointAnalysis = () => import(pathToFileURL(path.join(__dirname, "../src/utils/boPointAnalysis.js")).href);

// Run the page's event handlers with a mock transport and controlled reply order.
// Reading the SFC AST keeps the test on the same handlers as the production template.
// App.vue sits beside the views folder, so it is loaded with "" as the folder.
function loadHandlers(view, names, bindings, folder = "views") {
  const filename = path.join(__dirname, "../src", folder, view + ".vue");
  const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
  const script = compileScript(descriptor, { id: view });
  const declarations = script.scriptSetupAst.flatMap(node => node.declarations || []);
  const context = vm.createContext({ ...bindings, AbortController, API_BASE: "/api" });
  for (const name of names) {
    const declaration = declarations.find(item => item.id.name === name);
    assert.ok(declaration, "Missing handler " + name);
    const { start, end } = declaration.init;
    const source = descriptor.scriptSetup.content.slice(start, end);
    context[name] = vm.runInContext("(" + source + ")", context);
  }
  return context;
}

const ref = value => ({ value });
const message = { warning() {}, success() {}, loading() {}, error: assert.fail };

for (const view of ["CstSweep", "CstOpt"]) {
  test(view + " can stop only its own acknowledged task", async () => {
    const sent = [];
    const page = loadHandlers(view, ["stopOptimization"], {
      currentTaskId: ref(null), logs: ref([]), message, scrollToBottom() {},
      axios: {
        get: async () => ({ data: { status: "success", task_id: "nn_elsewhere" } }),
        post: async url => {
          sent.push(url);
          return { data: { status: "success" } };
        },
      },
    });
    await page.stopOptimization();
    assert.deepEqual(sent, []);
    page.currentTaskId.value = "owned";
    await page.stopOptimization();
    assert.deepEqual(sent, ["/api/stop_optimization/owned"]);
  });
}

test("starting a new sweep replaces the previous sweep's samples", async () => {
  const page = loadHandlers("CstSweep", ["clearSweepResults", "resetSweepAxes", "sweepPayload", "startSweep"], {
    config: { cstPath: "fixture", env: { useStableTime: false }, paramsList: [{ name: "x", isSweep: true, min: 0 }],
      targetsList: [{ name: "P", path: "synthetic" }] },
    sweepInputError: (await import("../src/utils/cstTargets.js")).sweepInputError,
    activeWaveTab: ref(""), scatterConfig: {}, sweepLoading: ref(false),
    allDataPool: { 1: {}, 2: {}, 3: {} }, currentSweepIdx: ref(3), inspectIdx: ref(3),
    currentTaskId: ref(null), isRunning: ref(false), islandState: null, logs: ref([]),
    inspectorChart: null, scatterChart: null, sweepInspectorRequestToken: 0, message,
    connectWebSocket() {},
    axios: { post: async () => ({ data: { status: "success", task_id: "sweep_new" } }) },
  });
  await page.startSweep();
  assert.deepEqual(Object.keys(page.allDataPool), []);
  assert.equal(page.currentSweepIdx.value, 0);
  assert.equal(page.currentTaskId.value, "sweep_new");
  assert.equal(page.scatterConfig.xAxis, "metric:P");
  assert.equal(page.activeWaveTab.value, "P");
});

function sweepPage(post) {
  const warnings = [];
  const page = loadHandlers("CstSweep", ["blankSweep", "sweepPathKey", "resetSweepAxes", "applySweepConfig",
    "syncSweepPath", "clearSweepResults", "sortParamsList", "sweepPayload", "saveConfig", "readFromCST"], {
    config: {}, sweepRequest: 0, boundSweepPath: "", sweepLoading: ref(false), isPageUnmounting: false,
    isRunning: ref(false), activeWaveTab: ref(""), scatterConfig: {}, logs: ref([]),
    allDataPool: {}, currentSweepIdx: ref(0), inspectIdx: ref(1), sweepInspectorRequestToken: 0,
    inspectorChart: null, scatterChart: null, fetchModelPreview() {},
    axios: { post }, message: { ...message, info() {}, warning: note => warnings.push(note) }, warnings,
  });
  page.applySweepConfig({}, "");
  return page;
}

test("fresh sweeps have no tube defaults and changing projects removes explicit settings from the previous one", async () => {
  const page = sweepPage(async () => ({ data: { status: "not_found", projectRevision: "fresh" } }));
  assert.deepEqual(snapshot(page.config.targetsList), []);
  assert.deepEqual(snapshot(page.config.env), { useStableTime: true, stableTime: 20 });
  const env = { useStableTime: false, stableTime: 0.0002, pollInterval: 1 };
  page.applySweepConfig({ paramsList: [{ name: "v" }], targetsList: [{ name: "custom" }],
    projectRevision: "original", env }, "D:/old/tube.cst", "sweep_previous");
  page.allDataPool[8] = { metrics: { custom: 5 } };
  assert.deepEqual(snapshot(page.sweepPayload().env), env);
  assert.equal(page.sweepPayload().projectRevision, "original");
  assert.equal("selectedHistoryTask" in page.sweepPayload(), false);
  await page.syncSweepPath("D:/new/tube.cst");
  assert.deepEqual(snapshot([page.config.paramsList, page.config.targetsList, page.allDataPool]), [[], [], {}]);
  assert.equal(page.sweepPayload().projectRevision, "fresh");
  assert.equal(page.config.env.useStableTime, true);
  assert.equal(page.activeWaveTab.value, "");
  page.axios.post = async (_url, saved) => {
    assert.equal(saved.projectRevision, "fresh");
    return { data: { status: "success", projectRevision: "saved" } };
  };
  await page.saveConfig();
  assert.equal(page.sweepPayload().projectRevision, "saved");
});

test("sweep loader rejects stale A-B-A variable replies and mismatched project revisions", async () => {
  let old;
  const page = sweepPage(async (url, { cstPath }) => {
    if (url.endsWith("/parse_cst_params")) return new Promise(resolve => { old = resolve; });
    return { data: { status: "success", projectRevision: "latest", config: {
      cstPath, configType: "sweep", targetsList: [{ name: "f" }], paramsList: [{ name: "actual" }],
      env: { useStableTime: true, stableTime: 0.125 },
    } } };
  });
  await page.syncSweepPath("A.cst");
  const pending = page.readFromCST();
  await page.syncSweepPath("B.cst");
  await page.syncSweepPath("A.cst");
  old({ data: { status: "success", params: { stale: 99 }, projectRevision: "old" } });
  await pending;
  assert.equal(page.config.paramsList[0].name, "actual");
  assert.equal(page.sweepPayload().env.stableTime, 0.125);
  assert.equal(page.sweepPayload().projectRevision, "latest");
  page.axios.post = async () => ({ data: { status: "success", params: { tiny: 0.000003 }, projectRevision: "new" } });
  await page.readFromCST();
  assert.equal(page.config.paramsList[0].val, 0.000003);
  assert.equal(page.config.targetsList.length, 0);
  assert.equal(page.config.projectRevision, "new");
  assert.match(page.warnings[0], /工程文件已变化/);
  page.axios.post = async () => ({ data: { status: "project_changed", message: "replaced", projectRevision: "replaced" } });
  await page.syncSweepPath("A.cst", true);
  assert.equal(page.config.paramsList.length, 0);
  assert.equal(page.config.projectRevision, "replaced");
  assert.equal(page.warnings[1], "replaced");
});

test("archive resume honors the baseline checkpoint and submits only the corrected paths", async () => {
  const task = { id: "sim_a", has_checkpoint: true, status: "stopped" };
  const events = [], posts = [];
  const page = loadHandlers("DataCenter", ["isResumable", "resumeTask", "resumeBaseline"], {
    API_BASE: "/api", workspaceRequests: new AbortController(), tasks: ref([task]), resumingTaskId: ref(null),
    baselineDialog: ref({ open: id => events.push(id), close: () => events.push("closed"), fail: msg => events.push(msg) }),
    message: { success() {}, error: msg => assert.fail(msg) }, fetchTasks() {},
    axios: {
      get: async url => {
        assert.equal(url, "/api/bo/baseline_review/sim_a");
        return { data: { baseline_review: { targets: [] } } };
      },
      post: async (url, data) => {
        assert.equal(url, "/api/resume_optimization/sim_a");
        posts.push(JSON.parse(JSON.stringify(data)));
        if (posts.length === 1) throw { response: { data: { detail: "请重试" } } };
        return { data: { status: "success" } };
      },
    },
  });
  await page.resumeTask(task);
  assert.deepEqual(events, ["sim_a"]);
  assert.equal(posts.length, 0);
  await page.resumeBaseline(task.id, {});
  await page.resumeBaseline(task.id, { P: "new" });
  assert.deepEqual(events, ["sim_a", "请重试", "closed"]);
  assert.deepEqual(posts, [{ paths: {} }, { paths: { P: "new" } }]);
});

test("a workspace switch drops the archive selection and does not open a matching id from the old URL", async () => {
  const pending = [], replacements = [];
  const page = loadHandlers("DataCenter", ["onWorkspaceChanged", "fetchTasks", "selectTask"], {
    route: { query: { taskId: "same", filter: "all" } }, router: { replace: value => replacements.push(value) },
    baselineDialog: ref(null),
    workspaceRequests: new AbortController(), taskListRequest: null, taskListLoading: ref(false), taskListError: ref(""),
    consumedRouteTaskId: "", tasks: ref([{ id: "same" }]), aiPanelVisible: ref(true), exportingTaskId: ref("same"), resumingTaskId: ref(null),
    selectedTaskId: ref("same"), selectedTask: ref({ id: "same" }), activeMainTab: ref("data"), taskFilter: ref("all"),
    individualData: ref(["old"]), columns: ref([]), selectedTaskStats: {}, currentViewingInd: ref("old"),
    showWaveformModal: ref(true), fetchedWaves: ref({ old: true }), waveformChart: null, nnLogChart: null,
    isLogArchive: ref(false), isNnTask: ref(false), taskRequest: new AbortController(), waveformRequest: new AbortController(),
    llmCalls: ref([]), activeLlmCallId: ref(1), activeLlmCall: ref({}), llmCallCache: new Map([[1, "old"]]),
    syncMainTabsCapsule() {}, axios: { get: () => new Promise(resolve => pending.push(resolve)) },
  });
  const previous = page.fetchTasks();
  const old = [page.taskListRequest, page.taskRequest, page.waveformRequest, page.workspaceRequests];
  const current = page.onWorkspaceChanged();
  assert.ok(old.every(item => item.signal.aborted));
  assert.deepEqual([page.tasks.value.length, page.selectedTask.value, page.individualData.value.length, page.llmCallCache.size,
    page.aiPanelVisible.value, page.showWaveformModal.value], [0, null, 0, 0, false, false]);
  assert.equal(replacements[0].query.taskId, undefined);
  assert.equal(replacements[0].query.filter, "all");
  pending[1]({ data: [{ id: "same", name: "new" }] });
  await current;
  pending[0]({ data: [{ id: "same", name: "old" }] });
  await previous;
  assert.equal(page.selectedTaskId.value, null);
  assert.equal(page.tasks.value[0].name, "new");
});

test("the home page drops old task and record responses when the workspace changes", async () => {
  const pending = [];
  let refreshes = 0, clears = 0;
  const page = loadHandlers("Home", ["onWorkspaceChanged", "fetchRecentTasks", "fetchTubeRecords"], {
    workspaceRequests: new AbortController(), recentWindow: { total: 3 }, RECENT_DAYS: 7,
    windowTasks: ref(["old"]), recentTasks: ref(["old"]), tubeRecords: ref({ old: true }), recordLoadState: ref("ready"),
    syncHiddenState() {}, readHiddenIds: () => [], fetchLatestConvergence() { clears++; }, refreshHomePage() { refreshes++; },
    axios: { get: () => new Promise(resolve => pending.push(resolve)) },
  });
  const previous = [page.fetchRecentTasks(), page.fetchTubeRecords()];
  page.onWorkspaceChanged();
  assert.deepEqual([refreshes, clears, page.recentWindow.total, page.recentWindow.loading], [1, 1, "—", false]);
  for (const resolve of pending) resolve({ data: { status: "success", tasks: [{ id: "old" }] } });
  await Promise.all(previous);
  assert.deepEqual([page.recentTasks.value.length, page.windowTasks.value.length, page.tubeRecords.value, page.recordLoadState.value], [0, 0, null, "loading"]);
});

test("late archive responses cannot replace the newly selected task", async () => {
  const pending = new Map();
  // the score column comes from the shared helper; it is not what this test is about
  const page = loadHandlers("DataCenter", ["scoreColumn", "selectTask"], {
    ...await boScore(), formatScore: String,
    selectedTaskId: ref(null), selectedTask: ref(null), activeMainTab: ref("data"),
    individualData: ref([]), columns: ref([]), selectedTaskStats: {}, currentViewingInd: ref(null),
    showWaveformModal: ref(false), fetchedWaves: ref({}), waveformChart: null, nnLogChart: null,
    isLogArchive: ref(false), isNnTask: ref(false), taskRequest: null, waveformRequest: null,
    // the model-call listing is fetched alongside on the same signal; it is not what this test is about
    llmCalls: ref([]), activeLlmCallId: ref(null), activeLlmCall: ref(null), llmCallCache: new Map(),
    fetchLlmCalls: () => {}, syncMainTabsCapsule: () => {},
    message, axios: { get: url => new Promise(resolve => pending.set(url, resolve)) },
  });
  const first = page.selectTask({ id: "A" });
  const second = page.selectTask({ id: "B" });
  for (const [id, request] of [["B", second], ["A", first]]) {
    pending.get("/api/tasks/" + id + "/individuals")({ data: { individuals: [{ id }] } });
    await request;
  }
  assert.equal(page.selectedTask.value.id, "B");
  assert.equal(page.individualData.value[0].id, "B");
});

test("refreshing an NN monitor uses the server's model identity without reloading it", async () => {
  const urls = [];
  const sockets = [];
  const model = { model_id: "fixture", meta: {}, input_features: [], outputs: [] };
  const active = {
    task_id: "nn_random", model_id: "fixture", nn_config: { n_gen: 17, online: { enable: false } },
  };
  const page = loadHandlers("NeuralNet", ["applyModelConfig", "attachRunningTask"], {
    isPageUnmounting: false, isRunning: ref(false), currentTaskId: ref(null),
    modelRegistry: ref({ fixture: model }), currentModelKey: ref(null), currentModelConfig: ref(null),
    currentModelMeta: ref({}), currentParams: ref([]), isModelLoaded: ref(false),
    config: { online: {}, algo: {} }, islandState: null, message, nextTick: async () => {},
    initAllCharts() {}, clearAllData() {}, connectWebSocket: id => sockets.push(id),
    fetch: async url => {
      urls.push(url);
      return { ok: true, json: async () => active };
    },
  });
  await page.attachRunningTask("nn_other");
  assert.deepEqual(sockets, []);
  await page.attachRunningTask("nn_random");
  assert.deepEqual(sockets, ["nn_random"]);
  assert.equal(page.currentModelKey.value, "fixture");
  assert.equal(page.isModelLoaded.value, true);
  assert.equal(page.config.algo.nGen, 17);
  assert.ok(urls.every(url => url === "/api/get_running_task"));
});

// ---- CstOpt / BO: stored switches -> page shape -> what is sent to the engine ----
const computedLike = getter => ({ get value() { return getter(); } });
// objects built inside the vm context have another prototype: compare their plain copy
const snapshot = value => JSON.parse(JSON.stringify(value));
// what /api/llm/options would have given the page before the settings are sent
const llmOptions = { available: true, model: "m1", fallback: ["m2"], efforts: ["low", "high", "max"] };

test("stored BO switches load into the page's shape whatever their age", () => {
  const page = loadHandlers("CstOpt", ["defaultBo", "normalizeBo", "sanitizeBo"], {});
  const fresh = page.defaultBo();
  assert.equal(fresh.band.enabled && fresh.lock.enabled && fresh.trust.challengers, true);
  assert.deepEqual([fresh.band.pullIn, fresh.band.rescue, fresh.physics.workingRatio.enabled], [true, true, true]);
  const legacy = page.normalizeBo({});
  assert.deepEqual([legacy.band.pullIn, legacy.band.rescue, legacy.physics.workingRatio.enabled], [true, true, true]);
  assert.deepEqual([legacy.hybridRandom, legacy.trust.margin, legacy.parameterDecimals, legacy.llmAssist.enabled], [10, null, null, false]);
  assert.deepEqual([fresh.hybridRandom, fresh.trust.margin, fresh.parameterDecimals, fresh.llmAssist.enabled], [12, 15, 2, true]);
  assert.deepEqual(snapshot(fresh.reuse), { enabled: true, verify: 0 });
  assert.equal(fresh.llmAssist.warmStart.control, false);
  // 联合扰动开着，默认不带敏感度来源。
  assert.equal(fresh.jointPerturbation, true);
  assert.equal(fresh.llmAssist.warmStart.sensitivitiesFrom, null);
  // a run from before the cleaning: sub-switches written separately, backend-fixed keys still present
  const old = page.normalizeBo({
    perturbation: 0.1, confirmationCount: 3, pauseAfterSensitivity: true,
    band: { pullIn: true, rescue: true, reach: 0.15 }, lock: { margin: 0.02 },
    trust: { deadCenters: true, challengers: true }, anchor: { radius: 0.2 },
    physics: { workingRatio: { low: 0.9, high: 1.3, throughout: true }, quota: { count: 5, every: 5 } },
    llmAssist: { enabled: true, precheck: false,
      warmStart: { count: 4, structure: "geometry", archive: false, laws: [["H1", "x"]], windowTubes: ["c10", "aco_fr"] } },
  });
  assert.equal(old.band.enabled, true);
  assert.equal(old.band.reach, 0.15);
  assert.deepEqual([old.lock.enabled, old.lock.margin], [true, 0.02]);
  assert.deepEqual([old.trust.challengers, old.anchor.radius], [true, 0.2]);
  assert.deepEqual([old.physics.quota.enabled, old.llmAssist.precheck], [true, false]);
  assert.equal(old.llmAssist.warmStart.control, true);
  assert.deepEqual(snapshot(old.llmAssist.warmStart.windowTubes), ["c10", "aco_fr"]);
  for (const key of ["perturbation", "pauseAfterSensitivity"]) assert.equal(key in old, false);
  assert.equal(old.confirmationMode, "off");
  assert.equal(old.confirmationCount, 0);
  // a plain run: what was switched off stays off
  const plain = page.normalizeBo({ band: { enabled: false }, lock: { enabled: false }, trust: { challengers: false },
    physics: { workingRatio: false }, llmAssist: { enabled: false } });
  assert.equal(plain.band.enabled || plain.lock.enabled || plain.trust.challengers, false);
  assert.equal(plain.physics.workingRatio.enabled || plain.physics.quota.enabled, false);
  // Only an explicitly selected two-decimal grid may round optimization variables.
  assert.equal(plain.parameterDecimals, null);
  assert.equal(page.normalizeBo({ parameterDecimals: null }).parameterDecimals, null);
  assert.equal(page.normalizeBo({ parameterDecimals: 2 }).parameterDecimals, 2);
  // an older stored config has no joint-probe switch: that is "on"; a spread-only run keeps its "off"
  assert.equal(page.normalizeBo({}).jointPerturbation, true);
  assert.equal(page.normalizeBo({ jointPerturbation: false }).jointPerturbation, false);
  // the sensitivity source chosen for a run comes back with its stored config
  const sourced = page.normalizeBo({ llmAssist: { enabled: true, warmStart: { count: 4, sensitivitiesFrom: "sim_ax" } } });
  assert.equal(sourced.llmAssist.warmStart.sensitivitiesFrom, "sim_ax");
  // A legacy assistant-only setting must not silently opt into quota steps or reorder its opening.
  const llmOnly = page.normalizeBo({ llmAssist: { enabled: true } });
  assert.deepEqual([llmOnly.llmAssist.enabled, llmOnly.physics.quota.enabled, llmOnly.llmAssist.warmStart.afterSpread], [true, false, false]);
  assert.equal(fresh.llmAssist.warmStart.afterSpread, true);
  assert.equal(sourced.llmAssist.warmStart.afterSpread, false);
  assert.equal(page.normalizeBo({ llmAssist: { enabled: true, warmStart: { count: 4, afterSpread: true } } }).llmAssist.warmStart.afterSpread, true);
  // a GA or PSO run stores an empty BO section: that is "no settings", not an error
  assert.deepEqual(snapshot(page.normalizeBo(null)), snapshot(fresh));
  assert.deepEqual(snapshot(page.normalizeBo(undefined)), snapshot(fresh));
});

test("loading another optimiser's stored config leaves the BO section at its defaults", () => {
  const config = { algo: { type: "BO-COLD", nGen: 24, ga: { pc: 0.7 }, pso: { w: 0.8 }, bo: null } };
  const page = loadHandlers("CstOpt", ["defaultBo", "normalizeBo", "sanitizeBo", "applySavedAlgo"], { config });
  page.applySavedAlgo({ type: "SAEA-GA", nPop: 20, nGen: 50, ga: { pc: 0.9 }, pso: null, bo: null });
  assert.deepEqual([config.algo.type, config.algo.nPop, config.algo.nGen, config.algo.ga.pc, config.algo.pso.w], ["SAEA-GA", 20, 50, 0.9, 0.8]);
  assert.deepEqual(snapshot(config.algo.bo), snapshot(page.defaultBo()));
  page.applySavedAlgo({ type: "BO-COLD", nGen: 18 });
  assert.deepEqual([config.algo.nGen, config.algo.bo.hybridRandom, config.algo.bo.llmAssist.enabled], [18, 10, false]);
  page.applySavedAlgo({ type: "BO-ONLINE", nGen: 46, bo: { lock: { margin: 0.02 } } });
  assert.deepEqual([config.algo.type, config.algo.nGen, config.algo.bo.lock.margin], ["BO-COLD", 46, 0.02]);
  assert.equal(config.algo.bo.llmAssist.enabled, false);
});

test("the page sends the engine only the keys it reads", () => {
  const config = { cstPath: "x", selectedHistoryPath: "p", algo: { type: "BO-COLD", nGen: 24, bo: null } };
  const page = loadHandlers("CstOpt", ["DEFAULT_ROLES", "defaultBo", "sanitizeBo", "buildConfigPayload"], {
    config, isColdBo: ref(true), llmOptions: ref(llmOptions),
  });
  config.algo.bo = { ...page.defaultBo(), perturbation: 0.1, confirmationCount: 2 };
  const payload = page.buildConfigPayload();
  assert.equal("selectedHistoryPath" in payload, false);
  const bo = payload.algo.bo;
  assert.equal(bo.confirmationMode, "off");
  assert.equal(bo.confirmationCount, 0);
  for (const key of ["perturbation", "pauseAfterSensitivity", "anchor", "roles", "cavities", "customRoles", "discernible"]) {
    assert.equal(key in bo, false, key);
  }
  assert.deepEqual(snapshot(bo.band), { enabled: true, pullIn: true, rescue: true, ratio: 1.05, sigma: [0.85, 3.83] });
  assert.deepEqual(snapshot(bo.lock), { enabled: true });
  assert.deepEqual(snapshot(bo.trust), { challengers: true, margin: 0.15 });
  assert.deepEqual(snapshot(bo.physics), {
    workingRatio: { enabled: true, low: 0.9, high: 1.3, throughout: true }, quota: { count: 5, every: 5 },
  });
  assert.deepEqual(snapshot(bo.llmAssist), { enabled: true, precheck: true, report: true,
    warmStart: { count: 4, structure: "geometry", afterSpread: true } });
  assert.equal(bo.parameterDecimals, 2);
  assert.equal("reuse" in bo, false);   // reuse enabled, zero verification runs = engine default
  assert.equal("jointPerturbation" in bo, false);   // joint probes on = the engine's default: not sent
  // LLM on with quota and the control-trial firewall; two modules off; a variable renamed on another tube
  Object.assign(config.algo.bo, { band: { enabled: false }, lock: { enabled: false }, anchor: { radius: null } });
  config.algo.bo.roles.voltage = "v_anode";
  config.algo.bo.llmAssist.warmStart.control = true;
  config.algo.bo.llmAssist.warmStart.afterSpread = false;
  let sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.band), { enabled: false });
  assert.deepEqual(snapshot(sent.lock), { enabled: false });
  assert.equal("anchor" in sent, false);
  assert.deepEqual(snapshot(sent.roles), { voltage: "v_anode" });
  assert.deepEqual(snapshot(sent.physics.quota), { count: 5, every: 5 });
  assert.equal("quota" in sent.llmAssist, false);   // the quota call's effort and model are still the defaults
  assert.deepEqual(snapshot(sent.llmAssist.warmStart), { count: 4, structure: "geometry", archive: false,
    laws: [], windowTubes: [] });
  // a sensitivity source picked from the earlier tasks goes out; none picked, the key stays out
  config.algo.bo.llmAssist.warmStart.sensitivitiesFrom = "sim_ax";
  assert.equal(page.buildConfigPayload().algo.bo.llmAssist.warmStart.sensitivitiesFrom, "sim_ax");
  config.algo.bo.llmAssist.warmStart.sensitivitiesFrom = null;
  assert.equal("sensitivitiesFrom" in page.buildConfigPayload().algo.bo.llmAssist.warmStart, false);
  // opening designs after the spread points: off = not sent (the old order); on = sent as true
  assert.equal("afterSpread" in page.buildConfigPayload().algo.bo.llmAssist.warmStart, false);
  config.algo.bo.llmAssist.warmStart.afterSpread = true;
  assert.equal(page.buildConfigPayload().algo.bo.llmAssist.warmStart.afterSpread, true);
  config.algo.bo.llmAssist.warmStart.afterSpread = false;
  // joint probes switched off: a spread-only opening; back on: not sent
  config.algo.bo.jointPerturbation = false;
  assert.equal(page.buildConfigPayload().algo.bo.jointPerturbation, false);
  config.algo.bo.jointPerturbation = true;
  assert.equal("jointPerturbation" in page.buildConfigPayload().algo.bo, false);
  // an explicit return to the default must override a saved role for this project
  Object.assign(config.algo.bo, { band: { enabled: true, reach: 0.15 }, lock: { enabled: true, margin: 0.02 },
    anchor: { radius: 0.2 } });
  config.algo.bo.roles.voltage = "Va";
  sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.band), { enabled: true, ratio: 1.05, sigma: [0.85, 3.83], reach: 0.15 });
  assert.deepEqual(snapshot(sent.lock), { enabled: true, margin: 0.02 });
  assert.deepEqual(snapshot(sent.anchor), { radius: 0.2 });
  assert.deepEqual(snapshot(sent.roles), { voltage: "Va" });
  // other optimizers never carry the BO-only sections
  const other = loadHandlers("CstOpt", ["defaultBo", "sanitizeBo", "buildConfigPayload"], { config, isColdBo: ref(false) });
  config.algo.bo = { ...other.defaultBo(), perturbation: 0.1 };
  const gaBo = other.buildConfigPayload().algo.bo;
  for (const key of ["band", "lock", "trust", "anchor", "roles", "cavities", "customRoles", "physics", "llmAssist", "hybridRandom", "seed", "parameterDecimals", "discernible", "jointPerturbation", "perturbation"]) {
    assert.equal(key in gaBo, false, key);
  }
});

test("the cavity count and the custom roles load, are edited and go out the way the engine reads them", () => {
  const config = { cstPath: "x", algo: { type: "BO-COLD", nGen: 24, bo: null },
    paramsList: [{ name: "rc", opt: true }, { name: "endcap_r", opt: false }, { name: "old", opt: true }] };
  const page = loadHandlers("CstOpt", ["defaultBo", "normalizeBo", "sanitizeBo", "buildConfigPayload",
    "setBoCavities", "addBoCustomRole", "removeBoCustomRole"], { config, isColdBo: ref(true), llmOptions: ref(llmOptions) });
  config.algo.bo = page.defaultBo();
  // defaults: no cavity count (the engine reads it from the project) and no custom roles; neither key goes out
  assert.equal(config.algo.bo.cavities, null);
  assert.equal(config.algo.bo.customRoles.length, 0);
  assert.equal("cavities" in page.buildConfigPayload().algo.bo, false);
  assert.equal("customRoles" in page.buildConfigPayload().algo.bo, false);
  // the cavity count box: an odd number snaps to the nearest even one, 0 or 1 becomes 2, cleared stays empty
  for (const [typed, kept] of [[11, 12], [13, 14], [1, 2], [0, 2], [null, null], [10, 10]]) {
    page.setBoCavities(typed);
    assert.equal(config.algo.bo.cavities, kept, "typed " + typed);
  }
  // a custom role: a name, the parameter it describes and a sentence for the model; a row not filled in yet is not sent
  page.addBoCustomRole();
  Object.assign(config.algo.bo.customRoles[0], { name: " 端帽 ", param: "endcap_r", note: " 阴极两端的圆盘，挡住电子 " });
  page.addBoCustomRole();
  let sent = page.buildConfigPayload().algo.bo;
  assert.equal(sent.cavities, 10);
  assert.deepEqual(snapshot(sent.customRoles), [{ name: "端帽", param: "endcap_r", note: "阴极两端的圆盘，挡住电子" }]);
  assert.equal("key" in sent.customRoles[0], false);             // the list key is for the page only
  // a stored config comes back the same way; junk rows and counts that are not even do not
  const stored = page.normalizeBo({ cavities: 12, customRoles: [{ name: "端帽", param: "old", note: "x" }, "junk", { name: 3, param: "rc" }] });
  assert.equal(stored.cavities, 12);
  assert.deepEqual(snapshot(stored.customRoles).map(({ name, param, note }) => [name, param, note]), [["端帽", "old", "x"], ["3", "rc", ""]]);
  assert.equal(page.normalizeBo({ cavities: 11 }).cavities, null);
  assert.equal(page.normalizeBo({ cavities: 2.5 }).cavities, null);
  assert.deepEqual(snapshot(page.normalizeBo({}).customRoles), []);
  // the project changed and "old" is gone: that row stays on the page but is not sent
  config.paramsList.splice(2, 1);
  config.algo.bo.customRoles[1] = { key: 0.5, name: "旧参数", param: "old", note: "换了工程" };
  sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.customRoles), [{ name: "端帽", param: "endcap_r", note: "阴极两端的圆盘，挡住电子" }]);
  // rows are removed one at a time; with none left the key stays out
  page.removeBoCustomRole(config.algo.bo.customRoles[0].key);
  assert.deepEqual(snapshot(config.algo.bo.customRoles).map(r => r.name), ["旧参数"]);
  page.removeBoCustomRole(config.algo.bo.customRoles[0].key);
  assert.equal(config.algo.bo.customRoles.length, 0);
  assert.equal("customRoles" in page.buildConfigPayload().algo.bo, false);
});

test("the optional BO settings are sent only when changed, in the engine's units", () => {
  const config = { cstPath: "x", algo: { type: "BO-COLD", nGen: 24, bo: null } };
  const page = loadHandlers("CstOpt", ["DEFAULT_ROLES", "defaultBo", "normalizeBo", "sanitizeBo", "buildConfigPayload"], {
    config, isColdBo: ref(true), llmOptions: ref(llmOptions),
  });
  config.algo.bo = page.defaultBo();
  // 新策略中挑战者门槛是 15%，其余留空项由引擎决定。
  let sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.lock), { enabled: true });
  assert.deepEqual(snapshot(sent.trust), { challengers: true, margin: 0.15 });
  assert.equal("discernible" in sent, false);
  // soft limit on with the box left empty: true means "half the band width" to the engine
  Object.assign(config.algo.bo.lock, { softOn: true, soft: null, restartFree: true, margin: 0.02 });
  Object.assign(config.algo.bo.trust, { margin: 12.5, steps: 2 });   // 12.5 % on the page, 0.125 to the engine
  config.algo.bo.discernible = 0.1;
  sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.lock), { enabled: true, margin: 0.02, soft: true, restartFree: true });
  assert.deepEqual(snapshot(sent.trust), { challengers: true, margin: 0.125, steps: 2 });
  assert.equal(sent.discernible, 0.1);
  config.algo.bo.lock.soft = 0.05;
  sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.lock), { enabled: true, margin: 0.02, soft: 0.05, restartFree: true });
  // a round trip through a stored config keeps what was set
  const loaded = page.normalizeBo(JSON.parse(JSON.stringify(sent)));
  assert.deepEqual([loaded.lock.softOn, loaded.lock.soft, loaded.lock.restartFree, loaded.trust.margin, loaded.trust.steps, loaded.discernible],
    [true, 0.05, true, 12.5, 2, 0.1]);
  // the challenger switch off: its threshold and step count are not the engine's business any more
  config.algo.bo.trust.challengers = false;
  sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.trust), { challengers: false });
  // quota call: effort and model go out only when they differ from "high" and the default model
  config.algo.bo.llmAssist.enabled = true;
  config.algo.bo.physics.quota.enabled = true;
  sent = page.buildConfigPayload().algo.bo;
  assert.equal("quota" in sent.llmAssist, false);
  Object.assign(config.algo.bo.llmAssist.quota, { effort: "high", model: "m2" });
  sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.llmAssist.quota), { model: "m2" });
  Object.assign(config.algo.bo.llmAssist.quota, { effort: "low", model: null });
  sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.llmAssist.quota), { effort: "low" });
  config.algo.bo.llmAssist.quota.effort = "medium";                  // a level the provider does not accept for this model
  sent = page.buildConfigPayload().algo.bo;
  assert.equal("quota" in sent.llmAssist, false);
  config.algo.bo.llmAssist.quota.effort = "max";
  config.algo.bo.physics.quota.enabled = false;                       // no quota steps: nothing to configure
  sent = page.buildConfigPayload().algo.bo;
  assert.equal("quota" in sent.llmAssist, false);
});

test("cleared optional boxes go back to the engine's defaults instead of being sent as blanks", () => {
  const config = { cstPath: "x", algo: { type: "BO-COLD", nGen: 24, bo: null } };
  const page = loadHandlers("CstOpt", ["defaultBo", "normalizeBo", "sanitizeBo", "buildConfigPayload"], {
    config, isColdBo: ref(true), llmOptions: ref(llmOptions),
  });
  // an older stored config: none of the optional keys exist yet
  const loaded = page.normalizeBo({ lock: { enabled: true, margin: 0.02 }, trust: { challengers: true }, llmAssist: { enabled: true } });
  assert.deepEqual([loaded.lock.softOn, loaded.lock.soft, loaded.lock.restartFree, loaded.trust.margin, loaded.trust.steps,
    loaded.discernible, loaded.llmAssist.quota.effort, loaded.llmAssist.quota.model], [false, null, false, null, null, null, null, null]);
  Object.assign(loaded.lock, { softOn: true, soft: 0, restartFree: false });
  Object.assign(loaded.trust, { margin: 0, steps: 0 });
  loaded.discernible = -1;
  config.algo.bo = loaded;
  const sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.lock), { enabled: true, margin: 0.02, soft: 0 });
  assert.deepEqual(snapshot(sent.trust), { challengers: true, margin: 0 });
  loaded.lock.soft = loaded.trust.margin = null;
  const reset = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(reset.lock), { enabled: true, margin: 0.02, soft: true });
  assert.deepEqual(snapshot(reset.trust), { challengers: true });
  assert.equal("discernible" in sent, false);
});

test("the small number boxes in the switch rows leave their whole width to the digits", () => {
  // 110 px wide, no step buttons: with them the typing area shrank to 15 px (0 px when empty) and the value was clipped
  const source = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  const boxes = source.split(/\r?\n/).filter(line => line.includes('class="quota-input"'));
  assert.ok(boxes.length >= 5, "expected the quota, soft-limit and challenger boxes");
  for (const line of boxes) assert.match(line, /:show-button="false"/, line.trim());
});

test("the quota effort and model lists come from the backend and survive it being unreachable", async () => {
  const replies = { ok: { available: true, model: "glm-5.4", fallback: ["glm-5.3-flash"], efforts: ["low", "high", "max"] },
    odd: { available: true, model: 7, fallback: "x", efforts: [] } };
  let next = "ok";
  const page = loadHandlers("CstOpt",
    ["QUOTA_EFFORT_LABELS", "llmOptions", "fetchLlmOptions", "quotaEffortOptions", "quotaModelOptions"], {
      computed: computedLike, ref,
      axios: { get: async url => (url === "/api/llm/options" ? { data: replies[next] } : assert.fail(url)) },
    });
  // before the answer arrives the page already has the three levels the provider documents
  assert.deepEqual(snapshot(page.quotaEffortOptions.value.map(o => o.label)), ["低", "高（默认）", "最大"]);
  assert.deepEqual(snapshot(page.quotaModelOptions.value), [{ value: "", label: "默认模型" }]);
  await page.fetchLlmOptions();
  assert.deepEqual(snapshot(page.quotaModelOptions.value), [{ value: "", label: "默认模型（glm-5.4）" }, { value: "glm-5.3-flash", label: "glm-5.3-flash" }]);
  // the backend has answered: from now on "not available" means no model is configured
  assert.equal(page.llmOptions.value.loaded, true);
  // a malformed answer changes nothing
  next = "odd";
  await page.fetchLlmOptions();
  assert.equal(page.llmOptions.value.model, "glm-5.4");
  assert.equal(page.llmOptions.value.fallback.length, 1);
});

test("cross-tube references use the server catalog and flag unsupported saved keys without dropping them", async () => {
  const config = { algo: { bo: null } };
  const options = [{ value: "ref_1", label: "对照管（6 腔）" }];
  const page = loadHandlers("CstOpt",
    ["defaultBo", "sanitizeBo", "normalizeBo", "llmOptions", "fetchLlmOptions", "windowTubeWarning", "buildConfigPayload"], {
      config, computed: computedLike, ref, isColdBo: ref(true),
      axios: { get: async () => ({ data: { efforts: ["high"], windowTubes: [...options, null] } }) },
    });
  const saved = ["old_id", "ref_1"];
  config.algo.bo = page.normalizeBo({ llmAssist: { enabled: true, warmStart: { archive: false, windowTubes: saved } } });
  assert.match(page.windowTubeWarning.value, /未取得/);
  await page.fetchLlmOptions();
  assert.deepEqual(snapshot(page.llmOptions.value.windowTubes), options);
  assert.match(page.windowTubeWarning.value, /old_id/);
  assert.doesNotMatch(page.windowTubeWarning.value, /ref_1/);
  assert.deepEqual(snapshot(page.buildConfigPayload().algo.bo.llmAssist.warmStart.windowTubes), saved);
  config.algo.bo.llmAssist.warmStart.windowTubes = ["ref_1"];
  assert.equal(page.windowTubeWarning.value, "");
  assert.deepEqual(snapshot(page.buildConfigPayload().algo.bo.llmAssist.warmStart.windowTubes), ["ref_1"]);
  const source = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  const select = source.match(/<n-select\b[^>]*warmStart\.windowTubes"[^>]*>/)?.[0];
  assert.match(select, /:options="llmOptions\.windowTubes"/);
  assert.doesNotMatch(select, /\btag\b/);
});

test("the CST-only progress denominator follows the opening layout and excludes the independent MAGIC solve", () => {
  const config = { paramsList: [], algo: { type: "SAEA-GA", nGen: 50, bo: null } };
  const page = loadHandlers("CstOpt", ["DEFAULT_ROLES", "BO_CONFIRM_COUNT", "defaultBo", "normalizeBo", "sanitizeBo", "boRoleValue", "boJointKept",
    "chooseOptimizer", "coldBoReuseBudget", "coldBoInitialBudget", "coldBoBudget"], {
    config, computed: computedLike, isColdBo: computedLike(() => config.algo.type === "BO-COLD"), runtimeTotal: ref(0), isRunning: ref(false),
  });
  config.algo.bo = page.defaultBo();
  page.isRunning.value = true;
  page.chooseOptimizer("BO-COLD");
  assert.equal(config.algo.type, "SAEA-GA");
  assert.equal(config.algo.nGen, 50);
  page.isRunning.value = false;
  page.chooseOptimizer("BO-COLD");
  assert.equal(config.algo.nGen, 30);
  assert.equal("maxCalls" in config.algo.bo, false);
  const variable = name => ({ name, opt: true });
  // New runs get 12 spread points, 30 search steps and 3 confirmations. Joint probes vary by project.
  config.paramsList = [variable("x")];
  assert.deepEqual([page.coldBoInitialBudget.value, page.coldBoBudget.value], [13, 43]);
  config.paramsList = ["anode_cavity_r", "slot_angle", "cathode_r", "Va", "slot_z2", "plug_angle", "anode_cavity_angle"].map(variable);
  assert.equal(page.boRoleValue("voltage"), null);
  assert.deepEqual([page.coldBoInitialBudget.value, page.coldBoBudget.value], [15, 45]);
  // A saved task predating per-project role mapping still uses its original layout.
  config.algo.bo = page.normalizeBo({});
  config.algo.nGen = 24;
  assert.deepEqual(snapshot([page.coldBoInitialBudget.value, page.coldBoBudget.value]), [15, 39]);
  // joint probes switched off: a spread-only opening, baseline + spread points, and the budget follows
  config.algo.bo.jointPerturbation = false;
  assert.deepEqual(snapshot([page.coldBoInitialBudget.value, page.coldBoBudget.value]), [11, 35]);
  config.algo.bo.jointPerturbation = true;
  // a tube without the cavity/slot pair: one pair left
  config.paramsList = ["cathode_r", "Va", "d1", "d2"].map(variable);
  assert.equal(page.coldBoInitialBudget.value, 13);
  // no pair at all: the engine pairs the first two variables
  config.paramsList = ["a", "b", "c"].map(variable);
  assert.equal(page.coldBoInitialBudget.value, 13);
  // a single variable: no pair
  config.paramsList = ["a"].map(variable);
  assert.equal(page.coldBoInitialBudget.value, 11);
  // roles renamed on another tube
  config.paramsList = ["rc", "vk", "ra", "rs"].map(variable);
  Object.assign(config.algo.bo.roles, { cathode_radius: "rc", voltage: "vk", cavity_radius: "ra", slot_angle: "rs" });
  assert.equal(page.coldBoInitialBudget.value, 15);
  // a baseline sitting on a limit cannot be perturbed past it: the engine leaves that joint point out
  config.algo.bo.roles = {};
  config.paramsList = [{ name: "cathode_r", opt: true, min: 8, max: 14, val: 14 }, { name: "Va", opt: true, min: 390000, max: 610000, val: 500000 }];
  assert.equal(page.coldBoInitialBudget.value, 12);
  // rounding to 2 decimals puts a baseline just inside the limit onto it; without the rounding it stays inside
  config.algo.bo.parameterDecimals = 2;
  config.paramsList[0].val = 13.999;
  assert.equal(page.coldBoInitialBudget.value, 12);
  config.algo.bo.parameterDecimals = null;
  assert.equal(page.coldBoInitialBudget.value, 13);
  config.algo.bo.parameterDecimals = 2;
  config.paramsList[0].val = 13.99;
  assert.equal(page.coldBoInitialBudget.value, 13);
  // both pinned at the top: the upward point goes, the downward one stays
  config.paramsList[0].val = 14;
  config.paramsList[1].val = 610000;
  assert.equal(page.coldBoInitialBudget.value, 12);
  // pinned on opposite sides: neither direction can move both variables
  config.paramsList[1].val = 390000;
  assert.equal(page.coldBoInitialBudget.value, 11);
});

test("the sensitivity source list offers earlier tasks with this project's first", () => {
  const config = { cstPath: "p/tube.cst" };
  const historyTasks = ref([
    { id: "sim_other", name: "别的管 敏感度", status: "completed", cst_path: "p/other.cst" },
    { id: "sim_copy", name: "本管 敏感度（粗网格）", status: "stopped", cst_path: "q/backups/tube.cst" },
    { id: "sim_mine", name: "本管的普通运行", status: "completed", cst_path: "p/tube.cst" },
    { id: "sim_busy", name: "在跑的任务", status: "running", cst_path: "p/tube.cst" },
  ]);
  const page = loadHandlers("CstOpt", ["projectPathKey", "sensitivitySourceOptions"], { config, historyTasks, computed: computedLike });
  // Same basename is not proof that a different project is compatible.
  assert.deepEqual(snapshot(page.sensitivitySourceOptions.value), [
    { value: "sim_mine", label: "本工程 · 本管的普通运行（sim_mine）" },
    { value: "sim_other", label: "别的工程 · 别的管 敏感度（sim_other） p/other.cst" },
    { value: "sim_copy", label: "别的工程 · 本管 敏感度（粗网格）（sim_copy） q/backups/tube.cst" }]);
  config.cstPath = "";
  assert.equal(page.sensitivitySourceOptions.value.every(o => o.label.startsWith("别的工程")), true);
});

test("historical verification accepts only integer counts from zero through twelve", () => {
  const page = loadHandlers("CstOpt", ["defaultBo", "normalizeBo", "sanitizeBo"], {});
  for (const verify of [0, 12]) assert.equal(page.normalizeBo({reuse: {verify}}).reuse.verify, verify);
  for (const verify of [true, -1, 1.9, 13, "3"]) {
    assert.throws(() => page.normalizeBo({reuse: {verify}}), /复验点数/);
  }
});

test("the phase label counts recorded points, so relay runs that keep numbering stay right", async () => {
  const record = (gen, phase) => ({ gen, ind: 1, metrics: { _bo: { phase, label: "铺开" } } });
  const scatterDataArrayRaw = [record(2, "sensitivity"), record(3, "sensitivity"), record(31, "search"),
    record(32, "search"), record(33, "search"), record(34, "confirmation")];
  const config = { paramsList: ["anode_cavity_r", "slot_angle", "cathode_r", "Va"].map(name => ({ name, opt: true })),
    algo: { nGen: 3, bo: null } };
  const historyTasks = ref([{ id: "sim_relay", status: "completed" }]);
  const page = loadHandlers("CstOpt", ["DEFAULT_ROLES", "BO_CONFIRM_COUNT", "BO_PHASE_LABELS", "BO_SOURCE_SHORT", "defaultBo", "normalizeBo", "sanitizeBo", "boRoleValue", "boJointKept", "coldBoInitialBudget",
    "pointBo", "countPhaseUpTo", "boPhaseLabel", "boPhaseDetail", "boSourceShort"], {
    ...await boPointAnalysis(),
    config, scatterDataArrayRaw, computed: computedLike, isColdBo: ref(true), currentGen: ref(33), runtimeTotal: ref(13),
    historyTasks, displayedTaskId: ref("sim_relay"),
  });
  config.algo.bo = page.normalizeBo({});  // replaying a legacy relay task
  assert.equal(page.boPhaseLabel.value, "逐点选点");
  assert.equal(page.boPhaseDetail.value, "第 3/3 步");
  // a relay run keeps the source task's step count in its config: a finished run goes by its own records
  config.algo.nGen = 28;
  assert.equal(page.boPhaseDetail.value, "第 3/3 步");
  // a run still in progress goes by the plan, or by the records once they have gone past it
  historyTasks.value = [{ id: "sim_relay", status: "running" }];
  assert.equal(page.boPhaseDetail.value, "第 3/28 步");
  config.algo.nGen = 24;
  for (const used of [0, 2, 4]) {
    page.runtimeTotal.value = 15 + 24 + 3 + used;
    scatterDataArrayRaw.push(...Array.from({length: used}, (_, i) => record(20 + i, "reuse")));
    assert.equal(page.boPhaseDetail.value, "第 3/24 步");
    if (used) {
      page.currentGen.value = 20;
      assert.equal(page.boPhaseLabel.value, "历史复验");
      page.currentGen.value = 33;
      scatterDataArrayRaw.splice(-used);
    }
  }
  page.runtimeTotal.value = 13;
  config.algo.nGen = 2;
  assert.equal(page.boPhaseDetail.value, "第 3/3 步");
  page.currentGen.value = 3;
  assert.equal(page.boPhaseLabel.value, "开局设计");
  assert.equal(page.boPhaseDetail.value, "第 2/14 个");
  page.currentGen.value = 34;
  assert.equal([page.boPhaseLabel.value, page.boPhaseDetail.value].join("|"), "复核验证|");
  assert.equal(page.boSourceShort("联合扰动 anode_cavity_r / slot_angle"), "联合扰动");
  assert.equal(page.boSourceShort("名额·LLM·改进"), "LLM·改进");
  assert.equal(page.boSourceShort("基准结构 / 候选电压"), "复算·换结构");
  // the label stored on rescue steps is still “救活”; the page shows it under the name it has used since 12-12
  assert.equal(page.boSourceShort("救活"), "起振修复");
  assert.equal(page.boSourceShort(undefined), "");
});

test("cleared number boxes fall back to the defaults instead of being sent as blanks", () => {
  const config = { paramsList: [], algo: { type: "BO-COLD", bo: null } };
  const page = loadHandlers("CstOpt", ["DEFAULT_ROLES", "defaultBo", "sanitizeBo", "buildConfigPayload"], {
    config, isColdBo: ref(true),
  });
  const bo = { ...page.defaultBo() };
  Object.assign(bo.band, { ratio: null, sigma: [null, "x"], reach: 0 });
  bo.lock.margin = undefined;
  bo.hybridRandom = null;
  bo.seed = -1;
  bo.physics.workingRatio.enabled = true;
  bo.physics.workingRatio.low = null;
  bo.llmAssist.enabled = true;
  bo.llmAssist.warmStart.count = null;
  config.algo.bo = bo;
  const sent = page.buildConfigPayload().algo.bo;
  assert.deepEqual(snapshot(sent.band), { enabled: true, pullIn: true, rescue: true, ratio: 1.05, sigma: [0.85, 3.83] });
  assert.deepEqual(snapshot(sent.lock), { enabled: true });
  assert.deepEqual([sent.hybridRandom, sent.seed, sent.llmAssist.warmStart.count], [12, 7, 4]);
  assert.deepEqual(snapshot(sent.physics.workingRatio), { enabled: true, low: 0.9, high: 1.3, throughout: true });
});

test("importing variables from CST keeps what was filled in for the ones it already knows", async () => {
  const notes = [];
  const config = { cstPath: "fixture", paramsList: [
    { id: "1", name: "cathode_r", min: 10.5, max: 12.4, val: 11, opt: true },
    { id: "2", name: "gone", min: 0, max: 1, val: 0.5, opt: false },
  ] };
  const page = loadHandlers("CstOpt", ["guessRange", "readFromCST"], {
    configBusy: ref(false), isRunning: ref(false), isPageUnmounting: false, variablesLoading: ref(false), variableRequest: 0,
    config, generateId: () => "new",
    message: { ...message, success: text => notes.push(text) },
    axios: { post: async () => ({ data: { status: "success", params: { cathode_r: 11, slot_z2: 32, zero: 0 } } }) },
  });
  await page.readFromCST();
  assert.deepEqual(config.paramsList.map(p => [p.name, p.min, p.max, p.opt]), [
    ["cathode_r", 10.5, 12.4, true], ["slot_z2", 16, 48, false], ["zero", -10, 10, false],
  ]);
  assert.match(notes[0], /保留 1 个原有设置，新增 2 个/);
  assert.match(notes[0], /去掉了（gone）/);
});

test("LLM replies are flattened into labelled rows and stay plain text", () => {
  const page = loadHandlers("CstOpt", ["RECORD_KEY_LABELS", "recordValueText", "parseLlmJson", "flattenRecord"], {});
  const parsed = page.parseLlmJson('```json\n{"designs":[{"params":{"Va":520000},"confidence":"medium","reason":"a <b>"}]}\n```');
  const rows = [];
  page.flattenRecord(parsed, null, 0, rows);
  // one indent for the fields of a design, two for the parameters inside it
  assert.deepEqual(snapshot(rows), [
    { depth: 0, heading: "开局设计 1" },
    { depth: 1, heading: "参数" },
    { depth: 2, label: "Va", text: "520000" },
    { depth: 1, label: "把握", text: "medium" },
    { depth: 1, label: "理由", text: "a <b>" },
  ]);
  // yes/no answers and [id, text] pairs
  const quota = [];
  page.flattenRecord({ candidates: [{ feasible: "likely", oscillate: true }], laws: [["H1", "x"], ["H2", "y"]] }, null, 0, quota);
  // a list of objects becomes one card each; a [id, text] table becomes "id: text" rows
  assert.deepEqual(snapshot(quota), [
    { depth: 0, heading: "候选建议 1" },
    { depth: 1, label: "预期可行", text: "likely" },
    { depth: 1, label: "预期起振", text: "是" },
    { depth: 0, heading: "规律" },
    { depth: 1, label: "H1", text: "x" },
    { depth: 1, label: "H2", text: "y" },
  ]);
  assert.equal(page.parseLlmJson("plain text"), null);
});

test("pause and resume use the engine's soft-pause endpoints for the task on screen", async () => {
  const sent = [];
  const pauseState = ref("none");
  const page = loadHandlers("CstOpt", ["setPageControl", "togglePause"], {
    islandState: null,
    currentTaskId: ref("sim_1"), pauseState, logs: ref([]), scrollToBottom() {}, message,
    axios: { post: async url => { sent.push(url); return { data: { status: "success", message: "ok" } }; } },
  });
  await page.togglePause();
  assert.deepEqual(sent, ["/api/pause_optimization/sim_1"]);
  assert.equal(pauseState.value, "pending");
  pauseState.value = "paused";
  await page.togglePause();
  assert.deepEqual(sent, ["/api/pause_optimization/sim_1", "/api/resume_pause/sim_1"]);
  assert.equal(pauseState.value, "none");
});

test("resuming a stopped task from its checkpoint attaches the page to the running task", async () => {
  const sockets = [];
  const errors = [];
  const island = { CstOpt: {} };
  const task = { id: "sim_half", name: "half", has_checkpoint: true, status: "stopped" };
  const config = { selectedHistoryTask: "sim_half", taskName: "half", cstPath: "x", algo: { type: "BO-COLD" } };
  const bindings = {
    historyTasks: ref([task]), config, isRunning: ref(false), isResuming: ref(false), pauseState: ref("paused"),
    autoTrackLatest: ref(false), currentTaskId: ref(null), displayedTaskId: ref("sim_half"), isColdBo: ref(true),
    selectLatestColdBoPoint() {}, updateInspectorChart() {}, islandState: island,
    doneSteps: ref(3), totalGen: ref(13), logs: ref([]), scrollToBottom() {},
    message: { ...message, error: text => errors.push(text) }, connectWebSocket: id => sockets.push(id), fetchHistoryTasks() {},
    axios: { post: async url => {
      if (!url.endsWith("/resume_optimization/sim_half")) throw new Error("unexpected " + url);
      throw { response: { data: "无可恢复的断点" } };
    } },
  };
  let page = loadHandlers("CstOpt", ["isResumable", "resumableTask", "resumeTask"], { ...bindings, computed: computedLike });
  assert.equal(page.resumableTask.value.id, "sim_half");
  // the engine has no checkpoint any more: say so and leave the page as it was
  await page.resumeTask();
  assert.deepEqual(errors, ["续跑失败: 无可恢复的断点"]);
  assert.deepEqual(snapshot([page.isRunning.value, sockets.length, page.isResuming.value]), [false, 0, false]);
  bindings.axios.post = async () => ({ data: { status: "success", message: "resumed" } });
  page = loadHandlers("CstOpt", ["isResumable", "resumableTask", "resumeTask"], { ...bindings, computed: computedLike });
  await page.resumeTask();
  assert.deepEqual(sockets, ["sim_half"]);
  assert.deepEqual(snapshot([page.isRunning.value, page.pauseState.value, page.autoTrackLatest.value]), [true, "none", true]);
  assert.equal(island.CstOpt.taskId, "sim_half");
  // a finished task, one already running elsewhere, or one without a checkpoint has nothing to resume
  const checkpoint = { has_checkpoint: true, status: "stopped" };
  assert.deepEqual(["stopped", "error", "completed", "running"].map(status => page.isResumable({ ...checkpoint, status })),
    [true, true, false, false]);
  assert.equal(page.isResumable({ has_checkpoint: false, status: "stopped" }), false);
  bindings.historyTasks.value = [{ ...task, status: "completed" }, { ...task, id: "sim_run", status: "running" }];
  assert.equal(page.resumableTask.value, null);
});

// ---- CstOpt / BO: the page says what the engine will actually do ----

test("a switch the engine cannot use this time says so", () => {
  const config = { paramsList: [{ name: "Va", opt: true }, { name: "cathode_r", opt: true }], targetsList: [], algo: { type: "BO-COLD", bo: null } };
  const page = loadHandlers("CstOpt", ["DEFAULT_ROLES", "defaultBo", "boRoleValue", "isBoFrequencyTarget", "boFrequencyTarget", "boBandWidth", "effectiveBoRole", "boVoltageWarning", "boIdleReasons", "boRescueHint"], {
    config, plan: {preview:null}, computed: computedLike,
  });
  config.algo.bo = page.defaultBo();
  config.algo.bo.physics.workingRatio.enabled = true;
  const noBand = "没有定值模式的频率目标，本次不生效";
  const frequency = { name: "频率", path: "FFT", mode: "target", extractMethod: "freq_peak", target_val: 5.8, tolerance: 0.08 };
  // no frequency target: the band, the lock and the working-ratio constraint all rest on it
  assert.deepEqual(snapshot(page.boIdleReasons.value), { band: noBand, lock: noBand, anchor: "", workingRatio: noBand });
  assert.equal(page.boBandWidth.value, null);
  // the engine only knows a frequency target that has a result path, the target mode and a spectrum extraction
  config.targetsList = [{ ...frequency, path: " " }];
  assert.deepEqual([page.boIdleReasons.value.band, page.boBandWidth.value], [noBand, null]);
  config.targetsList = [{ ...frequency, mode: "maximize" }];
  assert.equal(page.boIdleReasons.value.lock, noBand);
  config.targetsList = [frequency];
  assert.match(page.boIdleReasons.value.workingRatio, /电压角色/);
  page.plan.preview = { project: { roles: { voltage: "Va" } } };
  assert.equal(page.boIdleReasons.value.workingRatio, "");
  assert.equal(page.boRoleValue("voltage"), null);
  page.plan.preview = null;
  assert.match(page.boIdleReasons.value.workingRatio, /电压角色/);
  config.algo.bo.roles.voltage = "Va";
  assert.deepEqual(snapshot(page.boIdleReasons.value), { band: "", lock: "", anchor: "", workingRatio: "" });
  config.algo.bo.band.rescue = true;
  for (const settings of [{ opt: true, min: -1, max: 10 }, { opt: true, min: 0, max: 10 }, { opt: false, val: -5 }]) {
    Object.assign(config.paramsList[0], settings);
    assert.match(page.boIdleReasons.value.workingRatio, /电压幅值（V）.*大于 0/);
    assert.equal(page.boRescueHint.value, page.boIdleReasons.value.workingRatio);
    assert.equal(page.boIdleReasons.value.lock, "");
  }
  Object.assign(config.paramsList[0], { opt: false, val: 500000 });
  assert.equal(page.boIdleReasons.value.workingRatio, "");
  // the working-ratio constraint also has to know which variable is the voltage
  config.paramsList = [{ name: "U", opt: true }];
  assert.deepEqual(snapshot(page.boIdleReasons.value), { band: "", lock: "", anchor: "", workingRatio: "电压角色没有对应到参数，本次不生效" });
  config.algo.bo.roles.voltage = "U";
  assert.equal(page.boIdleReasons.value.workingRatio, "");
  // nothing is said about a switch that is off
  Object.assign(config.algo.bo, { band: { ...config.algo.bo.band, enabled: false }, lock: { ...config.algo.bo.lock, enabled: false } });
  config.algo.bo.physics.workingRatio.enabled = false;
  config.targetsList = [];
  assert.deepEqual(snapshot(page.boIdleReasons.value), { band: "", lock: "", anchor: "", workingRatio: "" });
  // an anchor radius that is filled in does need the band
  config.algo.bo.anchor.radius = 0.2;
  assert.equal(page.boIdleReasons.value.anchor, noBand);
});

test("a failed start shows the reason the backend wrote, whatever shape it came in", () => {
  const page = loadHandlers("CstOpt", ["errorText"], {});
  assert.equal(page.errorText({ response: { data: { status: "error", message: "请选择存在的 .cst 项目文件" } } }), "请选择存在的 .cst 项目文件");
  assert.equal(page.errorText({ response: { data: { detail: "任务不在运行中" } } }), "任务不在运行中");
  // a cleared number box: the schema's rejection is a list; the first entry names the field
  const rejected = { response: { data: { detail: [{ loc: ["body", "algo", "nGen"], msg: "Input should be a valid integer" }] } } };
  assert.equal(page.errorText(rejected), "algo.nGen：Input should be a valid integer");
  assert.equal(page.errorText({ response: { data: "Failed to start task: boom" } }), "Failed to start task: boom");
  assert.equal(page.errorText(new Error("Network Error"), "Network Error"), "Network Error");
  assert.equal(page.errorText({}, undefined), "未知错误");
});

test("the review note appears only when the backend will actually write a review", () => {
  const config = { paramsList: [{ name: "a", opt: true }], algo: { type: "BO-COLD", nGen: 3, bo: null } };
  const scatterDataArrayRaw = [];
  const page = loadHandlers("CstOpt", ["DEFAULT_ROLES", "BO_CONFIRM_COUNT", "defaultBo", "boRoleValue", "boJointKept", "coldBoInitialBudget",
    "boReportExpected", "boReviewExpected"], { config, computed: computedLike, isColdBo: ref(true), scatterDataArrayRaw });
  config.algo.bo = page.defaultBo();
  for (let i = 0; i < 4; i++) scatterDataArrayRaw.push({ gen: i + 1, ind: 1, metrics: { _bo: { status: "feasible" } } });
  // LLM off: never, whatever the points look like
  config.algo.bo.llmAssist.enabled = false;
  assert.equal(page.boReviewExpected(), false);
  // LLM on with the review on: only past the opening, and with a point that met every constraint
  config.algo.bo.llmAssist.enabled = true;
  assert.equal(page.boReviewExpected(), false);                 // four points, the opening takes thirteen
  config.algo.bo.hybridRandom = 1;                              // opening = the baseline + one spread point
  assert.equal(page.boReviewExpected(), true);
  scatterDataArrayRaw.forEach(point => { point.metrics._bo.status = "infeasible"; });
  assert.equal(page.boReviewExpected(), false);
  scatterDataArrayRaw[0].metrics._bo.status = "feasible";
  config.algo.bo.llmAssist.report = false;
  assert.equal(page.boReviewExpected(), false);
  config.algo.bo.llmAssist.report = true;
  assert.equal(page.boReviewExpected(), true);
});

test("a task from another page still running is pointed out instead of being ignored", () => {
  const shown = [];
  const page = loadHandlers("CstOpt", ["foreignTaskKind", "noticeForeignTask"], { dialog: { info: options => shown.push(options) } });
  assert.deepEqual(["sweep_1", "nn_2", "weird"].map(id => page.foreignTaskKind(id)), ["联合扫参", "神经网络", "其他页面"]);
  page.noticeForeignTask("sweep_abc");
  assert.equal(shown.length, 1);
  assert.match(shown[0].content, /联合扫参任务 \[sweep_abc\]/);
  assert.equal(shown[0].negativeText, undefined);              // nothing to terminate from this page
});

test("the sweep page also points out a task that belongs to another page", () => {
  const shown = [];
  const page = loadHandlers("CstSweep", ["foreignTaskKind", "noticeForeignTask"], { dialog: { info: options => shown.push(options) } });
  assert.deepEqual(["sim_1", "nn_2", "weird"].map(id => page.foreignTaskKind(id)), ["联合优化", "神经网络", "其他页面"]);
  page.noticeForeignTask("sim_abc");
  assert.equal(shown.length, 1);
  assert.match(shown[0].content, /联合优化任务 \[sim_abc\]/);
  assert.equal(shown[0].negativeText, undefined);
  // and it says so when the page opens and the running task is not a sweep
  const source = fs.readFileSync(path.join(__dirname, "../src/views/CstSweep.vue"), "utf8");
  assert.match(source, /\} else \{\s*noticeForeignTask\(activeTaskId\);\s*\}/);
});

test("the data center lists a task's model calls under names people can read", () => {
  const page = loadHandlers("DataCenter", ["LLM_STAGE_LABELS", "llmStageLabel", "llmTime", "llmMetaText", "readableText"], {});
  assert.equal(page.llmStageLabel({ tag: "review_agent" }), "收尾复盘");
  assert.equal(page.llmStageLabel({ tag: "law_binding" }), "规律绑定");
  assert.equal(page.llmStageLabel({}), "调用");
  assert.match(page.llmMetaText({ ts: 1700000000, point_index: 12, model: "glm-5.4", latency_s: 86.2, tokens: 4096 }),
    /落在第 12 点 · glm-5\.4 · 86 秒 · 4096 token/);
  assert.deepEqual(page.readableText('{"a":1}').split("\n"), ["{", '  "a": 1', "}"]);   // a JSON reply is laid out, anything else is left alone
  assert.equal(page.readableText("不是 JSON"), "不是 JSON");
  assert.equal(page.readableText(null), "");
  const source = fs.readFileSync(path.join(__dirname, "../src/views/DataCenter.vue"), "utf8");
  assert.match(source, /v-if="!isLogArchive && llmCalls\.length" name="llm" tab="大模型调用"/);   // only for a task that has calls
  assert.match(source, /fetchLlmCalls\(task\.id, signal\)/);
});

test("what the page shows matches what the engine does", () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  // a blank side-ratio limit: the old engines assume 10 %, the hybrid BO assumes no limit
  assert.match(source, /:placeholder="isColdBo \? '无\(不限\)' : '无\(默认10%\)'"/);
  // scale and weight are only read by the old engines' scoring
  assert.match(source, /<n-grid v-if="!isColdBo" :x-gap="20" :cols="2">\s*<n-gi>\s*<n-input-number\s*v-model:value="target.reference_scale"/);
  // the review note goes through the backend's own conditions
  assert.equal((source.match(/boReviewExpected\(\)/g) || []).length, 2);
  assert.doesNotMatch(source, /if \(boReportExpected\)/);
  // the backend's "no model configured" answer is used
  assert.match(source, /v-if="llmOptions\.loaded && !llmOptions\.available"/);
  // every stored field of a point is one click away in a detail drawer, not on the inspector itself
  assert.match(source, /@click="pointDetailVisible = true"/);
  // the live law binding is no longer called an old feature, and a tag nothing writes is gone
  const page = loadHandlers("CstOpt", ["RECORD_STAGES"], {});
  assert.equal(page.RECORD_STAGES.law_binding, "规律绑定");
  assert.equal("probe" in page.RECORD_STAGES, false);
});

test("a point's detail is laid out as titled sections holding only what was stored", async () => {
  const names = ["anode_cavity_r", "slot_angle", "cathode_r", "Va"];
  const page = loadHandlers("CstOpt", ["BO_PHASE_LABELS", "RECORD_KEY_LABELS", "boStatusLabels", "boConstraintLabel", "pointDetailModel",
    "recordValueText", "flattenRecord"], { ...await boPointAnalysis() });
  const rowsOf = (point) => {
    const rows = [];
    page.flattenRecord(page.pointDetailModel(point, 20, names), null, 0, rows);
    return rows;
  };
  const headings = rows => rows.filter(row => row.heading && row.depth === 0).map(row => row.heading);
  const pairs = rows => rows.filter(row => !row.heading).map(row => row.label + "=" + row.text);
  // a quota point: its origin, what the engine computed, the GP's judgement of it, the measured constraints, the LLM's proposal
  const quota = { phase: "search", label: "名额·LLM·改进", status: "feasible", error: null, seconds: 187.4, restart: false,
    constraints: { 效率: 52.25, 效率_fluc_rel: 0.031, 频率: 5.812, 频率_side_ratio: 0.04 },
    strategy: "名额", model: "GP", feasibility: 0.625, prediction: 51.2, uncertainty: 3.5, radius: 0.35,
    quota: { ordinal: 1, proposer: "llm", role: "improve", item: { role: "improve", params: { Va: 520000 }, reason: "near the best",
      confidence: "high", expected_freq: 5.8, expected_eff: 51, expected_power: 2 } },
    selection_audit: { selected_source: "名额·LLM·改进", gp_judge: { feasible_prob: 0.41, rank: 123, pool: 517, predicted_frequency: 5.9,
      frequency_sd: 0.08, predicted_objective: 49.5, objective_sd: 4.1, selected_label: "覆盖", llm_selected: false } } };
  let rows = rowsOf(quota);
  assert.deepEqual(snapshot(headings(rows)), ["来历与状态", "选点时引擎算的", "GP 对这个名额点的看法", "各项约束的实测值", "大模型这一步给出的"]);
  const pairsOf = (heading) => {
    const start = rows.findIndex(row => row.heading === heading);
    const end = rows.findIndex((row, i) => i > start && row.heading && row.depth === 0);   // the next section, not a sub-heading
    return pairs(rows.slice(start + 1, end === -1 ? undefined : end));
  };
  assert.deepEqual(snapshot(pairsOf("来历与状态")), ["阶段=逐点选点", "来历=名额·LLM·改进", "状态=达标", "耗时 (s)=187.4", "名额=第 1 个 · 大模型 · 改进"]);
  assert.deepEqual(snapshot(pairsOf("选点时引擎算的")), ["选点策略=名额", "选点模型=GP", "估计可行概率=62.5%", "预测的主目标=51.2",
    "主目标的不确定度=3.5", "信赖域半径=0.35"]);
  assert.deepEqual(snapshot(pairsOf("GP 对这个名额点的看法")), ["可行概率=41%", "名次 / 候选池=123 / 517", "预测频率=5.9", "频率的不确定度=0.08",
    "预测的主目标=49.5", "主目标的不确定度=4.1", "GP 本来会选=覆盖", "大模型给的点就是 GP 的首选=否"]);
  assert.deepEqual(snapshot(pairsOf("各项约束的实测值")), ["效率=52.25", "效率 波动（相对，小数）=0.031", "频率=5.812", "频率 杂模比（小数）=0.04"]);
  assert.deepEqual(snapshot(pairsOf("大模型这一步给出的")), ["角色=improve", "Va=520000", "理由=near the best", "把握=high",
    "预期频率 (GHz)=5.8", "预期效率 (%)=51", "预期功率 (GW)=2"]);
  assert.deepEqual(snapshot(rows.filter(row => row.heading).map(row => row.depth)), [0, 0, 0, 0, 0, 1]);   // the parameters sit one level under the proposal
  // a pull-in step: where it started and which knob it moved; a rescue step: the cathode and voltage it set
  rows = rowsOf({ phase: "search", label: "拉进带", status: "infeasible", seconds: 12, constraints: { 频率: 5.9 }, strategy: "进带", model: "—",
    radius: 0.7, restart: false, band: { kind: "pullIn", from: 6, variable: "anode_cavity_r", position: 27.4 } });
  assert.ok(pairs(rows).includes("进带=从第 6 点出发，把 anode_cavity_r 改到 27.4"));
  assert.ok(pairs(rows).includes("选点策略=进带"));
  rows = rowsOf({ phase: "search", label: "拉进带", status: "feasible", band_skipped: [4],
    band: { kind: "pullIn", from: 8, variable: "Va", position: 500000,
      positions: { Va: 500000, slot_angle: 0 }, predicted_frequency: 5.82 },
    progress: { kind: "first_feasible", failures: 0 },
    retry_log: [{ stage: "result_open" }] });
  assert.ok(pairs(rows).includes("进带=从第 8 点出发，把 Va 改到 500000、slot_angle 改到 0"));
  assert.ok(pairs(rows).includes("调频时的预测频率=5.82"));
  assert.ok(pairs(rows).includes("本步未生成进带方案的起点=第 4 点"));
  assert.ok(pairs(rows).includes("本步进展=首次全部达标"));
  assert.ok(!pairs(rows).some(text => text.startsWith("归一化总超限量=")));
  assert.ok(pairs(rows).includes("停滞计数=0"));
  assert.ok(pairs(rows).includes("自动恢复记录=重新打开结果文件"));
  rows = rowsOf({ phase: "search", label: "救活", status: "feasible", seconds: 12, constraints: {}, strategy: "进带", model: "—", radius: 0.7,
    restart: true, band: { kind: "rescue", from: 4, cathode_radius: 11.2, voltage: 525000 }, challenger: { index: 7, objective: 2.063, left: 2 } });
  assert.ok(pairs(rows).includes("进带=从第 4 点出发，阴极改成 11.2 mm、电压改成 525 kV"));
  assert.ok(pairs(rows).includes("来历=起振修复"));   // the record stores “救活”; the page shows the name it has used since 12-12
  assert.deepEqual(snapshot(pairs(rows).filter(text => /^(重启步|挑战者)=/.test(text))), ["重启步=是", "挑战者=以第 7 点为中心（那个点的主目标读数 2.063）"]);
  // an opening point has only its origin: no sections for what was not stored
  rows = rowsOf({ phase: "sensitivity", label: "联合扰动 anode_cavity_r / slot_angle", status: "feasible", seconds: 3, constraints: {}, pair: [0, 1] });
  assert.deepEqual(snapshot(headings(rows)), ["来历与状态"]);
  assert.deepEqual(snapshot(pairs(rows)), ["阶段=开局设计", "来历=联合扰动 anode_cavity_r / slot_angle", "状态=达标", "耗时 (s)=3",
    "联合扰动的两个变量=anode_cavity_r / slot_angle"]);
  assert.equal(page.pointDetailModel(null, 1, names), null);
  // a GP-chosen step says whether the choice differed from coverage alone and whether anchoring was used
  rows = rowsOf({ phase: "search", label: "锁频投影", status: "feasible", seconds: 9, constraints: { 频率: 5.8 }, strategy: "cEI", model: "GP",
    feasibility: 0.8, acquisition: 0.012345, prediction: 50, radius: 0.175, restart: false,
    selection_audit: { scoring_constraints: ["效率_fluc_rel", "频率"], selected_choice: { predicted_frequency: 5.81, predicted_objective: 50, log_score: -3.2, anchored: true },
      coverage_choice: { predicted_frequency: 5.95, predicted_objective: 48 }, changed_choice: true, max_normalized_parameter_difference: 0.12, anchored_candidates: 40 } });
  assert.deepEqual(snapshot(pairsOf("选点时引擎算的")), ["选点策略=cEI", "选点模型=GP", "估计可行概率=80%", "约束 EI=0.012345", "预测的主目标=50",
    "信赖域半径=0.175", "计分用到的约束=效率 波动（相对，小数）、频率", "选中的候选：预测频率=5.81", "选中的候选：预测的主目标=50",
    "选中的候选：对数得分=-3.2", "选中的候选：用了锚定预测=是", "只按覆盖会选的候选：预测频率=5.95", "只按覆盖会选的候选：预测的主目标=48",
    "最后选的不是只按覆盖的那一个=是", "两者最大的参数差（归一化）=0.12", "候选池里有锚的候选数=40"]);
});

// ---- the precheck that runs after "start" is clicked and before the task is created ----
const precheckReport = (extra) => ({ state: "findings", roles: [
  { role: "cathode_radius", label: "阴极半径", name: "cathode_r", source: "管型描述" },
  { role: "voltage", label: "电压", name: "U0", source: "大模型" },
  { role: "slot_angle", label: "缝隙张角", name: null, source: null }],
  findings: [{ kind: "working_ratio", severity: "warn", text: "电压范围只够得着窗口的 74%" },
    { kind: "baseline", severity: "info", text: "Va 的基准值贴着上限" }],
  notes: [], llm: { model: "glm-5.4", latency_s: 14.4 }, ...extra });

test("the precheck runs before the start only when the engine will use it", async () => {
  const config = { cstPath: "x.cst", algo: { type: "BO-COLD", nGen: 24, bo: null } };
  let choice = true;
  const shown = [];
  const page = loadHandlers("CstOpt", ["DEFAULT_ROLES", "defaultBo", "sanitizeBo", "buildConfigPayload", "errorText",
    "applyPrecheckRoles", "precheckBeforeStart"], { config, isColdBo: ref(true), llmOptions: ref(llmOptions),
    askPrecheckDecision: async (report) => { shown.push(report); return choice; } });
  config.algo.bo = page.defaultBo();
  const sent = [];
  let reply = { data: { status: "success", precheck: { ...precheckReport(), state: "passed", findings: [] } } };
  page.axios = { post: async (url, payload) => { sent.push([url, payload]); return reply; } };
  // the assistant or the precheck switched off: no request, nothing to say
  config.algo.bo.llmAssist.enabled = false;
  config.algo.bo.llmAssist.precheck = true;
  assert.deepEqual(snapshot(await page.precheckBeforeStart()), { decision: null, note: "" });
  config.algo.bo.llmAssist.enabled = true;
  config.algo.bo.llmAssist.precheck = false;
  assert.deepEqual(snapshot(await page.precheckBeforeStart()), { decision: null, note: "" });
  assert.deepEqual(sent, []);
  // nothing found: one request to the precheck endpoint; the roles the model found go into the "physical roles" boxes
  config.algo.bo.llmAssist.precheck = true;
  let result = await page.precheckBeforeStart();
  assert.deepEqual(sent.map(([url]) => url), ["/api/precheck"]);
  assert.equal(sent[0][1].algo.bo.cstPath, undefined);
  assert.equal("precheckDecision" in sent[0][1].algo.bo, false);
  assert.equal(result.decision, "passed");
  assert.ok(result.note.includes("没有发现问题") && result.note.includes("glm-5.4") && result.note.includes("认出 2 / 3"), result.note);
  assert.deepEqual(snapshot(config.algo.bo.roles), { voltage: "U0", cathode_radius: "cathode_r" });
  // findings: the page asks; skipping carries on and remembers the choice for the backend
  reply = { data: { status: "success", precheck: precheckReport() } };
  result = await page.precheckBeforeStart();
  assert.equal(shown.length, 1);
  assert.ok(result.note.includes("2 项发现") && result.note.includes("跳过"), result.note);
  assert.equal(result.decision, "skipped");
  choice = false;
  result = await page.precheckBeforeStart();
  assert.equal(result.decision, "back");
  assert.ok(result.note.includes("回去修改"), result.note);
  // the precheck could not run: the start is not held up, the reason goes into the log
  reply = { data: { status: "success", precheck: { state: "unavailable", reason: "大模型助手或开跑前体检没有打开", roles: [] } } };
  result = await page.precheckBeforeStart();
  assert.deepEqual([result.decision, result.note], [null, "开跑前体检没跑成（大模型助手或开跑前体检没有打开），照常启动"]);
  reply = Promise.reject({ message: "Request failed", response: { data: { detail: [{ loc: ["body", "algo"], msg: "字段不合法" }] } } });
  result = await page.precheckBeforeStart();
  assert.equal(result.decision, null);
  assert.equal(result.note, "开跑前体检没跑成（algo：字段不合法），照常启动");

  // The user may select a different configuration while the findings dialog is open.
  reply = { data: { precheck: precheckReport() } };
  config.algo.bo.roles = {};
  page.askPrecheckDecision = async () => { config.algo.nGen += 1; return true; };
  result = await page.precheckBeforeStart();
  assert.equal(result.decision, "back");
  assert.equal(result.stale, true);
  assert.deepEqual(config.algo.bo.roles, {});
  page.axios.post = async () => { config.cstPath = "other.cst"; throw new Error("offline"); };
  result = await page.precheckBeforeStart();
  assert.equal(result.decision, "back");
  assert.equal(result.stale, true);
  page.axios.post = async () => { config.selectedHistoryTask = "sim_pending"; return reply; };
  result = await page.precheckBeforeStart();
  assert.equal(result.stale, true);
  assert.deepEqual(config.algo.bo.roles, {});
});

test("the precheck dialog shows the roles and the findings and settles once", async () => {
  const opened = [];
  const h = (tag, props, children) => ({ tag, props, children: [children].flat(3).filter((child) => child !== null && child !== undefined) });
  const page = loadHandlers("CstOpt", ["askPrecheckDecision"], { h, dialog: { warning: (options) => opened.push(options) } });
  const text = (node) => typeof node === "string" ? node : (node.children || []).map(text).join("");
  let pending = page.askPrecheckDecision(precheckReport());
  const options = opened[0];
  assert.equal(options.title, "开跑前体检：2 项发现");
  assert.deepEqual([options.positiveText, options.negativeText, options.closable, options.maskClosable],
    ["跳过，照常跑", "回去修改", false, false]);
  const body = options.content();
  const findings = body.children.filter((node) => node.tag === "div" && node.props.class.includes("precheck-finding"));
  assert.deepEqual(findings.map((node) => [node.props.class.join(" ").trim(), text(node)]),
    [["precheck-finding is-warn", "提醒电压范围只够得着窗口的 74%"], ["precheck-finding", "提示Va 的基准值贴着上限"]]);
  const roles = body.children.find((node) => node.props.class === "precheck-roles");
  assert.deepEqual(roles.children.map(text), ["阴极半径", "cathode_r（管型描述）", "电压", "U0（大模型）", "缝隙张角", "没认出"]);
  assert.equal(roles.children[5].props.class, "is-missing");
  assert.ok(text(body).includes("认出的物理角色（2 / 3）") && text(body).includes("大模型的备注：") === false);
  options.onPositiveClick();
  options.onAfterLeave();                                   // leaving the dialog afterwards must not undo the choice
  assert.equal(await pending, true);
  pending = page.askPrecheckDecision({ ...precheckReport(), llm: { note: "腔半径拿不准" }, notes: ["管型描述没读出来"] });
  const second = opened[1];
  const secondBody = second.content();
  assert.ok(text(secondBody).includes("大模型的备注：腔半径拿不准") && text(secondBody).includes("没跑成的步骤：管型描述没读出来"));
  second.onNegativeClick();
  assert.equal(await pending, false);
  pending = page.askPrecheckDecision(precheckReport());
  opened[2].onAfterLeave();                                 // closed some other way (escape): counts as going back
  assert.equal(await pending, false);
});

test("a start asks the precheck before it locks the page, and tells the backend what was decided", () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  const start = source.slice(source.indexOf("const startOptimization = async () => {"));
  const order = ["await precheckBeforeStart()", 'precheck.decision === "back"', "isRunning.value = true",
    "payload.algo.bo.precheckDecision = precheck.decision", "axios.post(`${API_BASE}/start_optimization`"];
  const positions = order.map((piece) => start.indexOf(piece));
  assert.ok(positions.every((at) => at >= 0), order.join(" | "));
  assert.deepEqual(positions, [...positions].sort((a, b) => a - b));
  assert.ok(start.indexOf('axios.post(`${API_BASE}/precheck`') < 0);   // the precheck itself is asked through precheckBeforeStart
});


// ---- Home: the record of the tube, the last seven days, and what "online" means ----
const twoDecimals = (value) => Number(value).toFixed(2);
const recordData = () => ({
  tube: "5.8-12cavity_with cold.cst", tasks: 21, points: 143,
  records: [
    { kind: "efficiency", label: "效率", unit: "%", value: 78.2863880524615, task_id: "sim_a", task_name: "宽框普通 BO", index: 33,
      with: { power: { label: "功率", unit: "GW", value: 0.701 }, frequency: { label: "频率", unit: "GHz", value: 5.85 } } },
    { kind: "power", label: "功率", unit: "GW", value: 2.7934706297481307, task_id: "sim_b", task_name: "旧运行", index: 70,
      with: { efficiency: { label: "效率", unit: "%", value: 52.224 }, frequency: { label: "频率", unit: "GHz", value: 5.8208 } } },
  ],
});

test("the record card shows the best efficiency of the tube, then the best power and the frequency at that point", () => {
  const page = loadHandlers("Home", ["recordCard"], { formatScore: twoDecimals });
  const powerOnly = page.recordCard({ ...recordData(), records: [recordData().records[1]] });
  const card = page.recordCard(recordData());
  assert.deepEqual(snapshot([card.value, card.unit, card.stats, card.taskId, card.chip]),
  ["78.29", "%", ["最大功率 2.79 GW", "这一点频率 5.85 GHz"], "sim_a", "143 个达标点"]);
  // 哪一项、第几点在任务名前面，卡片把后面截掉时这两样还看得见
  assert.equal(card.subtitle, "5.8-12cavity_with cold.cst · 效率纪录出自第 33 点 ·「宽框普通 BO」");
  assert.equal(card.chipTitle, "21 个混合 BO 任务的达标点里挑出来的");
  assert.deepEqual(snapshot([powerOnly.value, powerOnly.unit, powerOnly.stats, powerOnly.taskId]),
    ["2.79", "GW", ["最高效率 —", "这一点频率 5.82 GHz"], "sim_b"]);
  const nothing = page.recordCard({ tube: "x.cst", tasks: 3, points: 0, records: [] });
  assert.deepEqual(snapshot([nothing.value, nothing.chip, nothing.taskId]), ["—", "暂无纪录", null]);
  assert.equal(page.recordCard(null).chip, "暂无任务");
});

test("the recent-experiments line counts a week of tasks and says when it is showing older ones", () => {
  const page = loadHandlers("Home", ["windowCountSummary"], {});
  const tasks = [{ status: "running" }, { status: "completed" }, { status: "completed" }, { status: "error" }, { status: "stopped" }];
  assert.equal(page.windowCountSummary({ total: 5, fallback: false }, tasks, 7), "近 7 天 · 运行中 1 · 已完成 2 · 中断 2");
  assert.equal(page.windowCountSummary({ total: 2, fallback: false }, [{ status: "completed" }, { status: "completed" }], 7),
    "近 7 天 · 运行中 0 · 已完成 2");
  assert.equal(page.windowCountSummary({ total: 0, fallback: false }, [], 7), "近 7 天还没有实验");
  assert.equal(page.windowCountSummary({ total: 5, fallback: true }, tasks, 7), "近 7 天没有实验，显示的是更早的 5 个");
});

test("the home page asks for the whole week and keeps the count when tasks are hidden by hand", async () => {
  const windowTasks = ref([]);
  const recentTasks = ref([]);
  const recentWindow = {};
  let stored = JSON.stringify(["sim_hidden"]);
  const sent = [];
  const page = loadHandlers("Home", ["fetchRecentTasks"], {
    workspaceRequests: new AbortController(),
    windowTasks, recentTasks, recentWindow, localStorage: { getItem: () => stored }, syncHiddenState() {}, RECENT_DAYS: 7,
    readHiddenIds: () => JSON.parse(stored),
    fetchLatestConvergence() {},
    axios: { get: async (url, options) => {
      sent.push([url, options]);
      return { data: { status: "success", total: 6, fallback: false, tasks: ["sim_a", "sim_hidden", "sim_b", "sim_c", "sim_d", "sim_e"].map((id) => ({ id })) } };
    } },
  });
  await page.fetchRecentTasks();
  assert.equal(sent[0][1].signal, page.workspaceRequests.signal);
  assert.deepEqual(JSON.parse(JSON.stringify([sent[0][0], sent[0][1].params])), ["/api/recent_tasks", { task_type: "all", days: 7, limit: 0 }]);
  assert.deepEqual([recentWindow.total, recentWindow.fallback, windowTasks.value.length, recentTasks.value.map((t) => t.id).join()],
    [6, false, 6, "sim_a,sim_b,sim_c,sim_d,sim_e"]);                       // the number is the real total; the list drops hidden ones
  stored = "[]";
  await page.fetchRecentTasks();
  assert.equal(recentTasks.value.length, 6);
});

test("CST is online only when the backend says the import worked; an unfinished probe keeps what was shown", async () => {
  const apiStatus = ref("error"), cstStatus = ref("error"), cstDetail = ref(""), sysEnv = { cst: "检测中" };
  let reply = { data: { status: "ok", cst_alive: true, cst_detail: "能调用 cst.interface" } };
  const page = loadHandlers("Home", ["refreshSystemStatus"], { apiStatus, cstStatus, cstDetail, sysEnv, axios: { get: async () => reply } });
  await page.refreshSystemStatus();
  assert.deepEqual([apiStatus.value, cstStatus.value, cstDetail.value], ["running", "running", "能调用 cst.interface"]);
  reply = { data: { status: "ok", cst_alive: null, cst_detail: "还没检测" } };
  await page.refreshSystemStatus();
  assert.equal(cstStatus.value, "running");                                // not probed yet: no flicker to offline
  reply = { data: { status: "ok", cst_alive: false, cst_detail: "导入 cst.interface 失败" } };
  await page.refreshSystemStatus();
  assert.deepEqual([cstStatus.value, cstDetail.value], ["error", "导入 cst.interface 失败"]);
  reply = { data: { status: "ok" } };                                      // a backend that reports nothing about CST
  sysEnv.cst = "CST Studio Suite 2024 (AMD64)";
  await page.refreshSystemStatus();
  assert.equal(cstStatus.value, "error");                                  // the environment string no longer counts as online
});

test("the score is named after what it is: the hybrid BO has no composite score", async () => {
  const { coldBoObjectiveName, rawScoreLabel, scoreColumnTitle, trueScore } = await boScore();
  const targets = [{ name: "效率 (%)", mode: "maximize" }, { name: "频率 (GHz)", mode: "target" }, { name: "功率 (GW)", mode: "maximize" }];
  assert.equal(coldBoObjectiveName({ targetsList: targets, algo: { bo: { objective: "功率 (GW)" } } }), "功率 (GW)");
  assert.equal(coldBoObjectiveName({ targetsList: targets }), "效率 (%)");   // not chosen in the form: efficiency comes first, as in the engine
  assert.equal(coldBoObjectiveName({ targetsList: [{ name: "频率偏差 (GHz)", mode: "minimize" }] }),
    "频率偏差 (GHz)（取相反数，越大越好）");                                      // the engine stores a minimised objective negated
  assert.equal(coldBoObjectiveName({}), "主目标");
  const bo = { targetsList: targets, algo: { type: "BO-COLD", bo: { objective: "功率 (GW)" } } };
  assert.equal(rawScoreLabel(bo), "可行点的功率 (GW)");                         // the scatter draws the stored number
  assert.equal(rawScoreLabel({ targetsList: targets, algo: { type: "SAEA-GA" } }), "综合得分 (Score)");
  assert.equal(rawScoreLabel({ ...bo, algo: { type: "BO-ONLINE" } }), "可行点的效率 (%)");   // the name before the clean-up: the same engine
  assert.equal(scoreColumnTitle(bo), "可行点的功率 (GW)");                     // the table shows the value as measured
  assert.equal(scoreColumnTitle({ targetsList: targets }), "综合得分");
  const deviation = { targetsList: [{ name: "频率偏差 (GHz)", mode: "minimize" }], algo: { type: "BO-COLD" } };
  assert.equal(scoreColumnTitle(deviation), "可行点的频率偏差 (GHz)");
  assert.deepEqual([trueScore(-0.30, deviation), trueScore(null, deviation), trueScore(1.98, bo), trueScore(-3, { targetsList: targets })],
    [0.30, null, 1.98, -3]);
});

test("the data center names the score column after what it is and shows a minimised objective as measured", async () => {
  const page = loadHandlers("DataCenter", ["scoreColumn", "scoreTitle", "championTitle"], {
    ...await boScore(), formatScore: (value) => Number(value).toFixed(2), computed: computedLike,
    selectedTask: ref({ config_json: null }),
  });
  const targets = [{ name: "频率偏差 (GHz)", mode: "minimize" }, { name: "功率 (GW)", mode: "maximize" }];
  const deviation = { targetsList: targets, algo: { type: "BO-COLD", bo: { objective: "频率偏差 (GHz)" } } };
  const column = page.scoreColumn(deviation);
  const rows = [{ score: -0.30 }, { score: -0.12 }, { score: -0.25 }, { score: null }];
  assert.equal(column.title, "可行点的频率偏差 (GHz)");                         // not the same name as the plain metric column
  assert.deepEqual(rows.map(column.render), ["0.30", "0.12", "0.25", "--"]);          // the engine stores a minimised objective negated
  assert.deepEqual([...rows].sort(column.sorter).map((row) => row.score), [null, -0.12, -0.25, -0.30]);   // by the number shown
  page.selectedTask.value = { config_json: deviation };
  assert.deepEqual([page.scoreTitle.value, page.championTitle.value], ["可行点的频率偏差 (GHz)", "历史冠军（频率偏差 (GHz) 最低）"]);
  const power = { targetsList: targets, algo: { type: "BO-COLD", bo: { objective: "功率 (GW)" } } };
  page.selectedTask.value = { config_json: power };
  assert.deepEqual([page.scoreColumn(power).title, page.scoreColumn(power).render({ score: 1.98 }), page.championTitle.value],
    ["可行点的功率 (GW)", "1.98", "历史冠军（功率 (GW) 最高）"]);                        // a maximised objective is stored as measured
  const ga = { targetsList: targets, algo: { type: "SAEA-GA" } };
  page.selectedTask.value = { config_json: ga };
  assert.deepEqual([page.scoreTitle.value, page.championTitle.value, page.scoreColumn(ga).render({ score: -3 })],
    ["综合得分", "历史冠军 (Top Score)", "-3.00"]);                                     // another algorithm: as before
});

test("the recent-experiments table says which quantity it shows for the hybrid BO", () => {
  const page = loadHandlers("Home", ["formatBestScore"], { formatScore: twoDecimals });
  assert.equal(page.formatBestScore({ bestEff: "Score: 1.98e+00" }), "1.98");            // another algorithm: the composite score, as before
  assert.equal(page.formatBestScore({ bestEff: "Score: -3.00e-01", objectiveMinimize: true }), "0.30");   // the engine stores a minimised objective negated
  assert.equal(page.formatBestScore({ bestEff: "--" }), "—");
  // which objective it is sits on the line above the number, so the number stays clear of the arrow button
  const source = fs.readFileSync(path.join(__dirname, "../src/views/Home.vue"), "utf8");
  assert.ok(source.includes('<span v-if="row.objective" class="score-name">{{ row.objective }}</span>'));
});

test("what the home page says matches what it does", () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/views/Home.vue"), "utf8");
  assert.ok(source.includes("<h2>最近任务 · 迭代曲线</h2>"));
  assert.ok(!source.includes("最近最优得分"));                              // the old card is gone
  assert.ok(source.includes('{{ recentWindow.total }}<span class="kpi-unit">条</span>'));
  assert.ok(source.includes('<span class="count-pill tabular-nums">{{ recentWindow.total }}</span>'));
  assert.ok(source.includes(':title="cstDetail || null"'));                // the CST verdict can be inspected
  assert.ok(source.includes("fetchTubeRecords();"));                       // asked again on “刷新状态”
  // the header button next to “刷新状态” was removed on 12-08 (the top bar already links to the optimization page);
  // “重新检测” makes the backend probe CST now instead of reading its 5-second cache
  assert.ok(!/<header class="page-head">[\s\S]*?<\/header>/.test(source) || !/<header class="page-head">[\s\S]*?<\/header>/.exec(source)[0].includes("发起联合优化"));
  assert.ok(source.includes('params: force ? { force: 1 } : {}'));
  // 12-08 的教训：给“刷新状态”的处理函数改名时漏了页面加载时那一处调用，首页加载后什么都没取。
  // 加载时调用的每个函数都必须还声明着
  const script = source.split("<script setup>")[1].split("</script>")[0];
  const mounted = /onMounted\(\(\) => \{([\s\S]*?)\n\}\);/.exec(script)[1];
  const called = [...new Set([...mounted.matchAll(/(?<![.\w$])([a-zA-Z_$][\w$]*)\s*\(/g)].map((m) => m[1]))]
    .filter((name) => !["if"].includes(name));
  assert.ok(called.length >= 5, "the mount hook was not read");
  for (const name of called) {
    assert.ok(new RegExp("(?:const|let|function)\\s+" + name + "\\b").test(script), "the page calls " + name + " when it mounts but it is not declared");
  }
  assert.ok(/\.table-scroll\s*\{[^}]*max-height:\s*384px/.test(source));   // a long week scrolls inside the card
  // the scoring tab and old sandbox were replaced by the aligned manual + hybrid BO strategy guide
  assert.ok(!source.includes("ScoreSandbox"));
  assert.ok(!source.includes("评分公式"));
  assert.ok(!source.includes("打分机制"));
  assert.ok(source.includes("<BoStrategyGuide />"));
  // the manual's drawer left this page on 12-08 for a global component, so it opens on whatever page is showing
  assert.ok(!source.includes("<n-drawer"));
  const manual = fs.readFileSync(path.join(__dirname, "../src/components/PlatformManual.vue"), "utf8");
  assert.ok(manual.includes('tab="运行指南"') && manual.includes('tab="图表解读"'));
});

test("the BO strategy guide covers every optional module and matches the engine's Buneman-Hartree formula", () => {
  const filename = path.join(__dirname, "../src/components/BoStrategyGuide.vue");
  const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
  const script = compileScript(descriptor, { id: "BoStrategyGuide" });
  const declarations = script.scriptSetupAst.flatMap(node => node.declarations || []);
  const context = vm.createContext({ Math });
  for (const name of ["M0C2_KEV", "C_LIGHT", "E_OVER_M", "vBhKv"]) {
    const declaration = declarations.find(item => item.id.name === name);
    assert.ok(declaration, "Missing " + name);
    const { start, end } = declaration.init;
    context[name] = vm.runInContext("(" + descriptor.scriptSetup.content.slice(start, end) + ")", context);
  }
  // 12-cavity C-band reference: f0=5.8 GHz, r_a=21 mm, r_c=11.15 mm, B=0.55 T, n=6 -> ~480.4 kV
  const vbh = context.vBhKv(5.8, 21.0, 11.15, 0.55, 6);
  assert.ok(Math.abs(vbh - 480.4) < 0.5, "unexpected vBhKv: " + vbh);
  const raw = fs.readFileSync(filename, "utf8");
  for (const key of ["模块 1 · 尽快进带", "模块 2 · 进带后锁频", "挑战者", "工作比约束", "锚定预测", "LLM 助手"]) {
    assert.ok(raw.includes(key), "missing strategy module " + key);
  }
});

// ---- BoStrategyGuide: the interactive demos follow the engine ----
const guideBindings = () => ({
  computed: computedLike, reactive: (object) => object, ref,
  Workflow: {}, Compass: {}, Crosshair: {}, Gauge: {}, Lock: {}, Sparkles: {}, Target: {}, Trophy: {}, Anchor: {},
});

test("the trust-region demo keeps the radius and switches centre after four misses, the way the engine does", () => {
  const page = loadHandlers("BoStrategyGuide", [
    "TRUST_RULE", "TRUST_CENTER_OPTIONS", "trustFresh", "trustSnapshot", "trustResult", "trustAdvance", "trustInSession", "trustCloseSession",
  ], guideBindings(), "components");
  // one fixed radius for the main search, one session radius per kind of centre, and nothing counted at the start
  assert.deepEqual(snapshot(page.TRUST_RULE), { radius: 0.35, stall: 4, maxFailed: 3, steps: 3, blockedRadius: 0.175, jumpRadius: 0.0875 });
  assert.deepEqual(snapshot(page.trustFresh()), { failures: 0, sessionsFailed: 0, session: null });
  // a miss counts and an improvement throws the count back to zero; neither moves any radius
  const state = { ...page.trustFresh(), centerKind: "blocked" };
  page.trustAdvance(state, false);
  page.trustAdvance(state, false);
  assert.equal(state.failures, 2);
  page.trustAdvance(state, true);
  assert.deepEqual(snapshot([state.failures, state.session]), [0, null]);
  // four misses in a row are a stall: the next step is a session around a blocked point, three steps, never counted as a miss
  const events = [];
  for (let i = 0; i < 4; i++) events.push(page.trustAdvance(state, false).event);
  assert.deepEqual(events, [null, null, null, "stuck"]);
  assert.deepEqual(snapshot([state.failures, state.session.kind, state.session.left]), [4, "blocked", 3]);
  // a session around a blocked point ends the moment it finds a better point
  page.trustInSession(state, false);
  assert.deepEqual(snapshot([state.failures, state.session.left]), [4, 2]);
  page.trustInSession(state, true);
  assert.deepEqual(snapshot([state.failures, state.sessionsFailed, state.session]), [0, 0, null]);
  // three sessions in a row that find nothing: the first two hand over to the next centre, the third clears the count
  for (let i = 0; i < 4; i++) page.trustAdvance(state, false);
  const closes = [];
  for (let session = 1; session <= 3; session++) {
    const steps = [];
    for (let i = 0; i < 3; i++) steps.push(page.trustInSession(state, false));
    closes.push(steps[2].event);
    // the stalled count only moves when the third session clears it
    if (session < 3) {
      assert.equal(state.failures, 4);
      assert.deepEqual(snapshot([state.sessionsFailed, state.session.kind, state.session.left]), [session, "blocked", 3]);
    }
  }
  assert.deepEqual(closes, ["chain", "chain", "pause"]);
  assert.deepEqual(snapshot([state.failures, state.sessionsFailed, state.session]), [0, 0, null]);
  // back on the regular search it takes four misses again before the next session
  for (let i = 0; i < 3; i++) assert.equal(page.trustAdvance(state, false).event, null);
  assert.equal(state.session, null);
  assert.equal(page.trustAdvance(state, false).event, "stuck");
  // a session around an LLM landing runs its three steps even when one of them improves the best point
  state.failures = 3;
  state.centerKind = "llm";
  assert.equal(page.trustAdvance(state, false).event, "stuck");
  assert.equal(state.session.kind, "llm");
  page.trustInSession(state, false);
  page.trustInSession(state, true);
  assert.deepEqual(snapshot([state.failures, state.sessionsFailed, state.session.left, state.session.hit]), [0, 0, 1, true]);
  // ...and when it runs out having improved, it is not a failed session and there is no next one
  assert.equal(page.trustInSession(state, false).event, null);
  assert.deepEqual(snapshot([state.failures, state.sessionsFailed, state.session]), [0, 0, null]);
  // the snapshot taken before each step puts everything back for the undo button
  const saved = page.trustSnapshot(state);
  page.trustAdvance(state, false);
  Object.assign(state, saved);
  assert.deepEqual(snapshot([state.failures, state.session]), [0, null]);
});

test("the trust-region demo draws the fixed box, and inside a session a smaller box around another centre, both inside the chart", () => {
  const page = loadHandlers("BoStrategyGuide", [
    "TRUST_RULE", "TRUST_PLOT", "TRUST_EVALUATED", "TRUST_DIRECTIONS", "TRUST_SCALES", "TRUST_PICKED", "TRUST_SESSION_CENTER",
    "vanDerCorput", "TRUST_COVER", "trustFresh", "trustState", "trustVisual",
  ], guideBindings(), "components");
  const inside = (point) => point.x >= 40 && point.x <= 432 && point.y >= 28 && point.y <= 264;
  const boxInside = (box) => box.x >= 40 && box.x + box.w <= 432 && box.y >= 28 && box.y + box.h <= 264;
  // regular search: the box is the fixed radius around the middle of the chart
  const regular = page.trustVisual.value;
  assert.equal(regular.inSession, false);
  assert.ok(Math.abs(regular.mainBox.x - (40 + 0.15 * 392)) < 1e-9 && Math.abs(regular.mainBox.w - 0.7 * 392) < 1e-9);
  assert.equal(regular.coverage.length, 44);
  assert.ok(inside(regular.picked));
  // a session: the main box stays where it was and a smaller one goes around the new centre
  for (const [kind, radius, points] of [["blocked", 0.175, 24], ["llm", 0.0875, 12]]) {
    Object.assign(page.trustState, page.trustFresh(), { session: { kind, left: 3, hit: false } });
    const view = page.trustVisual.value;
    assert.equal(view.inSession, true);
    assert.ok(Math.abs(view.box.w - 2 * radius * 392) < 1e-9 && Math.abs(view.box.h - 2 * radius * 236) < 1e-9, kind);
    assert.equal(view.coverage.length, points);
    assert.ok(boxInside(view.box) && boxInside(view.mainBox) && inside(view.picked) && inside(view.sessionCenter), kind + " session leaves the chart");
    // the session centre sits at least a fifth of the range from the main centre, like a landing the engine would accept
    assert.ok(Math.max(...page.TRUST_SESSION_CENTER.map(Math.abs)) >= 0.2);
  }
});

test("the guide's tabs walk in the order they are shown and deep links land on a tab", () => {
  const page = loadHandlers("BoStrategyGuide", ["MODULE_ORDER", "nextModuleId", "LLM_STAGES", "guideTargetFrom"], guideBindings(), "components");
  assert.deepEqual(snapshot(page.MODULE_ORDER), ["overview", "opening", "trust", "llm", "band", "lock", "challenger", "workingRatio", "anchor"]);
  assert.equal(page.nextModuleId("ArrowRight", "opening"), "trust");
  assert.equal(page.nextModuleId("ArrowDown", "llm"), "band");            // the end of the first row carries on into the second
  assert.equal(page.nextModuleId("ArrowUp", "band"), "llm");
  assert.equal(page.nextModuleId("ArrowLeft", "overview"), "anchor");    // and wraps round
  assert.equal(page.nextModuleId("End", "overview"), "anchor");
  assert.equal(page.nextModuleId("Home", "anchor"), "overview");
  assert.equal(page.nextModuleId("Enter", "overview"), null);            // other keys are left to the browser
  assert.deepEqual(snapshot(page.guideTargetFrom("llm.quota")), { module: "llm", stage: "quota" });
  assert.deepEqual(snapshot(page.guideTargetFrom("band")), { module: "band", stage: null });
  assert.equal(page.guideTargetFrom("llm.nonsense").module, "llm");
  assert.equal(page.guideTargetFrom("llm.nonsense").stage, null);
  assert.equal(page.guideTargetFrom("nope"), null);
  assert.equal(page.guideTargetFrom(["band"]), null);
  assert.equal(page.guideTargetFrom(""), null);
});

test("the guide's round budget is the same sum the joint-optimization page shows", () => {
  const page = loadHandlers("BoStrategyGuide", [
    "JOINT_STEP", "DEMO_LHS_COORDS", "DEMO_LLM_COORDS", "openingState", "openingVisual", "overviewState",
    "BUDGET_OPTIONS", "BUDGET_KEYS", "budgetChipX", "budgetState", "budget", "REUSE_OPTIONS", "reuseChipX",
  ], guideBindings(), "components");
  // 1 baseline + 12 spread (including LLM) + 4 joint points + 30 search, with verification outside the search budget
  assert.deepEqual(snapshot([page.openingVisual.value.total, page.budget.value.total]), [17, 47]);
  assert.deepEqual(snapshot(page.budget.value.counts),
    { reuse: 0, baseline: 1, opening: 16, search: 30, confirm: 0 });
  // the joint points move a tenth of the range, so a baseline sitting on a limit loses one of them
  assert.equal(page.JOINT_STEP, 0.1);
  page.openingState.pinnedEdge = true;
  assert.deepEqual(snapshot([page.openingVisual.value.jointTotal, page.openingVisual.value.total, page.budget.value.total]), [3, 16, 46]);
  page.openingState.pinnedEdge = false;
  page.budgetState.nGen = 15;
  assert.equal(page.budget.value.total, 32);
  // quota marks show up only when the demo's quota is switched on: every fifth step, at most five
  assert.equal(page.budget.value.quotaMarks.length, 3);
  page.overviewState.quotaOn = false;
  assert.deepEqual(snapshot(page.budget.value.quotaMarks), []);
  page.overviewState.quotaOn = true;
  assert.equal(page.budget.value.quotaMarks.length, 3);
  page.budgetState.nGen = 40;
  assert.equal(page.budget.value.quotaMarks.length, 5);
  // the segments fill the track from end to end and the chips are evenly spaced
  const { x, w } = page.budget.value;
  assert.ok(Math.abs(x.baseline - 18) < 1e-9 && Math.abs(x.confirm + w.confirm - 622) < 1e-9);
  assert.deepEqual(snapshot(page.BUDGET_OPTIONS.map((option) => page.budgetChipX(option))), [466, 520, 574]);
  // re-verifying a design of the same project costs budget the way the page counts it: it comes first
  assert.deepEqual(snapshot(page.REUSE_OPTIONS), [0, 4, 8]);
  assert.deepEqual(snapshot(page.REUSE_OPTIONS.map((option) => page.reuseChipX(option))), [288, 348, 408]);
  assert.ok(page.reuseChipX(8) + 56 <= page.budgetChipX(15), "the re-verification chips do not reach the search-step chips");
  page.budgetState.reuse = 4;
  assert.equal(page.budget.value.counts.reuse, 4);
  assert.equal(page.budget.value.total, 4 + 1 + 16 + 40);
  assert.equal(page.budget.value.x.reuse, 18);
  assert.ok(page.budget.value.x.baseline > 18, "the baseline moves right, the re-verification points come first");
  assert.ok(Math.abs(page.budget.value.x.reuse + page.budget.value.w.reuse - page.budget.value.x.baseline) < 1e-9);
  assert.match(page.budget.value.legend, /^合计 61 次仿真 = 复验 4 \+ 基准 1/);
  assert.match(page.budget.value.titles.reuse, /历史复验 4 次：同一工程改目标后重判仍可用的设计，排在开局设计之前重测一遍/);
  // zero re-verification points draw no segment and leave the sum alone
  page.budgetState.reuse = 0;
  assert.equal(page.budget.value.total, 57);
  assert.equal(page.budget.value.counts.reuse, 0);
  assert.equal(page.budget.value.legend.includes("复验"), false);
  assert.match(page.budget.value.titles.reuse, /只重判不新增仿真/);
});

test("the guide's overview says where the re-verification points come from and that a finished task can be appended to", () => {
  const page = loadHandlers("BoStrategyGuide",
    ["GLOSSARY", "strategyModules", "lifecyclePhases"], guideBindings(), "components");
  const overview = page.strategyModules.find((module) => module.id === "overview");
  const text = overview.points.join("\n");
  assert.match(text, /仿真预算 = 历史复验 \+ 基准 1 次/);
  assert.match(text, /「复用同一工程的历史设计」/);
  assert.match(text, /排在开局设计之前重测（历史复验）/);
  assert.match(text, /跑完之后再点「追加」/);
  assert.match(text, /逐点任务按点加、按批任务按代加，原记录不动/);
  const labels = overview.configs.map((config) => config.label);
  assert.ok(labels.includes("复用同一工程的历史设计"), "the guide names the switch on the page");
  assert.ok(labels.includes("其中重测几个设计（0 = 只重判）"), "the guide names the re-verification count");
  for (const term of overview.terms) assert.ok(page.GLOSSARY[term], term + " is not explained");
  assert.match(page.GLOSSARY["历史复验"], /旧分数、旧预测和失败记录都不当成本次的观测/);
  assert.match(page.GLOSSARY["完成快照"], /精确续算/);
  // the lifecycle strip shows the re-verification points before the opening design
  assert.ok(page.lifecyclePhases.find((phase) => phase.id === "open").desc.includes("复验"));
});

test("the rescue demo shows the handbook's cathode and voltage as they are, inside the chart, for every cavity count", () => {
  const page = loadHandlers("BoStrategyGuide", [
    "M0C2_KEV", "C_LIGHT", "E_OVER_M", "vBhKv", "RESCUE_CAVITIES", "RESCUE_VOLT_MAX", "bandState", "rescueRcToX", "rescueVoltToY", "rescueVisual",
  ], guideBindings(), "components");
  assert.deepEqual(snapshot(page.RESCUE_CAVITIES), [10, 12, 14]);
  for (const cavities of page.RESCUE_CAVITIES) {
    for (let i = 0; i <= 7; i++) {
      page.bandState.cavities = cavities;
      page.bandState.ratio = 1 + i * 0.05;
      const view = page.rescueVisual.value;
      // cathode = (0.85 − 3.83/N) × anode inner radius, never nudged to fit the axis
      assert.ok(Math.abs(view.targetRc - (0.85 - 3.83 / cavities) * 21) < 1e-12, "cathode " + view.targetRc);
      assert.ok(Math.abs(view.targetV - view.targetBh * page.bandState.ratio) < 1e-9);
      assert.ok(view.targetX >= 74 && view.targetX <= 602 && view.targetY >= 28 && view.targetY <= 260, `${cavities} cavities at x${page.bandState.ratio} leaves the chart`);
      assert.ok(view.curvePoints.every((point) => point.y >= 28 && point.y <= 260), `${cavities} cavities: threshold curve leaves the chart`);
    }
  }
});

test("every module in the guide says what backs it, explains its terms and names the page's own controls", () => {
  const page = loadHandlers("BoStrategyGuide", ["GLOSSARY", "EVIDENCE_LABELS", "strategyModules"], guideBindings(), "components");
  const cstOpt = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  const used = new Set();
  for (const module of page.strategyModules) {
    assert.ok(page.EVIDENCE_LABELS[module.evidence.level], module.id + " has no evidence level");
    assert.ok(module.evidence.text.length > 20, module.id + " says nothing about its evidence");
    assert.ok(module.points.length >= 3 && module.configs.length >= 2 && module.terms.length >= 1, module.id);
    for (const term of module.terms) {
      assert.ok(page.GLOSSARY[term], `${module.id} uses "${term}", which the glossary does not explain`);
      used.add(term);
    }
    // a built-in rule has no box on the page; everything else is named exactly as the page names it
    for (const cfg of module.configs) {
      if (cfg.where !== "内置") assert.ok(cstOpt.includes(cfg.label), `${module.id}: "${cfg.label}" is not written anywhere on the joint-optimization page`);
    }
  }
  assert.equal(page.strategyModules.length, 9);
  assert.deepEqual(Object.keys(page.GLOSSARY).filter((term) => !used.has(term)), []);   // no orphan glossary entries
});

test("the guide explains the modules in plain words and no longer claims that pulling in leaves voltage and cathode alone", () => {
  const raw = fs.readFileSync(path.join(__dirname, "../src/components/BoStrategyGuide.vue"), "utf8");
  const template = raw.slice(raw.indexOf("<template>"), raw.indexOf("<script setup>"));
  for (const leftover of ["P_feas", "cEI", "电压与阴极不动", "电压与阴极不变", "过压易跨模", "(hybridRandom)", "(margin)", "(reach)", "(anchor.radius)", ">8 腔<"]) {
    assert.ok(!template.includes(leftover), "the guide still says " + leftover);
  }
  for (const stale of ["每个出发点只试一次", "就只动一个旋钮", "还没有时是离约束最近的点"]) {
    assert.ok(!raw.includes(stale), "the guide still says " + stale);
  }
  for (const needed of ["单变量示例", "联合调整多个变量", "归一化超限量", "候选池全被砍光时", "本步没走到", "已有可行点：模块 1 不参与", "这是要求，不是保证"]) {
    assert.ok(raw.includes(needed), "the guide lost the line " + needed);
  }
});

test("the real-run strip reads each point's source from what the task record stores", () => {
  const page = loadHandlers("BoStrategyGuide", ["RUN_KINDS", "tasksToOptions", "runPointsFrom", "summarizeRun"], guideBindings(), "components");
  const targets = [{ name: "频率 (GHz)", path: "spectrum", extractMethod: "freq_peak", mode: "target", target_val: 5.8, tolerance: 0.08 }];
  const row = (gen, info, freq) => ({ gen, metrics: { _bo: info, "频率 (GHz)": freq } });
  const points = page.runPointsFrom([
    { gen: 1, metrics: {} },                                                                  // not a BO run: nothing was recorded
    row(2, { phase: "baseline", label: "基准", status: "feasible" }, 5.8),
    row(3, { phase: "search", label: "覆盖", status: "infeasible", restart: true }, 6.2),
    row(4, { phase: "search", label: "拉进带", status: "feasible", band: { kind: "pullIn" } }, 5.86),
    row(5, { phase: "search", label: "锁频投影", status: "infeasible" }, 5.9),
    row(6, { phase: "search", label: "名额·LLM·改进", status: "feasible", quota: { ordinal: 5 } }, 5.77),
    row(7, { phase: "search", label: "覆盖", status: "feasible", challenger: { index: 19 } }, null),
    row(8, { phase: "confirmation", label: "最佳候选复算", status: "feasible" }, 5.8),
  ], targets);
  assert.deepEqual(snapshot(points.map((point) => point.kind)), ["plain", "initial", "restart", "band", "lock", "quota", "challenger", "confirm"]);
  assert.deepEqual(snapshot(points.map((point) => point.inBand)), [null, true, false, true, false, true, null, true]);
  const summary = snapshot(page.summarizeRun(points));
  const other = { name: "输出 (MHz)", path: "trace", extractMethod: "time_fft", mode: "target",
    target_val: 8300, tolerance: 40, constraints: { enable: true, max_diff: 20 } };
  const [selected] = page.runPointsFrom([{ gen: 1, metrics: { "输出 (MHz)": 8330 } }], [...targets, other], other.name);
  assert.deepEqual([selected.freq, selected.inBand, selected.frequencyName], [8330, false, other.name]);
  assert.deepEqual([summary.total, summary.plain, summary.feasible, summary.inBand, summary.outBand], [8, 1, 5, 4, 2]);
  // without a fixed-value frequency target nothing is called in or out of band
  assert.ok(page.runPointsFrom([{ gen: 1, metrics: { f: 5.8 } }], []).every((point) => point.inBand === null));
  // only optimisation runs that already have points are offered
  const options = page.tasksToOptions([
    { id: "sim_a", name: "接力 C", type: "opt", currentGen: 43 },
    { id: "sweep_b", name: "扫参", type: "sweep", currentGen: 9 },
    { id: "sim_c", type: "opt", currentGen: 0 },
    null,
  ]);
  assert.deepEqual(snapshot(options), [{ value: "sim_a", label: "接力 C" }]);
});

test("the guide links beside the BO switches open the guide in a drawer on the same page, so a half-filled form is kept", () => {
  const guideVisible = ref(false);
  const guideKey = ref("");
  const page = loadHandlers("CstOpt", ["openGuide"], { guideVisible, guideKey });
  page.openGuide("llm.quota");
  assert.equal(guideVisible.value, true);
  assert.equal(guideKey.value, "llm.quota");
  const source = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  for (const guide of ["llm", "llm.precheck", "llm.quota", "llm.report", "band", "lock", "challenger", "workingRatio", "opening", "anchor", "trust"]) {
    assert.ok(source.includes(`openGuide('${guide}')`), "no guide link for " + guide);
  }
  // a new tab cannot open inside the desktop shell (the click did nothing), and routing away would drop the form
  assert.equal(source.includes('class="switch-guide" :href='), false);
  assert.equal(source.includes("target=\"_blank\""), false);
  assert.equal(source.split('class="switch-guide"').length, source.split('@click="openGuide(').length);
  assert.ok(source.includes('width="min(1180px, 100vw)"') && source.includes('<BoStrategyGuide v-if="guideVisible" embedded :guide="guideKey" />'));
});

test("the guide lands on the module and stage the joint-optimization page named, and hides its own link back to that page", () => {
  const activeModuleId = ref("overview");
  const llmState = { stage: "precheck" };
  const page = loadHandlers("BoStrategyGuide", ["MODULE_ORDER", "LLM_STAGES", "guideTargetFrom", "landOnGuide"],
    { ...guideBindings(), activeModuleId, llmState }, "components");
  page.landOnGuide("llm.quota");
  assert.deepEqual([activeModuleId.value, llmState.stage], ["llm", "quota"]);
  page.landOnGuide("band");
  assert.deepEqual([activeModuleId.value, llmState.stage], ["band", "quota"]);
  page.landOnGuide("nope");
  assert.equal(activeModuleId.value, "band");
  const raw = fs.readFileSync(path.join(__dirname, "../src/components/BoStrategyGuide.vue"), "utf8");
  assert.ok(raw.includes('<div v-if="!embedded" class="guide-header-actions">'));
});

// ---- the manual: what it describes can be found, and its search reads every part of an entry ----
const loadManualContent = () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/content/platformManual.js"), "utf8")
    .replace(/^import .* from "lucide-vue-next";/m, "")
    .replace(/^\s*icon: \w+,?\r?\n/gm, "")
    .replace(/^export const /gm, "const ");
  return vm.runInNewContext(`${source}\n;({ manualGuideSections, manualChartSections })`, {});
};

test("every chart the manual describes has one description, starts collapsed, and the stale wording is gone", () => {
  const content = loadManualContent();
  const sourceOf = (view) => fs.readFileSync(path.join(__dirname, "../src", "views", view + ".vue"), "utf8");
  const charts = content.manualChartSections.flatMap((section) => section.items);
  assert.ok(charts.length >= 15);
  for (const chart of charts) {
    // what the chart is and what to read off it are one paragraph now: no separate “重点看”, no jump target
    assert.ok(chart.title && chart.desc.includes("。"), "no description for " + chart.title);
    assert.deepEqual(Object.keys(chart).sort(), ["desc", "title"]);
  }
  const manual = fs.readFileSync(path.join(__dirname, "../src/components/PlatformManual.vue"), "utf8");
  for (const stale of ["优胜个体", "或参数", "离群值"]) {
    for (const [name, text] of [["content", fs.readFileSync(path.join(__dirname, "../src/content/platformManual.js"), "utf8")], ["drawer", manual], ["NeuralNet", sourceOf("NeuralNet")]]) {
      assert.ok(!text.includes(stale), `${name} still says ${stale}`);
    }
  }
  // the drawer is a global component now: it opens from any page and reads both tabs
  assert.ok(manual.includes('tab="运行指南"') && manual.includes('tab="图表解读"'));
  assert.ok(manual.includes("inject(\"globalDocsVisible\"") && manual.includes("inject(\"manualTarget\""));
  // the first visit shows the questions only; “去看这张图” was removed on 12-08 because it had no use
  assert.ok(manual.includes("const expandedNames = ref([]);"));
  for (const gone of ["重点看", "去看这张图", "goToChart", "manual-jump", "manual-readout"]) {
    assert.ok(!manual.includes(gone), "the manual still has " + gone);
  }
});

// The five things the 12-23 slices added: signal diagnosis, per-model admission, reuse of one project's
// earlier designs, appending points to a finished task, and the closing review checked against the facts.
test("the manual and the README say what each new record is for, where to read it and what it costs", () => {
  const content = loadManualContent();
  const manual = fs.readFileSync(path.join(__dirname, "../src/content/platformManual.js"), "utf8");
  const readme = fs.readFileSync(path.join(__dirname, "../../README.md"), "utf8");
  const items = content.manualGuideSections.flatMap((section) => section.items);
  const chartText = content.manualChartSections.flatMap((section) => section.items).map((item) => item.desc).join("\n");
  const all = manual + "\n" + chartText;

  // 点详情：信号诊断与逐模型准入都写在同一份详情里，预测是预测、实测是实测
  for (const needed of ["信号诊断", "逐模型准入与预测", "统计窗有没有落在稳态区间内", "原量纲", "不是实测值"]) {
    assert.ok(all.includes(needed), "the manual lost " + needed);
  }
  assert.ok(items.some((item) => item.points.some((point) => point.includes("H<源点号>"))),
    "reused observations keep their own point numbers");
  assert.ok(items.some((item) => item.points.some((point) => point.includes("对照事实清单核出来的"))),
    "the closing review is checked against the run's own facts");

  // 续跑 / 追加 / 历史复验：三条路各管一件事，单位与预算变化都写清
  const continuing = items.find((item) => item.id === "data-continue-options");
  assert.ok(continuing, "the manual answers how a finished or stopped task goes on");
  const joined = continuing.points.join("\n");
  for (const needed of ["断点续跑", "追加", "完成快照", "精确续算", "安全继承", "历史复验", "只重判不新增仿真",
    "同工程兼容界限", "工程不同", "变量或边界不兼容", "指标口径不同", "主目标不可重算", "源数据不足", "summary.json"]) {
    assert.ok(joined.includes(needed), "the continuing entry lost " + needed);
  }
  assert.match(joined, /逐点任务按「点」说、按批的 GA \/ PSO \/ BO 按「代」说/);

  // 归档与导出：完成快照能追加，导出列名照实写（试算标签、逐模型准入）
  assert.match(chartText, /完成快照，可以在卡片上直接「追加 1点\/1代」/);
  assert.match(chartText, /试算标签（这个点是怎么选出来的）/);
  assert.match(chartText, /「逐模型准入」一格写完每个模型收了多少点/);
  assert.equal(chartText.includes("选点来源"), false, "the export column is named after what it stores");

  // 统计窗控制与诊断阈值：起点是用户的设置，判据写死在代码里
  assert.ok(items.some((item) => item.points.some((point) =>
    point.includes("起振时间（统计起点）") && point.includes("允许 0 和小数") && point.includes("engine/signal_diagnosis.py"))),
    "the manual says which setting moves the window and which code holds the thresholds");
  const datasetGuide = items.find(item => item.id === "data-import-cst");
  assert.ok(datasetGuide && datasetGuide.points.join("").includes("带入 BO 配置"));

  // README 的第 4、5 节说同一件事
  assert.match(readme, /追加「点」或「代」/);
  assert.match(readme, /历史复验/);
  assert.match(readme, /信号诊断/);
});

test("the manual's search reads titles, purposes and bullets and drops the sections left empty", () => {
  const page = loadHandlers("PlatformManual", ["normalize", "itemMatches", "chartMatches", "filterSections"], { ref }, "components");
  const sections = [
    { id: "a", title: "运行", items: [{ title: "暂停", summary: "x", points: ["软暂停只对混合 BO"] }, { title: "b" }] },
    { id: "b", title: "别的", items: [{ title: "别的" }] },
  ];
  assert.deepEqual(snapshot(page.filterSections(sections, page.itemMatches, "")), sections);   // an empty query shows everything
  assert.deepEqual(snapshot(page.filterSections(sections, page.itemMatches, "混合 bo")).map((section) => section.id), ["a"]);
  assert.equal(page.filterSections(sections, page.itemMatches, "没有的词").length, 0);
  assert.equal(page.chartMatches({ title: "热力图", desc: "统计 Pearson 相关系数" }, "pearson"), true);
  assert.equal(page.chartMatches({ title: "热力图", desc: "统计 Pearson 相关系数" }, "散点"), false);
});

// ---- NeuralNet: the correlation heatmap is labelled with the parameters and the output heads ----
test("the heatmap names its rows and columns from the backend's list, falling back to parameters plus output heads", () => {
  const page = loadHandlers("NeuralNet", ["heatmapColumns"], {
    currentParams: { value: [{ name: "cathode_r" }, { name: "Va" }] },
    outputOptions: { value: [{ value: "Power", label: "功率 (GW)" }, { value: "Frequency", label: "频率 (GHz)" }] },
  });
  // the backend now sends the column order with the data
  assert.deepEqual(snapshot(page.heatmapColumns(["cathode_r", "Va", "Power", "Frequency"])), ["cathode_r", "Va", "功率 (GW)", "频率 (GHz)"]);
  // an older backend sends none: the same order is rebuilt here
  assert.deepEqual(snapshot(page.heatmapColumns(undefined)), ["cathode_r", "Va", "功率 (GW)", "频率 (GHz)"]);
  assert.deepEqual(snapshot(page.heatmapColumns([])), ["cathode_r", "Va", "功率 (GW)", "频率 (GHz)"]);
  // a head the page has no display name for is shown as it is
  assert.deepEqual(snapshot(page.heatmapColumns(["Efficiency"])), ["Efficiency"]);
  const raw = fs.readFileSync(path.join(__dirname, "../src/views/NeuralNet.vue"), "utf8");
  assert.ok(raw.includes("renderCorrelationHeatmap(data.heatmap_data, data.heatmap_cols)"));
  assert.ok(!raw.includes("优胜个体相关性热力图"));
});

// ---- CstOpt: the scatter plot ----
const scatterBindings = (extra) => ({ computed: computedLike, reactive: (object) => object, ref, ...extra });
const AXES = ["BO_ATTEMPT_AXIS", "GEN_AXIS", "axisOptions", "colorOptions", "setDefaultScatterAxes", "scatterConfig"];

test("the score is only offered as a colour, named after what it is for this algorithm; the default horizontal axis is the step count", async () => {
  const { rawScoreLabel } = await boScore();
  const config = { paramsList: [{ name: "cathode_r", opt: true }, { name: "Bz", opt: false }],
    targetsList: [{ name: "效率", mode: "maximize" }, { name: "功率", mode: "maximize" }, { name: "频率", mode: "target" }],
    algo: { type: "BO-COLD", bo: { objective: "功率" } } };
  let page = loadHandlers("CstOpt", AXES, scatterBindings({ config, isColdBo: ref(true), rawScoreLabel, coldBoObjective: (await boScore()).coldBoObjective }));
  page.setDefaultScatterAxes();
  assert.deepEqual([page.scatterConfig.xAxis, page.scatterConfig.yAxis, page.scatterConfig.color], [page.BO_ATTEMPT_AXIS, "metric:功率", "score"]);
  assert.deepEqual(snapshot(page.axisOptions.value), [
    { label: "仿真点序号", value: page.BO_ATTEMPT_AXIS }, { label: "[参数] cathode_r", value: "param:cathode_r" },
    { label: "[指标] 效率", value: "metric:效率" }, { label: "[指标] 功率", value: "metric:功率" }, { label: "[指标] 频率", value: "metric:频率" }]);
  assert.deepEqual(snapshot(page.colorOptions.value).slice(0, 2),
    [{ label: "可行点的功率", value: "score" }, { label: "仿真点序号", value: page.BO_ATTEMPT_AXIS }]);
  // the horizontal axis was changed by hand: the defaults leave it alone
  page.scatterConfig.xAxis = "param:cathode_r";
  config.algo.bo.objective = "效率";
  page.setDefaultScatterAxes();
  assert.equal(page.scatterConfig.xAxis, "param:cathode_r");
  assert.equal(page.colorOptions.value[0].label, "可行点的效率");                // follows the chosen objective
  // a genetic-algorithm run: the horizontal axis is the generation number, not the score; the score is the composite one
  page = loadHandlers("CstOpt", AXES, scatterBindings({ config: { ...config, algo: { type: "SAEA-GA" } }, isColdBo: ref(false), rawScoreLabel }));
  page.setDefaultScatterAxes();
  assert.deepEqual([page.scatterConfig.xAxis, page.scatterConfig.yAxis], [page.GEN_AXIS, "metric:效率"]);
  assert.equal(page.axisOptions.value[0].label, "代数");
  assert.equal(JSON.stringify(snapshot(page.axisOptions.value)).includes("score"), false);
  assert.equal(page.colorOptions.value[0].label, "综合得分 (Score)");
});

test("the scatter's hover box and filter call the score what it is for this algorithm", () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  assert.match(source, /\$\{rawScoreLabel\(config\)\}: <span/);            // the hover box line is named like the colour option
  assert.equal(source.includes("Score: <span"), false);
  assert.match(source, /粗调：\$\{scoreWord\}范围很大时/);
  assert.match(source, /aria-label': `\$\{scoreWord\}过滤底线`/);
  const page = loadHandlers("CstOpt", ["scoreWord"], { computed: computedLike, isColdBo: ref(true) });
  assert.equal(page.scoreWord.value, "主目标");
  page.isColdBo.value = false;
  assert.equal(page.scoreWord.value, "得分");
});

test("numbers on the scatter plot are shortened the same way everywhere", () => {
  const page = loadHandlers("CstOpt", ["axisNumber", "valueNumber"], {});
  assert.deepEqual([1149.607, -25.364, 502176.22, 1910, -392, 0.5, 5.812, 60, 345000, -10000000].map(page.axisNumber),
    ["1,150", "-25.4", "502,176", "1,910", "-392", "0.5", "5.812", "60", "345,000", "-1.0e+7"]);
  assert.deepEqual([448545.837, 52.25, 5.812, 0.7010546369, -10000000, 280.0527930862719, 0.00035, "坏数据"].map(page.valueNumber),
    ["448,546", "52.25", "5.812", "0.7011", "-1.0e+7", "280.1", "0.00035", "坏数据"]);
});

test("the hover box flips and stays inside the browser window whatever the chart's position", () => {
  const at = (left, top) => loadHandlers("CstOpt", ["scatterTooltipPosition"], {
    scatterChartRef: ref({ getBoundingClientRect: () => ({ left, top }) }), window: { innerWidth: 1920, innerHeight: 1080 } });
  const place = (page, point, tip = [300, 200]) =>
    JSON.parse(JSON.stringify(page.scatterTooltipPosition(point, null, null, null, { contentSize: tip, viewSize: [1200, 500] })));
  assert.deepEqual(place(at(300, 200), [400, 200]), [414, 214]);            // a point in the middle: to its lower right
  assert.deepEqual(place(at(640, 120), [1150, 10]), [836, 24]);              // near the card's top-right: to the left of the point, not cropped
  assert.deepEqual(place(at(300, 600), [400, 480]), [414, 266]);             // near the window's bottom: above the point
  assert.deepEqual(place(at(300, 20), [400, 480], [300, 600]), [414, -12]);  // taller than the room below: lifted to the window's top edge
});

test("scatter distinguishes a metric and a parameter named score from the ranking column", async () => {
  const setOption = [];
  const config = { paramsList: [{ name: "score", opt: true }], targetsList: [{ name: "score", mode: "maximize" }], algo: {} };
  const page = loadHandlers("CstOpt", [...AXES, "refreshScatterFilter", "axisNumber", "niceAxis",
    "scatterFilterScore", "getThemeColor"], scatterBindings({
    scatterDataArrayRaw: [{ gen: 1, score: 11, metrics: { score: 22 }, params: { score: 33 } }],
    isColdBo: ref(true), isDarkMode: ref(false), ...await boScore(), config,
    scatterChart: { setOption: (option) => setOption.push(option) } }));
  page.setDefaultScatterAxes();
  page.scatterConfig.xAxis = "param:score";
  page.refreshScatterFilter();
  assert.deepEqual(snapshot(setOption[0].series[0].data[0].slice(0, 3)), [33, 22, 11]);
});

test("a blank filter shows every point and the slider bounds leave a blank filter alone", async () => {
  const { rawScoreLabel } = await boScore();                                  // the axis names are looked up among the colour options
  const scatterDataArrayRaw = [{ gen: 1, score: 300 }, { gen: 2, score: 20 }, { gen: 3, score: -253434 }, { gen: 4, score: null }]
    .map((d) => ({ ...d, metrics: { "效率": 50 } }));
  const setOption = [];
  const page = loadHandlers("CstOpt", [...AXES, "updateScatterBounds", "refreshScatterFilter", "axisNumber", "niceAxis",
    "scatterFilterScore", "scatterSliderMin", "scatterSliderMax", "getThemeColor"], scatterBindings({
    scatterDataArrayRaw, isColdBo: ref(true), isDarkMode: ref(false), rawScoreLabel, coldBoObjective: (await boScore()).coldBoObjective,
    config: { paramsList: [], targetsList: [{ name: "效率", mode: "maximize" }], algo: {} },
    scatterChart: { setOption: (option) => setOption.push(option) } }));
  page.refreshScatterFilter();
  assert.equal(setOption[0].series[0].data.length, 3);
  assert.equal(setOption[0].series[1].data.length, 1); // unscored, independent of the colour scale
  const range = (axis) => [axis.min, axis.max, axis.interval];
  assert.deepEqual(range(setOption[0].xAxis), [0, 5, 1]);                 // points 1..4: whole ticks, nothing below zero
  assert.deepEqual(range(setOption[0].yAxis), [49, 51, 0.5]);             // one distinct value: half a unit either side
  page.scatterFilterScore.value = 0;
  page.refreshScatterFilter();
  assert.deepEqual(setOption[1].series[0].data.map((d) => d[7]), [300, 20]);
  assert.equal(setOption[1].series[1].data.length, 0);
  page.updateScatterBounds();
  assert.deepEqual([page.scatterSliderMin.value, page.scatterSliderMax.value], [-253534, 400]);
  page.scatterFilterScore.value = 1e9;                                    // typed outside the data: pulled back so points stay visible
  page.updateScatterBounds();
  assert.equal(page.scatterFilterScore.value, -253534);
  page.scatterFilterScore.value = null;
  page.updateScatterBounds();
  assert.equal(page.scatterFilterScore.value, null);                      // blank stays blank
  assert.equal(setOption[1].xAxis.axisLabel.formatter(1149.607), "1,150");
  assert.equal(setOption[1].visualMap.formatter(502176.22), "502,176");
});

test("batch monitoring preserves invalid flags, skips missing readings and clears a failed batch", async () => {
  const { rawScoreLabel } = await boScore();
  let chart;
  const page = loadHandlers("CstOpt", [...AXES, "updateScatterBounds", "refreshScatterFilter", "axisNumber", "niceAxis",
    "scatterFilterScore", "scatterSliderMin", "scatterSliderMax", "getThemeColor", "connectWebSocket",
    "indexColdBoPoints", "historyInspectionPoint", "latestByAttempt"], scatterBindings({
    scatterDataArrayRaw: [], isColdBo: ref(false), isDarkMode: ref(false), rawScoreLabel,
    config: { paramsList: [], targetsList: [{ name: "value", mode: "maximize" }], algo: { type: "BO" } },
    scatterChart: { setOption: option => { chart = option; } },
    WS_BASE: "ws://local", WebSocket: class {}, ws: null, currentTaskId: ref("sim_test"), isPageUnmounting: false,
    pendingSnapshot: null, currentGen: ref(0), islandState: null, trendChart: null, trendSeriesData: {}, trendAxisData: [],
    autoTrackLatest: ref(false), bestMetrics: {}, logs: ref([]), allDataPool: {}, scrollToBottom() {},
  }));
  page.connectWebSocket("sim_test");
  const receive = data => page.ws.onmessage({ data: JSON.stringify(data) });
  const progress = (gen, batch_logs, best_metrics) =>
    receive({ type: "progress", gen, batch_logs, best_metrics, waves_dict: {} });
  await progress(1, [{ No: 1, Score: 4, metrics: { value: 0 }, is_valid: true }], { value: 0 });
  await progress(1, [], {});
  assert.equal(page.bestMetrics.value, 0);
  await receive({ type: "individual_progress", gen: 2, ind: 1, score: -50000, metrics: {}, is_valid: false,
    wave_data: { params: {} } });
  assert.equal(page.scatterDataArrayRaw[1].is_valid, false);
  assert.equal(chart.series[0].data.length, 1);
  await progress(2, [{ No: 1, Score: -50000, metrics: { value: 99 }, is_valid: false }], {});
  assert.equal(page.scatterDataArrayRaw[1].is_valid, false);
  assert.deepEqual(page.bestMetrics, {});
  assert.deepEqual(snapshot(page.trendSeriesData.value), [0, null]);
  assert.equal(page.scatterSliderMin.value, -96);
  const legacy = { gen: 3, score: 5, metrics: { value: 7 } };
  const invalid = { gen: 4, score: 50, is_valid: false, metrics: { value: 99 } };
  page.scatterDataArrayRaw.push(legacy, invalid, { gen: 5, score: 2, metrics: { value: null } });
  page.refreshScatterFilter();
  assert.deepEqual(snapshot(chart.series[0].data.map(row => row.slice(0, 2))), [[1, 0], [3, 7]]);
  assert.equal(page.historyInspectionPoint([invalid, legacy]), legacy);
  assert.equal(page.historyInspectionPoint([invalid]), undefined);
  page.isColdBo.value = true;
  const infeasible = { ...invalid, score: null };
  assert.equal(page.historyInspectionPoint([infeasible]), infeasible);
});

test("the two ends of a scatter axis land on whole ticks", () => {
  const { niceAxis } = loadHandlers("CstOpt", ["niceAxis"], {});
  assert.deepEqual(snapshot(niceAxis(0.55, 10.4, true)), { min: 0, max: 12, interval: 2 });      // ten generations
  assert.deepEqual(snapshot(niceAxis(-1.1, 45.1, true)), { min: 0, max: 50, interval: 10 });     // 43 points: no negative point numbers
  assert.deepEqual(snapshot(niceAxis(-4.03, 84.57, false, true)), { min: 0, max: 100, interval: 20 });   // efficiency 0..81: the axis is 0..100
  assert.deepEqual(snapshot(niceAxis(-4.03, 84.57, false, false)), { min: -20, max: 100, interval: 20 }); // a quantity that may be negative keeps the room below zero
  assert.deepEqual(snapshot(niceAxis(11.2, 83.9, false)), { min: 10, max: 90, interval: 10 });   // efficiency 14..80 %
  assert.deepEqual(snapshot(niceAxis(0.30000000000000004, 0.7, false)), { min: 0.3, max: 0.7, interval: 0.05 });  // no floating tail
  assert.deepEqual(snapshot(niceAxis(Infinity, NaN, false)), {});                                 // no data: ECharts decides
});

test("the scatter plot's hover box is not held by its card and the score box takes typed numbers", () => {
  const source = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  const scatter = source.slice(source.indexOf("scatterChart.setOption("), source.indexOf("const refreshScatterFilter"));
  assert.ok(scatter.includes("appendTo: scatterTooltipHost()") && scatter.includes("position: scatterTooltipPosition"));
  assert.equal((source.match(/:options="axisOptions"/g) || []).length, 2);   // the two axes
  assert.equal((source.match(/:options="colorOptions"/g) || []).length, 1);  // the colour, the only place the score is offered
  assert.match(source, /<n-input-number\s+v-model:value="scatterFilterScore"[\s\S]{0,400}?:show-button="false"[\s\S]{0,200}?placeholder="不过滤"/);
  assert.ok(!source.includes("scatter-filter-value"));                       // the 44-pixel label that wrapped is gone
  assert.equal((source.match(/createScatterChart\(\)/g) || []).length, 2);   // entering the page, and the fullscreen change just below
});

test("the hover box sits on the page normally and inside the card while that card is fullscreen", () => {
  // In browser fullscreen the card is the top layer: anything left on the page is painted over by it
  const card = { className: "n-card chart-card scatter-card" };
  const at = (fullscreenElement, chartEl = { closest: () => card }) =>
    loadHandlers("CstOpt", ["scatterTooltipHost"], { scatterChartRef: ref(chartEl), document: { fullscreenElement } });
  assert.equal(at(null).scatterTooltipHost(), "body");
  assert.equal(at(card).scatterTooltipHost(), card);
  assert.equal(at({ another: "card" }).scatterTooltipHost(), "body");       // some other card fullscreen: not ours
  assert.equal(at(card, { closest: () => null }).scatterTooltipHost(), "body");
  // ECharts fixes the host when the chart is created, so a fullscreen change of this card rebuilds the chart and puts the data back
  const source = fs.readFileSync(path.join(__dirname, "../src/views/CstOpt.vue"), "utf8");
  const start = source.indexOf("const handleFullscreenChange");
  const change = source.slice(start, source.indexOf("const axisFontSize", start));
  assert.ok(change.includes("document.fullscreenElement === scatterCard") && change.includes("createScatterChart();") && change.includes("refreshScatterFilter();"));
});

// ---- header pill: the app itself keeps the name, the project path and the progress current ----
const islandStates = () => ({
  CstSweep: { isRunning: false, taskId: null, taskName: "", filePath: "", progress: 0 },
  CstOpt: { isRunning: false, taskId: null, taskName: "", filePath: "", progress: 0 },
  NeuralNet: { isRunning: false, taskId: null, modelName: "", progress: 0, isOnlineLearning: false, filePath: "" },
});
let taskControl;
test.before(async () => { taskControl = await import("../src/utils/taskControl.js"); });
function headerSync(reply, states) {
  const islandState = states || islandStates();
  const urls = [];
  const page = loadHandlers("App", ["getRouteKeyForTask", "syncGlobalTaskState"], {
    ...taskControl,
    islandState, pollInFlight: false,
    fetch: async url => { urls.push(url); return { ok: true, json: async () => reply }; },
  }, "");
  return { page, islandState, urls };
}
const running = { status: "success", task_id: "sim_live", task_name: "三臂C", cst_path: "x.cst", currentGen: 30, totalGen: 46 };

test("header polling shows the worker acknowledgement and gives stopping priority", async () => {
  const states = islandStates();
  for (const [snapshot, label] of [
    [{ task_status: "running", pause_state: "pending" }, "已请求暂停"],
    [{ task_status: "running", pause_state: "paused" }, "已暂停"],
    [{ task_status: "running", pause_state: "resuming" }, "正在继续"],
    [{ task_status: "stopping", pause_state: "paused" }, "正在停止"],
  ]) {
    await headerSync({ ...running, ...snapshot }, states).page.syncGlobalTaskState();
    assert.equal(states.CstOpt.phase, label);
  }
});

test("late pause telemetry cannot change the task page after stop is acknowledged", async () => {
  const pauseState = ref("paused");
  const island = { CstOpt: { taskId: "sim_active" } };
  const page = loadHandlers("CstOpt", ["setPageControl", "stopOptimization", "togglePause"], {
    ...taskControl, currentTaskId: ref("sim_active"), pauseState, islandState: island, logs: ref([]),
    message, scrollToBottom() {}, axios: { post: async url => {
      assert.equal(url, "/api/stop_optimization/sim_active");
      return { data: { status: "success", task_status: "stopping" } };
    } },
  });
  await page.stopOptimization();
  page.setPageControl("paused");
  await page.togglePause();
  assert.equal(pauseState.value, "stopping");
  assert.equal(island.CstOpt.phase, "正在停止");
});

test("the header pill gets the task's name, project path and progress from the backend while its own page is closed", async () => {
  // what a takeover left behind: the id as the name, "恢复中..." as the path, the progress of the moment the page was left
  const states = islandStates();
  Object.assign(states.CstOpt, { isRunning: true, taskId: "sim_live", taskName: "sim_live", filePath: "恢复中...", progress: 46 });
  const { page, islandState, urls } = headerSync(running, states);
  await page.syncGlobalTaskState();
  assert.deepEqual(urls, ["/api/get_running_task"]);
  assert.deepEqual(snapshot({ ...islandState.CstOpt }), { isRunning: true, taskId: "sim_live", taskName: "三臂C", filePath: "x.cst", progress: 65, progressTotal: 46 });
});

test("after a refresh the pill knows the running task before its page has taken it over", async () => {
  const { page, islandState } = headerSync(running);
  await page.syncGlobalTaskState();
  assert.deepEqual(snapshot({ ...islandState.CstOpt }), { isRunning: true, taskId: "sim_live", taskName: "三臂C", filePath: "x.cst", progress: 65, progressTotal: 46 });
});

test("a poll that is older than what the page just heard cannot move the progress back", async () => {
  // the page wrote 23 of 46 (50%) from the message; the database has not got that point yet when the poll reads it
  const states = islandStates();
  Object.assign(states.CstOpt, { isRunning: true, taskId: "sim_live", taskName: "三臂C", filePath: "x.cst", progress: 50 });
  await headerSync({ ...running, currentGen: 22 }, states).page.syncGlobalTaskState();
  assert.equal(states.CstOpt.progress, 50);
});

test("another task starts from its own progress, not from the previous task's", async () => {
  const states = islandStates();
  Object.assign(states.CstOpt, { isRunning: true, taskId: "sim_old", taskName: "旧任务", filePath: "old.cst", progress: 100 });
  await headerSync({ ...running, task_id: "sim_new", task_name: "新任务", currentGen: 3, totalGen: 10 }, states).page.syncGlobalTaskState();
  assert.deepEqual(snapshot({ ...states.CstOpt }), { isRunning: true, taskId: "sim_new", taskName: "新任务", filePath: "x.cst", progress: 30, progressTotal: 10 });
});

test("an answer without the task record leaves what the page wrote alone", async () => {
  const states = islandStates();
  Object.assign(states.CstOpt, { isRunning: true, taskId: "sim_live", taskName: "三臂C", filePath: "x.cst", progress: 41 });
  await headerSync({ status: "success", task_id: "sim_live" }, states).page.syncGlobalTaskState();
  assert.deepEqual(snapshot({ ...states.CstOpt }), { isRunning: true, taskId: "sim_live", taskName: "三臂C", filePath: "x.cst", progress: 41 });
  // a task nobody has seen before still shows, named by its id
  const fresh = islandStates();
  await headerSync({ status: "success", task_id: "sweep_live" }, fresh).page.syncGlobalTaskState();
  assert.deepEqual(snapshot({ ...fresh.CstSweep }), { isRunning: true, taskId: "sweep_live", taskName: "sweep_live", filePath: "", progress: 0 });
});

test("when nothing runs any more the pill is cleared", async () => {
  const states = islandStates();
  Object.assign(states.CstOpt, { isRunning: true, taskId: "sim_live", taskName: "三臂C", filePath: "x.cst", progress: 65, progressTotal: 46 });
  await headerSync({ status: "none" }, states).page.syncGlobalTaskState();
  assert.deepEqual(snapshot({ ...states.CstOpt }), { isRunning: false, taskId: null, taskName: "三臂C", filePath: "x.cst", progress: 0 });
});

test("taking a task over names it in the header pill instead of showing its id", () => {
  for (const key of ["CstOpt", "CstSweep"]) {
    const source = fs.readFileSync(path.join(__dirname, "../src/views", key + ".vue"), "utf8");
    assert.ok(source.includes(`islandState.${key}.taskName = resTask.data.task_name || activeTaskId;`), key);
    assert.ok(source.includes(`islandState.${key}.filePath = resTask.data.cst_path || config.cstPath || "恢复中...";`), key);
    assert.ok(!source.includes(`islandState.${key}.taskName = activeTaskId;`), key);   // the placeholder that stayed
  }
});

test("manual trust of an unverified CST folder is tied to the folder the box was ticked for", async () => {
  const sent = [];
  const page = loadHandlers("Settings", ["onCstTrustToggled", "cstPathEdited", "resetCstTrust", "verifyCurrentCst"], {
    form: { cst_install_dir: "D:/CST A", cst_python_path: "D:/CST A/AMD64/python_cst_libraries" },
    cstTrustPath: ref(""), cstNeedsUnverifiedConfirm: ref(true), verifyingCst: ref(false),
    cstCheckState: { ok: false, text: "" }, runtime: { cst_python_path: "" }, message,
    axios: { post: async (url, body) => {
      sent.push(body);
      return { data: { valid: true, requires_confirm: false, detail: "ok", install_dir: "D:/CST A", python_path: "D:/CST A/AMD64/python_cst_libraries" } };
    } },
  });
  // 勾选时记下当前目录；验证请求把这份信任连同目录一起发出
  page.onCstTrustToggled(true);
  assert.equal(page.cstTrustPath.value, "D:/CST A");
  await page.verifyCurrentCst();
  // 页面函数跑在另一个上下文里，对象原型不同，按 JSON 比较
  assert.equal(JSON.stringify(sent[0]), JSON.stringify({ path: "D:/CST A", allow_unverified: true, trust_path: "D:/CST A" }));
  // 用户一改目录：上次的勾选作废、提醒行收起
  page.form.cst_install_dir = "D:/CST B";
  page.cstPathEdited();
  assert.equal(page.cstTrustPath.value, "");
  assert.equal(page.cstNeedsUnverifiedConfirm.value, false);
  await page.verifyCurrentCst();
  assert.equal(JSON.stringify(sent[1]), JSON.stringify({ path: "D:/CST B", allow_unverified: false, trust_path: "" }));
  // 取消勾选同样清掉
  page.onCstTrustToggled(true);
  page.onCstTrustToggled(false);
  assert.equal(page.cstTrustPath.value, "");
});

test("saving after typing a new CST folder sends that folder, not the previously resolved library path", async () => {
  const sent = [];
  const form = {
    cst_install_dir: "D:/CST B", cst_python_path: "",
    magic_exe_path: "", magic_template_dir: "", data_dir: "", db_path: "", work_dir: "", assistant_docs_dir: "",
    embedding_model_dir: "", embedding_kb_dir: "",
    llm: { base_url: "", model: "", api_key: "", fallback_models: [] },
    desktop: {}, addons: {},
  };
  const page = loadHandlers("Settings", ["cstPathEdited", "resetCstTrust", "saveAllSettings"], {
    storagePanel: ref(null), form, desktopWindow: false, cstTrustPath: ref(""), cstNeedsUnverifiedConfirm: ref(false), saving: ref(false),
    clearKeyPending: ref(false), restartRequired: ref(false),
    message, fetchSettings: async () => {},
    axios: { post: async (url, body) => { sent.push(body); return { data: { status: "success", message: "ok" } }; } },
  });
  // 输入框改成新目录之前，表单里还留着上一个目录解析出的库路径
  form.cst_python_path = "D:/CST A/AMD64/python_cst_libraries";
  page.cstPathEdited();
  await page.saveAllSettings();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].cst_install_dir, "D:/CST B");
  assert.equal(sent[0].cst_python_path, "");
  assert.equal("desktop" in sent[0], false);
});

// a computed the test can also write to
const writableComputed = spec => Object.defineProperty({}, "value", { get: spec.get || spec, set: spec.set });

test("the model dropdown is filled from the provider's list and never drops what is already filled in", async () => {
  const sent = [];
  let reply = { data: { remote: true, remote_count: 2, models: ["glm-5.4", "glm-5.5", "glm-4.7"], reason: "" } };
  const form = { llm: { base_url: "https://api.z.ai/api/paas/v4", api_key: "", model: "glm-5.4", fallback_models: ["glm-4.7-flash"] } };
  const llmProviders = ref([{ label: "DeepSeek", base_url: "https://api.deepseek.com/v1", models: ["deepseek-flash"] }]);
  const llmModelList = ref([]);
  const page = loadHandlers("Settings", ["trimUrl", "providerOf", "llmProvider", "fallbackModel", "uniqueModels", "llmModelOptions", "fetchLlmModels", "onLlmKeyEdited"], {
    form, llmProviders, llmModelList, llmModelState: {}, computed: writableComputed, message, CUSTOM_PROVIDER: "__custom__",
    axios: { post: async (url, body) => { sent.push([url, body]); return reply; } },
    llmModelsFetchedFor: "", llmModelRequest: 0,
  });
  // the stored address is not one of the known providers: the provider box says so and leaves the address alone
  assert.equal(page.llmProvider.value, "__custom__");
  // on entering the page the list is asked for once with the stored address; what is filled in stays at the top
  await page.fetchLlmModels();
  assert.equal(JSON.stringify(sent[0]), JSON.stringify(["/api/settings/list_models", { base_url: "https://api.z.ai/api/paas/v4", api_key: "" }]));
  assert.deepEqual(snapshot(page.llmModelOptions.value.map((item) => item.value)), ["glm-5.4", "glm-4.7-flash", "glm-5.5", "glm-4.7"]);
  await page.fetchLlmModels();
  assert.equal(sent.length, 1);                                           // same address and key: no second request
  await page.fetchLlmModels(true);
  assert.equal(sent.length, 2);                                           // “刷新列表” asks again
  // a key typed on this page is sent for the same address
  form.llm.api_key = "sk-typed-0000000000";
  page.onLlmKeyEdited();
  assert.equal(sent.length, 3);
  assert.equal(sent[2][1].api_key, "sk-typed-0000000000");
  // the backup model is one choice; it is stored as a one-item list
  page.fallbackModel.value = "glm-5.5";
  assert.deepEqual(snapshot(form.llm.fallback_models), ["glm-5.5"]);
  page.fallbackModel.value = null;
  assert.deepEqual(snapshot(form.llm.fallback_models), []);
});

test("picking another provider clears what belonged to the old one and ignores a late list for the old address", async () => {
  const pending = [];
  const form = { llm: { base_url: "https://api.z.ai/api/paas/v4", api_key: "sk-typed-0000000000", model: "glm-5.4", fallback_models: ["glm-4.7"] } };
  const llmProviders = ref([
    { label: "Z.ai", base_url: "https://api.z.ai/api/paas/v4", models: ["glm-5.4"] },
    { label: "DeepSeek", base_url: "https://api.deepseek.com/v1", models: ["deepseek-flash"] },
  ]);
  const llmModelList = ref(["glm-5.4"]);
  const page = loadHandlers("Settings", ["trimUrl", "providerOf", "llmProvider", "fallbackModel", "uniqueModels", "llmModelOptions", "fetchLlmModels"], {
    form, llmProviders, llmModelList, llmModelState: {}, computed: writableComputed, message, CUSTOM_PROVIDER: "__custom__",
    axios: { post: url => new Promise(resolve => pending.push(resolve)) },
    llmModelsFetchedFor: "", llmModelRequest: 0,
  });
  assert.equal(page.llmProvider.value, "https://api.z.ai/api/paas/v4");   // a known address shows the provider's name
  const oldRequest = page.fetchLlmModels();
  page.llmProvider.value = "https://api.deepseek.com/v1";                  // clears the old provider's fields and asks for its list
  assert.deepEqual(snapshot(form.llm), { base_url: "https://api.deepseek.com/v1", api_key: "", model: "", fallback_models: [] });
  assert.deepEqual(snapshot(page.llmModelOptions.value), []);              // the old provider's list is gone while the new one loads
  assert.equal(page.llmProvider.value, "https://api.deepseek.com/v1");
  pending[1]({ data: { remote: true, remote_count: 1, models: ["deepseek-flash", "deepseek-new"], reason: "" } });
  await new Promise(resolve => setImmediate(resolve));
  pending[0]({ data: { remote: true, remote_count: 1, models: ["glm-5.4", "glm-stale"], reason: "" } });   // the old answer arrives late
  await oldRequest;
  assert.deepEqual(snapshot(page.llmModelOptions.value.map((item) => item.value)), ["deepseek-flash", "deepseek-new"]);
  assert.equal(page.llmModelState.loading, false);
});

test("when the provider cannot list its models the built-in ones stay and the reason is shown", async () => {
  const form = { llm: { base_url: "https://api.deepseek.com/v1", api_key: "", model: "", fallback_models: [] } };
  const llmProviders = ref([{ label: "DeepSeek", base_url: "https://api.deepseek.com/v1", models: ["deepseek-flash", "deepseek-v4-pro"] }]);
  const llmModelList = ref([]);
  const page = loadHandlers("Settings", ["trimUrl", "fetchLlmModels", "fallbackModel", "uniqueModels", "llmModelOptions", "llmModelHint"], {
    form, llmProviders, llmModelList, llmModelState: {}, computed: writableComputed, message,
    axios: { post: async () => ({ data: { remote: false, remote_count: 0, models: ["deepseek-flash", "deepseek-v4-pro"], reason: "这个地址还没有可用的 API Key" } }) },
    llmModelsFetchedFor: "", llmModelRequest: 0,
  });
  await page.fetchLlmModels();
  assert.deepEqual(snapshot(page.llmModelOptions.value.map((item) => item.value)), ["deepseek-flash", "deepseek-v4-pro"]);
  assert.ok(page.llmModelHint.value.includes("还没有可用的 API Key"));
  assert.ok(page.llmModelHint.value.includes("直接输入模型名"));
});

test("全局保存沿用 MAGIC 迁移核对，取消时不发请求，确认时提交同一目录和核对标识", async () => {
  const sent = [], checked = [];
  const form = {
    cst_install_dir: "", cst_python_path: "", magic_exe_path: null, magic_template_dir: "", magic_runs_dir: " D:/实验归档 ",
    data_dir: "", db_path: "", work_dir: "", assistant_docs_dir: "", embedding_model_dir: "", embedding_kb_dir: "",
    llm: {base_url: "", model: "", api_key: "", fallback_models: []}, desktop: {}, addons: {},
  };
  let decision = false;
  const saving = ref(false);
  const page = loadHandlers("Settings", ["saveAllSettings"], {
    storagePanel: ref({ confirmChange: async path => { checked.push(path); return decision; } }),
    form, desktopWindow: false, cstTrustPath: ref(""), cstNeedsUnverifiedConfirm: ref(false), saving,
    clearKeyPending: ref(false), restartRequired: ref(false), message, fetchSettings: async () => {},
    axios: { post: async (url, body) => { sent.push(body); return { data: { status: "success", message: "ok" } }; } },
  });
  await page.saveAllSettings();
  assert.equal(sent.length, 0);
  assert.equal(saving.value, false);
  decision = "1".repeat(64);
  await page.saveAllSettings();
  assert.deepEqual(checked, ["D:/实验归档", "D:/实验归档"]);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].magic_plan_id, decision);
  assert.equal(sent[0].magic_runs_dir, checked[1]);
  assert.equal(sent[0].magic_exe_path, "");
});

test("saving sends one backup model, a cleared model as an empty string, and no update channel", async () => {
  const sent = [];
  const form = {
    cst_install_dir: "", cst_python_path: "", magic_exe_path: "", magic_template_dir: "", data_dir: "", db_path: "", work_dir: "",
    assistant_docs_dir: " D:/文档 ", embedding_model_dir: "", embedding_kb_dir: "",
    llm: { base_url: "https://x.invalid/v1", model: null, api_key: "", fallback_models: ["a", "b"] },
    desktop: { minimize_to_tray: false, update_channel: "beta", update_url: "" }, addons: {},
  };
  const page = loadHandlers("Settings", ["saveAllSettings"], {
    storagePanel: ref(null), form, desktopWindow: true, cstTrustPath: ref(""), cstNeedsUnverifiedConfirm: ref(false), saving: ref(false),
    clearKeyPending: ref(false), restartRequired: ref(false), message, fetchSettings: async () => {},
    axios: { post: async (url, body) => { sent.push(body); return { data: { status: "success", message: "ok" } }; } },
  });
  await page.saveAllSettings();
  assert.equal(JSON.stringify(sent[0].llm), JSON.stringify({ base_url: "https://x.invalid/v1", model: "", fallback_models: ["a"], api_key: "", clear_api_key: false }));
  assert.equal(JSON.stringify(sent[0].desktop), JSON.stringify({ minimize_to_tray: false, update_url: "" }));
  assert.equal(sent[0].assistant_docs_dir, "D:/文档");                      // where the assistant's documents go (12-12)
  // the page offers providers, a refresh button and a single backup model; the update channel box is gone
  const source = fs.readFileSync(path.join(__dirname, "../src/views/Settings.vue"), "utf8");
  assert.ok(source.includes('v-model:value="llmProvider"') && source.includes("刷新列表") && source.includes('v-model:value="fallbackModel"'));
  assert.ok(!source.includes('class="field-label">更新通道') && !source.includes("channelOptions"));
});

test("the first-run wizard sends the folder its trust box was ticked for and forgets it when the folder changes", async () => {
  const sent = [];
  const page = loadHandlers("CstSetupModal", ["onTrustToggled", "onPathEdited", "testPath"], {
    selectedPath: ref("D:/CST A"), verifying: ref(false), allowUnverifiedCst: ref(false),
    unverifiedTrustPath: ref(""), verifyFeedback: ref(null),
    axios: { post: async (url, body) => {
      sent.push(body);
      return { data: { valid: true, requires_confirm: false, detail: "ok", install_dir: "D:/CST A" } };
    } },
  }, "components");
  page.onTrustToggled(true);
  assert.equal(page.unverifiedTrustPath.value, "D:/CST A");
  await page.testPath();
  assert.equal(JSON.stringify(sent[0]), JSON.stringify({ path: "D:/CST A", allow_unverified: true, trust_path: "D:/CST A" }));
  page.selectedPath.value = "D:/CST B";
  page.onPathEdited();
  assert.equal(page.allowUnverifiedCst.value, false);
});

test("an import cannot switch to an unpreviewed source while the preview request is pending", async () => {
  const importSourcePath = ref("path-A");
  const importPreview = ref(null);
  const requests = [];
  let finish;
  const page = loadHandlers("Settings", ["previewWorkspaceImport", "executeWorkspaceImport"], {
    importSourcePath, importMagicDir: ref(""), importPreview, previewingImport: ref(false), importingWorkspace: ref(false), message,
    axios: { post: (_url, body) => { requests.push(body); return new Promise(resolve => { finish = resolve; }); } },
  });
  const pending = page.previewWorkspaceImport();
  importSourcePath.value = "path-B";
  finish({ data: { same_db: false } });
  await pending;
  assert.equal(importPreview.value, null);
  await page.executeWorkspaceImport();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].dry_run, true);
});

test("workspace migration binds the separate MAGIC archive to the exact preview", async () => {
  const importMagicDir = ref("magic-A"), importPreview = ref(null), requests = [];
  let finish;
  const page = loadHandlers("Settings", ["previewWorkspaceImport", "executeWorkspaceImport"], {
    importSourcePath: ref("db-A"), importMagicDir, importPreview,
    previewingImport: ref(false), importingWorkspace: ref(false), message,
    axios: { post: (_url, body) => {
      requests.push(body);
      if (!body.dry_run) throw Error("unexpected import");
      return new Promise(resolve => { finish = resolve; });
    } },
  });
  const pending = page.previewWorkspaceImport();
  importMagicDir.value = "magic-B";
  finish({ data: { source: {} } });
  await pending;
  assert.equal(importPreview.value, null);
  const second = page.previewWorkspaceImport();
  finish({ data: { source: {} } });
  await second;
  assert.equal(importPreview.value.requestedMagicDir, "magic-B");
  importMagicDir.value = "magic-C";
  await page.executeWorkspaceImport();
  importMagicDir.value = "magic-B";
  importPreview.value.source.magic_problem = "archive missing";
  await page.executeWorkspaceImport();
  assert.equal(requests.length, 2);
  assert.deepEqual(requests.map(r => r.magic_runs_dir), ["magic-A", "magic-B"]);
  assert.ok(requests.every(r => r.dry_run));
});

test("skipping CST applies an explicitly chosen database; reopening only for CST keeps the current database", async () => {
  const requests = [], events = [];
  const { setupLocation } = await import("../src/utils/workspacePaths.js");
  const initialDbSelection = ref({mode:"new",root:"chosen-folder",path:""});
  const page = loadHandlers("CstSetupModal", ["buildDbPayload", "completeSetup", "skipForNow", "confirmAndEnter"], {
    setupLocation, dbMode: ref("existing"), existingDbPath: ref("archive.db"), newDbDir: ref("chosen-folder"),
    linkSiblingWorkspace: ref(true), submitting: ref(false), visible: ref(true), initialDbSelection,
    selectedPath: ref("test"), allowUnverifiedCst: ref(false), unverifiedTrustPath: ref(""), verifyFeedback: ref(null),
    window: { dispatchEvent: e => events.push(e.type) }, CustomEvent: class { constructor(type) { this.type = type; } },
    message: { ...message, info() {} }, emit() {},
    axios: { post: async (_url, body) => { requests.push(body); return { data: { status: "success", restart_required: body.skip } }; } },
  }, "components");
  await page.skipForNow();
  assert.equal(requests[0].skip, true);
  assert.equal(requests[0].db_mode, "existing");
  assert.equal(requests[0].db_path, "archive.db");
  initialDbSelection.value = { mode: "existing", root: "chosen-folder", path: "archive.db" };
  assert.equal(page.buildDbPayload().db_mode, "keep");
  await page.skipForNow();
  assert.deepEqual(events, ["hpm-workspace-changed"]);
  page.newDbDir.value = "other-folder";
  await page.confirmAndEnter();
  assert.deepEqual(events, ["hpm-workspace-changed"]);
  assert.equal(requests.at(-1).workspace_root,"other-folder/HPM_Data");
  assert.equal(requests.at(-1).use_default_db, false);
  page.newDbDir.value = "chosen-folder";
  page.existingDbPath.value = "second.db";
  await page.confirmAndEnter();
  assert.deepEqual(events, ["hpm-workspace-changed", "hpm-workspace-changed"]);
  page.axios.post = async () => { throw new Error("failed"); };
  await page.confirmAndEnter();
  assert.equal(events.length, 2);
});

test("settings allows the full installer after a patch failure and prevents a duplicate launch", async () => {
  const requests = [], errors = [];
  const info = { can_install: true, kind: "patch" };
  const page = loadHandlers("Settings", ["installAvailableUpdate"], {
    desktopWindow: true, updateResult: ref(info), installingUpdate: ref(false),
    message: { ...message, error: text => errors.push(text) },
    installDesktopUpdate: async (update, kind = update.kind) => {
      requests.push(kind);
      if (kind === "patch") throw new Error("更新包校验失败");
    },
  });
  await page.installAvailableUpdate();
  assert.deepEqual(errors, ["更新包校验失败"]);
  assert.ok(!info.installerLaunched);
  await page.installAvailableUpdate("full");
  await page.installAvailableUpdate();
  assert.equal(info.installerLaunched, true);
  assert.deepEqual(requests, ["patch", "full"]);
});

test("the project copy setting offers three modes, warns about the source project when copying is off, and is saved with the other paths", async () => {
  const sent = [];
  const form = {
    cst_install_dir: "", cst_python_path: "", magic_exe_path: "", magic_template_dir: "", data_dir: "", db_path: "",
    work_dir: "", project_copy_mode: "none", assistant_docs_dir: "", embedding_model_dir: "", embedding_kb_dir: "",
    llm: { base_url: "", model: "", api_key: "", fallback_models: [] },
    desktop: {}, addons: {},
  };
  const page = loadHandlers("Settings", ["PROJECT_COPY_OPTIONS", "PROJECT_COPY_HINTS", "projectCopyHint", "saveAllSettings"], {
    storagePanel: ref(null), form, desktopWindow: false, cstTrustPath: ref(""), cstNeedsUnverifiedConfirm: ref(false), saving: ref(false),
    clearKeyPending: ref(false), restartRequired: ref(false),
    message, fetchSettings: async () => {}, computed: writableComputed,
    axios: { post: async (url, body) => { sent.push(body); return { data: { status: "success", message: "ok" } }; } },
  });
  assert.deepEqual(Array.from(page.PROJECT_COPY_OPTIONS, option => option.value), ["keep", "clean", "none"]);
  for (const mode of ["keep", "clean", "none"]) {
    form.project_copy_mode = mode;
    assert.equal(page.projectCopyHint.value, page.PROJECT_COPY_HINTS[mode]);
  }
  assert.ok(page.PROJECT_COPY_HINTS.none.includes("源工程会被改写"));
  form.project_copy_mode = undefined;
  assert.equal(page.projectCopyHint.value, page.PROJECT_COPY_HINTS.keep);
  form.project_copy_mode = "none";
  await page.saveAllSettings();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].project_copy_mode, "none");
});

// ====== 已完成任务的追加：原预算、正整数增量、新总量与可用条件 ======

test("检查台给跑完的任务追加点数：按后端说过的预算报新预算，原结果不动", async () => {
  const sent = [];
  const page = loadHandlers("CstOpt", ["extendOptimization"], {
    extendableTask: ref({ id: "sim_point", status: "completed", can_extend: true, extend_unit: "点" }),
    extendPlan: ref({ budget: 1, completed: 3, total: 4, unit: "点", resume: "precise", resume_note: null }),
    runtimeTotal: ref(4), extendCount: ref(2), extendUnit: ref("点"), extendBudgetWord: ref("逐点选点预算"), isExtending: ref(false),
    isRunning: ref(false), displayedTaskId: ref("sim_point"), currentTaskId: ref("sim_point"),
    autoTrackLatest: ref(false), pauseState: ref("none"), isColdBo: ref(true), islandState: null,
    doneSteps: ref(3), totalGen: ref(4), selectLatestColdBoPoint() {}, updateInspectorChart() {},
    connectWebSocket() {}, fetchHistoryTasks() {}, logs: ref([]), scrollToBottom() {}, message,
    axios: { post: async (url, body) => {
      sent.push({ url, body });
      return { data: { status: "success", message: "已追加 2 点", budget: 1, new_budget: 3,
        total: 4, new_total: 6 } };
    } },
  });
  await page.extendOptimization();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].url, "/api/extend_optimization/sim_point");
  assert.equal(page.runtimeTotal.value, 6);
  assert.equal(sent[0].body.extra, 2);                    // 增量原样交给后端，页面不自己算新预算
  assert.equal(page.currentTaskId.value, "sim_point");
  assert.ok(page.logs.value.some(line => line.includes("逐点选点预算 1 点") && line.includes("新逐点选点预算 3 点")));
  assert.ok(page.logs.value.some(line => line.includes("总调用 4 → 6")));
});

test("历史复验输入不在失焦时取整，启动前明确拒绝超限和小数", () => {
  const page = loadHandlers("CstOpt", ["boConfigurationIssue"], {});
  for (const verify of [true, -1, 1.9, 13]) {
    assert.match(page.boConfigurationIssue({ algo: { bo: { reuse: { verify } } } }), /0 到 12 的整数/);
  }
});

test("the append hint names the budget the way the page names it, per algorithm", () => {
  const hint = (unit, word, completed, budget, total, extra = {}) => {
    const page = loadHandlers("CstOpt", ["extendHint"], {
      computed: computedLike,
      extendPlan: ref({ budget, completed, total, unit, resume: "precise", resume_note: null, reason: null, ...extra }),
      extendableTask: ref({ id: "sim_x", status: "completed", can_extend: true, extend_unit: unit }),
      extendUnit: ref(unit), extendBudgetWord: ref(word), extendCount: ref(2),
    });
    return page.extendHint.value;
  };
  // a finished point task: nGen is the per-point selection budget, the finished count is every stored point
  const point = hint("点", "逐点选点预算", 42, 24, 42);
  assert.match(point, /^已完成 42 点，逐点选点预算 24 点，追加 2 点 后逐点选点预算 26 点，总调用最多 44 点，按完成时的状态精确续算。$/);
  assert.match(hint("点", "逐点选点预算", 42, 24, 42, { confirmations: 4, new_confirmation_limit: 2 }),
    /另有最多 2 次复核，原有 4 次复核保留，总调用最多 46 点/);
  // a batch task: nGen is the generation budget
  assert.match(hint("代", "迭代代数预算", 20, 20, 20), /^已完成 20 代，迭代代数预算 20 代，追加 2 代 后迭代代数预算 22 代，总计 22 代/);
  // an inherited append says what went back to its default
  const page = loadHandlers("CstOpt", ["extendHint"], {
    computed: computedLike,
    extendPlan: ref({ budget: 10, completed: 10, total: 24, unit: "点", resume: "inherited",
      reason: null, resume_note: "信赖域半径、卡住计数回到默认" }),
    extendableTask: ref({ id: "sim_old", status: "completed", can_extend: true, extend_unit: "点" }),
    extendUnit: ref("点"), extendBudgetWord: ref("逐点选点预算"), extendCount: ref(1),
  });
  assert.match(page.extendHint.value, /按任务库里的记录继承（信赖域半径、卡住计数回到默认）/);
  // a task the backend has not judged yet, or one it refuses: say the reason instead of inventing numbers
  const refused = loadHandlers("CstOpt", ["extendHint"], {
    computed: computedLike,
    extendPlan: ref({ budget: 10, completed: 10, total: 24, unit: "点", resume: "none", reason: "任务没有任何记录，无从追加" }),
    extendableTask: ref({ id: "sim_empty", status: "completed", can_extend: false, extend_unit: "点" }),
    extendUnit: ref("点"), extendBudgetWord: ref("逐点选点预算"), extendCount: ref(1),
  });
  assert.equal(refused.extendHint.value, "这个任务已经跑完：任务没有任何记录，无从追加");
  const checking = loadHandlers("CstOpt", ["extendHint"], {
    computed: computedLike, extendPlan: ref(null),
    extendableTask: ref({ id: "sim_y", status: "completed", can_extend: true, extend_unit: "点" }),
    extendUnit: ref("点"), extendBudgetWord: ref("逐点选点预算"), extendCount: ref(1),
  });
  assert.equal(checking.extendHint.value, "这个任务已经跑完：正在核对能不能追加");
});

test("检查台的追加增量必须是正整数，未选中跑完的任务不发请求", async () => {
  const sent = [];
  const errors = [];
  const page = loadHandlers("CstOpt", ["extendOptimization"], {
    extendableTask: ref({ id: "sim_point", status: "completed", can_extend: true }),
    runtimeTotal: ref(0), extendPlan: ref(null), extendCount: ref(0), extendUnit: ref("点"), isExtending: ref(false),
    isRunning: ref(false), displayedTaskId: ref("sim_point"), currentTaskId: ref(null),
    autoTrackLatest: ref(false), pauseState: ref("none"), isColdBo: ref(false), islandState: null,
    doneSteps: ref(0), totalGen: ref(0), selectLatestColdBoPoint() {}, updateInspectorChart() {},
    connectWebSocket() {}, fetchHistoryTasks() {}, logs: ref([]), scrollToBottom() {},
    message: { ...message, error: note => errors.push(note) },
    axios: { post: async (url, body) => { sent.push({ url, body }); return { data: { status: "success" } }; } },
  });
  await page.extendOptimization();                       // 增量 0：只提醒，不发请求
  assert.deepEqual(sent, []);
  assert.equal(errors.length, 1);
  assert.ok(errors[0].includes("至少追加 1 点"));
  page.extendCount.value = 1;
  await page.extendOptimization();
  assert.equal(sent.length, 1);                          // 增量 1：发出去，原预算与总调用照后端说的写进日志
  assert.equal(sent[0].url, "/api/extend_optimization/sim_point");
  assert.ok(page.logs.value.some(line => line.includes("追加")));
});

test("数据中心给跑完的归档任务追加一个单位，单位跟着算法走", async () => {
  const sent = [];
  const page = loadHandlers("DataCenter", ["isExtendable", "extendUnit", "extendTask"], {
    extendingTaskId: ref(null), workspaceRequests: { signal: new AbortController().signal },
    message: { ...message, error: assert.fail }, fetchTasks: async () => {},
    axios: { post: async url => { sent.push(url); return { data: { status: "success", message: "已追加 1 代" } }; } },
  });
  assert.equal(page.isExtendable({ id: "a", status: "completed", can_extend: true }), true);
  assert.equal(page.isExtendable({ id: "b", status: "running", can_extend: true }), false);
  assert.equal(page.isExtendable({ id: "c", status: "completed", can_extend: false }), false);
  assert.equal(page.extendUnit({ extend_unit: "代" }), "代");
  assert.equal(page.extendUnit({ extend_unit: "点" }), "点");
  await page.extendTask({ id: "sim_running", status: "running", can_extend: true });
  assert.deepEqual(sent, []);                            // 正在跑的：后端说还在跑，不发请求
  await page.extendTask({ id: "sim_ga", status: "completed", can_extend: true, extend_unit: "代" });
  assert.deepEqual(sent, ["/api/extend_optimization/sim_ga"]);
});
