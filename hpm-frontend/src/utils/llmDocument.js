/**
 * 大模型调用记录的正文（回复、推理过程、提示词、复盘查到的资料）里混着几种不是 markdown 的东西：
 * 字符画拼的剖面图、一行一个点的“已评估的点”、LaTeX 公式。这里先把它们认出来切成块，
 * 其余的交给 safeMarkdown。只做文字处理、不碰 DOM；认不出来的原样当 markdown。
 */
import { escapeHtml, renderSafeMarkdown } from "./safeMarkdown.js";

// 剖面图的一行：z <高度> <每格一个字符，# 非真空、. 真空>（engine/tube_describe.py 的 map）
const FIGURE_ROW_RE = /^z\s+(-?\d+)\s+([.#]{6,})\s*$/;
const FIGURE_AXIS_RE = /<-\s*半径/;
const FIGURE_CAPTION_RE = /^\[.*\].*剖面/;
const FIGURE_MIN_ROWS = 6;
// 名额提示词“已评估的点”的一行：- #12 [feasible] 主目标 43.11；效率 43.11，…；Va 190 kV，…
const POINT_ITEM_RE = /^\s*-\s+#(\d+)\s+\[([^\]\n]*)\]\s+(.*)$/;
const POINT_MIN_ROWS = 3;
// 成绩单的一行：- #12 开局设计：预期 2.84 / 22 / — → 实测 2.764 / 39.17 / 268.8（不可行），频率差 -0.076 GHz，…
const SCORE_ITEM_RE = /^\s*-\s+#(\d+)\s+(\S+?)：预期\s+(.*?)\s*→\s*(.*)$/;
const SCORE_MIN_ROWS = 2;

function runEnd(lines, start, regex) {
  let i = start;
  while (i < lines.length && regex.test(lines[i])) i++;
  return i;
}

function parseCaption(line) {
  const caption = String(line ?? "");
  const label = caption.match(/^\[(.+?)\]/);
  const phi = caption.match(/φ\s*=\s*([\d.]+)\s*°/);
  const radius = caption.match(
    /列\s*=\s*半径\s*(-?[\d.]+)\s*[–—-]\s*(-?[\d.]+)\s*mm（每格\s*(-?[\d.]+)\s*mm）/,
  );
  const depth = caption.match(
    /行\s*=\s*z\s*从\s*(-?[\d.]+)\s*到\s*(-?[\d.]+)\s*（每格\s*(-?[\d.]+)\s*mm）/,
  );
  return {
    label: label ? label[1] : "",
    phi: phi ? phi[1] : "",
    r0: radius ? Number(radius[1]) : 0,
    r1: radius ? Number(radius[2]) : null,
    dr: radius ? Number(radius[3]) : null,
    zTop: depth ? Number(depth[1]) : null,
    zBottom: depth ? Number(depth[2]) : null,
    dz: depth ? Number(depth[3]) : null,
  };
}

function parseFigure(lines, start, caption) {
  const zs = [];
  const rows = [];
  let i = start;
  for (; i < lines.length; i++) {
    const match = lines[i].match(FIGURE_ROW_RE);
    if (!match) break;
    zs.push(Number(match[1]));
    rows.push(match[2]);
  }
  const figure = parseCaption(caption);
  const cols = Math.max(...rows.map((row) => row.length));
  // 标题行没写或写不全的，用图自己的行列补上
  if (figure.dz == null && zs.length > 1) figure.dz = Math.abs(zs[0] - zs[1]);
  if (figure.dr == null) figure.dr = figure.r1 != null ? figure.r1 / cols : 1;
  if (figure.zTop == null) figure.zTop = zs[0];
  if (figure.zBottom == null) figure.zBottom = zs[zs.length - 1];
  return { type: "figure", ...figure, zs, rows, end: i };
}

// 一行拆成“名字 值”；值后面括号里的（你的开局设计）（按目标频率算）是备注
function parsePointRow(line) {
  const match = line.match(POINT_ITEM_RE);
  const values = {};
  const notes = [];
  let pairs = 0;
  for (const piece of match[3].split(/[；，]/)) {
    const text = piece.trim();
    if (!text) continue;
    const kv = text.match(/^(\S+)\s+(.*)$/);
    if (!kv) {
      notes.push(text);
      continue;
    }
    for (const note of kv[2].matchAll(/（([^（）]*)）/g)) notes.push(note[1]);
    values[kv[1]] = kv[2].replace(/（[^（）]*）/g, "").trim() || kv[2];
    pairs++;
  }
  return { num: Number(match[1]), status: match[2].trim(), values, notes, pairs };
}

function parseScoreRow(line) {
  const match = line.match(SCORE_ITEM_RE);
  const rest = match[4].trim();
  let measured = rest;
  let result = "";
  let notes = "";
  if (/^实测/.test(rest)) {
    const parts = rest.replace(/^实测\s*/, "").split("，");
    const tag = parts[0].match(/（(可行|不可行)）/);
    if (tag) {
      result = tag[1];
      parts[0] = parts[0].replace(tag[0], "");
    }
    measured = parts[0].trim();
    notes = parts.slice(1).map((part) => part.trim()).filter(Boolean).join("；");
  } else if (/^没起振/.test(rest)) {
    result = "没起振";
    measured = "";
    notes = rest.replace(/^没起振/, "").trim();
  }
  return { num: Number(match[1]), source: match[2], expected: match[3].trim(), measured, result, notes };
}

// ====== 公式 ======
// 公式先换成占位记号，markdown 排完再换回 <span class="md-math">（里面是原始写法），页面上由 safeMath 换成 KaTeX 排好的。
// 只认“像公式”的：知识库摘录里常有落单的 $$，一对就会把中间一大段正文夹走
const MATH_TOKEN = "\u0000MATH";

function looksLikeMath(tex, display) {
  if (!tex || tex.length > 400) return false;
  if (/\\[a-zA-Z]+/.test(tex)) {
    // 带命令的：中间不能夹空行、表格行、分隔线（落单的 $$ 会把一段带公式的正文夹走）
    return !/\n\s*\n/.test(tex) && !/^\s*\|.*\|\s*$/m.test(tex) && !/^\s*-{3,}\s*$/m.test(tex);
  }
  // 不带命令的：只认单行、短、没有中文的算式（$$\sigma = 0.85 - 3.83/18 = 0.64$$），或者单独一个变量名（$I$、$h_a$）。
  // 带数字的不算，免得把“$5 和 $10”这种金额当成公式
  return (
    !tex.includes("\n") &&
    tex.length <= 80 &&
    /[=^_]/.test(tex) &&
    !/[\u4e00-\u9fff，。；：、]/.test(tex)
  ) || /^[A-Za-z\u0370-\u03ff]{1,3}$/.test(tex);
}

function protectMath(segment, store) {
  const token = (tex, display) => {
    store.push({ tex, display });
    return `${MATH_TOKEN}${store.length - 1}\u0000`;
  };
  let text = segment.replace(/\\\[([\s\S]+?)\\\]|\$\$([^$][\s\S]*?)\$\$/g, (whole, bracket, dollar) => {
    // 判的时候用没去首尾空白的原文：去了以后夹在两头的空行就看不出来了
    const raw = bracket ?? dollar;
    return looksLikeMath(raw, true) ? token(raw.trim(), true) : whole;
  });
  // 行内：同一行里的 $…$，反引号代码里的不算
  return text
    .split("\n")
    .map((line) =>
      line
        .split("`")
        .map((part, idx) =>
          idx % 2
            ? part
            : part.replace(/(?<![\\$])\$(?!\$)([^$\n]+?)(?<!\s)\$(?!\$)/g, (whole, tex) => {
                const body = tex.trim();
                return looksLikeMath(body, false) ? token(body, false) : whole;
              }),
        )
        .join("`"),
    )
    .join("\n");
}

function renderMathMarkdown(markdown) {
  const store = [];
  const out = [];
  let inFence = false;
  let buffer = [];
  // raw：代码块里的原样过去，不认公式
  const flush = (raw) => {
    if (buffer.length) {
      out.push(raw ? buffer.join("\n") : protectMath(buffer.join("\n"), store));
      buffer = [];
    }
  };
  for (const line of String(markdown ?? "").split("\n")) {
    if (/^\s*```/.test(line)) {
      if (!inFence) flush(false);
      inFence = !inFence;
      buffer.push(line);
      if (!inFence) flush(true);
      continue;
    }
    buffer.push(line);
  }
  flush(false);
  return renderSafeMarkdown(out.join("\n")).replace(/\u0000MATH(\d+)\u0000/g, (_whole, idx) => {
    const { tex, display } = store[Number(idx)];
    return `<span class="md-math" data-display="${display ? "1" : "0"}" data-tex="${escapeHtml(tex)}">${escapeHtml(display ? tex : `$${tex}$`)}</span>`;
  });
}

/** 一段正文切成块：markdown（已排好）、剖面图、点表。 */
export function splitDocument(text) {
  const lines = String(text ?? "").replace(/\r\n?/g, "\n").split("\n");
  const blocks = [];
  let textLines = [];
  // 只有空行的正文块不留：两张剖面图中间隔着一个空行，留了空块就并不到一组
  const flush = () => {
    if (textLines.join("\n").trim()) {
      blocks.push({ type: "markdown", html: renderMathMarkdown(textLines.join("\n")) });
    }
    textLines = [];
  };
  let i = 0;
  while (i < lines.length) {
    const block = takeBlock(lines, i, textLines);
    if (block) {
      // absorbed：块把紧挨着的几行正文（剖面图的标题和刻度）一并收进去了
      textLines.splice(textLines.length - (block.absorbed || 0), block.absorbed || 0);
      delete block.absorbed;
      flush();
      blocks.push(block);
      i = block.end;
      continue;
    }
    textLines.push(lines[i]);
    i++;
  }
  flush();
  return blocks;
}

// 从 start 起是一个图或一张表就返回它（带 end），不是返回 null
function takeBlock(lines, start, textLines) {
  const line = lines[start];
  if (FIGURE_ROW_RE.test(line) && runEnd(lines, start, FIGURE_ROW_RE) - start >= FIGURE_MIN_ROWS) {
    // 图前面两行是标题和半径刻度，有的话归到图里
    const axis = textLines[textLines.length - 1] || "";
    const caption = textLines[textLines.length - 2] || "";
    const hasAxis = FIGURE_AXIS_RE.test(axis);
    const isCaption = hasAxis && FIGURE_CAPTION_RE.test(caption);
    return {
      ...parseFigure(lines, start, isCaption ? caption : ""),
      absorbed: isCaption ? 2 : hasAxis ? 1 : 0,
    };
  }
  if (POINT_ITEM_RE.test(line)) {
    const end = runEnd(lines, start, POINT_ITEM_RE);
    if (end - start < POINT_MIN_ROWS) return null;
    const rows = lines.slice(start, end).map(parsePointRow);
    // 多数行都拆出了“名字 值”才算表，不然照旧当列表
    if (rows.filter((row) => row.pairs >= 4).length * 2 < rows.length) return null;
    return { type: "points", columns: [...new Set(rows.flatMap((row) => Object.keys(row.values)))], rows, end };
  }
  if (SCORE_ITEM_RE.test(line)) {
    const end = runEnd(lines, start, SCORE_ITEM_RE);
    if (end - start < SCORE_MIN_ROWS) return null;
    return { type: "scorecard", rows: lines.slice(start, end).map(parseScoreRow), end };
  }
  return null;
}

// ====== 回复是 JSON 的（开局设计、名额建议、旧的搜索建议）：排成卡片 ======
const ROLE_LABELS = { improve: "改进", repair: "修正", explore: "探索", jump: "换片区", settle: "扎根" };
const FACTS = [
  ["expected_freq", "预期频率 (GHz)"],
  ["expected_eff", "预期效率 (%)"],
  ["expected_power", "预期功率 (GW)"],
  ["working_ratio", "工作比"],
  ["oscillate", "预期起振"],
  ["feasible", "预期可行"],
  ["confidence", "把握"],
];
const WORDS = {
  yes: "是", no: "否", likely: "多半会", unlikely: "多半不会", maybe: "不一定", unknown: "不确定",
  high: "高", medium: "中", low: "低", none: "—",
};
const LIST_LABELS = { candidates: "候选", designs: "开局设计", bindings: "规律绑定", corrections: "更正", pairs: "变量对" };
const TOP_LABELS = { diagnosis: "诊断", rationale: "理由", summary: "总结" };

const isPlainObject = (value) => Boolean(value) && typeof value === "object" && !Array.isArray(value);
const present = (value) => value != null && value !== "";

function showValue(value) {
  if (typeof value === "number") {
    return Number.isInteger(value) && Math.abs(value) >= 10000 ? value.toLocaleString("en-US") : String(value);
  }
  if (typeof value === "string") return WORDS[value] || value;
  if (Array.isArray(value)) return value.map(showValue).join("，");
  if (isPlainObject(value)) {
    return Object.entries(value)
      .filter(([, item]) => item != null)
      .map(([k, v]) => `${k}=${showValue(v)}`)
      .join("，");
  }
  return String(value);
}

function cardOf(item, index, listKey) {
  const used = new Set(["role", "params", "reason", ...FACTS.map(([key]) => key)]);
  let title = `${LIST_LABELS[listKey] || "条目"} ${index + 1}`;
  if (item.role) title = ROLE_LABELS[item.role] || item.role;
  else if (item.law_id != null) {
    title = String(item.law_id);
    used.add("law_id");
  }
  // 其余字段：短的名字值对排成一行，长的（改写后的规律陈述之类）当正文段落
  const rest = Object.keys(item)
    .filter((key) => !used.has(key) && present(item[key]))
    .map((key) => ({ label: key, value: showValue(item[key]) }));
  return {
    role: typeof item.role === "string" ? item.role : "",
    title,
    rawParams: isPlainObject(item.params) ? item.params : null,
    params: isPlainObject(item.params) ? Object.entries(item.params) : [],
    facts: FACTS.filter(([key]) => present(item[key])).map(([key, label]) => ({ label, value: showValue(item[key]) })),
    rest: rest.filter((row) => row.value.length <= 60),
    texts: rest.filter((row) => row.value.length > 60),
    reason: typeof item.reason === "string" ? item.reason : "",
  };
}

/** 回复是 JSON、而且里面有一列条目的，拆成卡片用的结构；不是的返回 null（照旧显示 JSON）。 */
export function parseJsonReply(text) {
  const raw = String(text ?? "").trim().replace(/^```[A-Za-z]*\s*\n?/, "").replace(/\n?```\s*$/, "");
  let obj;
  try {
    obj = JSON.parse(raw);
  } catch (e) {
    return null;
  }
  if (!isPlainObject(obj)) return null;
  const arrays = Object.keys(obj).filter((key) => Array.isArray(obj[key]) && obj[key].length && obj[key].every(isPlainObject));
  // 有几列条目的（规律绑定：规律、更正、变量对）：优先排带设计参数的那一列，没有就排第一列
  const listKey = arrays.find((key) => obj[key].every((item) => isPlainObject(item.params))) || arrays[0];
  if (!listKey) return null;
  return {
    notes: Object.keys(obj)
      .filter((key) => typeof obj[key] === "string" && obj[key].trim())
      .map((key) => ({ label: TOP_LABELS[key] || key, text: obj[key].trim() })),
    rest: Object.keys(obj)
      .filter((key) => key !== listKey && !arrays.includes(key) && present(obj[key]) && typeof obj[key] !== "string")
      .map((key) => ({ label: key, value: showValue(obj[key]) })),
    items: obj[listKey].map((item, index) => cardOf(item, index, listKey)),
  };
}

// ====== 复盘的工具轨迹 ======
const TOOL_LABELS = {
  get_task_state: "查任务状态",
  get_sensitivity_report: "查灵敏度报告",
  query_knowledge_base: "查知识库",
};

/** 带工具的复盘（meta.messages）：按先后列出它说了什么、查了什么、查到了什么。最后那条就是“回复”，不重复列。 */
export function toolTrace(meta) {
  const messages = Array.isArray(meta?.messages) ? meta.messages : [];
  const steps = [];
  const waiting = [];
  const list = messages.slice();
  if (list.length && list[list.length - 1]?.type === "ai") list.pop();
  for (const message of list) {
    if (message?.type === "ai") {
      if (String(message.content || "").trim()) steps.push({ kind: "said", text: String(message.content).trim() });
      for (const call of message.tool_calls || []) {
        waiting.push({ name: call?.name || "", args: call?.args || {} });
      }
    } else if (message?.type === "tool") {
      const call = waiting.shift() || { name: "", args: {} };
      steps.push({
        kind: "tool",
        label: TOOL_LABELS[call.name] || call.name || "工具",
        query: typeof call.args?.query === "string" ? call.args.query : "",
        args: call.args,
        result: String(message.content || ""),
      });
    }
  }
  return steps;
}

// ====== 复盘的核对结论 ======
// engine/review_facts.check 的 kind：对不上的点号、判定、最优点、数值、上下限、物理角色、参数名、机理证据、前后矛盾
const FACTS_CHECK_LABELS = {
  point: "对不上的点号", verdict: "判定", best: "最优点", number: "数值",
  bound: "上下限", role: "物理角色", name: "参数名", mechanism: "机理证据", contradiction: "前后矛盾",
};

/** 这条调用对照事实清单核出来的条目（meta.facts_check）：kind 认不出来就归“核对”，正文为空的不列。
 *  旧记录里也可能只存了一串文字，照样列得出来。没有就是空数组。 */
export function factsCheck(meta) {
  const notes = Array.isArray(meta?.facts_check) ? meta.facts_check : [];
  return notes
    .map((note) => {
      const kind = String(note?.kind ?? "");
      const text = String(note?.text ?? (typeof note === "string" ? note : "")).trim();
      return { kind, text, label: FACTS_CHECK_LABELS[kind] || "核对" };
    })
    .filter((note) => note.text);
}

/** 一段正文：JSON 回复拆成卡片（structured），其余切成块。 */
export function buildDocument(text, { structured = false } = {}) {
  const source = String(text ?? "");
  const json = structured ? parseJsonReply(source) : null;
  if (json) return { json, blocks: [] };
  return { json: null, blocks: source.trim() ? splitDocument(source) : [] };
}
