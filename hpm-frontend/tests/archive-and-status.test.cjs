const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { pathToFileURL } = require("node:url");
const { parse, compileScript } = require("vue/compiler-sfc");

// Exercise the production handlers with the response shapes of the local HTTP API.
function handler(view, name, bindings) {
  const filename = path.join(__dirname, "../src/views", view + ".vue");
  const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
  const nodes = compileScript(descriptor, { id: view }).scriptSetupAst;
  const { init } = nodes.flatMap(node => node.declarations || []).find(decl => decl.id.name === name);
  const source = descriptor.scriptSetup.content.slice(init.start, init.end);
  return vm.runInNewContext("(" + source + ")", { API_BASE: "/api", ...bindings });
}

const ref = value => ({ value });

test("host telemetry distinguishes a measured zero from an unavailable probe", async () => {
  let data = { status: "success", cpu: 0, ram: 67.6 };
  const cpuUsage = ref(null), ramUsage = ref(null);
  const refresh = handler("Home", "fetchHardwareStatus", {
    cpuUsage, ramUsage, axios: { get: async () => ({ data }) },
  });
  await refresh();
  assert.deepEqual([cpuUsage.value, ramUsage.value], [0, 68]);
  data = { status: "error", message: "probe unavailable" };
  await refresh();
  assert.deepEqual([cpuUsage.value, ramUsage.value], [null, null]);
});

test("the home chart selects by stored score and displays measured values, including trend fallback", async () => {
  const scoring = await import(pathToFileURL(path.join(__dirname, "../src/utils/boScore.js")).href);
  const config = { algo: { type: "BO-COLD" }, targetsList: [{ name: "误差 (mm)", mode: "minimize" }] };
  async function chart(scatter, trend) {
    const convergenceMeta = {};
    const fetchChart = handler("Home", "fetchLatestConvergence", {
      ...scoring, recentTasks: ref([{ type: "opt", id: "chart-fixture", name: "测试任务" }]),
      convergenceRequest: null, loadedConvergenceTaskId: null, convergenceChart: null,
      convergenceMeta, latestTrend: {}, AbortController, nextTick: async () => {}, renderConvergenceChart() {},
      axios: { get: async () => ({
        data: { status: "success", config_json: config, scatter_data: scatter, trend_data: trend },
      }) },
    });
    await fetchChart();
    return convergenceMeta;
  }
  const best = await chart([{ gen: 1, score: -5 }, { gen: 1, score: -4 },
    { gen: 3, score: -1.5 }, { gen: 4, score: -2 }], {});
  assert.equal(best.seriesName, "最优可行点的误差 (mm)");
  assert.deepEqual([...best.axis], [1, 2, 3, 4]);
  assert.deepEqual([...best.values], [4, 4, 1.5, 1.5]);
  const fallback = await chart([{ gen: 1, score: -5 }], { axis: [1, 2], "误差 (mm)": [5, 4] });
  assert.equal(fallback.seriesName, "误差 (mm)");
  assert.deepEqual([...fallback.values], [5, 4]);
});

test("a switched, failed, or empty home chart never displays an earlier task and can be retried", async () => {
  const scoring = await import(pathToFileURL(path.join(__dirname, "../src/utils/boScore.js")).href);
  const recentTasks = ref([{ id: "A", name: "任务 A", type: "opt", status: "running" }]);
  const requests = [], convergenceMeta = {}, latestTrend = {};
  const refresh = handler("Home", "fetchLatestConvergence", {
    ...scoring, recentTasks, convergenceMeta, latestTrend, convergenceChart: null,
    loadedConvergenceTaskId: null, convergenceRequest: null, AbortController,
    nextTick: async () => {}, renderConvergenceChart() {},
    axios: { get: (_url, { signal }) => new Promise((resolve, reject) => requests.push({ resolve, reject, signal })) },
  });
  const fixture = { status: "success", trend_data: { axis: [1, 2], "读数": [2, 3] } };
  const first = refresh();
  assert.equal(convergenceMeta.state, "loading");
  requests[0].reject(new Error("连接失败"));
  await first;
  assert.equal(convergenceMeta.state, "error");
  assert.match(convergenceMeta.error, /连接失败/);
  const retry = refresh(true);
  requests[1].resolve({ data: fixture });
  await retry;
  assert.equal(convergenceMeta.state, "ready");
  assert.deepEqual([...convergenceMeta.values], [2, 3]);

  const older = refresh();
  recentTasks.value = [{ id: "B", name: "任务 B", type: "opt", status: "completed" }];
  const newer = refresh();
  assert.ok(requests[2].signal.aborted);
  assert.equal(convergenceMeta.taskName, "任务 B");
  assert.equal(convergenceMeta.values.length, 0);
  requests[3].resolve({ data: { status: "error", message: "任务不存在" } });
  await newer;
  requests[2].resolve({ data: fixture });
  await older;
  assert.equal(convergenceMeta.state, "error");
  assert.match(convergenceMeta.error, /任务不存在/);
  assert.equal(convergenceMeta.values.length, 0);

  const requestEmpty = refresh();
  requests[4].resolve({ data: { status: "success", trend_data: { axis: [1, 2], "读数": [null, 9] } } });
  await requestEmpty;
  assert.equal(convergenceMeta.state, "empty");
  assert.equal(convergenceMeta.values.length, 0);
  await refresh();
  assert.equal(requests.length, 5, "finished tasks with an empty series are cached");
  const retryEmpty = refresh(true);
  requests[5].resolve({ data: { status: "success", trend_data: { axis: [1, 2], "缺失": [null, null], "读数": [3, 2] } } });
  await retryEmpty;
  assert.equal(convergenceMeta.state, "ready");
  assert.equal(convergenceMeta.seriesName, "读数");
  recentTasks.value = [];
  await refresh();
  assert.equal(convergenceMeta.taskId, "");
  assert.equal(convergenceMeta.axis.length, 0);
});

test("an unsuccessful export reports the server detail without saving an error document", async () => {
  const exportingTaskId = ref(null), errors = [];
  const exportFile = handler("DataCenter", "exportToExcel", {
    workspaceRequests: new AbortController(),
    exportingTaskId, message: { error: msg => errors.push(msg) },
    fetch: async () => ({ ok: false, status: 404, json: async () => ({ detail: "无数据可导出" }) }),
    document: { createElement: () => assert.fail("downloaded an error response") },
  });
  await exportFile("old-task");
  assert.equal(exportingTaskId.value, null);
  assert.deepEqual(errors, ["导出失败：无数据可导出"]);
});

test("the archive clears selection after confirmed deletion even if compaction failed", async () => {
  let data = { status: "error", message: "操作失败" };
  const selectedTaskId = ref("selected"), notices = [];
  const remove = handler("DataCenter", "deleteTask", {
    workspaceRequests: new AbortController(),
    selectedTaskId, selectTask: task => { selectedTaskId.value = task; }, fetchTasks() {},
    message: { warning: msg => notices.push(msg), error: msg => notices.push(msg) },
    axios: { delete: async () => ({ data }) },
  });
  await remove("selected");
  assert.equal(selectedTaskId.value, "selected");
  data = { status: "success", compacted: false, message: "归档记录已删除，数据库文件暂未压缩。" };
  await remove("selected");
  assert.equal(selectedTaskId.value, null);
  assert.deepEqual(notices, ["删除失败: 操作失败", data.message]);
});

test("archive and optimization workspaces offer the same resumable checkpoints", () => {
  const archive = handler("DataCenter", "isResumable", {});
  const workspace = handler("CstOpt", "isResumable", {});
  for (const [status, expected] of [
    ["running", false], ["stopping", false], ["completed", false], ["stopped", true], ["error", true],
  ]) {
    const task = { status, has_checkpoint: true };
    assert.equal(archive(task), expected);
    assert.equal(archive(task), workspace(task));
    assert.equal(archive({ ...task, has_checkpoint: false }), false);
  }
});

test("an error payload cannot replace the neural history list and a retry clears the error", async () => {
  let reply = { ok: false, json: async () => ({ detail: "后台不可用" }) };
  const historyTasks = ref([{ id: "nn_old" }]), historyListError = ref(false);
  const refresh = handler("NeuralNet", "fetchHistoryTasks", {
    historyTasks, historyListError, fetch: async () => reply,
  });
  await refresh();
  assert.equal(historyListError.value, true);
  assert.deepEqual(historyTasks.value, [{ id: "nn_old" }]);
  reply = { ok: true, json: async () => [] };
  await refresh();
  assert.equal(historyListError.value, false);
  assert.deepEqual(historyTasks.value, []);
});
