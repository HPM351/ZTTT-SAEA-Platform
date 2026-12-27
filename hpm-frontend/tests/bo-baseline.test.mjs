import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { computed, createSSRApp, reactive, ref } from "vue";
import { parse, compileScript } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";

function component(path) {
  const file = new URL("../src/" + path + ".vue", import.meta.url);
  return parse(readFileSync(file, "utf8"), { filename: file.pathname }).descriptor;
}

// Run the actual page handlers against an in-memory socket and HTTP client.
const pageSource = component("views/CstOpt");
const declarations = compileScript(pageSource, { id: "page" }).scriptSetupAst.flatMap(n => n.declarations || []);
const dialogSource = compileScript(component("components/BoBaselineDialog"), { id: "dialog", inlineTemplate: true });
const js = dialogSource.content.replaceAll('"vue"', JSON.stringify(import.meta.resolve("vue")));
const { default: Dialog } = await import("data:text/javascript;base64," + Buffer.from(js).toString("base64"));
const id = "sim_baseline";
const endpoint = "/api/resume_optimization/" + id;
const statusUrl = "/api/bo/baseline_review/" + id;
const review = {
  message: "请核对基准结果路径",
  targets: [{ name: "功率", path: "P-old", reason: "找不到功率曲线" }],
};

function fixture() {
  const requests = [], errors = [];
  const transport = {
    status: async () => ({ ...review, paths: ["P-new", "Eta"] }),
    resume: async () => ({ status: "success" }),
  };
  const page = vm.createContext({
    computed, API_BASE: "/api", WS_BASE: "ws://local", ws: null, pendingSnapshot: null,
    reconnectTimer: null, isPageUnmounting: false, islandState: null, baselineDialog: { value: null },
    config: reactive({ selectedHistoryTask: id, targetsList: [
      { name: "功率", path: "P-old" }, { name: "效率", path: "Eta" },
    ] }),
    historyTasks: ref([{ id, status: "stopped", has_checkpoint: true }]),
    isRunning: ref(false), isResuming: ref(false), pauseState: ref("none"), autoTrackLatest: ref(false),
    inspectorRequestToken: 0, waveformRequests: new Map([[7,{}]]), allDataPool: {1:{1:{db_id:7,waveform_loaded:true}}},
    isColdBo: ref(true), displayedTaskId: ref(id), currentTaskId: ref(null),
    fetchHistoryTasks() {}, scrollToBottom() {}, selectLatestColdBoPoint() {}, updateInspectorChart() {},
    logs: ref([]), message: { error: e => errors.push(e) },
    WebSocket: class {
      constructor(url) { this.url = url; }
      close() { this.closed = true; }
    },
    axios: {
      async get(url) {
        requests.push(["GET", url]);
        return { data: { baseline_review: await transport.status() } };
      },
      async post(url, body) {
        requests.push(["POST", url, structuredClone(body)]);
        return { data: await transport.resume() };
      },
    },
  });
  for (const key of ["isResumable", "resumableTask", "errorText", "resetOptimizationRuntime",
    "connectWebSocket", "reviewBaseline", "requestResume", "resumeTask"]) {
    const { start, end } = declarations.find(node => node.id.name === key).init;
    page[key] = vm.runInContext("(" + pageSource.scriptSetup.content.slice(start, end) + ")", page);
  }

  // Keep one dialog instance across re-renders. Stub only the Naive UI widgets,
  // capturing the actual v-model events, button callbacks and disabled state.
  let submitted;
  const render = Dialog.setup({ get busy() { return page.isResuming.value; } }, {
    expose(api) { page.baselineDialog.value = api; },
    emit(type, ...args) {
      assert.equal(type, "submit");
      submitted = page.resumeTask(...args);
    },
  });
  async function dialog() {
    const app = createSSRApp({ render: () => render({}, []) });
    const controls = {};
    for (const name of ["n-modal", "n-alert", "n-select", "n-input", "n-button"]) {
      app.component(name, (attrs, { slots }) => {
        (controls[name] ??= []).push(attrs);
        return [...(slots.default?.() || []), ...(slots.footer?.() || [])];
      });
    }
    const html = await renderToString(app);
    const [keep, submit] = controls["n-button"];
    return {
      html, show: controls["n-modal"][0].show, keep, submit,
      field: (controls["n-select"] || controls["n-input"] || [])[0],
      retry() { submit.onClick(); return submitted; },
    };
  }
  return { page, requests, errors, transport, dialog };
}

test("首点路径失败且无法取回候选列表，仍能用推送内容保留断点，之后手动打开", async () => {
  const { page, requests, errors, transport, dialog } = fixture();
  page.config.selectedHistoryTask = null;
  page.isRunning.value = true;
  page.currentTaskId.value = id;
  page.connectWebSocket(id);
  const socket = page.ws;
  const original = transport.status;
  transport.status = async () => { throw new Error("offline"); };
  await socket.onmessage({ data: JSON.stringify({ type: "stopped", baseline_review: review }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(socket.closed, true);
  assert.equal(page.isRunning.value, false);
  assert.equal(page.currentTaskId.value, null);
  assert.equal(page.resumableTask.value.id, id);
  const paused = await dialog();
  assert.equal(paused.show, true);
  assert.match(paused.html, /找不到功率曲线/);
  assert.equal(paused.field.value, "P-old");
  assert.equal(paused.field.options, undefined);
  paused.keep.onClick();
  assert.equal((await dialog()).show, false);
  transport.status = original;
  await page.requestResume();
  const reopened = await dialog();
  assert.equal(reopened.show, true);
  assert.equal(reopened.field.options[0].value, "P-new");
  assert.deepEqual(requests, [["GET", statusUrl], ["GET", statusUrl]]);
  assert.deepEqual(errors, []);
});

test("仅提交改动的路径，核验失败保留编辑内容，重试成功后才更新原任务并恢复监控", async () => {
  const { page, requests, errors, transport, dialog } = fixture();
  await page.requestResume();
  const form = await dialog();
  form.field["onUpdate:value"]("  ");
  assert.equal((await dialog()).submit.disabled, true);
  form.field["onUpdate:value"](" P-wrong ");
  transport.resume = async () => { throw { response: { status: 409, data: { message: "功率仍不可读" } } }; };
  await form.retry();
  const failed = await dialog();
  assert.equal(failed.show, true);
  assert.match(failed.html, /功率仍不可读/);
  assert.equal(failed.field.value.trim(), "P-wrong");
  assert.equal(page.config.targetsList[0].path, "P-old");
  assert.equal(page.isResuming.value, false);
  assert.equal(page.isRunning.value, false);
  assert.equal(page.ws, null);

  let finish;
  transport.resume = () => new Promise(resolve => { finish = resolve; });
  failed.field["onUpdate:value"]("P-new");
  const resuming = failed.retry();
  const busy = await dialog();
  assert.equal(busy.keep.disabled, true);
  assert.equal(busy.submit.loading, true);
  busy.submit.onClick();
  finish({ status: "success" });
  await resuming;
  assert.deepEqual(requests, [
    ["GET", statusUrl], ["POST", endpoint, { paths: { 功率: "P-wrong" } }],
    ["POST", endpoint, { paths: { 功率: "P-new" } }],
  ]);
  assert.equal((await dialog()).show, false);
  assert.deepEqual(page.config.targetsList.map(row => row.path), ["P-new", "Eta"]);
  assert.equal(page.currentTaskId.value, id);
  assert.equal(page.ws.url, "ws://local/progress/" + id);
  assert.equal(page.isRunning.value, true);
  assert.deepEqual(errors, []);
});

test("路径未改时仍可显式重读基准，与普通续跑的空请求体区分", async () => {
  const { page, requests, dialog } = fixture();
  await page.requestResume();
  await (await dialog()).retry();
  assert.deepEqual(requests, [["GET", statusUrl], ["POST", endpoint, { paths: {} }]]);
  assert.equal(page.isRunning.value, true);
});

test("普通手动续跑不弹核验框，只有混合 BO 先查询基准状态", async () => {
  for (const cold of [true, false]) {
    const { page, requests, transport, dialog } = fixture();
    page.isColdBo.value = cold;
    transport.status = async () => null;
    await page.requestResume();
    assert.deepEqual(requests, [...(cold ? [["GET", statusUrl]] : []), ["POST", endpoint, undefined]]);
    assert.equal((await dialog()).show, false);
    assert.equal(page.currentTaskId.value, id);
    assert.equal(page.isRunning.value, true);
  }
});

test("手动核验查询失败或已切换到别的任务时，禁止自动续跑或展示旧弹窗", async () => {
  const { page, requests, errors, transport, dialog } = fixture();
  transport.status = async () => { throw new Error("offline"); };
  await page.requestResume();
  assert.match(errors[0], /无法读取基准核验状态/);
  let finish;
  transport.status = () => new Promise(resolve => { finish = resolve; });
  const pending = page.requestResume();
  await page.requestResume();
  page.displayedTaskId.value = "sim_other";
  finish(review);
  await pending;
  assert.equal(page.isResuming.value, false);
  assert.equal((await dialog()).show, false);
  assert.deepEqual(requests, [["GET", statusUrl], ["GET", statusUrl]]);
});
