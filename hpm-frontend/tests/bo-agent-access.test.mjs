import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createSSRApp, nextTick, reactive } from "vue";
import { compileScript, parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";

const file = new URL("../src/components/BoAgentAccess.vue", import.meta.url);
const { descriptor } = parse(readFileSync(file, "utf8"), { filename: file.pathname });
const { content } = compileScript(descriptor, { id: "access", inlineTemplate: true });
const js = content.replace(/from ['"]vue['"]/g, 'from "' + import.meta.resolve("vue") + '"')
  .replace("import axios from 'axios';", "export const axios = {}, navigator = {};")
  .replace("import { useMessage } from 'naive-ui';", "const useMessage = () => ({ success() {} });");
const { default: Access, axios, navigator } = await import("data:text/javascript;base64," + Buffer.from(js).toString("base64"));
const installButton = "生成并复制 Agent 接入提示词";
const importOption = "允许经逐次确认后导入 CST 数据集";
const installPrompt = "接入 hpm-bo-draft\n请读取本机目录 D:/安装 目录/kit，并核对 MCP 和 Skill。";

function fixture() {
  const requests = [], copied = [];
  navigator.clipboard = { async writeText(text) { copied.push(text); } };
  axios.post = async (path, body) => {
    requests.push([path, body]);
    const data = { workspace: true, tools: 14, history: body.history, dataset_import_enabled: !!body.allow_dataset_import };
    if (path.endsWith("/generate")) {
      data.directory = "agent-kit";
      data.install_prompt = installPrompt + (body.history ? "已授权历史" : "不读取历史");
      if (body.allow_dataset_import) data.install_prompt += "允许申请导入";
    }
    return { data };
  };
  const props = reactive({ databasePath: "a.db", dataDir: "data", workspaceRevision: 0 });
  const render = Access.setup(props);
  async function view() {
    const app = createSSRApp({ render: () => render({}, []) });
    const controls = {};
    for (const name of ["n-checkbox", "n-button", "n-tag", "n-alert"]) {
      app.component(name, (attrs, { slots }) => {
        const nodes = slots.default();
        controls[nodes[0].children] = attrs;
        return nodes;
      });
    }
    const html = await renderToString(app);
    return { html, controls, history: controls["允许只读查询同工程的历史记录"] };
  }
  return { view, requests, copied, props };
}

test("一键准备本机接入并复制后端提示词，试用指令与接入分开", async () => {
  const { view, requests, copied } = fixture();
  const click = async (label) => (await view()).controls[label].onClick();
  await click(installButton);
  assert.deepEqual(requests, [["/api/settings/bo-agent/generate", { history: true }]]);
  assert.deepEqual(copied, [installPrompt + "已授权历史"]);
  assert.match((await view()).html, /接入提示词已复制/);
  await click(installButton);
  assert.equal(requests.length, 1, "重复复制不应创建多份接入配置");
  await click("复制试用指令");
  assert.match(copied.at(-1), /inspect_project/);
  assert.match(copied.at(-1), /preview_cst_dataset/);
  assert.match(copied.at(-1), /由我在本机弹窗中确认/);
  assert.doesNotMatch(copied.at(-1), /安装 目录/);
});

test("工作区切换使已生成和仍在请求的提示词都失效", async () => {
  const { view, props, requests, copied } = fixture();
  const click = async () => (await view()).controls[installButton].onClick();
  await click();
  props.databasePath = "b.db";
  assert.doesNotMatch((await view()).html, /agent-kit|接入提示词已复制/);
  await click();
  assert.equal(requests.length, 2);
  props.workspaceRevision++;
  let release;
  axios.post = () => new Promise(resolve => { release = resolve; });
  const pending = (await view()).controls[installButton].onClick();
  props.databasePath = "c.db";
  release({ data: { install_prompt: "stale" } });
  await pending;
  assert.equal(copied.length, 2);
  assert.doesNotMatch((await view()).html, /agent-kit|接入提示词已复制/);
});

test("申请导入要单独勾选，关闭历史后清除权限和缓存的提示词", async () => {
  const { view, requests, copied } = fixture();
  const initial = await view();
  assert.equal(initial.controls[importOption].checked, false);
  await initial.controls[installButton].onClick();
  initial.controls[importOption]["onUpdate:checked"](true);
  await nextTick();
  const enabled = await view();
  assert.doesNotMatch(enabled.html, /agent-kit|接入提示词已复制/);
  await enabled.controls["测试连接"].onClick();
  await enabled.controls[installButton].onClick();
  for (const [, body] of requests.slice(-2)) {
    assert.deepEqual(body, { history: true, allow_dataset_import: true });
  }
  assert.match(copied.at(-1), /允许申请导入/);
  assert.match((await view()).html, /导入需逐次确认/);
  enabled.history["onUpdate:checked"](false);
  await nextTick();
  const disabled = await view();
  assert.equal(disabled.controls[importOption].disabled, true);
  assert.equal(disabled.controls[importOption].checked, false);
  assert.doesNotMatch(disabled.html, /agent-kit|接入提示词已复制/);
  disabled.history["onUpdate:checked"](true);
  await nextTick();
  await (await view()).controls[installButton].onClick();
  assert.deepEqual(requests.at(-1)[1], { history: true });
  assert.doesNotMatch(copied.at(-1), /允许申请导入/);
});

test("返回的导入权限和所选权限不一致时禁止复制接入包", async () => {
  const { view, copied } = fixture();
  axios.post = async () => ({ data: { dataset_import_enabled: true, install_prompt: "不要复制" } });
  await (await view()).controls[installButton].onClick();
  const failed = await view();
  assert.match(failed.html, /数据集导入权限与所选设置不一致/);
  assert.deepEqual(copied, []);
  assert.equal(failed.controls["复制 Codex 配置"], undefined);
});

test("剪贴板受限时展示完整文本，撤销历史授权后重新生成", async () => {
  const { view, requests, copied } = fixture();
  navigator.clipboard = undefined;
  await (await view()).controls[installButton].onClick();
  const denied = await view();
  assert.ok(denied.html.includes(installPrompt + "已授权历史"));
  assert.match(denied.html, /textarea[^>]*readonly/);
  assert.doesNotMatch(denied.html, /提示词已复制/);
  denied.history["onUpdate:checked"](false);
  await nextTick();
  const changed = await view();
  assert.doesNotMatch(changed.html, /已授权历史|安装 目录|agent-kit/);
  navigator.clipboard = { async writeText(text) { copied.push(text); } };
  await changed.controls[installButton].onClick();
  assert.deepEqual(copied, [installPrompt + "不读取历史"]);
  assert.deepEqual(requests.at(-1), ["/api/settings/bo-agent/generate", { history: false }]);
});

test("连接失败或后端未提供接入提示词时不写入剪贴板，仍允许手动配置", async () => {
  const { view, copied } = fixture();
  axios.post = async () => { throw new Error("连接失败"); };
  await (await view()).controls[installButton].onClick();
  assert.match((await view()).html, /连接失败/);
  axios.post = async () => ({ data: { tools: 12, directory: "agent-kit" } });
  await (await view()).controls[installButton].onClick();
  const fallback = await view();
  assert.match(fallback.html, /未生成接入提示词/);
  assert.ok(fallback.controls["复制 ZCode / MCP JSON"]);
  assert.deepEqual(copied, []);
});

test("MCP 连接检测和接入配置生成无需指定工程或参考文件", async () => {
  const { view, requests } = fixture();
  const initial = await view();
  assert.equal(initial.history.checked, true);
  assert.doesNotMatch(initial.html, /选择工程|选择 JSON|历史快照/);
  for (const label of ["测试连接", "生成接入配置"]) {
    const button = (await view()).controls[label];
    assert.equal(button.disabled, false);
    await button.onClick();
  }
  assert.deepEqual(requests, [
    ["/api/settings/bo-agent/probe", { history: true }],
    ["/api/settings/bo-agent/generate", { history: true }],
  ]);
  const result = await view();
  assert.match(result.html, /14 个工具/);
  assert.doesNotMatch(result.html, /个参数|条结果路径|同路径任务/);
  for (const label of ["复制 Codex 配置", "复制 ZCode / MCP JSON", "复制试用指令", "导出 Skill"]) {
    assert.ok(result.controls[label]);
  }
});

test("关闭历史查询后不再提供旧配置，重新生成时明确禁用历史", async () => {
  const { view, requests } = fixture();
  await (await view()).controls["生成接入配置"].onClick();
  (await view()).history["onUpdate:checked"](false);
  await nextTick();
  const changed = await view();
  assert.doesNotMatch(changed.html, /agent-kit|复制 Codex|复制 ZCode/);
  await changed.controls["生成接入配置"].onClick();
  assert.deepEqual(requests.at(-1), ["/api/settings/bo-agent/generate", { history: false }]);
  assert.match((await view()).html, /历史查询已关闭/);
});
