const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

async function loadRenderer() {
  const modPath = path.join(__dirname, "../src/utils/safeMarkdown.js");
  return import(pathToFileURL(modPath).href);
}

test("renderSafeMarkdown escapes raw HTML and blocks javascript: URLs", async () => {
  const { renderSafeMarkdown } = await loadRenderer();
  const html = renderSafeMarkdown(
    '<script>alert(1)</script> [click](javascript:alert(2)) and [safe](https://example.com)',
  );
  assert.ok(!html.includes("<script>"));
  assert.ok(html.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
  assert.ok(!html.includes('href="javascript:'));
  assert.ok(html.includes('href="https://example.com"'));
});

test("renderSafeMarkdown renders headings, GFM tables, lists, inline code, and fenced blocks", async () => {
  const { renderSafeMarkdown } = await loadRenderer();
  const md = [
    "### 参数对比",
    "",
    "| 参数 | 样本 #1 | 样本 #2 |",
    "| :--- | ---: | ---: |",
    "| `anode_r` | 24.5 | 26.1 |",
    "",
    "- **结论**：增大 `anode_r` 后效率提升",
    "",
    "```json",
    '{"anode_r": 26.1}',
    "```",
  ].join("\n");

  const html = renderSafeMarkdown(md);
  assert.ok(html.includes('<h3 class="md-h md-h3">参数对比</h3>'));
  assert.ok(html.includes('<div class="md-table-wrap"><table class="md-table">'));
  assert.ok(html.includes('<code class="md-inline-code">anode_r</code>'));
  assert.ok(html.includes("<strong>结论</strong>"));
  assert.ok(html.includes('class="md-code-copy"'));
});
