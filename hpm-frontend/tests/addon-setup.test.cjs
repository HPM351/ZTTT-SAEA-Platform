const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");
const { pathToFileURL } = require("node:url");

const load = () => import(pathToFileURL(path.join(__dirname, "..", "src", "utils", "addonSetup.js")).href);

// The first-launch page for the optional components (PyTorch / local knowledge base, 12-13):
// the checkbox coupling, the progress and the speed shown while downloading.

test("ticking the knowledge base ticks PyTorch too, and clearing PyTorch clears it", async () => {
  const { toggleAddon, chosenAddons } = await load();
  assert.deepEqual(chosenAddons(toggleAddon({}, "embedding", true)), ["pytorch", "embedding"]);
  assert.deepEqual(chosenAddons(toggleAddon({ pytorch: true, embedding: true }, "pytorch", false)), []);
  assert.deepEqual(chosenAddons(toggleAddon({ pytorch: false, embedding: false }, "pytorch", true)), ["pytorch"]);
  assert.deepEqual(chosenAddons(toggleAddon({ pytorch: true }, "embedding", false)), ["pytorch"]);
  assert.deepEqual(chosenAddons(toggleAddon({ pytorch: true, embedding: true }, "embedding", false)), ["pytorch"]);
});

test("the original selection object is never modified", async () => {
  const { toggleAddon } = await load();
  const before = Object.freeze({ pytorch: false });
  const after = toggleAddon(before, "embedding", true);
  assert.deepEqual(after, { pytorch: true, embedding: true });
  assert.deepEqual(before, { pytorch: false });
});

test("retry covers only the components that did not finish", async () => {
  const { remainingAddons } = await load();
  assert.deepEqual(remainingAddons({ requested: ["pytorch", "embedding"], finished: ["pytorch"] }), ["embedding"]);
  assert.deepEqual(remainingAddons({ requested: ["pytorch"], finished: [] }), ["pytorch"]);
  assert.deepEqual(remainingAddons(null), []);
});

test("progress is a whole percent and stays inside 0 to 100", async () => {
  const { jobPercent } = await load();
  assert.equal(jobPercent({ item_done: 0, item_total: 0 }), 0, "the size is unknown before the download starts");
  assert.equal(jobPercent({ item_done: 55, item_total: 110 }), 50);
  assert.equal(jobPercent({ item_done: 333, item_total: 1000 }), 33);
  assert.equal(jobPercent({ item_done: 500, item_total: 400 }), 100);
  assert.equal(jobPercent({ item_done: -5, item_total: 400 }), 0);
});

test("speed and remaining time come from the change between two polls", async () => {
  const { createSpeedTracker } = await load();
  const tracker = createSpeedTracker();
  assert.deepEqual(tracker.push({ addon: "pytorch", detail: "torch", item_done: 0, item_total: 1000 }, 0), { bps: null, eta: null });
  assert.deepEqual(tracker.push({ addon: "pytorch", detail: "torch", item_done: 300, item_total: 1000 }, 1000), { bps: 300, eta: 700 / 300 });
  // 下一秒又下了 100 字节：和上一次的 300 取加权
  const second = tracker.push({ addon: "pytorch", detail: "torch", item_done: 400, item_total: 1000 }, 2000);
  assert.equal(second.bps, 300 * 0.6 + 100 * 0.4);
  assert.equal(second.eta, 600 / second.bps);
});

test("switching to another file or a shrinking count starts the measurement over", async () => {
  const { createSpeedTracker } = await load();
  const tracker = createSpeedTracker();
  tracker.push({ addon: "pytorch", detail: "torch", item_done: 300, item_total: 1000 }, 0);
  assert.deepEqual(tracker.push({ addon: "pytorch", detail: "sympy", item_done: 300, item_total: 500 }, 1000), { bps: null, eta: null });
  tracker.push({ addon: "pytorch", detail: "sympy", item_done: 450, item_total: 500 }, 2000);
  assert.deepEqual(tracker.push({ addon: "pytorch", detail: "sympy", item_done: 10, item_total: 500 }, 3000), { bps: null, eta: null });
  tracker.push({ addon: "pytorch", detail: "sympy", item_done: 100, item_total: 500 }, 3500);
  tracker.reset();
  assert.deepEqual(tracker.push({ addon: "pytorch", detail: "sympy", item_done: 200, item_total: 500 }, 4000), { bps: null, eta: null });
});

test("the remaining time is left out when the size or the speed is unknown", async () => {
  const { createSpeedTracker } = await load();
  const tracker = createSpeedTracker();
  tracker.push({ addon: "embedding", detail: "config.json", item_done: 0, item_total: 0 }, 0);
  assert.deepEqual(tracker.push({ addon: "embedding", detail: "config.json", item_done: 300, item_total: 0 }, 1000), { bps: 300, eta: null });
  tracker.reset();
  tracker.push({ addon: "embedding", detail: "config.json", item_done: 300, item_total: 300 }, 0);
  assert.deepEqual(tracker.push({ addon: "embedding", detail: "config.json", item_done: 300, item_total: 300 }, 1000), { bps: 0, eta: null });
});

test("sizes, speeds and durations are written the way the page shows them", async () => {
  const { formatBytes, formatSpeed, formatDuration } = await load();
  assert.equal(formatBytes(110.9 * 1024 * 1024), "110.9 MB");
  assert.equal(formatBytes(1191586416), "1.11 GB");
  assert.equal(formatBytes(null), "0.0 MB");
  assert.equal(formatSpeed(3.2 * 1024 * 1024), "3.2 MB/s");
  assert.equal(formatSpeed(0), "");
  assert.equal(formatSpeed(Number.NaN), "");
  assert.equal(formatDuration(45.4), "45 秒");
  assert.equal(formatDuration(0.2), "1 秒");
  assert.equal(formatDuration(125), "2 分 5 秒");
  assert.equal(formatDuration(3725), "1 小时 2 分");
  assert.equal(formatDuration(null), "");
});

test("each component's row says what is happening to it", async () => {
  const { stepState, stepText } = await load();
  const running = { running: true, stage: "downloading", addon: "pytorch", requested: ["pytorch", "embedding"], finished: [] };
  assert.equal(stepText(running, "pytorch"), "正在下载");
  assert.equal(stepText(running, "embedding"), "等待中");
  assert.equal(stepText({ ...running, stage: "resolving" }, "pytorch"), "正在查需要哪些包");
  assert.equal(stepText({ ...running, stage: "installing" }, "pytorch"), "正在安装");
  const second = { ...running, addon: "embedding", finished: ["pytorch"] };
  assert.equal(stepText(second, "pytorch"), "已装好");
  assert.equal(stepText(second, "embedding"), "正在下载");
  const failed = { running: false, stage: "error", addon: "embedding", requested: ["pytorch", "embedding"], finished: ["pytorch"] };
  assert.equal(stepText(failed, "pytorch"), "已装好");
  assert.equal(stepText(failed, "embedding"), "没装成");
  assert.equal(stepText({ ...failed, stage: "cancelled" }, "embedding"), "已暂停");
  const done = { running: false, stage: "done", addon: "embedding", requested: ["pytorch", "embedding"], finished: ["pytorch", "embedding"] };
  assert.deepEqual(["pytorch", "embedding"].map(name => stepText(done, name)), ["已装好", "已装好"]);
  assert.equal(stepText({ running: false, stage: "idle", requested: [] }, "pytorch"), "等待中");
});
