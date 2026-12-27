const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { parse, compileScript } = require("vue/compiler-sfc");

function page(file, names, bindings) {
  const filename = path.resolve(__dirname, "../src", file + ".vue");
  const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
  const declarations = compileScript(descriptor, { id: file }).scriptSetupAst.flatMap(n => n.declarations || []);
  const scope = vm.createContext({ API_BASE: "/api", ...bindings });
  for (const name of names) {
    const { start, end } = declarations.find(d => d.id.name === name).init;
    scope[name] = vm.runInContext(`(${descriptor.scriptSetup.content.slice(start, end)})`, scope);
  }
  return scope;
}
const ref = value => ({ value });
const reply = data => ({ ok: true, json: async () => data });

test("desktop startup queues only a newer version, without loading full settings or downloading", async () => {
  const requests = [];
  let response;
  const signal = { aborted: false };
  const ctx = page("App", ["runStartupUpdateCheck"], {
    isTauriDesktop: () => true, queuedUpdate: ref(null), startupUpdate: { signal },
    axios: { post: async (url, data) => {
      requests.push({ url, startup: data.startup });
      if (response instanceof Error) throw response;
      return { data: response };
    } },
  });
  for (response of [{ status: "skipped" }, { status: "success", has_update: false },
    { status: "error", has_update: true }, new Error("offline")]) {
    await ctx.runStartupUpdateCheck();
    assert.equal(ctx.queuedUpdate.value, null);
  }
  response = { status: "success", has_update: true, latest_version: "1.2.3" };
  await ctx.runStartupUpdateCheck();
  assert.equal(ctx.queuedUpdate.value, response);
  ctx.queuedUpdate.value = null;
  signal.aborted = true;
  await ctx.runStartupUpdateCheck();
  assert.equal(ctx.queuedUpdate.value, null);
  ctx.isTauriDesktop = () => false;
  await ctx.runStartupUpdateCheck();
  assert.equal(requests.length, 6);
  assert.ok(requests.every(r => r.url === "/api/desktop/check_update" && r.startup));
});

test("startup update keeps the reason for a refusal and prevents a second installer launch", async () => {
  const requests = [];
  const ctx = page("App", ["startAutoUpdateInstall"], {
    pendingUpdate: ref({ can_install: true, kind: "patch" }), updateInstallError: ref(""),
    installingAutoUpdate: ref(false), installerLaunched: ref(false),
    installDesktopUpdate: async (info, kind = info.kind) => {
      requests.push(kind);
      if (requests.length === 1) throw new Error("任务仍在运行");
    },
  });
  await ctx.startAutoUpdateInstall();
  assert.equal(ctx.updateInstallError.value, "任务仍在运行");
  assert.equal(ctx.installerLaunched.value, false);
  await ctx.startAutoUpdateInstall("full");
  await ctx.startAutoUpdateInstall();
  assert.deepEqual(requests, ["patch", "full"]);
  assert.equal(ctx.installerLaunched.value, true);
  assert.equal(ctx.installingAutoUpdate.value, false);
});

test("a failed model-list refresh preserves the last options and reports the error", async () => {
  const groups = [{ provider_id: "fixture", models: ["one"] }];
  const errors = [];
  const ctx = page("components/AIPanel", ["loadChatOptions"], {
    chatOptionsError: ref(""), refreshingOptions: ref(false), chatOptionsLoaded: ref(false),
    chatGroups: ref(groups), fetch: async () => ({ ok: false }),
    toast: { error: text => errors.push(text) },
  });
  await ctx.loadChatOptions(true);
  assert.equal(ctx.chatGroups.value, groups);
  assert.deepEqual(errors, [ctx.chatOptionsError.value]);
  assert.match(ctx.chatOptionsError.value, /读取失败/);
  assert.equal(ctx.refreshingOptions.value, false);
});

for (const view of ["CstOpt", "CstSweep"]) {
  test(`${view} drops stale previews and releases its previous object URL`, async () => {
    const pending = new Map();
    const released = [];
    const ctx = page("views/" + view, ["clearModelPreview", "fetchModelPreview"], {
      config: { cstPath: "A" }, modelImageUrl: ref("old"), isFetchingImage: ref(false),
      isPageUnmounting: false, previewRequest: 0, message: { error: assert.fail },
      URL: { revokeObjectURL: url => released.push(url), createObjectURL: blob => "blob:" + blob },
      axios: { get: (_, options) => new Promise(resolve => pending.set(options.params.cst_path, resolve)) },
    });
    const first = ctx.fetchModelPreview();
    ctx.config.cstPath = "B";
    const second = ctx.fetchModelPreview();
    pending.get("B")({ data: "B" });
    await second;
    pending.get("A")({ data: "A" });
    await first;
    assert.equal(ctx.modelImageUrl.value, "blob:B");
    ctx.config.cstPath = "";
    await ctx.fetchModelPreview();
    assert.equal(ctx.modelImageUrl.value, "");
    assert.deepEqual(released, ["old", "blob:B"]);
  });
}

test("history guide keeps the latest selection and surfaces an HTTP 200 task error", async () => {
  const pending = [];
  const ctx = page("components/BoStrategyGuide", ["loadRealRun"], {
    runRequest: 0, realRun: {}, fetch: () => new Promise(resolve => pending.push(resolve)),
    runPointsFrom: rows => rows, summarizeRun: () => ({ plain: 0 }),
  });
  const a = ctx.loadRealRun("A");
  const b = ctx.loadRealRun("B");
  pending[1](reply({ status: "success", scatter_data: [{ id: "B" }] }));
  await b;
  pending[0](reply({ status: "error", message: "old error" }));
  await a;
  assert.equal(ctx.realRun.id, "B");
  assert.equal(ctx.realRun.points[0].id, "B");
  assert.equal(ctx.realRun.error, "");
  const missing = ctx.loadRealRun("missing");
  pending[2](reply({ status: "error", message: "任务不存在" }));
  await missing;
  assert.match(ctx.realRun.error, /任务不存在/);
  assert.equal(ctx.realRun.loading, false);
});

test("a failed guide list can be retried", async () => {
  let requests = 0;
  const ctx = page("components/BoStrategyGuide", ["loadRealRunList"], {
    runListLoaded: false, realRun: {}, tasksToOptions: rows => rows, loadRealRun: async () => {},
    fetch: async () => reply(++requests === 1 ? { status: "error", message: "unavailable" }
      : { status: "success", tasks: [{ value: "B" }] }),
  });
  await ctx.loadRealRunList();
  assert.match(ctx.realRun.error, /unavailable/);
  await ctx.loadRealRunList();
  assert.equal(ctx.realRun.options[0].value, "B");
  assert.equal(ctx.realRun.error, "");
});

test("a rejected submission preserves the task currently on screen", async () => {
  const errors = [];
  const ctx = page("views/CstOpt", ["errorText", "checkStableTime", "startOptimization"], {
    isRunning: ref(false), prechecking: ref(false), isResuming: ref(false), isPageUnmounting: false,
    configBusy: ref(false), isColdBo: ref(false),
    batchConfigIssue: (await import("../src/utils/boDraft.js")).batchConfigIssue,
    config: { cstPath: "example", algo: { type: "PSO" }, env: { stableTime: 0 },
      paramsList: [{ opt: true }], targetsList: [{ mode:"maximize", path:"P" }] },
    logs: ref([]), pauseState: ref("none"), scatterDataArrayRaw: [{ id: 9 }],
    precheckBeforeStart: async () => ({ decision: null }), scrollToBottom() {}, buildConfigPayload: () => ({}),
    console: { error() {} }, message: { error: text => errors.push(text) },
    axios: { post: async () => { throw { response: { data: { message: "后台任务尚未退出" } } }; } },
    resetOptimizationRuntime() {},
  });
  await ctx.startOptimization();
  assert.deepEqual(ctx.scatterDataArrayRaw, [{ id: 9 }]);
  assert.match(errors[0], /后台任务尚未退出/);
});

test("sweep messages that arrive during snapshot loading update the restored monitor", async () => {
  let releaseSnapshot;
  const snapshot = new Promise(resolve => { releaseSnapshot = resolve; });
  const ctx = page("views/CstSweep", ["connectWebSocket"], {
    ws: null, WS_BASE: "ws://example.test", WebSocket: class {}, currentTaskId: ref("sweep_example"),
    isPageUnmounting: false, pendingSnapshot: snapshot, currentSweepIdx: ref(1), inspectIdx: ref(1),
    allDataPool: {}, totalCombinations: ref(6), islandState: null, logs: ref([]),
    updateInspectorChart() {}, refreshScatterChart() {}, scrollToBottom() {}, nextTick: async () => {},
  });
  ctx.connectWebSocket("sweep_example");
  const progress = ctx.ws.onmessage({ data: JSON.stringify({ type: "sweep_progress", current: 2, data: { score: 7 } }) });
  assert.equal(ctx.allDataPool[2], undefined);
  ctx.allDataPool[1] = { score: 3 };
  ctx.currentSweepIdx.value = 3;
  releaseSnapshot();
  await progress;
  assert.equal(ctx.allDataPool[1].score, 3);
  assert.equal(ctx.allDataPool[2].score, 7);
  assert.equal(ctx.currentSweepIdx.value, 3);
});

test("a pending pause request can be withdrawn before acknowledgement", async () => {
  const requests = [];
  const ctx = page("views/CstOpt", ["setPageControl", "togglePause"], {
    islandState: null,
    currentTaskId: ref("demo"), pauseState: ref("pending"), logs: ref([]), scrollToBottom() {},
    message: { error: assert.fail }, axios: { post: async url => {
      requests.push(url);
      return { data: { status: "success", message: "已恢复" } };
    } },
  });
  await ctx.togglePause();
  assert.deepEqual(requests, ["/api/resume_pause/demo"]);
  assert.equal(ctx.pauseState.value, "none");
});
