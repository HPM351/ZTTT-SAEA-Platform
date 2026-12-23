const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { parse, compileScript } = require("vue/compiler-sfc");
const { ref, shallowRef, computed, watch } = require("vue");

function compile(file) {
  const filename = path.join(__dirname, "../src", file + ".vue");
  const { descriptor } = parse(fs.readFileSync(filename, "utf8"), { filename });
  return { script: compileScript(descriptor, { id: file }), source: descriptor.scriptSetup.content };
}

// Exercise the modal's actual request lifecycle with local responses and no running backend.
function modal(name, props, post) {
  const { script } = compile("components/" + name);
  const events = [];
  const source = script.content.replace(/^import .*$/gm, "").replace("export default", "");
  const component = vm.runInNewContext("(" + source + ")", {
    ref, shallowRef, computed, watch, AbortController, axios: { post },
    onBeforeUnmount() {}, onMounted() {}, useRouter() {},
    useMessage: () => ({ warning() {}, error: assert.fail }),
  });
  const setup = component.setup({ ...props, errorText: (err, msg) => err.response?.data?.detail || msg }, {
    expose() {}, emit: (...args) => events.push(args),
  });
  return { ...setup, events };
}

function configForBo() {
  return {
    cstPath: "F:/tube.cst", projectRevision: "r1", env: { stableTime: 0 },
    paramsList: [{ name: "x", opt: true }], targetsList: [{ path: "Power", mode: "maximize" }],
    algo: { type: "BO", bo: { reuse: { enabled: true, verify: 3 } } },
  };
}
const preview = { status: "success", name: "tube", accepted: 1, fingerprint: "a".repeat(64),
  rows: [{ run_id: 0, params: { x: 1 }, metrics: { Power: 3.5 }, feasible: false }] };

function importer(post) {
  const config = configForBo();
  return modal("CstDatasetImport", { config, buildPayload: () => structuredClone(config) }, post);
}

test("CST 导入要求有效起点。允许 0 和未达约束的有效读数，仅确认时提交预览指纹", async () => {
  const calls = [];
  const box = importer(async (url, body) => {
    calls.push({ url, body });
    return { data: url.endsWith("/preview") ? preview : { status: "success", task_id: "cst_1" } };
  });
  for (const value of [null, -1, "", undefined, Infinity]) {
    box.props.config.env.stableTime = value;
    await box.open();
    assert.deepEqual(box.events.at(-1), ["configure", "targets"]);
  }
  assert.equal(calls.length, 0);
  box.props.config.env.stableTime = 0;
  await box.open();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/cst_datasets/preview");
  box.name.value = "   ";
  assert.equal(box.canSave.value, false);
  box.name.value = " 实验一 ";
  await Promise.all([box.save(), box.save()]);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].url, "/api/cst_datasets/import");
  assert.deepEqual(structuredClone(calls[1].body), {
    config: calls[0].body.config, name: "实验一", fingerprint: preview.fingerprint,
  });
  assert.equal(box.datasetId.value, "cst_1");
  assert.equal(box.canSave.value, false);
  assert.deepEqual(box.events.at(-1), ["imported"]);
});

test("预览期间换工程、空数据集、重复导入及过期指纹不会写入或误报成功", async () => {
  for (const extra of [{ existing_id: "cst_existing" }, { accepted: 0 }, { fingerprint: null }]) {
    let n = 0;
    const box = importer(async () => { n++; return { data: { ...preview, ...extra } }; });
    await box.open();
    await box.save();
    assert.equal(n, 1);
    assert.equal(box.canSave.value, false);
  }
  const box = importer(async () => ({ data: preview }));
  await box.open();
  box.props.config.cstPath = "F:/changed.cst";
  await box.save();
  assert.match(box.error.value, /重新预览/);
  assert.equal(box.canSave.value, false);
  const changed = importer(async url => {
    if (url.endsWith("/preview")) return { data: preview };
    throw { response: { data: { detail: "工程内容已变化" } } };
  });
  await changed.open();
  await changed.save();
  assert.equal(changed.error.value, "工程内容已变化");
  assert.equal(changed.events.length, 0);
});

test("关闭结果树后到达的响应不会覆盖新工程的结果路径", async () => {
  const pending = [];
  const picker = modal("CstResultPicker", { path: "A.cst" }, (url, body) => {
    assert.equal(url, "/api/cst_datasets/paths");
    return new Promise(resolve => pending.push({ path: body.cstPath, resolve }));
  });
  const first = picker.browse();
  picker.close();
  picker.props.path = "B.cst";
  const second = picker.browse();
  pending[1].resolve({ data: { status: "success", paths: ["Power", "Current"] } });
  await second;
  pending[0].resolve({ data: { status: "success", paths: ["Old"] } });
  await first;
  picker.filter.value = "pow";
  assert.deepEqual(picker.matches.value, ["Power"]);
  picker.select("Power");
  assert.deepEqual(picker.events, [["select", "Power"]]);
});

const { script, source } = compile("views/CstOpt");
function handlers(list, globals) {
  const env = vm.createContext({ API_BASE: "/api", ...globals });
  const nodes = script.scriptSetupAst.flatMap(node => node.declarations || []);
  for (const name of list) {
    const init = nodes.find(node => node.id.name === name).init;
    env[name] = vm.runInContext("(" + source.slice(init.start, init.end) + ")", env);
  }
  return env;
}

test("普通 BO 默认复用导入数据，关闭时只发禁用标记，其他优化器不带复用设置", () => {
  const config = configForBo();
  const page = handlers(["buildConfigPayload"], { config, isColdBo: ref(false) });
  assert.equal(page.buildConfigPayload().algo.bo.reuse, undefined);
  config.algo.bo.reuse.enabled = false;
  assert.deepEqual(structuredClone(page.buildConfigPayload().algo.bo.reuse), { enabled: false, verify: 0 });
  config.algo.type = "PSO";
  assert.equal(page.buildConfigPayload().algo.bo.reuse, undefined);
});

test("从数据库带回 BO 配置须验证原工程路径和摘要，绝不自动启动求解", async () => {
  const config = configForBo();
  const source = { id: "cst_x", cst_path: config.cstPath, config_json: { ...config, cstDataset: { count: 1 } } };
  let loaded = 0;
  const ctx = handlers(["projectPathKey", "loadDatasetConfig"], {
    config, configRequest: 0, isPageUnmounting: false, isRunning: ref(false), projectLoading: ref(false),
    message: { warning() {}, success() {}, error: assert.fail },
    applyProjectConfig() { loaded++; }, sortVariables() {}, fetchModelPreview() {},
    axios: { post: async url => { assert.equal(url, "/api/load_config"); return { data: { projectRevision: "r2" } }; } },
  });
  await ctx.loadDatasetConfig("cst_x", [source]);
  assert.equal(loaded, 0);
  source.config_json.projectRevision = "r2";
  source.cst_path = "F:/other.cst";
  await ctx.loadDatasetConfig("cst_x", [source]);
  assert.equal(loaded, 0);
  source.cst_path = config.cstPath;
  config.algo.bo.reuse.enabled = false;
  await ctx.loadDatasetConfig("cst_x", [source]);
  assert.equal(loaded, 1);
  assert.equal(config.algo.bo.reuse.enabled, true);
  assert.equal(ctx.projectLoading.value, false);
});
