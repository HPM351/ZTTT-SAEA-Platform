const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

async function load(rel) {
  return import(pathToFileURL(path.join(__dirname, "..", "src", "utils", rel)).href);
}

const strip = (html) => html.replace(/<[^>]+>/g, "\n");

// ---------- safeMarkdown：嵌套列表 ----------

test("markdown keeps a flat list as one list and nests items indented deeper", async () => {
  const { renderSafeMarkdown } = await load("safeMarkdown.js");
  const flat = renderSafeMarkdown("- 甲\n- 乙\n- 丙");
  assert.equal(flat, '<ul class="md-list md-ul"><li>甲</li><li>乙</li><li>丙</li></ul>');

  const nested = renderSafeMarkdown("小结：\n\n- 部件尺寸跟着参数变：\n   - anode_cavity_r：外半径\n   - cold_channle1：内半径\n- 另一项");
  assert.ok(nested.includes("部件尺寸跟着参数变：<ul"));
  assert.ok(nested.includes("<li>anode_cavity_r：外半径</li><li>cold_channle1：内半径</li></ul></li>"));
  assert.equal((nested.match(/<li>/g) || []).length, 4);
});

test("markdown starts a new list when a numbered item follows bullets at the same depth", async () => {
  const { renderSafeMarkdown } = await load("safeMarkdown.js");
  const html = renderSafeMarkdown("- 甲\n   - 子项\n1. 第一\n2. 第二");
  assert.ok(html.includes("<li>甲<ul"));
  assert.ok(html.includes('<ol class="md-list md-ol"><li>第一</li><li>第二</li></ol>'));
});

// ---------- 剖面图 ----------

const caption = "[过腔中心] r–z 剖面（φ=0°），列=半径 0–64 mm（每格 1.9 mm），行=z 从 280 到 -120（每格 4.1 mm）；# 非真空（金属，或在定义的真空区之外）  . 真空";
const axis = "       0     1    2    3     4     5    6    <- 半径/10 mm";
const row = (z, cells) => `z${String(z).padStart(6)} ${cells}`;

test("a character-drawn cross-section becomes a figure block with its scale; nothing around it is lost", async () => {
  const { splitDocument } = await load("llmDocument.js");
  const rows = [];
  for (let i = 0; i < 8; i++) rows.push(row(280 - i * 4, i % 2 ? "..............####..............##" : "....##########........................"));
  const text = ["### 六、剖面图", "", caption, axis, ...rows, "", "### 七、各部件的作用"].join("\n");
  const blocks = splitDocument(text);
  assert.equal(blocks.length, 3);
  assert.equal(blocks[0].type, "markdown");
  assert.ok(blocks[0].html.includes("六、剖面图"));
  assert.ok(!strip(blocks[0].html).includes("r–z 剖面"), "标题行和刻度行归到图里");
  const figure = blocks[1];
  assert.equal(figure.type, "figure");
  assert.equal(figure.label, "过腔中心");
  assert.equal(figure.phi, "0");
  assert.deepEqual([figure.r0, figure.r1, figure.dr, figure.zTop, figure.zBottom, figure.dz], [0, 64, 1.9, 280, -120, 4.1]);
  assert.equal(figure.rows.length, 8);
  assert.equal(figure.zs[0], 280);
  assert.ok(blocks[2].html.includes("七、各部件的作用"));
});

test("a few figure-like lines are left as text, no line dropped", async () => {
  const { splitDocument } = await load("llmDocument.js");
  const text = ["上一行", "z   280 ..............####..............##", "z   276 ..............................", "z   272 ....##########................", "下一行"].join("\n");
  const blocks = splitDocument(text);
  assert.equal(blocks.length, 1);
  for (const line of text.split("\n")) assert.ok(strip(blocks[0].html).includes(line), line);
});

test("a figure without the header lines still parses and the line before it is kept", async () => {
  const { splitDocument } = await load("llmDocument.js");
  const rows = [];
  for (let i = 0; i < 6; i++) rows.push(row(100 - i * 2, "......####............"));
  const blocks = splitDocument(["读法如下", ...rows].join("\n"));
  assert.equal(blocks.length, 2);
  assert.ok(strip(blocks[0].html).includes("读法如下"));
  assert.equal(blocks[1].type, "figure");
  assert.equal(blocks[1].dz, 2);
});

// ---------- 已评估的点 / 成绩单 ----------

const pointLine = (n, status, obj, metrics, ratio, mark, params) =>
  `  - #${n} [${status}] 主目标 ${obj}；${metrics}${ratio}${mark}；${params}`;

test("the evaluated-points list becomes a table: values, notes, None kept apart", async () => {
  const { splitDocument } = await load("llmDocument.js");
  const lines = [
    "## 已评估的点（全部，按评估顺序；物理参数与结果）",
    pointLine(1, "infeasible", "22.4013", "效率 22.4，效率波动 0.009187，功率 208.3，频率 2.48，频率杂模比 1", "，工作比 1.06", "", "Va 189 kV，cathode_r 7.99，anode_out_r 34，anode_in_r 16.9"),
    pointLine(2, "infeasible", "None", "效率 0.1211，功率 0.4062，频率 2.492", "，工作比 0.69（按目标频率算）", "", "Va 196 kV，cathode_r 8.03，anode_out_r 36.5，anode_in_r 19.2"),
    pointLine(14, "feasible", "43.1125", "效率 43.11，效率波动 0.0147，功率 210.4，频率 2.82", "，工作比 1.06", "（你的开局设计）", "Va 190 kV，cathode_r 7.2，anode_out_r 30，anode_in_r 15.8"),
    pointLine(22, "solve_error", "None", "", "，工作比 1.02（按目标频率算）", "", "Va 234 kV，cathode_r 7.24，anode_out_r 30，anode_in_r 17.3"),
    "",
    "当前最优可行点: #14 主目标 43.11",
  ];
  const blocks = splitDocument(lines.join("\n"));
  assert.equal(blocks.length, 3);
  const table = blocks[1];
  assert.equal(table.type, "points");
  assert.deepEqual(table.columns, ["主目标", "效率", "效率波动", "功率", "频率", "频率杂模比", "工作比", "Va", "cathode_r", "anode_out_r", "anode_in_r"]);
  assert.equal(table.rows.length, 4);
  assert.deepEqual(table.rows[0].values, { 主目标: "22.4013", 效率: "22.4", 效率波动: "0.009187", 功率: "208.3", 频率: "2.48", 频率杂模比: "1", 工作比: "1.06", Va: "189 kV", cathode_r: "7.99", anode_out_r: "34", anode_in_r: "16.9" });
  assert.deepEqual(table.rows[1].notes, ["按目标频率算"]);
  assert.deepEqual(table.rows[2].notes, ["你的开局设计"]);
  assert.equal(table.rows[2].status, "feasible");
  assert.equal(table.rows[3].values["工作比"], "1.02");
  assert.equal(table.rows[3].values["Va"], "234 kV");
  assert.ok(blocks[2].html.includes("当前最优可行点"));
});

test("a lone scorecard line or an unrelated list stays markdown", async () => {
  const { splitDocument } = await load("llmDocument.js");
  const blocks = splitDocument(
    [
      "  - #12 开局设计：预期 2.84 / 22 / — → 实测 2.764 / 39.17 / 268.8（不可行），频率差 -0.076 GHz",
      "  - 频率先用已评估点做局部差分估计，再用方向表核对。",
    ].join("\n"),
  );
  assert.equal(blocks.length, 1);
  assert.equal(blocks[0].type, "markdown");
  assert.equal((blocks[0].html.match(/<li>/g) || []).length, 2);
});

test("the scorecard becomes a table and its summary line stays text", async () => {
  const { splitDocument } = await load("llmDocument.js");
  const lines = [
    "## 你之前的提议：预期对实测（成绩单）",
    "  - #12 开局设计：预期 2.84 / 22 / — → 实测 2.764 / 39.17 / 268.8（不可行），频率差 -0.076 GHz，效率差 +17.2 点",
    "  - #14 开局设计：预期 2.83 / 22 / — → 实测 2.82 / 43.11 / 210.4（可行），频率差 -0.010 GHz，效率差 +21.1 点",
    "  - #20 名额·改进：预期 2.84 / 22 / 0.27 → 没起振",
    "   频率偏差（实测 − 预期）：2 个起振的点平均 -0.043 GHz；给出新预期时先把这个偏差修正掉。",
  ];
  const blocks = splitDocument(lines.join("\n"));
  assert.equal(blocks.length, 3);
  const table = blocks[1];
  assert.equal(table.type, "scorecard");
  assert.deepEqual(table.rows[0], { num: 12, source: "开局设计", expected: "2.84 / 22 / —", measured: "2.764 / 39.17 / 268.8", result: "不可行", notes: "频率差 -0.076 GHz；效率差 +17.2 点" });
  assert.equal(table.rows[1].result, "可行");
  assert.deepEqual([table.rows[2].result, table.rows[2].measured, table.rows[2].source], ["没起振", "", "名额·改进"]);
  assert.ok(blocks[2].html.includes("频率偏差（实测 − 预期）"));
});

// ---------- 公式 ----------

test("formulas become placeholders that keep the original writing; prose between stray $$ is left alone", async () => {
  const { splitDocument } = await load("llmDocument.js");
  const text = [
    "电子效率",
    "$$",
    "\\eta_{e0} = 1 - \\frac{1+\\sigma}{2\\,\\frac{B}{B_{0a}} - 1+\\sigma}",
    "$$",
    "阈值 $U_{H}$ 由 $\\pi$ 模决定，$$\\sigma = 0.85 - 3.83/18 = 0.64$$",
    "价格是 $5 和 $10，代码里的 `$x_1$` 不算。",
    "",
    "知识库摘录里的落单符号：",
    "$$",
    "在一定的功率输出条件下，增加 $h_a$ 可改善阳极、阴极的热状态，降低阴极支取电流密度，",
    "",
    "$$",
    "后面的正文",
  ].join("\n");
  const blocks = splitDocument(text);
  assert.equal(blocks.length, 1, "没有被误认成别的块");
  const html = blocks[0].html;
  const placeholders = [...html.matchAll(/<span class="md-math" data-display="([01])" data-tex="([^"]*)">([^<]*)<\/span>/g)];
  assert.deepEqual(
    placeholders.map((m) => [m[1], m[2]]),
    [
      ["1", "\\eta_{e0} = 1 - \\frac{1+\\sigma}{2\\,\\frac{B}{B_{0a}} - 1+\\sigma}"],
      ["0", "U_{H}"],
      ["0", "\\pi"],
      ["1", "\\sigma = 0.85 - 3.83/18 = 0.64"],
      ["0", "h_a"],
    ],
  );
  assert.ok(placeholders[1][3].includes("$U_{H}$"), "占位里留着原始写法，没加载到 KaTeX 也能读");
  assert.ok(html.includes("价格是 $5 和 $10"), "不是公式的美元符不动");
  assert.ok(html.includes("<code class=\"md-inline-code\">$x_1$</code>"), "行内代码里的不动");
  assert.ok(html.includes("落单符号"), "落单 $$ 之间的正文照旧是正文");
  assert.ok(!html.includes("\u0000"), "占位记号都换掉了");
});

test("formulas inside fenced code are not touched and the TeX is escaped in attributes", async () => {
  const { splitDocument } = await load("llmDocument.js");
  const blocks = splitDocument("```latex\n$$\\frac{a}{b}$$\n```\n\n$$a < b \\text{&} \"c\"$$");
  assert.equal(blocks.length, 1);
  const html = blocks[0].html;
  assert.ok(html.includes("<pre class=\"md-code-pre\"><code>$$\\frac{a}{b}$$</code></pre>"));
  assert.ok(html.includes("data-tex=\"a &lt; b \\text{&amp;} &quot;c&quot;\""));
  assert.ok(!/<span class="md-math"[^>]*>[^<]*<[a-z]/.test(html), "占位的文字里不出现标签");
});

test("a $$ pair around prose that merely contains a formula is left as text", async () => {
  const { splitDocument } = await load("llmDocument.js");
  const text = [
    "$$",
    "\\rho_s = ",
    "---",
    "[磁控管设计手册] | $P_{0M}$（千瓦） | $\\lambda$（厘米） |",
    "| --- | --- | --- |",
    "| 300～700 | 20～30 | 3～3.2 |",
    "$$",
  ].join("\n");
  const blocks = splitDocument(text);
  assert.equal(blocks.length, 1);
  const html = blocks[0].html;
  assert.ok(html.includes("$$"), "落单的一对 $$ 原样留着");
  assert.ok(html.includes("<table"), "夹在里面的表格照旧是表格");
  assert.deepEqual(
    [...html.matchAll(/data-tex="([^"]*)"/g)].map((m) => m[1]),
    ["P_{0M}", "\\lambda"],
    "只有行内公式被认出来",
  );
});

// ---------- JSON 回复 ----------

test("a fenced JSON reply with candidates becomes cards; roles and yes/no words are translated", async () => {
  const { parseJsonReply } = await load("llmDocument.js");
  const model = parseJsonReply([
    "```json",
    JSON.stringify({
      diagnosis: "所有稳定起振的好点挤在频率带下边缘。",
      candidates: [
        { role: "improve", params: { Va: 212000, cathode_r: 7.45 }, expected_freq: 2.87, expected_eff: 41, oscillate: "yes", feasible: "likely", confidence: "medium", working_ratio: 1.05, reason: "锚在当前最优可行点 #14。" },
        { role: "jump", params: { Va: 250000 }, reason: "换个片区。" },
      ],
    }),
    "```",
  ].join("\n"));
  assert.deepEqual(model.notes, [{ label: "诊断", text: "所有稳定起振的好点挤在频率带下边缘。" }]);
  assert.equal(model.items[0].title, "改进");
  assert.deepEqual(model.items[0].params, [["Va", 212000], ["cathode_r", 7.45]]);
  assert.deepEqual(model.items[0].facts.map((f) => [f.label, f.value]), [
    ["预期频率 (GHz)", "2.87"], ["预期效率 (%)", "41"], ["工作比", "1.05"], ["预期起振", "是"], ["预期可行", "多半会"], ["把握", "中"],
  ]);
  assert.equal(model.items[1].title, "换片区");
});

test("JSON replies that are not a list of entries, or not JSON, give null", async () => {
  const { parseJsonReply } = await load("llmDocument.js");
  assert.equal(parseJsonReply("不是 JSON"), null);
  assert.equal(parseJsonReply('{"summary": "优化成功", "mechanism": "……"}'), null);
  assert.equal(parseJsonReply("[1, 2, 3]"), null);
  const statement = "同步窗内输出功率对阳极电压单峰：450kV≈1.58GW、499kV≈2.19GW、509kV≈1.76GW；当前 Va=450kV 处于峰左侧。";
  const laws = parseJsonReply(JSON.stringify({
    bindings: [{ law_id: "L005", confidence: "high", mapping: { Va: "Va", Bz: null }, adapted_statement: statement }],
    pairs: [{ vars: ["Va", "cathode_r"], reason: "补偿对" }],
  }));
  // 有几列时排第一列“规律”，不是带 reason 的“变量对”
  assert.deepEqual([laws.items[0].title, laws.items[0].facts[0].value, laws.items[0].rest], ["L005", "高", [{ label: "mapping", value: "Va=Va" }]]);
  assert.deepEqual(laws.items[0].texts, [{ label: "adapted_statement", value: statement }]);
});

test("buildDocument only reads JSON for the reply part", async () => {
  const { buildDocument } = await load("llmDocument.js");
  const json = '{"designs": [{"params": {"Va": 1}, "reason": "甲", "expected_freq": 2.8}]}';
  assert.equal(buildDocument(json, { structured: true }).json.items.length, 1);
  assert.equal(buildDocument(json).json, null);
  assert.deepEqual(buildDocument("", { structured: true }).blocks, []);
});

// ---------- 复盘的核对结论 ----------

test("factsCheck labels each mismatch and drops the ones without text", async () => {
  const { factsCheck } = await load("llmDocument.js");
  const notes = factsCheck({
    facts_check: [
      { kind: "verdict", text: "第 2 点被说成达标，实测是未达标。" },
      { kind: "mechanism", text: "提到了「模式竞争」，但这次运行没有带外峰值幅度比或峰值判定。" },
      { kind: "什么都没见过", text: "照实列出。" },
      { kind: "number", text: "   " },
      "旧记录里只存了一串文字。",
    ],
  });
  assert.deepEqual(notes.map((note) => note.label), ["判定", "机理证据", "核对", "核对"]);
  assert.equal(notes[0].kind, "verdict");
  assert.equal(notes[3].text, "旧记录里只存了一串文字。");
  assert.deepEqual(factsCheck(null), []);
  assert.deepEqual(factsCheck({}), []);
  assert.deepEqual(factsCheck({ facts_check: "不是列表" }), []);
});

// ---------- 复盘的工具轨迹 ----------

test("toolTrace pairs each call with its result in order and leaves the final report out", async () => {
  const { toolTrace } = await load("llmDocument.js");
  const steps = toolTrace({
    messages: [
      { type: "human", content: "优化任务已完成。" },
      { type: "ai", content: "我先并行查询。", tool_calls: [
        { name: "get_task_state", args: { query: "查任务状态" } },
        { name: "query_knowledge_base", args: { query: "Hartree 方程" } },
      ] },
      { type: "tool", content: "任务状态…" },
      { type: "tool", content: "[磁控管设计手册] $$U_t = \\frac{…}$$" },
      { type: "ai", content: "# 复盘报告\n\n正文", tool_calls: null },
    ],
  });
  assert.deepEqual(steps.map((s) => s.kind), ["said", "tool", "tool"]);
  assert.deepEqual(steps[1], { kind: "tool", label: "查任务状态", query: "查任务状态", args: { query: "查任务状态" }, result: "任务状态…" });
  assert.equal(steps[2].label, "查知识库");
  assert.equal(steps[2].result.includes("Hartree"), false);
  assert.ok(steps[2].result.includes("\\frac"));
  assert.deepEqual(toolTrace(null), []);
  assert.deepEqual(toolTrace({ messages: [{ type: "tool", content: "没有对应调用" }] }), [{ kind: "tool", label: "工具", query: "", args: {}, result: "没有对应调用" }]);
});
