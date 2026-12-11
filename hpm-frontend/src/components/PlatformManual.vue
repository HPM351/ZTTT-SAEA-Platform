<template>
  <!-- 平台手册全局抽屉：挂在 App 里，任何页面点顶栏“手册”都在当前页打开；浮层保留轻度毛玻璃 -->
  <n-drawer
    v-model:show="visible"
    width="min(760px, 100vw)"
    placement="left"
    class="manual-drawer"
    @after-enter="scrollToPending"
  >
    <n-drawer-content closable class="manual-drawer-content">
      <template #header>
        <div class="manual-heading">
          <span class="manual-heading-icon" aria-hidden="true">
            <BookOpen :size="18" :stroke-width="1.8" />
          </span>
          <div class="manual-heading-copy">
            <strong>平台使用手册</strong>
            <span>依据当前前后端工作流与混合 BO 引擎整理</span>
          </div>
        </div>
      </template>

      <div class="manual-toolbar">
        <n-input
          v-model:value="query"
          class="manual-search"
          clearable
          placeholder="搜索手册，比如：暂停、名额、散点图"
          aria-label="搜索手册"
        >
          <template #prefix>
            <n-icon :size="15"><Search /></n-icon>
          </template>
        </n-input>
        <n-button
          v-if="!query && activeTab === 'guide'"
          quaternary
          size="small"
          class="manual-toggle"
          @click="toggleAll"
        >
          {{ allOpen ? "全部收起" : "全部展开" }}
        </n-button>
      </div>
      <p v-if="query" class="manual-hit">
        {{ hitSummary }}
      </p>

      <n-tabs v-model:value="activeTab" class="manual-tabs" type="segment">
        <n-tab-pane name="guide" tab="运行指南">
          <n-scrollbar class="manual-scroll">
            <div class="manual-pane">
              <section v-if="!query" class="manual-card">
                <h2>先核对边界与角色，再启动仿真</h2>
                <p>
                  这里集中说明任务准备、开跑前体检、算法选择、软暂停与断点续跑，以及历史数据与记录读取。内容以当前前后端代码行为为准。
                </p>
                <div class="manual-tags">
                  <span>单任务串行 CST</span>
                  <span>仿真样本归档</span>
                  <span>混合 BO 支持软暂停与续跑</span>
                  <span>历史波形按需加载</span>
                </div>
              </section>

              <article
                v-for="section in guideSections"
                :key="section.id"
                class="manual-card"
                :data-manual-id="section.id"
              >
                <header class="manual-section-head">
                  <component :is="section.icon" :size="16" :stroke-width="1.8" aria-hidden="true" />
                  <h3>{{ section.title }}</h3>
                </header>

                <n-collapse
                  class="manual-collapse"
                  arrow-placement="right"
                  :expanded-names="shownExpanded"
                  @update:expanded-names="(names) => (expandedNames = names)"
                >
                  <n-collapse-item
                    v-for="item in section.items"
                    :key="item.id"
                    :name="item.id"
                    :data-manual-id="item.id"
                  >
                    <template #header>
                      <span class="manual-question">{{ item.title }}</span>
                    </template>
                    <div class="manual-answer">
                      <p>{{ item.summary }}</p>
                      <ul v-if="item.points?.length">
                        <li v-for="point in item.points" :key="point">{{ point }}</li>
                      </ul>
                    </div>
                  </n-collapse-item>
                </n-collapse>
              </article>
              <p v-if="query && !guideSections.length" class="manual-empty">运行指南里没有提到“{{ query }}”</p>
            </div>
          </n-scrollbar>
        </n-tab-pane>

        <n-tab-pane name="charts" tab="图表解读">
          <n-scrollbar class="manual-scroll">
            <div class="manual-pane">
              <section v-if="!query" class="manual-card">
                <h2>图表先回答问题，再回到单点查物理细节</h2>
                <p>
                  按首页、联合优化、联合扫参、神经网络与数据库几个工作区整理。先从趋势与分布识别规律或异常，再到检查台核对波形、参数与引擎选点细节。
                </p>
              </section>

              <section
                v-for="section in chartSections"
                :key="section.id"
                class="manual-card"
                :data-manual-id="section.id"
              >
                <header class="manual-section-head">
                  <component :is="section.icon" :size="16" :stroke-width="1.8" aria-hidden="true" />
                  <h3>{{ section.title }}</h3>
                </header>

                <div class="manual-chart-grid">
                  <article
                    v-for="chart in section.items"
                    :key="chart.title"
                    class="manual-subcard"
                    :data-manual-id="chart.title"
                  >
                    <h4>{{ chart.title }}</h4>
                    <p>{{ chart.desc }}</p>
                  </article>
                </div>
              </section>
              <p v-if="query && !chartSections.length" class="manual-empty">图表解读里没有提到“{{ query }}”</p>
            </div>
          </n-scrollbar>
        </n-tab-pane>
      </n-tabs>
    </n-drawer-content>
  </n-drawer>
</template>

<script setup>
import { ref, computed, inject, watch, nextTick } from "vue";
import { BookOpen, Search } from "lucide-vue-next";
import { manualGuideSections, manualChartSections } from "@/content/platformManual";

// 全局的开关和“打开后落到哪一节”的目标由 App 提供：顶栏的按钮、首页的入口都只改这两个值
const visible = inject("globalDocsVisible", ref(false));
const manualTarget = inject("manualTarget", ref(null));

const activeTab = ref("guide");
const query = ref("");
const GUIDE_TAB = "guide";

const normalize = (text) => String(text ?? "").toLowerCase();

// 搜索：一条问答的标题、摘要、要点，一张图表的标题、描述，任一处含关键词就算命中
const itemMatches = (item, word) =>
  !word || [item.title, item.summary, ...(item.points || [])].some((text) => normalize(text).includes(word));
const chartMatches = (chart, word) =>
  !word || [chart.title, chart.desc].some((text) => normalize(text).includes(word));

const filterSections = (sections, matches, word) =>
  sections
    .map((section) => ({ ...section, items: section.items.filter((item) => matches(item, word)) }))
    .filter((section) => section.items.length);

const word = computed(() => normalize(query.value.trim()));
const guideSections = computed(() => filterSections(manualGuideSections, itemMatches, word.value));
const chartSections = computed(() => filterSections(manualChartSections, chartMatches, word.value));

const guideCount = computed(() => guideSections.value.reduce((sum, s) => sum + s.items.length, 0));
const chartCount = computed(() => chartSections.value.reduce((sum, s) => sum + s.items.length, 0));
const hitSummary = computed(() =>
  guideCount.value + chartCount.value
    ? `找到 ${guideCount.value + chartCount.value} 条：运行指南 ${guideCount.value} · 图表解读 ${chartCount.value}`
    : "两页都没有匹配的内容");

// 问答默认全部收起：先只看问题，想看哪条再点开（右上角的按钮可以一次全展开）
const everyItem = manualGuideSections.flatMap((section) => section.items);
const everyId = everyItem.map((item) => item.id);
const expandedNames = ref([]);
const allOpen = computed(() => expandedNames.value.length === everyId.length);
const shownExpanded = computed(() => (
  word.value ? guideSections.value.flatMap((section) => section.items.map((item) => item.id)) : expandedNames.value
));
const toggleAll = () => {
  expandedNames.value = allOpen.value ? [] : [...everyId];
};

// 搜索时这一页没有结果、另一页有，就切过去
watch([word, guideCount, chartCount], () => {
  if (!word.value) return;
  if (activeTab.value === GUIDE_TAB && !guideCount.value && chartCount.value) activeTab.value = "charts";
  else if (activeTab.value !== GUIDE_TAB && !chartCount.value && guideCount.value) activeTab.value = GUIDE_TAB;
});

// 带目标打开：落到指定的页签和条目
const pendingId = ref(null);
watch([visible, manualTarget], ([open, target]) => {
  if (!open || !target) return;
  activeTab.value = target.tab === "charts" ? "charts" : GUIDE_TAB;
  query.value = "";
  const id = target.item || target.section;
  if (everyId.includes(id) && !expandedNames.value.includes(id)) expandedNames.value = [...expandedNames.value, id];
  pendingId.value = id || null;
}, { immediate: true });

const scrollToPending = async () => {
  const id = pendingId.value;
  if (!id) return;
  pendingId.value = null;
  await nextTick();
  const el = document.querySelector(`.manual-drawer [data-manual-id="${CSS.escape(id)}"]`);
  if (!el) return;
  el.scrollIntoView({ block: "start" });
  el.classList.remove("is-focus-flash");
  void el.offsetWidth;
  el.classList.add("is-focus-flash");
  window.setTimeout(() => el.classList.remove("is-focus-flash"), 1800);
};
</script>

<style>
/* ================= 手册抽屉（全变量驱动，零硬编码卡片色） ================= */
.manual-drawer .manual-heading {
  display: flex;
  align-items: center;
  gap: 12px;
}

.manual-drawer .manual-heading-icon {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: var(--radius-chip);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  color: var(--accent-primary);
}

.manual-drawer .manual-heading-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.manual-drawer .manual-heading-copy strong {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
}

.manual-drawer .manual-heading-copy span {
  font-size: 13px;
  color: var(--text-muted);
}

/* 搜索框 + 全部展开 / 收起 */
.manual-drawer .manual-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}

.manual-drawer .manual-search {
  flex: 1;
}

.manual-drawer .manual-hit,
.manual-drawer .manual-empty {
  margin: 0 0 10px;
  font-size: 13px;
  color: var(--text-muted);
}

.manual-drawer .manual-empty {
  padding: 24px 16px;
  text-align: center;
  font-size: 14px;
}

.manual-drawer .manual-scroll {
  height: calc(100vh - 210px) !important;
  overscroll-behavior: contain;
}

.manual-drawer .manual-pane {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 14px 6px 24px 2px;
}

.manual-drawer .manual-card {
  padding: 18px 20px;
  border-radius: var(--radius-card);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-card);
}

.manual-drawer .manual-card h2 {
  margin: 0 0 8px;
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
}

.manual-drawer .manual-card > p,
.manual-drawer .manual-note {
  margin: 0;
  font-size: 14px;
  line-height: 1.65;
  color: var(--text-secondary);
}

.manual-drawer .manual-note {
  margin-bottom: 12px;
}

.manual-drawer .manual-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}

.manual-drawer .manual-tags span {
  padding: 4px 10px;
  border-radius: var(--radius-pill);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
}

.manual-drawer .manual-section-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  color: var(--accent-primary);
}

.manual-drawer .manual-section-head h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.manual-drawer .manual-collapse .n-collapse-item {
  margin-top: 8px;
  padding: 0 14px;
  border: 0 !important;
  border-radius: var(--radius-chip);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.manual-drawer .manual-collapse .n-collapse-item__header {
  min-height: 44px;
  padding: 0 !important;
}

.manual-drawer .manual-question {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.manual-drawer .manual-answer {
  padding: 12px 14px;
  margin-bottom: 12px;
  border-radius: var(--radius-chip);
  background-color: var(--surface-card);
  color: var(--text-secondary);
}

.manual-drawer .manual-answer p {
  margin: 0;
  font-size: 14px;
  line-height: 1.65;
}

.manual-drawer .manual-answer ul {
  margin: 8px 0 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.manual-drawer .manual-answer li {
  font-size: 13px;
  line-height: 1.6;
}

.manual-drawer .manual-chart-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.manual-drawer .manual-subcard {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 14px;
  border-radius: var(--radius-chip);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.manual-drawer .manual-subcard h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.manual-drawer .manual-subcard p {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-secondary);
}

@media (max-width: 640px) {
  .manual-drawer .manual-chart-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
