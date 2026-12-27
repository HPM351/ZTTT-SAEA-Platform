const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { computed, ref, watch, nextTick } = require("vue");
const { parse, compileScript } = require("vue/compiler-sfc");

const filename = path.join(__dirname, "../src/components/WechatAssistant.vue");
const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
const setup = compileScript(descriptor, { id: "WechatAssistant" }).scriptSetupAst
  .filter(node => node.type !== "ImportDeclaration")
  .map(node => descriptor.scriptSetup.content.slice(node.start, node.end)).join("\n");

const state = (value, overrides = {}) => ({
  state: value, commands: [{ id: "progress" }, { id: "best", label: "最优结果" }, { id: "help" }], ...overrides,
});

// Exercise the actual component handlers without contacting a backend or scanning a QR.
function assistant(overrides = {}) {
  const shown = ref(true);
  const timers = new Set();
  const requests = [];
  const axios = {
    get: async () => ({ data: { text: "预览" } }),
    post: async (path, body) => {
      requests.push([path, JSON.parse(JSON.stringify(body))]);
      return { data: state("idle") };
    },
    ...overrides,
  };
  const handlers = vm.runInNewContext(setup + `
    ({ applyStatus, status, refreshStatus, preview, example, reply, change, pair, remember,
       autoStart, pin, submitPin, schedule, command, asking, trial, question, resetTrial, ask })`, {
    computed, ref, watch, axios, AbortController,
    useDocumentVisibility: () => ref("visible"), useElementVisibility: () => shown,
    onBeforeUnmount() {},
    clearTimeout: id => timers.delete(id),
    setTimeout: cb => { timers.add(cb); return cb; },
  });
  return { ...handlers, timers, requests, shown };
}

test("WechatAssistant defaults to reconnect, respects this-session-only and resets on forget", async () => {
  const page = assistant();
  page.applyStatus(state("idle", { can_save: true }));
  await page.pair();
  page.remember.value = false;
  await page.pair();
  await page.change("forget");
  assert.equal(page.remember.value, true);
  assert.equal(page.autoStart.value, true);
  assert.deepEqual(page.requests, [
    ["/api/wechat/pair", { remember: true, auto_start: true }],
    ["/api/wechat/pair", { remember: false, auto_start: false }],
    ["/api/wechat/forget", {}],
  ]);
});

test("Local trial reuses a private thread, resets on demand and ignores late replies", async () => {
  const pending = [];
  const page = assistant({ post: (url, body, { signal }) => new Promise(resolve => {
    assert.equal(url, "/api/wechat/ask");
    pending.push({ body, signal, resolve: text => resolve({ data: { text } }) });
  }) });
  page.applyStatus(state("idle"));
  assert.equal(pending.length, 0);
  page.question.value = "  最近任务 ";
  const first = page.ask();
  await page.ask();
  assert.equal(pending.length, 1);
  assert.equal(pending[0].body.text, "最近任务");
  pending[0].resolve("1. 测试任务");
  await first;
  assert.equal(page.trial.value[0].answer, "1. 测试任务");
  page.question.value = "进度 1";
  const another = page.ask();
  assert.equal(pending[0].body.conversation, pending[1].body.conversation);
  page.resetTrial();
  assert.equal(pending[1].signal.aborted, true);
  page.question.value = "当前任务";
  const last = page.ask();
  assert.notEqual(pending[2].body.conversation, pending[0].body.conversation);
  pending[1].resolve("旧数据");
  await another;
  assert.equal(page.trial.value.length, 0);
  assert.equal(page.asking.value, true);
  page.shown.value = false;
  await nextTick();
  pending[2].resolve("已关闭");
  await last;
  assert.equal(page.trial.value.length, 0);
  assert.equal(page.asking.value, false);
});

test("WechatAssistant ignores stale status after stop and never polls while idle", async () => {
  let resolve;
  const page = assistant({ get: url => url.endsWith("status")
    ? new Promise(done => { resolve = done; }) : Promise.resolve({ data: { text: "预览" } }) });
  page.applyStatus(state("qr", { qr: "test-only" }));
  page.schedule();
  assert.equal(page.timers.size, 1);
  const late = page.refreshStatus();
  await page.change("stop");
  resolve({ data: state("qr", { qr: "stale" }) });
  await late;
  assert.equal(page.status.value.state, "idle");
  assert.equal(page.status.value.qr, null);
  assert.equal(page.timers.size, 0);
  assert.deepEqual(page.requests, [["/api/wechat/stop", {}]]);
});

test("WechatAssistant protects temporary pairing data and disables unsupported persistence", async () => {
  const page = assistant();
  page.applyStatus(state("idle", { can_save: false }));
  page.remember.value = page.autoStart.value = true;
  await page.pair();
  page.applyStatus(state("pin", { qr: "old code" }));
  assert.equal(page.status.value.qr, null);
  page.pin.value = "0019";
  await page.submitPin();
  assert.equal(page.pin.value, "");
  assert.deepEqual(page.requests, [
    ["/api/wechat/pair", { remember: false, auto_start: false }],
    ["/api/wechat/pin", { pin: "0019" }],
  ]);
  page.applyStatus(state("qr", { qr: "test-only" }));
  page.schedule();
  page.shown.value = false;
  await nextTick();
  assert.equal(page.timers.size, 0);
  assert.equal(page.status.value.qr, null);
  assert.equal(page.reply.value, "");
});

test("WechatAssistant previews numbered queries locally and ignores stale responses", async () => {
  const pending = [];
  const page = assistant({ get: (url, { params }) => new Promise(resolve => {
    assert.equal(url, "/api/wechat/preview");
    pending.push({ ...params, resolve });
  }) });
  page.applyStatus(state("idle"));
  const active = page.preview("best", 2);
  assert.equal(page.example.value, "最优结果 2");
  pending[1].resolve({ data: { text: "第 2 项" } });
  await active;
  pending[0].resolve({ data: { text: "旧进度" } });
  await nextTick();
  assert.equal(page.reply.value, "第 2 项");
  const help = page.preview("help");
  pending[2].resolve({ data: { text: "帮助" } });
  await help;
  assert.deepEqual(pending.map(item => [item.query, item.index]), [["progress", 0], ["best", 2], ["help", 0]]);
  assert.deepEqual(page.requests, []);
});

test("Desktop token covers WeChat reads and writes, retries once on 403 and stays off unrelated reads", async () => {
  const { default: axios } = await import("axios");
  const { installAuthInterceptor } = await import("../src/utils/desktopBridge.js");
  const prior = axios.defaults.adapter;
  let sessions = 0;
  const requests = [];
  axios.defaults.adapter = async config => {
    if (config.url === "/api/auth/session") return { data: { token: "test-" + ++sessions } };
    requests.push([config.url, config.headers.get("X-HPM-Token")]);
    if (requests.length === 1) throw { config, response: { status: 403 } };
    return { data: {} };
  };
  try {
    installAuthInterceptor();
    await axios.get("/api/wechat/status");
    await axios.get("/api/wechat/preview");
    await axios.post("/api/wechat/stop", {});
    await axios.get("/api/settings");
    assert.deepEqual(requests, [
      ["/api/wechat/status", "test-1"],
      ["/api/wechat/status", "test-2"],
      ["/api/wechat/preview", "test-2"],
      ["/api/wechat/stop", "test-2"],
      ["/api/settings", undefined],
    ]);
  } finally {
    axios.defaults.adapter = prior;
  }
});
