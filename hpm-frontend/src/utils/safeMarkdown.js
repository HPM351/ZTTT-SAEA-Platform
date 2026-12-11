/**
 * Lightweight, zero-dependency, XSS-safe Markdown renderer tailored for
 * scientific/engineering LLM responses (headings, GFM tables, lists,
 * fenced code blocks with copy buttons, inline code, emphasis, blockquotes).
 *
 * Security: all raw text is HTML-escaped BEFORE any formatting tags are emitted;
 * arbitrary HTML in model output is never interpreted as DOM.
 */

export function escapeHtml(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatInline(rawText) {
  // 1. Protect inline code spans first so markers inside `...` stay literal
  const codeTokens = [];
  let text = String(rawText ?? "").replace(/`([^`\n]+)`/g, (_m, code) => {
    const idx = codeTokens.length;
    codeTokens.push(`<code class="md-inline-code">${escapeHtml(code)}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });

  // 2. Escape remaining HTML characters
  text = escapeHtml(text);

  // 3. Safe HTTPS/HTTP links only: [label](https://...)
  text = text.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a class="md-link" href="$2" target="_blank" rel="noopener noreferrer">$1</a>',
  );

  // 4. Bold, italic, strikethrough
  text = text.replace(/\*\*([^*]+?)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/__([^_]+?)__/g, "<strong>$1</strong>");
  text = text.replace(/~~([^~]+?)~~/g, "<del>$1</del>");
  text = text.replace(/(^|[^*])\*([^*\n]+?)\*(?!\*)/g, "$1<em>$2</em>");

  // 5. Restore protected inline code spans
  text = text.replace(/\u0000CODE(\d+)\u0000/g, (_m, idx) => codeTokens[Number(idx)] || "");
  return text;
}

function splitTableRow(line) {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);
  return trimmed.split("|").map((cell) => cell.trim());
}

function isTableSeparator(line) {
  const trimmed = line.trim();
  if (!trimmed.includes("-")) return false;
  const cells = splitTableRow(trimmed);
  return cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c));
}

function parseTableAlignments(sepLine) {
  return splitTableRow(sepLine).map((cell) => {
    const left = cell.startsWith(":");
    const right = cell.endsWith(":");
    if (left && right) return "center";
    if (right) return "right";
    return "left";
  });
}

const LIST_ITEM_RE = /^(\s*)([-*•]|\d+[.)])\s+(.*)$/;

function readList(lines, start) {
  // One run of consecutive list lines. An item at a depth already seen with the other kind of
  // marker ("1." under "-") starts a new list instead of joining this one.
  const items = [];
  const orderedAtDepth = {};
  let i = start;
  while (i < lines.length) {
    const match = lines[i].match(LIST_ITEM_RE);
    if (!match) break;
    const indent = match[1].replace(/\t/g, "    ").length;
    const ordered = /\d/.test(match[2]);
    if (orderedAtDepth[indent] === !ordered) break;
    Object.keys(orderedAtDepth).forEach((depth) => {
      if (Number(depth) > indent) delete orderedAtDepth[depth];
    });
    orderedAtDepth[indent] = ordered;
    items.push({ indent, ordered, text: match[3] });
    i++;
  }
  return { items, end: i };
}

function renderList(items) {
  // Depth follows how the indents rank within the run (two spaces under a heading, three under
  // a list item in the prompts), not a fixed step per level
  const indents = [...new Set(items.map((item) => item.indent))].sort((a, b) => a - b);
  const root = { children: [] };
  const stack = [{ depth: -1, node: root }];
  for (const item of items) {
    const depth = indents.indexOf(item.indent);
    while (stack[stack.length - 1].depth >= depth) stack.pop();
    const node = { text: item.text, ordered: item.ordered, children: [] };
    stack[stack.length - 1].node.children.push(node);
    stack.push({ depth, node });
  }
  return renderListNode(root.children);
}

function renderListNode(nodes) {
  const ordered = nodes[0].ordered;
  const tag = ordered ? "ol" : "ul";
  const items = nodes
    .map(
      (node) =>
        `<li>${formatInline(node.text)}${node.children.length ? renderListNode(node.children) : ""}</li>`,
    )
    .join("");
  return `<${tag} class="md-list ${ordered ? "md-ol" : "md-ul"}">${items}</${tag}>`;
}

export function renderSafeMarkdown(markdown) {
  const source = String(markdown ?? "").replace(/\r\n?/g, "\n");
  if (!source.trim()) return "";

  const lines = source.split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    // Blank line
    if (!trimmed) {
      i++;
      continue;
    }

    // Fenced code block (```lang ... ```), tolerant of unclosed block during streaming
    const fenceMatch = trimmed.match(/^```([A-Za-z0-9_+-]*)/);
    if (fenceMatch) {
      const lang = fenceMatch[1] || "";
      const codeLines = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length && lines[i].trim().startsWith("```")) {
        i++;
      }
      const rawCode = codeLines.join("\n");
      const langBadge = lang ? `<span class="md-code-lang">${escapeHtml(lang)}</span>` : '<span class="md-code-lang">code</span>';
      out.push(
        `<div class="md-code-block">` +
          `<div class="md-code-head">${langBadge}<button type="button" class="md-code-copy" data-copy-code="${escapeHtml(rawCode)}">复制</button></div>` +
          `<pre class="md-code-pre"><code>${escapeHtml(rawCode)}</code></pre>` +
        `</div>`,
      );
      continue;
    }

    // Horizontal rule
    if (/^(?:---+|\*\*\*+|___+)$/.test(trimmed)) {
      out.push('<hr class="md-hr" />');
      i++;
      continue;
    }

    // Heading (# ~ ####)
    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      out.push(`<h${level} class="md-h md-h${level}">${formatInline(headingMatch[2])}</h${level}>`);
      i++;
      continue;
    }

    // GFM Table: header line + separator line
    if (trimmed.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(line);
      const aligns = parseTableAlignments(lines[i + 1]);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        bodyRows.push(splitTableRow(lines[i]));
        i++;
      }
      const thHtml = headers
        .map((h, idx) => `<th style="text-align:${aligns[idx] || "left"}">${formatInline(h)}</th>`)
        .join("");
      const tbHtml = bodyRows
        .map((row) => {
          const tds = headers
            .map((_h, idx) => `<td style="text-align:${aligns[idx] || "left"}">${formatInline(row[idx] ?? "")}</td>`)
            .join("");
          return `<tr>${tds}</tr>`;
        })
        .join("");
      out.push(
        `<div class="md-table-wrap"><table class="md-table"><thead><tr>${thHtml}</tr></thead><tbody>${tbHtml}</tbody></table></div>`,
      );
      continue;
    }

    // Blockquote
    if (trimmed.startsWith(">")) {
      const quoteLines = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i++;
      }
      out.push(`<blockquote class="md-quote">${quoteLines.map(formatInline).join("<br />")}</blockquote>`);
      continue;
    }

    // List (ordered or unordered), nested items included
    if (LIST_ITEM_RE.test(line)) {
      const { items, end } = readList(lines, i);
      i = end;
      out.push(renderList(items));
      continue;
    }

    // Paragraph (collect consecutive plain lines)
    const paraLines = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith("```") &&
      !/^#{1,4}\s+/.test(lines[i].trim()) &&
      !/^(?:---+|\*\*\*+|___+)$/.test(lines[i].trim()) &&
      !lines[i].trim().startsWith(">") &&
      !LIST_ITEM_RE.test(lines[i]) &&
      !(lines[i].includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
    ) {
      paraLines.push(formatInline(lines[i]));
      i++;
    }
    if (paraLines.length) {
      out.push(`<p class="md-p">${paraLines.join("<br />")}</p>`);
    }
  }

  return out.join("");
}
