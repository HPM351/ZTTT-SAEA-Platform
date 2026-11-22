const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { parse, compileScript } = require("vue/compiler-sfc");

// Run the page's event handlers with a mock transport and controlled reply order.
// Reading the SFC AST keeps the test on the same handlers as the production template.
function loadHandlers(view, names, bindings) {
  const filename = path.join(__dirname, "../src/views", view + ".vue");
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
  const page = loadHandlers("CstSweep", ["clearSweepResults", "startSweep"], {
    config: { cstPath: "fixture", paramsList: [{ isSweep: true }], targetsList: [{}] },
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
});

test("late archive responses cannot replace the newly selected task", async () => {
  const pending = new Map();
  const page = loadHandlers("DataCenter", ["selectTask"], {
    selectedTaskId: ref(null), selectedTask: ref(null), activeMainTab: ref("data"),
    individualData: ref([]), columns: ref([]), selectedTaskStats: {}, currentViewingInd: ref(null),
    showWaveformModal: ref(false), fetchedWaves: ref({}), waveformChart: null, nnLogChart: null,
    isLogArchive: ref(false), isNnTask: ref(false), taskRequest: null, waveformRequest: null,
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
