import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createSSRApp } from "vue";
import { compileScript, parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";

// Render the real summary and its native disclosures without a running API.
const file = new URL("../src/components/BoPlanSummary.vue", import.meta.url);
const { descriptor } = parse(readFileSync(file, "utf8"), { filename: file.pathname });
const { content } = compileScript(descriptor, { id: "plan", inlineTemplate: true, templateOptions: { ssr: true } });
const js = content.replace(/from "(vue(?:\/server-renderer)?)"/g, (_, name) => 'from "' + import.meta.resolve(name) + '"');
const { default: Summary } = await import("data:text/javascript;base64," + Buffer.from(js).toString("base64"));

async function render(status, sources = [], usable = 0) {
  const history = { status, sources, usable, feasible: 0 };
  const plan = { budget: {}, preview: { status: "ok", history } };
  const app = createSSRApp(Summary, { plan, notes: [] });
  app.component("NButton", () => null);
  return (await renderToString(app)).replace(/<!--.*?-->/g, "");
}

test("任务级原因优先于点数，重复原因只显示一次，保留各任务名称", async () => {
  const reason = "缺少工程摘要；优化变量不同";
  const html = await render("empty", [
    { task: "a", name: "种子 10", reason, points: 0 },
    { task: "b", name: "种子 11", reason, points: 0 },
    { task: "c", name: "另一个任务", points: 0 },
  ]);
  assert.match(html, /查看未复用原因/);
  assert.match(html, /种子 10.*种子 11.*<li\b[^>]*>缺少工程摘要<\/li><li\b[^>]*>优化变量不同<\/li>/);
  assert.equal(html.split("缺少工程摘要").length, 2);
  assert.equal(html.split("还没有设计点记录").length, 2);
  assert.doesNotMatch(html, /没有找到同一工程/);
});

test("部分复用按类别显示排除点和示例，保留旧接口回退，跳过完全复用的任务", async () => {
  const html = await render("ok", [
    { task: "a", name: "局部数据", points: 4, reused: 2, excluded: 2,
      exclusion_reasons: [{ cause: "variables", label: "变量超出范围", count: 2, example: "a < 3" }] },
    { task: "b", name: "完整数据", points: 2, reused: 2, excluded: 0 },
    { task: "c", name: "旧接口", points: 1, reused: 0, excluded: 1 },
  ], 4);
  assert.match(html, /共 4 点，可复用 2 点，排除 2 点/);
  assert.match(html, /变量超出范围 2 点.*示例 a &lt; 3/);
  assert.match(html, /旧接口.*没有提供逐点排除原因/);
  assert.doesNotMatch(html, /完整数据/);
});

test("空库直接解释，全部复用但未达标、关闭复用和查库失败均不显示排除入口", async () => {
  assert.match(await render("empty"), /没有找到同一工程的历史任务/);
  const all = await render("ok", [{ task: "a", points: 3, reused: 3, excluded: 0 }], 3);
  assert.match(all, /可复用 3 点，其中 0 点达标/);
  assert.doesNotMatch(all, /未复用原因/);
  for (const status of ["disabled", "unavailable", "not_checked"]) {
    assert.doesNotMatch(await render(status), /未复用原因|没有找到同一工程|可复用 0 点/);
  }
});
