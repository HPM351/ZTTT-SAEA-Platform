const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { parse, compileScript } = require("vue/compiler-sfc");

const ref = value => ({ value });
const idle = () => {};
function handlers(view, names, bindings) {
  const filename = path.join(__dirname, "../src/views", view + ".vue");
  const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
  const declarations = compileScript(descriptor, { id: view }).scriptSetupAst.flatMap(n => n.declarations || []);
  const ctx = vm.createContext(bindings);
  for (const name of names) {
    const { start, end } = declarations.find(d => d.id.name === name).init;
    ctx[name] = vm.runInContext("(" + descriptor.scriptSetup.content.slice(start, end) + ")", ctx);
  }
  return ctx;
}

test("archive merge preserves duplicate archive IDs and uncommitted live positions", async () => {
  const { mergeMonitorPoints, mergeMonitorTrends } = await import("../src/utils/monitorSnapshot.js");
  const archive = [{ gen: 1, ind: 1, id: 10 }, { gen: 1, ind: 1, id: 11 }];
  const live = [{ gen: 1, ind: 1 }, { gen: 2, ind: 1 }];
  assert.deepEqual(mergeMonitorPoints(archive, live), [...archive, live[1]]);
  assert.deepEqual(mergeMonitorTrends({ axis: [1, 2], score: [6, 7] }, [1, 3], { score: [0, 9] }),
    { axis: [1, 2, 3], score: [6, 7, 9] });
});

test("快照恢复时重读原位修正的归档曲线，保留随后到达的实时值", () => {
  const allDataPool = {};
  const waveformRequests = new Map();
  const ctx = handlers("CstOpt", ["indexArchivedIndividuals"], { allDataPool, waveformRequests });
  const initial = { gen: 1, ind: 1, id: 21, score: null, metrics: { Loss:null }, has_waveform:true };
  ctx.indexArchivedIndividuals([initial]);
  const before = allDataPool[1][1];
  before.waveform_loaded = true;
  before.Power_curve = {y: [2,2]};
  waveformRequests.set(21, Promise.resolve({}));
  const fixed = { ...initial, score:-3, metrics:{ Loss:3 } };
  ctx.indexArchivedIndividuals([fixed], true);
  assert.equal(waveformRequests.size, 0);
  assert.equal(allDataPool[1][1].waveform_loaded, false);
  assert.equal(allDataPool[1][1].metrics.Loss, 3);
  assert.equal(allDataPool[1][1].Power_curve, undefined);
  const live = { Loss_curve:{y:[3,3]} };
  allDataPool[1][1] = live;
  ctx.indexArchivedIndividuals([fixed], true);
  assert.equal(allDataPool[1][1], live);
  assert.equal(live.db_id, 21);
});

for (const view of ["CstOpt", "CstSweep"]) {
  test(view + " opens the socket before reading archived points and buffers incoming frames", async () => {
    const requests = [];
    let finish;
    const opt = view === "CstOpt";
    const latest = opt ? 3 : 4;
    const initial = { gen: 1, ind: 1, id: 10, metrics: {}, params: {} };
    const omitted = { gen: 2, ind: 2, id: 20, metrics: {}, params: {}, is_valid: false };
    const ctx = handlers(view, ["indexArchivedIndividuals", "restoreMonitorSnapshot", "connectWebSocket"], {
      ...(await import("../src/utils/monitorSnapshot.js")),
      axios: { get(url, options) { requests.push({ url, options }); return new Promise(resolve => { finish = resolve; }); } },
      API_BASE: "/api", WS_BASE: "ws://local", WebSocket: class {}, ws: null,
      currentTaskId: ref("fixture"), isPageUnmounting: false, pendingSnapshot: null,
      logs: ref([]), scrollToBottom: idle, config: { targetsList: [] }, isColdBo: ref(false),
      allDataPool: opt ? { 1: { 1: { retained: true } } } : { 1: { retained: true } },
      currentSweepIdx: ref(1), inspectIdx: ref(1), totalCombinations: ref(8), islandState: null,
      runtimeTotal: ref(0), currentGen: ref(1), trendAxisData: [1], trendSeriesData: {}, trendChart: null,
      scatterDataArrayRaw: [initial], indexColdBoPoints: idle, autoTrackLatest: ref(false),
      updateScatterBounds: idle, refreshScatterFilter: idle, updateInspectorChart: idle,
      refreshScatterChart: idle, nextTick: async () => {}, message: { error: assert.fail },
    });
    ctx.connectWebSocket("fixture");
    assert.equal(requests.length, 0);
    ctx.ws.onopen();
    assert.equal(requests[0].options.params.include_waveforms, false);
    const live = opt ? { type: "individual_progress", gen: latest, ind: 1, metrics: {}, wave_data: { params: {} } }
      : { type: "sweep_progress", current: latest, data: { score: 9 } };
    const receiving = ctx.ws.onmessage({ data: JSON.stringify(live) });
    assert.equal(ctx.allDataPool[latest], undefined);
    finish({ data: { status: "success", scatter_data: [initial, omitted], trend_data: { axis: [1, 2] } } });
    await receiving;
    assert.ok(ctx.allDataPool[latest]);
    const archived = opt ? ctx.allDataPool[2][2] : ctx.allDataPool[2];
    assert.equal(archived.db_id, 20);
    assert.equal((opt ? ctx.allDataPool[1][1] : ctx.allDataPool[1]).retained, true);
    if (!opt) assert.equal(archived.is_valid, false);
  });
}

test("NN reconnect requests the last applied generation and ignores an overlapping replay", async () => {
  const ctx = handlers("NeuralNet", ["connectWebSocket"], {
    reconnectTimer: null, wsClient: null, WS_BASE: "ws://local",
    WebSocket: class { constructor(url) { this.url = url; } }, currentTaskId: ref("nn_a"),
    currentGen: ref(9), isPageUnmounting: false, config: { online: { enable: false } },
    islandState: null, parallelChart: null, paretoChart: null, boxplotChart: null, paretoData: [], boxplotData: [],
  });
  ctx.connectWebSocket("nn_a");
  assert.match(ctx.wsClient.url, /after=9$/);
  for (const gen of [9, 10, 10, 14]) {
    await ctx.wsClient.onmessage({ data: JSON.stringify({ gen, pareto_data: [{ Gen: gen }], boxplot_data: {} }) });
  }
  assert.deepEqual(Array.from(ctx.boxplotData, row => row.gen), [10, 14]);
  assert.equal(ctx.paretoData.length, 2);
});

test("online NN merges persisted loss with a newer live measurement but ignores a superseded socket", async () => {
  const old = {}, now = {};
  const rows = [{ gen_index: 2, loss: 0.4, error: 2 }, { gen_index: 4, loss: 1, error: 1 }];
  const ctx = handlers("NeuralNet", ["mergeMonitorLoss", "restoreMonitorLoss"], {
    fetch: async () => ({ ok: true, json: async () => rows }), AbortSignal, API_BASE: "/api",
    wsClient: now, currentTaskId: ref("nn_a"), isPageUnmounting: false,
    onlineLossData: { gen: ["G4"], loss: [0.2], error: [1.5] },
    onlineLossChart: null, onlineLossChartRef: ref(null), message: { warning: assert.fail },
  });
  await ctx.restoreMonitorLoss("nn_a", old);
  assert.deepEqual(ctx.onlineLossData.gen, ["G4"]);
  await ctx.restoreMonitorLoss("nn_a", now);
  assert.deepEqual(Array.from(ctx.onlineLossData.gen), ["G2", "G4"]);
  assert.deepEqual(Array.from(ctx.onlineLossData.loss), [0.4, 0.2]);
});
