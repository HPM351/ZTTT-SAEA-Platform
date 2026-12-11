<template>
  <!-- 一段正文：markdown 排版（先转义再排版，大模型写的网页代码一律当文字）、剖面图、点表；公式由 safeMath 换成 KaTeX -->
  <div ref="rootRef" class="llm-doc" :class="{ 'is-dark': dark }" @click="onClick">
    <nav v-if="toc.length" class="doc-toc" aria-label="小标题">
      <button
        v-for="item in toc"
        :key="item.id"
        type="button"
        class="doc-toc-item"
        :title="item.label"
        @click="jumpTo(item.id)"
      >
        {{ item.short }}
      </button>
    </nav>
    <template v-for="(block, index) in blocks" :key="index">
      <section v-if="block.type === 'figures'" class="doc-figures">
        <header class="doc-figure-head">
          <span class="doc-figure-title">剖面图</span>
          <span class="doc-figure-hint">
            每格 {{ cellText(block.figures[0].dr) }} × {{ cellText(block.figures[0].dz) }} mm，按真实比例
          </span>
          <span class="doc-figure-zoom">
            <button
              v-for="option in LAYOUTS"
              :key="option.value"
              type="button"
              class="doc-zoom-btn"
              :class="{ 'is-active': figureLayout === option.value }"
              @click="figureLayout = option.value"
            >
              {{ option.label }}
            </button>
            <button
              v-for="zoom in ZOOMS"
              :key="zoom.label"
              type="button"
              class="doc-zoom-btn"
              :class="{ 'is-active': figureZoom === zoom.k }"
              @click="figureZoom = zoom.k"
            >
              {{ zoom.label }}
            </button>
          </span>
        </header>
        <div class="doc-figure-row" :class="{ 'is-horizontal': figureLayout === 'horizontal' }">
          <figure v-for="(figure, idx) in block.figures" :key="idx" class="doc-figure">
            <LlmFigure
              :figure="figure"
              :layout="figureLayout"
              :cell="figureCell(block.figures[0])"
            />
            <figcaption>{{ figureTitle(figure) }}</figcaption>
          </figure>
        </div>
        <p class="doc-figure-legend">
          深色：非真空（金属，或在定义的真空区之外）；浅色：真空。{{
            figureLayout === "horizontal" ? "管轴横放，左端是 z 大的一端" : "同字符画，上端是 z 大的一端"
          }}
        </p>
      </section>
      <LlmPointTable
        v-else-if="block.type === 'points' || block.type === 'scorecard'"
        :block="block"
      />
      <div v-else class="doc-markdown" v-html="block.html" />
    </template>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { splitDocument } from "../utils/llmDocument";
import { mountMath } from "../utils/safeMath";
import LlmFigure from "./LlmFigure.vue";
import LlmPointTable from "./LlmPointTable.vue";

const props = defineProps({
  text: { type: String, default: "" },
  dark: { type: Boolean, default: false },
});

const LAYOUTS = [
  { label: "横放", value: "horizontal" },
  { label: "竖放", value: "vertical" },
];
// 相对“小”的倍数。小：横放时整根管子铺满正文宽度，竖放时一张 188 px 宽
const ZOOMS = [
  { label: "小", k: 1 },
  { label: "中", k: 1.7 },
  { label: "大", k: 2.8 },
];
const VERTICAL_BASE = 4;
// 同一页里会有好几份正文（回复、提示词、查到的资料），小标题的锚点各用各的
let instanceSeed = 0;
const instanceId = `llm-doc-${++instanceSeed}`;

const rootRef = ref(null);
const rootWidth = ref(0);
const figureLayout = ref("horizontal");
const figureZoom = ref(1);
const toc = ref([]);

// 连着的几张剖面图排成一组
const blocks = computed(() => {
  const out = [];
  for (const block of splitDocument(props.text)) {
    const last = out[out.length - 1];
    if (block.type !== "figure") out.push(block);
    else if (last?.type === "figures") last.figures.push(block);
    else out.push({ type: "figures", figures: [block] });
  }
  return out;
});

// 一格的像素（横放沿 z、竖放沿半径）。横放的小号按正文宽度算：去掉内边距和刻度留白后正好铺满
const figureCell = (figure) => {
  if (figureLayout.value !== "horizontal") return VERTICAL_BASE * figureZoom.value;
  const zCells = Math.max(1, figure.rows.length);
  const fit = Math.max(1.5, Math.floor(((rootWidth.value - 84) / zCells) * 2) / 2);
  return fit * figureZoom.value;
};

const cellText = (value) => (Number.isFinite(value) ? Number(value.toFixed(2)) : "—");
const figureTitle = (figure) =>
  `${figure.label || "r–z 剖面"}${figure.phi !== "" ? `，φ=${figure.phi}°` : ""}`;

// 小标题多的长文档（复盘报告、提示词）顶上放一排可以点的标题；取够三个的最浅那一级
function buildToc(root) {
  const heads = Array.from(root.querySelectorAll(".doc-markdown .md-h"));
  const count = {};
  heads.forEach((el) => {
    const level = Number(el.tagName.slice(1));
    count[level] = (count[level] || 0) + 1;
  });
  const level = Object.keys(count)
    .map(Number)
    .filter((lv) => count[lv] >= 3)
    .sort((a, b) => a - b)[0];
  if (level == null) return [];
  return heads
    .filter((el) => Number(el.tagName.slice(1)) === level)
    .map((el, idx) => {
      el.id = `${instanceId}-h${idx}`;
      const label = el.textContent.trim();
      return { id: el.id, label, short: label.length > 16 ? `${label.slice(0, 16)}…` : label };
    });
}

const jumpTo = (id) => {
  document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
};

const refresh = () => {
  const root = rootRef.value;
  if (!root) return;
  toc.value = buildToc(root);
  mountMath(root);
};

watch(blocks, () => {
  nextTick(refresh);
});
let widthObserver = null;
onMounted(() => {
  refresh();
  // 正文区变宽变窄时，剖面图“小”号跟着重新铺满
  if (typeof ResizeObserver === "undefined" || !rootRef.value) return;
  widthObserver = new ResizeObserver((entries) => {
    rootWidth.value = Math.round(entries[0]?.contentRect.width ?? 0);
  });
  widthObserver.observe(rootRef.value);
});
onBeforeUnmount(() => widthObserver?.disconnect());

// 代码块右上角的“复制”（按钮在 v-html 里，事件挂在外层）
const onClick = async (event) => {
  const button = event.target?.closest?.(".md-code-copy");
  if (!button) return;
  try {
    await navigator.clipboard.writeText(button.getAttribute("data-copy-code") || "");
    const previous = button.textContent;
    button.textContent = "已复制";
    window.setTimeout(() => {
      button.textContent = previous || "复制";
    }, 1400);
  } catch (e) {
    // 剪贴板用不了就什么都不做
  }
};
</script>

<style scoped>
.llm-doc {
  position: relative;
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--text-primary);
  overflow-wrap: anywhere;
}

/* 小标题目录：读长文档时一直贴在正文区顶上 */
.doc-toc {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  gap: 6px;
  margin: 0 0 8px;
  padding: 6px 0;
  overflow-x: auto;
  background: var(--surface-card);
  scrollbar-width: none;
}

.doc-toc::-webkit-scrollbar {
  display: none;
}

.doc-toc-item {
  flex: none;
  padding: 1px 10px;
  border: 0;
  border-radius: var(--radius-pill);
  background: var(--surface-subtle);
  color: var(--text-secondary);
  font: inherit;
  font-size: 12.5px;
  line-height: 22px;
  white-space: nowrap;
  cursor: pointer;
}

.doc-toc-item:hover {
  background: var(--surface-subtle-hover);
  color: var(--text-primary);
}

/* ---- markdown ---- */
.llm-doc :deep(.md-p) {
  margin: 0 0 10px;
}

.llm-doc :deep(.md-p:last-child) {
  margin-bottom: 0;
}

.llm-doc :deep(.md-h) {
  margin: 18px 0 8px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--text-primary);
  scroll-margin-top: 44px;
}

.llm-doc :deep(.md-h:first-child) {
  margin-top: 4px;
}

.llm-doc :deep(.md-h1) {
  font-size: 18px;
}

.llm-doc :deep(.md-h2) {
  padding-left: 10px;
  border-left: 3px solid var(--accent-primary);
  border-radius: 2px;
  font-size: 16px;
}

.llm-doc :deep(.md-h3) {
  font-size: 14.5px;
}

.llm-doc :deep(.md-h4) {
  font-size: 14px;
  color: var(--text-secondary);
}

.llm-doc :deep(.md-list) {
  margin: 4px 0 10px;
  padding-left: 22px;
}

.llm-doc :deep(.md-list li) {
  margin-bottom: 4px;
}

.llm-doc :deep(.md-list li)::marker {
  color: var(--text-muted);
}

.llm-doc :deep(.md-list .md-list) {
  margin: 4px 0 0;
}

.llm-doc :deep(.md-inline-code) {
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--tray-bg);
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--accent-primary);
}

.llm-doc :deep(.md-quote) {
  margin: 8px 0 10px;
  padding: 6px 12px;
  border-left: 3px solid var(--accent-primary);
  border-radius: 0 8px 8px 0;
  background: var(--tray-bg);
  color: var(--text-secondary);
}

.llm-doc :deep(.md-hr) {
  margin: 12px 0;
  border: 0;
  border-top: 1px solid var(--table-divider);
}

.llm-doc :deep(.md-link) {
  color: var(--accent-primary);
  text-decoration: underline;
  text-underline-offset: 2px;
}

.llm-doc :deep(.md-table-wrap) {
  margin: 10px 0 12px;
  overflow-x: auto;
  border-radius: 10px;
  background: var(--surface-card);
  box-shadow: var(--ctl-shadow);
}

.llm-doc :deep(.md-table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}

.llm-doc :deep(.md-table th),
.llm-doc :deep(.md-table td) {
  padding: 8px 12px;
  border-bottom: 1px solid var(--table-divider);
  white-space: nowrap;
}

.llm-doc :deep(.md-table th) {
  background: var(--tray-bg);
  color: var(--text-secondary);
  font-weight: 600;
  text-align: left;
}

.llm-doc :deep(.md-table tbody tr:last-child td) {
  border-bottom: 0;
}

.llm-doc :deep(.md-code-block) {
  margin: 10px 0 12px;
  overflow: hidden;
  border-radius: 10px;
  background: var(--surface-code);
  box-shadow: var(--tray-shadow);
}

.llm-doc :deep(.md-code-head) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 12px;
  border-bottom: 1px solid var(--table-divider);
}

.llm-doc :deep(.md-code-lang) {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--text-muted);
  text-transform: uppercase;
}

.llm-doc :deep(.md-code-copy) {
  padding: 2px 6px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: 12px;
  cursor: pointer;
}

.llm-doc :deep(.md-code-copy:hover) {
  color: var(--text-primary);
  background: var(--surface-subtle-hover);
}

.llm-doc :deep(.md-code-pre) {
  margin: 0;
  padding: 12px;
  overflow-x: auto;
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-primary);
}

/* ---- 公式 ---- */
.llm-doc :deep(.md-math) {
  font-family: var(--font-mono);
  font-size: 12.5px;
  color: var(--text-secondary);
}

.llm-doc :deep(.katex-display) {
  margin: 10px 0;
  overflow-x: auto;
  overflow-y: hidden;
  padding: 2px 0;
}

/* ---- 剖面图 ---- */
.doc-figures {
  --fig-solid: #3f4460;
  --fig-void: #edeff5;
  margin: 10px 0 14px;
  padding: 12px 14px 10px;
  border-radius: var(--radius-control);
  background: var(--surface-card);
  box-shadow: var(--ctl-shadow);
}

.is-dark .doc-figures {
  --fig-solid: #d5d9e3;
  --fig-void: #0e1013;
}

.doc-figure-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 14px;
  margin-bottom: 10px;
}

.doc-figure-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.doc-figure-hint {
  font-size: 12.5px;
  color: var(--text-muted);
}

.doc-figure-zoom {
  display: inline-flex;
  gap: 2px;
  margin-left: auto;
  padding: 2px;
  border-radius: var(--radius-pill);
  background: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.doc-zoom-btn {
  min-width: 34px;
  padding: 0 10px;
  border: 0;
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--text-secondary);
  font: inherit;
  font-size: 12.5px;
  line-height: 22px;
  cursor: pointer;
}

.doc-zoom-btn:hover {
  color: var(--text-primary);
}

.doc-zoom-btn.is-active {
  background: var(--pill-active-bg);
  color: var(--pill-active-text);
  box-shadow: var(--pill-active-shadow);
}

.doc-figure-row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 12px 20px;
  /* 放大后在自己的框里滚，不把正文撑得很长 */
  max-height: 480px;
  overflow: auto;
}

.doc-figure-row.is-horizontal {
  flex-direction: column;
  flex-wrap: nowrap;
}

.doc-figure {
  margin: 0;
}

.doc-figure figcaption {
  margin-top: 6px;
  font-size: 12.5px;
  color: var(--text-secondary);
  text-align: center;
}

.doc-figure-legend {
  margin: 10px 0 0;
  font-size: 12.5px;
  color: var(--text-muted);
}
</style>
