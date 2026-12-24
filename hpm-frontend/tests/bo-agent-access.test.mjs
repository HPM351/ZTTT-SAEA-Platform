import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createSSRApp, nextTick } from "vue";
import { compileScript, parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";

const file = new URL("../src/components/BoAgentAccess.vue", import.meta.url);
const { descriptor } = parse(readFileSync(file, "utf8"), { filename: file.pathname });
const { content } = compileScript(descriptor, { id: "access", inlineTemplate: true });
const js = content.replace(/from ['"]vue['"]/g, 'from "' + import.meta.resolve("vue") + '"')
  .replace("import axios from 'axios';", "export const axios = {};")
  .replace("import { useMessage } from 'naive-ui';", "const useMessage = () => ({});");
const { default: Access, axios } = await import("data:text/javascript;base64," + Buffer.from(js).toString("base64"));

function fixture() {
  const requests = [];
  axios.post = async (path, body) => {
    requests.push([path, body]);
    return { data: { workspace: true, tools: 14, history: body.history, directory: "agent-kit" } };
  };
  const render = Access.setup({});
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
  return { view, requests };
}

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
