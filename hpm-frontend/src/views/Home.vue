<template>
  <div class="home-container">
<!-- ================= 模块 1: 欢迎区与主题切换 ================= -->
    <div class="home-theme-toggle">
      <n-switch v-model:value="isDarkMode" size="large">
        <template #checked-icon>🌙</template>
        <template #unchecked-icon>☀️</template>
      </n-switch>
      </div>
    <n-space vertical :size="32">
      <div class="welcome-header">
        <span class="welcome-eyebrow">RESEARCH OPTIMIZATION WORKBENCH</span>
        <h1 class="glow-text">ZTTT SAEA Platform</h1>
        <p class="sub-title">基于代理模型辅助进化算法的微波器件智能优化平台</p>
      </div>
<!-- ================= 模块 2: 核心功能导航卡片 ================= -->
      <div class="card-grid-wrap">
      <n-grid class="home-nav-grid" :x-gap="24" :y-gap="24" :cols="2">
        <n-gi>
          <n-card
            class="nav-card sweep-card"
            hoverable
            @click="goToPage('CstSweep')"
            @mousemove="handleCardMouseMove($event, 'sweep')"
            @mouseleave="handleCardMouseLeave('sweep')"
          >
            <div class="nav-content">
              <div class="custom-icon-box">
                <img
                  src="/cst-logo.png"
                  alt="CST Logo"
                  class="custom-logo-img"
                />
              </div>
              <div class="nav-text">
                <h3>CST 联合扫参</h3>
                <p>多维参数笛卡尔积遍历，快速构建物理样本空间</p>
              </div>
            </div>
            <div class="nav-action">进入工作台  <n-icon :size="16"><ArrowRight /></n-icon></div>
          </n-card>
        </n-gi>

        <n-gi>
          <n-card
            class="nav-card cst-card"
            hoverable
            @click="goToPage('CstOpt')"
            @mousemove="handleCardMouseMove($event, 'cst')"
            @mouseleave="handleCardMouseLeave('cst')"
          >
            <div class="nav-content">
              <div class="custom-icon-box">
                <img
                  src="/cst-logo.png"
                  alt="CST Logo"
                  class="custom-logo-img"
                />
              </div>
              <div class="nav-text">
                <h3>CST 联合仿真优化</h3>
                <p>调用 CST Studio Suite 进行电磁仿真与 GA 演化</p>
              </div>
            </div>
            <div class="nav-action">进入工作台  <n-icon :size="16"><ArrowRight /></n-icon></div>
          </n-card>
        </n-gi>

        <n-gi>
          <n-card
            class="nav-card nn-card"
            hoverable
            @click="goToPage('NeuralNet')"
            @mousemove="handleCardMouseMove($event, 'nn')"
            @mouseleave="handleCardMouseLeave('nn')"
          >
            <div class="nav-content">
              <div class="custom-icon-box">
                <img
                  src="/pycharm-logo.png"
                  alt="PyCharm Logo"
                  class="custom-logo-img"
                />
              </div>
              <div class="nav-text">
                <h3>神经网络预测模式</h3>
                <p>基于深度学习模型秒级预测器件性能，支持在线微调</p>
              </div>
            </div>
            <div class="nav-action">进入工作台  <n-icon :size="16"><ArrowRight /></n-icon></div>
          </n-card>
        </n-gi>

        <n-gi v-if="STRUCT_OPT_ENABLED">
          <n-card
            class="nav-card struct-card"
            hoverable
            @click="goToPage('StructOpt')"
            @mousemove="handleCardMouseMove($event, 'struct')"
            @mouseleave="handleCardMouseLeave('struct')"
          >
            <div class="nav-content">
              <div class="custom-icon-box">
                <n-icon :size="42" class="struct-card-icon"><Box /></n-icon>
              </div>
              <div class="nav-text">
                <h3>结构优化规划</h3>
                <p>交互预览几何参数、目标配置与结构优化过程</p>
              </div>
            </div>
            <div class="nav-action">进入看板 <n-icon :size="16"><ArrowRight /></n-icon></div>
          </n-card>
        </n-gi>

        <n-gi>
          <n-card
            class="nav-card db-card"
            hoverable
            @click="goToPage('DataCenter')"
            @mousemove="handleCardMouseMove($event, 'db')"
            @mouseleave="handleCardMouseLeave('db')"
          >
            <div class="nav-content">
              <div class="custom-icon-box">
                <img
                  src="/datagrip-logo.png"
                  alt="DataGrip Logo"
                  class="custom-logo-img"
                />
              </div>
              <div class="nav-text">
                <h3>数据资产管理</h3>
                <p>查阅历史仿真数据与波形，支持 Excel 导出与离线归档</p>
              </div>
            </div>
            <div class="nav-action">管理库  <n-icon :size="16"><ArrowRight /></n-icon></div>
          </n-card>
        </n-gi>
      </n-grid>
      </div>

      <n-grid :x-gap="24" :y-gap="24" :cols="3">
<!-- ================= 模块 3: 系统探针面板 (API/CST/硬件负载) ================= -->
        <n-gi :span="1">
          <n-card size="small" class="module-card system-probe-card">
            <template #header>
              <div style="display: flex; align-items: center; gap: 8px">
                <n-icon :size="20"><Monitor /></n-icon>
                <span>系统探针 (System Probe)</span>
              </div>
            </template>
            <template #header-extra>
              <n-button
                size="tiny"
                secondary
                type="primary"
                @click="reconnectSystemProbe"
              >
                <template #icon>
                  <n-icon><RefreshCw /></n-icon>
                </template>
                重连
              </n-button>
            </template>
            <n-space vertical :size="16">
              <div class="status-row">
                <span>CST 仿真引擎</span>
                <n-badge
                  dot
                  :type="cstStatus === 'running' ? 'success' : 'error'"
                  processing
                />
              </div>
              <div class="status-row">
                <span>FastAPI 后台服务</span>
                <n-badge
                  dot
                  :type="apiStatus === 'running' ? 'success' : 'error'"
                  processing
                />
              </div>
              <n-divider style="margin: 4px 0" />

              <n-grid :cols="2" :x-gap="12">
                <n-gi style="text-align: center">
                  <n-progress
                    type="dashboard"
                    gap-position="bottom"
                    :percentage="cpuUsage"
                    :color="cpuColor"
                  />
                  <div class="probe-label">CPU 负载</div>
                </n-gi>
                <n-gi style="text-align: center">
                  <n-progress
                    type="dashboard"
                    gap-position="bottom"
                    :percentage="ramUsage"
                    :color="ramColor"
                  />
                  <div class="probe-label">内存占用</div>
                </n-gi>
              </n-grid>

              <n-divider style="margin: 4px 0" />

              <n-descriptions label-placement="left" size="small" :column="1">
                <n-descriptions-item label="Python">
                  <span>{{ sysEnv.python }}</span>
                </n-descriptions-item>
                <n-descriptions-item label="PyTorch">
                  <span>{{ sysEnv.pytorch }}</span>
                </n-descriptions-item>
                <n-descriptions-item label="CST">
                  <span>{{ sysEnv.cst }}</span>
                </n-descriptions-item>
              </n-descriptions>
            </n-space>
          </n-card>
        </n-gi>
<!-- ================= 模块 4: 最近任务面板 ================= -->
        <n-gi :span="2">
          <n-card size="small" class="module-card recent-tasks-card">
            <template #header>
              <div style="display: flex; align-items: center; gap: 8px">
                <n-icon :size="20"><ClipboardList /></n-icon>
                <span>最近任务 (Recent Tasks)</span>
              </div>
            </template>

            <template #header-extra>
              <n-space :size="8">
                <n-button
                  size="tiny"
                  secondary
                  type="info"
                  @click="restoreTaskDisplay"
                >
                  恢复历史
                </n-button>
                <n-button
                  size="tiny"
                  secondary
                  type="warning"
                  @click="clearTaskDisplay"
                >
                  清空显示
                </n-button>
              </n-space>
            </template>

            <n-data-table
              :columns="taskColumns"
              :data="recentTasks"
              :bordered="false"
              size="small"
            />
          </n-card>
        </n-gi>

      </n-grid>
      <section class="manual-section">
        <button class="resource-launch-card manual-launch-card" type="button" @click="showDocs = true">
          <span class="resource-launch-copy">
            <small>PLATFORM DOCUMENTATION</small>
            <b>平台手册与打分机制</b>
            <span>集中查看操作说明、图表释义与评分公式</span>
          </span>
          <span class="resource-launch-action">查看手册与公式 →</span>
        </button>
      </section>
      <section class="sandbox-section">
        <button class="resource-launch-card sandbox-launch-card" type="button" @click="showScoreSandbox = !showScoreSandbox">
          <span class="resource-launch-copy">
            <small>SCORING LABORATORY</small>
            <b>去物理化评分引擎演示沙盒</b>
            <span>交互查看目标规则、拦截网关与综合适应度的计算过程</span>
          </span>
          <span class="resource-launch-action">{{ showScoreSandbox ? "收起实验室" : "展开实验室" }} →</span>
        </button>
        <transition name="sandbox-expand">
          <ScoreSandbox v-if="showScoreSandbox" />
        </transition>
      </section>
    </n-space>
<!-- ================= 模块 5: 平台使用手册与打分机制 (抽屉视图) ================= -->
    <n-drawer
      v-model:show="showDocs"
      :width="780"
      placement="left"
      :class="isDarkMode ? 'acrylic-drawer-dark' : 'acrylic-drawer-light'"
    >
      <n-drawer-content closable class="manual-drawer-content">
        <template #header>
          <div class="manual-drawer-heading">
            <span class="manual-drawer-icon"><n-icon :size="22"><BookOpen /></n-icon></span>
            <span class="manual-drawer-title">
              <small>PLATFORM REFERENCE</small>
              <strong>平台手册与打分机制</strong>
              <span>依据当前工作流与评分引擎整理</span>
            </span>
          </div>
        </template>

        <n-tabs class="manual-tabs" type="segment" animated>
          <n-tab-pane name="guide" tab="运行指南">
            <n-scrollbar class="manual-scroll">
              <div class="manual-pane">
                <section class="manual-hero guide-hero">
                  <span class="manual-hero-kicker">WORKFLOW GUIDE</span>
                  <h2>先确认边界，再启动计算</h2>
                  <p>这里集中说明任务启动、算法选择、异常恢复和历史数据读取。说明以当前前后端行为为准，不把试验性能力写成默认承诺。</p>
                  <div class="manual-meta-row">
                    <span>单任务串行 CST</span>
                    <span>个体结果实时落库</span>
                    <span>历史波形按需加载</span>
                  </div>
                </section>

                <article
                  v-for="section in manualGuideSections"
                  :key="section.id"
                  class="manual-topic-card"
                  :style="{ '--manual-accent': section.accent }"
                >
                  <header class="manual-topic-header">
                    <span class="manual-topic-icon"><n-icon :size="19"><component :is="section.icon" /></n-icon></span>
                    <span>
                      <small>{{ section.eyebrow }}</small>
                      <b>{{ section.title }}</b>
                    </span>
                  </header>

                  <n-collapse class="manual-collapse" arrow-placement="right">
                    <n-collapse-item
                      v-for="item in section.items"
                      :key="item.id"
                      :name="item.id"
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
              </div>
            </n-scrollbar>
          </n-tab-pane>

          <n-tab-pane name="charts" tab="图表解读">
            <n-scrollbar class="manual-scroll">
              <div class="manual-pane">
                <section class="manual-hero chart-hero">
                  <span class="manual-hero-kicker">VISUAL ANALYSIS</span>
                  <h2>图表先回答问题，再展示数据</h2>
                  <p>每张图都对应一个明确的分析问题。优先看趋势和异常，再回到单个个体的参数与波形进行物理判断。</p>
                </section>

                <section
                  v-for="section in manualChartSections"
                  :key="section.id"
                  class="manual-chart-section"
                  :style="{ '--manual-accent': section.accent }"
                >
                  <header class="manual-section-heading">
                    <span><n-icon :size="19"><component :is="section.icon" /></n-icon></span>
                    <div>
                      <small>{{ section.eyebrow }}</small>
                      <b>{{ section.title }}</b>
                    </div>
                  </header>

                  <div class="manual-chart-grid">
                    <article v-for="(chart, index) in section.items" :key="chart.title" class="manual-chart-card">
                      <span class="manual-chart-index">{{ String(index + 1).padStart(2, "0") }}</span>
                      <h3>{{ chart.title }}</h3>
                      <p>{{ chart.purpose }}</p>
                      <div class="manual-readout"><b>重点看</b><span>{{ chart.reading }}</span></div>
                    </article>
                  </div>
                </section>
              </div>
            </n-scrollbar>
          </n-tab-pane>

          <n-tab-pane name="scoring" tab="评分公式">
            <n-scrollbar class="manual-scroll">
              <div class="manual-pane">
                <section class="manual-hero score-hero">
                  <span class="manual-hero-kicker">FITNESS PIPELINE · V3</span>
                  <h2>评分由目标定义驱动，与具体物理量解耦</h2>
                  <p>每个目标独立完成基础得分、波形质量修正和刚性约束判定，最后按算法类型结算。仅展示目标不会进入评分。</p>
                  <div class="score-flow">
                    <span><i>01</i>基础得分</span>
                    <span><i>02</i>软惩罚</span>
                    <span><i>03</i>刚性约束</span>
                    <span><i>04</i>算法结算</span>
                  </div>
                </section>

                <section class="score-doc-section">
                  <header class="score-doc-heading">
                    <span>01</span>
                    <div><small>BASE FITNESS</small><b>基础适应度</b></div>
                  </header>
                  <p class="score-doc-copy">设指标值为 v、参考尺度为 r、权重为 w，计算时分母加入极小量 ε 以避免除零；有效配置要求 r &gt; 0、w ≥ 0。</p>
                  <div class="formula-grid">
                    <article class="formula-card maximize">
                      <small>MAXIMIZE · 最大化</small>
                      <div class="formula-expression">s = (v / (r + ε)) × w</div>
                      <p>指标越大，基础得分越高。</p>
                    </article>
                    <article class="formula-card minimize">
                      <small>MINIMIZE · 最小化</small>
                      <div class="formula-expression">s = [1 − v / (r + ε)] × w</div>
                      <p>将越小越优的指标翻转为正向奖励。</p>
                    </article>
                    <article class="formula-card target">
                      <small>TARGET · 逼近定值</small>
                      <div class="formula-expression">|v − t| ≤ τ：s = w</div>
                      <div class="formula-expression secondary">否则：s = [1 − (|v − t| − τ)/(r + ε)] × w</div>
                      <p>t 为目标值，τ 为允许容差。</p>
                    </article>
                  </div>
                </section>

                <section class="score-doc-section">
                  <header class="score-doc-heading">
                    <span>02</span>
                    <div><small>QUALITY PENALTIES</small><b>波形质量与软惩罚</b></div>
                  </header>
                  <div class="penalty-grid">
                    <article>
                      <b>时域波动</b>
                      <p>波动进入 A—B 区间后线性削减该目标基础分，最高削减 95%；超过硬阈值 B 则进入死区。</p>
                    </article>
                    <article>
                      <b>频域杂模</b>
                      <p>杂模比超过阈值 A 后开始判定；当 B 高于 A 时，A—B 区间最高削减 50%，超过 B 则按频域失效处理。</p>
                    </article>
                    <article>
                      <b>极值点要求</b>
                      <p>指定频点未满足极值条件时，对该目标施加固定 80% 的软惩罚。</p>
                    </article>
                  </div>
                </section>

                <section class="score-doc-section">
                  <header class="score-doc-heading">
                    <span>03</span>
                    <div><small>HARD GATE</small><b>刚性约束与失败判定</b></div>
                  </header>
                  <div class="hard-gate-card">
                    <p>以下情况会触发死区：越过目标最小值或最大值、超出 Target 最大偏差、频谱主峰提取失败，以及带宽目标未找到有效频段。</p>
                    <span>Depth 表示越过刚性边界后的归一化深度；多个违规项会累加深度。</span>
                  </div>
                </section>

                <section class="score-doc-section">
                  <header class="score-doc-heading">
                    <span>04</span>
                    <div><small>ALGORITHM SETTLEMENT</small><b>算法结算与总分</b></div>
                  </header>
                  <div class="settlement-grid">
                    <article class="settlement-card cliff">
                      <small>GA / PSO</small>
                      <b>刚性淘汰</b>
                      <p>任一计分目标进入死区，总分直接置为 −10,000,000。</p>
                    </article>
                    <article class="settlement-card smooth">
                      <small>BO</small>
                      <b>连续深度惩罚</b>
                      <p>单目标结算：s′ = s − 500 × Depth，为高斯过程保留连续梯度。</p>
                    </article>
                  </div>
                  <div class="total-formula">
                    <small>VALID RESULT</small>
                    <b>Total Fitness = 100 × Σ s′</b>
                    <span>CST 失败、指标提取无效或评分配置非法时：BO 返回 −50,000；GA/PSO 返回 −10,000,000。</span>
                  </div>
                </section>
              </div>
            </n-scrollbar>
          </n-tab-pane>
        </n-tabs>
      </n-drawer-content>
    </n-drawer>
  </div>
</template>

<script setup>
import {
  ref,
  h,
  onMounted,
  onUnmounted,
  computed,
  reactive,
  inject,
} from "vue";
import { useRouter } from "vue-router";
import { NTag, NProgress, NButton, useMessage } from "naive-ui";
import {
  Monitor,
  RefreshCw,
  ClipboardList,
  BookOpen,
  BrainCircuit,
  Box,
  Cpu,
  Network,
  ArrowRight,
} from "lucide-vue-next";
import axios from "axios";
import ScoreSandbox from "@/components/ScoreSandbox.vue";
import { STRUCT_OPT_ENABLED } from "@/featureFlags";
const showDocs = inject("globalDocsVisible", ref(false));

const manualGuideSections = [
  {
    id: "runtime",
    eyebrow: "TASK LIFECYCLE",
    title: "准备、运行与恢复",
    icon: Monitor,
    accent: "#22d3ee",
    items: [
      {
        id: "runtime-ready",
        title: "启动任务前需要确认什么？",
        summary: "先排除项目锁定和配置错误，再让 CST 接管计算。",
        points: [
          "关闭当前准备优化的 CST 项目；其他不占用该文件的 CST 窗口通常不会影响任务。",
          "确认系统探针能够访问后端，并检查 CST 项目路径、变量上下界、目标路径和提取方式。",
          "正式运行前保存配置，尤其要复核参考尺度、权重与刚性约束。",
        ],
      },
      {
        id: "runtime-browser",
        title: "关闭或刷新网页会终止任务吗？",
        summary: "不会直接终止。计算运行在后端进程中，浏览器主要负责配置、展示和控制。",
        points: [
          "只要后端 Python 进程和 CST 会话仍在运行，任务会继续计算。",
          "重新进入联合优化页面后，可重新连接正在运行的任务并恢复进度显示。",
        ],
      },
      {
        id: "runtime-recovery",
        title: "异常中断后哪些数据能够找回？",
        summary: "每个已完成个体的参数、指标和波形会及时写入 SQLite，已完成部分不会因网页关闭而丢失。",
        points: [
          "最近任务和数据库页面可以重新读取已落库的趋势、个体与波形。",
          "当前完整断点续跑能力主要面向 SAEA-GA；PSO 与 BO 应以已落库数据恢复展示为准。",
        ],
      },
    ],
  },
  {
    id: "algorithm",
    eyebrow: "SEARCH STRATEGY",
    title: "算法选择与高级参数",
    icon: BrainCircuit,
    accent: "#a78bfa",
    items: [
      {
        id: "algorithm-choice",
        title: "GA、PSO 和 BO 应该怎么选？",
        summary: "三种算法共用同一套目标与评分入口，但对搜索预算和评分连续性的偏好不同。",
        points: [
          "SAEA-GA：适合需要保持种群多样性、问题非线性明显的常规优化任务。",
          "PSO：适合连续参数空间，希望利用群体速度快速逼近优良区域的任务。",
          "BO：适合单次 CST 仿真代价高、评估预算较小的任务，评分采用连续深度惩罚。",
        ],
      },
      {
        id: "algorithm-injection",
        title: "初始优良基因注入如何使用？",
        summary: "将一组已验证参数作为第 1 代的首个个体，为 GA 或 PSO 提供可靠起点。",
        points: [
          "先生成当前变量模板，再填写所有需要控制的参数值。",
          "注入参数仍需位于变量边界内；BO 不使用该入口。",
        ],
      },
      {
        id: "algorithm-mutation",
        title: "自适应变异具体改变了什么？",
        summary: "该设置只作用于 SAEA-GA，并按代际进度切换变异策略。",
        points: [
          "前期使用均匀变异扩大探索，中期使用高斯变异聚焦优良区域，后期使用 BGA 进行局部压缩。",
          "阶段边界由算法超参数中的自适应区间决定，并非所有任务都必须开启。",
        ],
      },
      {
        id: "algorithm-serial",
        title: "可以并行运行多个 CST 任务吗？",
        summary: "不建议。平台按单任务串行方式使用 CST COM 接口。",
        points: [
          "多个并发 CST 实例可能引发项目锁、许可证冲突或内存压力。",
          "需要运行多组配置时，请按任务顺序串行执行。",
        ],
      },
    ],
  },
  {
    id: "data",
    eyebrow: "DATA ACCESS",
    title: "历史任务与结果读取",
    icon: ClipboardList,
    accent: "#f59e0b",
    items: [
      {
        id: "data-hide",
        title: "“清空显示”会删除数据库吗？",
        summary: "不会。它只在当前浏览器中隐藏主页任务列表，不修改 SQLite 中的底层记录。",
        points: ["点击“恢复历史”即可重新显示；真正的数据删除应在数据库管理页面执行。"],
      },
      {
        id: "data-waveform",
        title: "为什么历史任务先只显示一条波形？",
        summary: "历史恢复会完整加载趋势、散点和个体索引，但波形数据采用按需加载。",
        points: [
          "波形审查台默认请求得分最高的个体。",
          "切换代数或个体时再读取对应波形，避免一次传输全部曲线导致长时间等待。",
        ],
      },
      {
        id: "data-export",
        title: "需要离线分析时从哪里导出？",
        summary: "数据库管理页面负责历史任务检索、明细查看与 Excel 导出。",
        points: ["页面图表用于快速审查；需要严谨的原始曲线细节时，仍应回到 CST 工程数据。"],
      },
    ],
  },
];

const manualChartSections = [
  {
    id: "optimization",
    eyebrow: "CST OPTIMIZATION",
    title: "联合扫参与优化看板",
    icon: Cpu,
    accent: "#3b82f6",
    items: [
      {
        title: "个体散点分布",
        purpose: "观察目标、参数与综合得分之间的分布关系。",
        reading: "高分点是否形成稳定区域，以及变量切换后是否出现清晰边界。",
      },
      {
        title: "代际收敛趋势",
        purpose: "比较每代最优值和关键目标随迭代的变化。",
        reading: "长期平台期、突然回落和不同目标之间的相互牵制。",
      },
      {
        title: "波形审查台",
        purpose: "回看指定代数与个体的时域、频域曲线。",
        reading: "高分是否对应可信波形；历史任务默认先显示最高分个体，其余按需读取。",
      },
      {
        title: "算法遥测",
        purpose: "显示当前算法独有的搜索状态。",
        reading: "GA 的多样性与变异阶段、PSO 的群速度与全局极值、BO 的采集函数与不确定度。",
      },
    ],
  },
  {
    id: "surrogate",
    eyebrow: "SURROGATE INSIGHT",
    title: "代理模型分析图表",
    icon: Network,
    accent: "#a78bfa",
    items: [
      {
        title: "全局参数敏感度",
        purpose: "衡量输入参数对模型输出的总体影响。",
        reading: "稳定的高敏感参数值得优先分配搜索范围；低敏感不等于可以无条件删除。",
      },
      {
        title: "局部贡献解构",
        purpose: "解释某一次预测由哪些参数推高或拉低。",
        reading: "贡献方向、贡献量级，以及是否存在少数参数主导预测。",
      },
      {
        title: "相关性热力图",
        purpose: "统计优秀个体中参数与指标的线性相关关系。",
        reading: "强相关只提示联动关系，不能直接当作因果结论。",
      },
      {
        title: "平行坐标",
        purpose: "同时追踪高维参数组合与结果。",
        reading: "在目标高值区间框选后，优秀轨迹集中经过哪些参数区间。",
      },
      {
        title: "3D 参数地形",
        purpose: "固定其他参数后观察两个输入与输出的局部响应面。",
        reading: "峰谷位置、平坦区、边界效应和可能的参数交互。",
      },
      {
        title: "代际箱线图",
        purpose: "比较每代种群的中位数、四分位区间与离群点。",
        reading: "箱体是否整体向优值移动并逐渐收窄，而不是只看单个最优点。",
      },
      {
        title: "在线学习监控",
        purpose: "跟踪新 CST 样本回灌后的损失与预测误差。",
        reading: "连续多轮是否趋稳；单次波动不足以判断模型退化。",
      },
    ],
  },
];

const router = useRouter();
const isDarkMode = inject("globalTheme");
const message = useMessage();
const restoreTaskDisplay = () => {
  localStorage.removeItem("zttt_hidden_tasks");
  fetchRecentTasks(); // 重新向后端拉取一次完整数据
  message.success("已恢复所有历史任务显示！");
};
const API_BASE = "/api";
const goToPage = (routeName) => {
  router.push({ name: routeName });
};

// 液态玻璃：鼠标追踪折射光晕
const handleCardMouseMove = (e, cardName) => {
  const rect = e.currentTarget.getBoundingClientRect();
  const x = ((e.clientX - rect.left) / rect.width) * 100;
  const y = ((e.clientY - rect.top) / rect.height) * 100;
  e.currentTarget.style.setProperty('--mouse-x', `${x}%`);
  e.currentTarget.style.setProperty('--mouse-y', `${y}%`);
};
const handleCardMouseLeave = (cardName) => {
  // 光晕淡出由 CSS transition 处理
};

// ==========================================
// 模块 1: 系统探针逻辑
// ==========================================
const apiStatus = ref("error");
const cstStatus = ref("error");
const cpuUsage = ref(0);
const ramUsage = ref(0);
const showScoreSandbox = ref(false);

const sysEnv = reactive({
  python: "检测中...",
  pytorch: "检测中...",
  cst: "检测中...",
});

//2. 定义拉取接口的函数
const fetchEnvInfo = async () => {
  try {
    const res = await axios.get(`${API_BASE}/env_info`);
    if (res.data.status === "success") {
      sysEnv.python = res.data.data.python;
      sysEnv.pytorch = res.data.data.pytorch;
      sysEnv.cst = res.data.data.cst;
    }
  } catch (e) {
    console.error("无法获取系统环境信息", e);
    sysEnv.python = "获取失败";
    sysEnv.pytorch = "获取失败";
    sysEnv.cst = "获取失败";
  }
};

const cpuColor = computed(() =>
  cpuUsage.value > 80 ? "#ef4444" : cpuUsage.value > 50 ? "#f59e0b" : "#22d3ee",
);
const ramColor = computed(() => (ramUsage.value > 85 ? "#ef4444" : "#3b82f6"));

let pollInterval = null;

const refreshSystemStatus = async () => {
  try {
    const res = await axios.get(`${API_BASE}/health`);
    
    // 1. 只要这个接口没抛出异常（网络能通），说明 FastAPI 后台必定是活的
    apiStatus.value = "running";

    // 2. CST 探针：优先使用后端专门的探针结果，如果没有，借用环境检测的数据兜底
    if (res.data.cst_alive !== undefined) {
      cstStatus.value = res.data.cst_alive ? "running" : "error";
    } else {
      // 兜底：只要路径不是这几个失败词，就当它活着
      cstStatus.value = (sysEnv.cst && !["检测中...", "获取失败", "未安装"].includes(sysEnv.cst)) 
        ? "running" : "error";
    }

  } catch (e) {
    // 接口彻底不通（FastAPI 挂了或断网），服务探针统一标记为异常
    apiStatus.value = "error";
    cstStatus.value = "error";
  }
};
const fetchHardwareStatus = async () => {
  try {
    const res = await axios.get(`${API_BASE}/system_status`);
    if (res.data.status === "success") {
      cpuUsage.value = Math.round(res.data.cpu);
      ramUsage.value = Math.round(res.data.ram);
    }
  } catch (e) {
    console.error("无法获取硬件状态", e);
  }
};

const reconnectSystemProbe = () => {
  refreshSystemStatus();
  fetchHardwareStatus();
  fetchEnvInfo();
};

// ==========================================
// 模块 2: 最近任务逻辑 (DataTable)
// ==========================================
const taskColumns = [
  { 
    title: "任务名称", 
    key: "name", 
    width: 170,
    render(row) {
      const typeMap = { 
        opt: { type: 'success', label: '联合优化' }, 
        sweep: { type: 'info', label: '网格扫参' }, 
        nn: { type: 'warning', label: '在线学习' } 
      };
      const t = typeMap[row.type] || { type: 'default', label: '未知' };
      
      return h('div', { style: 'display: flex; flex-direction: column; gap: 6px; align-items: flex-start;' }, [
        h('span', { style: 'font-weight: 600;' }, row.name),
        h(NTag, { size: 'tiny', type: t.type, bordered: false }, { default: () => t.label })
      ]);
    }
  },
  {
    title: "状态",
    key: "status",
    width: 90,
    render(row) {
      const typeMap = { running: "info", completed: "success", error: "error", stopped: "warning" };
      const textMap = { running: "运行中", completed: "已完成", error: "异常中断", stopped: "已停止" };
      return h(
        NTag,
        { type: typeMap[row.status] || "default", bordered: false, size: "small" },
        { default: () => textMap[row.status] || row.status },
      );
    },
  },
  {
    title: "总体进度 (Progress)",
    key: "progress",
    render(row) {
      if (row.status === "error") return h("span", { style: "color: #ef4444; font-size: 14px;" }, "异常中断");
      if (row.status === "stopped") return h("span", { style: "color: #f59e0b; font-size: 14px;" }, "手动终止");
      
      const pct = row.totalGen ? Math.round((row.currentGen / row.totalGen) * 100) : 0;
      return h(NProgress, {
        type: "line",
        percentage: pct > 100 ? 100 : pct,
        indicatorPlacement: "inside",
        processing: row.status === "running",
      });
    },
  },
  {
    title: "操作",
    key: "actions",
    width: 110,
    render(row) {
      return h(
        NButton,
        {
          size: "small",
          secondary: true,
          type: "primary",
          onClick: () => {
            message.info(`正在前往 ${row.name} 工作台...`);
            // ✨ 核心机制：智能路由分发
            if (row.type === 'sweep') goToPage("CstSweep");
            else if (row.type === 'nn') goToPage("NeuralNet");
            else goToPage("CstOpt");
          },
        },
        { default: () => "进入工作台" },
      );
    },
  },
];

const recentTasks = ref([]);

const fetchRecentTasks = async () => {
  try {
    const res = await axios.get(`${API_BASE}/recent_tasks?task_type=all`);
    if (res.data.status === "success") {
      const hiddenTaskIds = JSON.parse(
        localStorage.getItem("zttt_hidden_tasks") || "[]",
      );
      recentTasks.value = res.data.tasks.filter(
        (t) => !hiddenTaskIds.includes(t.id),
      );
    }
  } catch (e) {
    console.error("获取最近任务失败", e);
  }
};

const clearTaskDisplay = () => {
  if (recentTasks.value.length === 0) {
    message.info("当前列表已经为空啦");
    return;
  }

  // 1. 获取已有的黑名单
  const hiddenTaskIds = JSON.parse(
    localStorage.getItem("zttt_hidden_tasks") || "[]",
  );

  // 2. 提取当前正在显示的所有任务 ID
  const currentIds = recentTasks.value.map((t) => t.id);

  // 3. 合并去重，生成新的黑名单并存入浏览器缓存
  const newHidden = [...new Set([...hiddenTaskIds, ...currentIds])];
  localStorage.setItem("zttt_hidden_tasks", JSON.stringify(newHidden));

  // 4. 瞬间清空当前界面的表格
  recentTasks.value = [];
  message.success("已清空列表显示（后台仿真数据安全保留）");
};
// ==========================================
// 初始化与定时轮询 (真实对接)
// ==========================================
onMounted(() => {
  reconnectSystemProbe();
  fetchRecentTasks();

  // 每 2.5 秒静默刷新一次系统探针和任务列表
  pollInterval = setInterval(() => {
    refreshSystemStatus();
    fetchHardwareStatus();
    fetchRecentTasks();
    if (["检测中...", "获取失败"].includes(sysEnv.python)) {
      fetchEnvInfo();
    }
  }, 2500);
});

onUnmounted(() => {
  if (pollInterval) clearInterval(pollInterval);
});

</script>

<style scoped>
.home-container {
  padding: 32px;
  max-width: 1400px;
  margin: 0 auto;
  min-height: 100vh;
  background-color: transparent;
  position: relative;
  isolation: isolate;
}

/* 整页缓慢漂移的环境光，底层仍保持纯黑 */
.home-container::before {
  content: '';
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: 0;
  background:
    radial-gradient(ellipse 720px 520px at 12% 12%, rgba(59, 130, 246, 0.11) 0%, transparent 70%),
    radial-gradient(ellipse 620px 430px at 86% 18%, rgba(34, 211, 238, 0.075) 0%, transparent 70%),
    radial-gradient(ellipse 560px 440px at 34% 48%, rgba(139, 92, 246, 0.075) 0%, transparent 70%),
    radial-gradient(ellipse 500px 380px at 82% 62%, rgba(245, 158, 11, 0.06) 0%, transparent 70%),
    radial-gradient(ellipse 460px 340px at 18% 88%, rgba(59, 130, 246, 0.055) 0%, transparent 70%);
  animation: mesh-drift 20s ease-in-out infinite alternate;
}
.home-container > * {
  position: relative;
  z-index: 1;
}
.card-grid-wrap {
  position: relative;
}
@keyframes mesh-drift {
  0% { transform: translate(0, 0) scale(1); }
  33% { transform: translate(18px, -12px) scale(1.025); }
  66% { transform: translate(-14px, 10px) scale(0.985); }
  100% { transform: translate(8px, -6px) scale(1.01); }
}

/* 欢迎区样式 */
.welcome-header {
  text-align: center;
  margin-bottom: 12px;
}
.welcome-eyebrow {
  display: block;
  margin-bottom: 8px;
  color: #22d3ee;
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 2.4px;
}
.glow-text {
  font-size: 36px;
  font-weight: 900;
  margin: 0;
  font-family: 'Outfit', 'MiSans', sans-serif;
  background: linear-gradient(90deg, #22d3ee, #3b82f6 52%, #a78bfa);
  -webkit-background-clip: text;
  -webkit-text-fill-color: transparent;
  letter-spacing: 2px;
}
.sub-title {
  color: var(--n-text-color-3);
  font-size: 16px;
  margin-top: 8px;
}

/* 导航大卡片 — 液态玻璃基础 */
.nav-card {
  --card-color: #9ca3af;
  --card-color-faint: rgba(156, 163, 175, 0.08);
  position: relative;
  height: 100%;
  min-height: 172px;
  border-radius: 18px;
  cursor: pointer;
  border: 1px solid rgba(148, 163, 184, 0.16) !important;
  border-left: 3px solid var(--card-color) !important;
  background: rgba(255, 255, 255, 0.025) !important;
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
  box-shadow:
    0 14px 38px rgba(0, 0, 0, 0.14),
    inset 0 1px 0 rgba(255, 255, 255, 0.04) !important;
  overflow: hidden;
  transition: border-left-width 0.3s, all 0.3s cubic-bezier(0.4, 0, 0.2, 1);
}
/* 伪透射光晕：跟随鼠标，hover 时显著提亮 */
.nav-card::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: radial-gradient(
    circle 180px at var(--mouse-x, 50%) var(--mouse-y, 50%),
    color-mix(in srgb, var(--card-color) 18%, transparent) 0%,
    transparent 70%
  );
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.4s;
}
/* 静态时的微光漂移：即使没有鼠标悬停，卡片也有缓慢的呼吸感 */
@keyframes card-shimmer {
  0%   { opacity: 0.12; }
  50%  { opacity: 0.22; }
  100% { opacity: 0.12; }
}
.nav-card:not(:hover)::after {
  animation: card-shimmer 8s ease-in-out infinite;
  /* 静态光晕固定在卡片中心 */
  background: radial-gradient(
    circle 200px at 50% 50%,
    color-mix(in srgb, var(--card-color) 10%, transparent) 0%,
    transparent 70%
  ) !important;
}
.nav-card:hover::after {
  animation: none;
  opacity: 1;
}

/* 顶部折射高光边缘：模拟玻璃上沿入射光 */
.nav-card::before {
  content: '';
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 1px;
  background: linear-gradient(
    90deg,
    transparent 0%,
    rgba(255, 255, 255, 0.18) 30%,
    rgba(255, 255, 255, 0.25) 50%,
    rgba(255, 255, 255, 0.18) 70%,
    transparent 100%
  );
  border-radius: inherit;
  opacity: 0;
  transition: opacity 0.4s;
  pointer-events: none;
  z-index: 1;
}
.nav-card:hover::before {
  opacity: 1;
}
/* 左侧折射色条 + hover 状态 */
.nav-card:hover {
  border-color: rgba(255, 255, 255, 0.12) !important;
  border-left-color: var(--card-color) !important;
  border-left-width: 4px !important;
  backdrop-filter: blur(28px) saturate(200%);
  -webkit-backdrop-filter: blur(28px) saturate(200%);
  box-shadow:
    0 8px 32px rgba(0, 0, 0, 0.2),
    0 0 0 1px rgba(255, 255, 255, 0.06) inset,
    0 0 32px color-mix(in srgb, var(--card-color) 15%, transparent) !important;
  transform: translateY(-2px);
}

/* 各卡片颜色配置 */
.nav-card.sweep-card { --card-color: #3b82f6; --card-color-faint: rgba(59, 130, 246, 0.1); }
.nav-card.cst-card { --card-color: #22a87a; --card-color-faint: rgba(34, 168, 122, 0.1); }
.nav-card.nn-card { --card-color: #8b5cf6; --card-color-faint: rgba(139, 92, 246, 0.1); }
.nav-card.struct-card { --card-color: #22d3ee; --card-color-faint: rgba(34, 211, 238, 0.1); }
.nav-card.db-card { --card-color: #f59e0b; --card-color-faint: rgba(245, 158, 11, 0.1); }
.nav-content {
  display: flex;
  align-items: center;
  gap: 20px;
  padding: 10px;
}

.custom-icon-box {
  display: flex;
  justify-content: center;
  align-items: center;
  width: 72px;
  height: 72px;
  background: var(--n-action-color);
  border-radius: 12px;
  padding: 8px;
  flex-shrink: 0;
}
/* 液态玻璃：图标容器做第二层玻璃 */
.nav-card .custom-icon-box {
  background: linear-gradient(
    135deg,
    rgba(255, 255, 255, 0.10) 0%,
    rgba(255, 255, 255, 0.04) 50%,
    rgba(255, 255, 255, 0.08) 100%
  );
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 14px;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.18),
    inset 0 -1px 0 rgba(0, 0, 0, 0.06),
    0 2px 8px rgba(0, 0, 0, 0.08);
  transition: box-shadow 0.3s, transform 0.3s;
}
.nav-card:hover .custom-icon-box {
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.25),
    inset 0 -1px 0 rgba(0, 0, 0, 0.08),
    0 4px 16px rgba(0, 0, 0, 0.15),
    0 0 20px color-mix(in srgb, var(--card-color) 12%, transparent);
  transform: translateY(-1px);
}
.custom-logo-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  filter: drop-shadow(0 4px 6px rgba(0, 0, 0, 0.3));
}

.nav-text h3 {
  margin: 0 0 8px 0;
  font-size: 20px;
  font-weight: 800;
  color: var(--n-text-color);
}
.nav-text p {
  margin: 0;
  color: var(--n-text-color-2);
  font-size: 14px;
  line-height: 1.6;
}
.nav-action {
  margin-top: 20px;
  text-align: right;
  font-weight: 750;
  color: var(--n-text-color-3);
}

.struct-card-icon {
  color: var(--card-color);
}
/* ============================
   模块卡片 — 液态玻璃（亮暗自适应）
   ============================ */
.module-card {
  --module-accent: #22d3ee;
  border-radius: 18px;
  height: 100%;
  position: relative;
  overflow: hidden;
  background: rgba(255, 255, 255, 0.025) !important;
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
  border: 1px solid rgba(148, 163, 184, 0.16) !important;
  box-shadow:
    0 14px 38px rgba(0, 0, 0, 0.14),
    inset 0 1px 0 rgba(255, 255, 255, 0.04) !important;
  transition: border-color 0.3s, box-shadow 0.3s;
}
.module-card:hover {
  border-color: rgba(255, 255, 255, 0.12) !important;
  box-shadow:
    0 16px 42px rgba(0, 0, 0, 0.18),
    inset 0 1px 0 rgba(255, 255, 255, 0.07) !important;
}
/* 顶部折射高光 */
.module-card::before {
  content: '';
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 1px;
  background: linear-gradient(
    90deg,
    transparent 0%,
    rgba(255, 255, 255, 0.15) 30%,
    rgba(255, 255, 255, 0.22) 50%,
    rgba(255, 255, 255, 0.15) 70%,
    transparent 100%
  );
  opacity: 0;
  transition: opacity 0.4s;
  pointer-events: none;
  z-index: 1;
}
.module-card:hover::before {
  opacity: 1;
}

/* ---- 亮色模式适配 ---- */
.light-mode .module-card {
  background: rgba(255, 255, 255, 0.55) !important;
  border: 1px solid rgba(0, 0, 0, 0.06) !important;
  box-shadow:
    0 4px 24px rgba(0, 0, 0, 0.06),
    inset 0 1px 0 rgba(255, 255, 255, 0.6),
    inset 0 -1px 0 rgba(0, 0, 0, 0.02) !important;
}
.light-mode .module-card:hover {
  border-color: rgba(0, 0, 0, 0.1) !important;
  box-shadow:
    0 8px 40px rgba(0, 0, 0, 0.1),
    inset 0 1px 0 rgba(255, 255, 255, 0.7),
    inset 0 -1px 0 rgba(0, 0, 0, 0.03) !important;
}
.light-mode .module-card::before {
  background: linear-gradient(
    90deg,
    transparent 0%,
    rgba(255, 255, 255, 0.7) 30%,
    rgba(255, 255, 255, 0.85) 50%,
    rgba(255, 255, 255, 0.7) 70%,
    transparent 100%
  );
}

/* 标题与内容共用同一层玻璃表面 */
.module-card :deep(.n-card-header) {
  padding: 18px 20px 10px;
  border-bottom: 0 !important;
  background: transparent !important;
  box-shadow: none !important;
}
.light-mode .module-card :deep(.n-card-header) {
  border-bottom: 0 !important;
  background: transparent !important;
}
.module-card :deep(.n-card-header__main) {
  color: var(--module-accent);
  font-size: 17px;
  font-weight: 800;
}
.module-card :deep(.n-card-content) {
  padding: 10px 20px 20px;
  background: transparent !important;
}
.system-probe-card { --module-accent: #22d3ee; }
.recent-tasks-card { --module-accent: #a78bfa; }
.system-probe-card :deep(.n-card-content) {
  font-family: "MiSans", "Outfit", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
}
.system-probe-card .status-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 14px;
  font-weight: 650;
  letter-spacing: 0;
  color: var(--n-text-color-2);
  line-height: 1.6;
}
.system-probe-card .probe-label {
  margin-top: 6px;
  color: var(--n-text-color-2);
  font-size: 14px;
  font-weight: 650;
  letter-spacing: 0;
}
/* 系统探针进度环: 加深轨道让填充弧线更突出 */
.system-probe-card :deep(.n-progress-graph-line .n-progress-graph-line__rail) {
  opacity: 0.12;
}
.system-probe-card :deep(.n-progress-graph-line .n-progress-graph-line__fill) {
  filter: brightness(1.1);
}

/* 探针正文统一使用界面字体，数值仅通过对齐和字重建立层级 */
.system-probe-card :deep(.n-progress-text) {
  font-family: "Outfit", "MiSans", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  font-size: 23px;
  font-weight: 750;
  font-variant-numeric: tabular-nums;
}
.system-probe-card :deep(.n-descriptions-table-content) {
  padding: 7px 0;
}
.system-probe-card :deep(.n-descriptions-table-content__label) {
  color: var(--n-text-color-3);
  font-family: "MiSans", "Outfit", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0;
}
.system-probe-card :deep(.n-descriptions-table-content__content) {
  color: var(--n-text-color-2);
  font-family: "Outfit", "MiSans", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  font-size: 14px;
  font-weight: 650;
  letter-spacing: 0;
  font-variant-numeric: tabular-nums;
}

.nav-action {
  transition: color 0.3s ease;
}

/* hover: 箭头跟随卡片主色 */
.nav-card.sweep-card:hover .nav-action { color: #3b82f6; }
.nav-card.cst-card:hover .nav-action { color: #22a87a; }
.nav-card.nn-card:hover .nav-action { color: #8b5cf6; }
.nav-card.struct-card:hover .nav-action { color: #22d3ee; }
.nav-card.db-card:hover .nav-action { color: #f59e0b; }

/* 最近任务表格保持透明，只用轻量分隔表达层级 */
.recent-tasks-card :deep(.n-data-table),
.recent-tasks-card :deep(.n-data-table-wrapper),
.recent-tasks-card :deep(.n-data-table-base-table),
.recent-tasks-card :deep(.n-data-table-table),
.recent-tasks-card :deep(.n-data-table-tbody),
.recent-tasks-card :deep(.n-data-table-tr) {
  background: transparent !important;
}
.recent-tasks-card :deep(.n-data-table) {
  --n-th-color: transparent !important;
  --n-td-color: transparent !important;
  --n-td-color-striped: transparent !important;
}
.recent-tasks-card :deep(.n-data-table-thead) {
  background: transparent !important;
}
.recent-tasks-card :deep(.n-data-table-th) {
  color: var(--n-text-color-2);
  font-size: 13px;
  font-weight: 750;
  background: transparent !important;
  border-bottom: 1px solid rgba(167, 139, 250, 0.16) !important;
}
.recent-tasks-card :deep(.n-data-table-td) {
  background: transparent !important;
  border-bottom: 1px solid rgba(148, 163, 184, 0.065) !important;
}
.recent-tasks-card :deep(.n-data-table-tr:hover .n-data-table-td) {
  background: rgba(148, 163, 184, 0.055) !important;
}
.recent-tasks-card :deep(.n-button) {
  border-radius: 10px;
}
.result-panel.error {
  background-color: rgba(244, 63, 94, 0.1);
  border-color: #f43f5e;
  color: #f43f5e;
}
.result-panel.warning {
  background-color: rgba(245, 158, 11, 0.1);
  border-color: #f59e0b;
  color: #f59e0b;
}
.result-panel.success {
  background-color: rgba(34, 168, 122, 0.1);
  border-color: #22a87a;
  color: #22a87a;
}
/* ==========================================
   平台手册：科研文档面板
   ========================================== */
.manual-drawer-heading {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
}
.manual-drawer-icon {
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  flex: 0 0 44px;
  color: #f59e0b;
  border: 1px solid rgba(245, 158, 11, 0.24);
  border-radius: 14px;
  background: linear-gradient(145deg, rgba(245, 158, 11, 0.13), rgba(255, 255, 255, 0.025));
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08), 0 10px 26px rgba(0, 0, 0, 0.16);
}
.manual-drawer-title {
  display: grid;
  gap: 2px;
  min-width: 0;
}
.manual-drawer-title small,
.manual-topic-header small,
.manual-section-heading small,
.score-doc-heading small {
  color: var(--n-text-color-3);
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 1.45px;
}
.manual-drawer-title strong {
  color: var(--n-text-color);
  font-size: 19px;
  font-weight: 850;
  line-height: 1.25;
}
.manual-drawer-title > span {
  color: var(--n-text-color-3);
  font-size: 12px;
  font-weight: 550;
}
.manual-scroll {
  height: calc(100vh - 182px);
}
.manual-pane {
  display: grid;
  gap: 18px;
  padding: 16px 10px 28px 2px;
}
.manual-hero {
  position: relative;
  overflow: hidden;
  padding: 24px 26px;
  border: 1px solid rgba(148, 163, 184, 0.15);
  border-radius: 20px;
  background:
    radial-gradient(circle at 88% 8%, color-mix(in srgb, var(--hero-accent) 17%, transparent), transparent 44%),
    rgba(255, 255, 255, 0.03);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.055), 0 16px 34px rgba(0, 0, 0, 0.13);
  backdrop-filter: blur(22px) saturate(170%);
}
.guide-hero { --hero-accent: #22d3ee; }
.chart-hero { --hero-accent: #a78bfa; }
.score-hero { --hero-accent: #f59e0b; }
.manual-hero-kicker {
  color: var(--hero-accent);
  font-size: 10px;
  font-weight: 850;
  letter-spacing: 1.8px;
}
.manual-hero h2 {
  margin: 8px 0 9px;
  color: var(--n-text-color);
  font-size: 24px;
  font-weight: 900;
  letter-spacing: -0.3px;
}
.manual-hero p {
  max-width: 650px;
  margin: 0;
  color: var(--n-text-color-2);
  font-size: 14px;
  font-weight: 520;
  line-height: 1.75;
}
.manual-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 18px;
}
.manual-meta-row span {
  padding: 6px 10px;
  color: var(--n-text-color-2);
  font-size: 11px;
  font-weight: 700;
  border: 1px solid rgba(34, 211, 238, 0.16);
  border-radius: 999px;
  background: rgba(34, 211, 238, 0.055);
}
.manual-topic-card,
.manual-chart-section,
.score-doc-section {
  --manual-accent: #22d3ee;
  padding: 18px;
  border: 1px solid rgba(148, 163, 184, 0.14);
  border-radius: 19px;
  background: rgba(255, 255, 255, 0.025);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.04), 0 12px 30px rgba(0, 0, 0, 0.1);
  backdrop-filter: blur(20px) saturate(165%);
}
.manual-topic-header,
.manual-section-heading {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 10px;
}
.manual-topic-icon,
.manual-section-heading > span {
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  flex: 0 0 38px;
  color: var(--manual-accent);
  border: 1px solid color-mix(in srgb, var(--manual-accent) 22%, transparent);
  border-radius: 12px;
  background: color-mix(in srgb, var(--manual-accent) 9%, transparent);
}
.manual-topic-header > span:last-child,
.manual-section-heading > div {
  display: grid;
  gap: 2px;
}
.manual-topic-header b,
.manual-section-heading b {
  color: var(--n-text-color);
  font-size: 16px;
  font-weight: 820;
}
.manual-collapse {
  background: transparent;
}
:deep(.manual-collapse .n-collapse-item) {
  margin-top: 8px;
  padding: 0 14px;
  border: 1px solid rgba(148, 163, 184, 0.11) !important;
  border-radius: 13px;
  background: rgba(148, 163, 184, 0.028);
  transition: border-color 0.22s ease, background 0.22s ease;
}
:deep(.manual-collapse .n-collapse-item:hover),
:deep(.manual-collapse .n-collapse-item--active) {
  border-color: color-mix(in srgb, var(--manual-accent) 26%, transparent) !important;
  background: color-mix(in srgb, var(--manual-accent) 4.5%, transparent);
}
:deep(.manual-collapse .n-collapse-item__header) {
  min-height: 48px;
  padding: 0 !important;
}
:deep(.manual-collapse .n-collapse-item__content-inner) {
  padding: 0 0 14px !important;
}
.manual-question {
  color: var(--n-text-color);
  font-size: 14px;
  font-weight: 730;
}
.manual-answer {
  padding: 13px 14px;
  color: var(--n-text-color-2);
  border-left: 2px solid var(--manual-accent);
  border-radius: 0 11px 11px 0;
  background: rgba(0, 0, 0, 0.1);
}
.manual-answer p {
  margin: 0;
  font-size: 14px;
  font-weight: 560;
  line-height: 1.7;
}
.manual-answer ul {
  display: grid;
  gap: 7px;
  margin: 11px 0 0;
  padding-left: 18px;
}
.manual-answer li {
  padding-left: 2px;
  font-size: 13px;
  line-height: 1.65;
}
.manual-chart-section {
  --manual-accent: #a78bfa;
}
.manual-chart-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 11px;
}
.manual-chart-card {
  position: relative;
  min-height: 156px;
  padding: 17px;
  overflow: hidden;
  border: 1px solid rgba(148, 163, 184, 0.12);
  border-radius: 15px;
  background: linear-gradient(145deg, color-mix(in srgb, var(--manual-accent) 5%, transparent), rgba(255, 255, 255, 0.018));
}
.manual-chart-index {
  position: absolute;
  top: 13px;
  right: 14px;
  color: color-mix(in srgb, var(--manual-accent) 58%, transparent);
  font-size: 11px;
  font-weight: 850;
}
.manual-chart-card h3 {
  margin: 0 30px 7px 0;
  color: var(--n-text-color);
  font-size: 15px;
  font-weight: 800;
}
.manual-chart-card p {
  margin: 0;
  color: var(--n-text-color-3);
  font-size: 13px;
  line-height: 1.6;
}
.manual-readout {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 8px;
  margin-top: 12px;
  padding-top: 11px;
  border-top: 1px solid rgba(148, 163, 184, 0.1);
}
.manual-readout b {
  color: var(--manual-accent);
  font-size: 11px;
  font-weight: 800;
}
.manual-readout span {
  color: var(--n-text-color-2);
  font-size: 12px;
  line-height: 1.55;
}
.score-flow {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  margin-top: 20px;
}
.score-flow span {
  display: grid;
  gap: 3px;
  padding: 10px 11px;
  color: var(--n-text-color-2);
  font-size: 11px;
  font-weight: 700;
  border: 1px solid rgba(245, 158, 11, 0.15);
  border-radius: 11px;
  background: rgba(245, 158, 11, 0.045);
}
.score-flow i {
  color: #f59e0b;
  font-size: 10px;
  font-style: normal;
  font-weight: 900;
}
.score-doc-section {
  padding: 20px;
}
.score-doc-heading {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
}
.score-doc-heading > span {
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  color: #f59e0b;
  font-size: 12px;
  font-weight: 900;
  border: 1px solid rgba(245, 158, 11, 0.22);
  border-radius: 12px;
  background: rgba(245, 158, 11, 0.075);
}
.score-doc-heading > div {
  display: grid;
  gap: 2px;
}
.score-doc-heading b {
  font-size: 17px;
  font-weight: 850;
}
.score-doc-copy {
  margin: -2px 0 14px;
  color: var(--n-text-color-3);
  font-size: 13px;
  line-height: 1.65;
}
.formula-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 11px;
}
.formula-card,
.penalty-grid article,
.settlement-card,
.hard-gate-card,
.total-formula {
  border: 1px solid rgba(148, 163, 184, 0.12);
  border-radius: 14px;
  background: rgba(148, 163, 184, 0.03);
}
.formula-card {
  padding: 16px;
}
.formula-card.target {
  grid-column: 1 / -1;
}
.formula-card small,
.settlement-card small,
.total-formula small {
  color: var(--formula-accent, #f59e0b);
  font-size: 10px;
  font-weight: 850;
  letter-spacing: 1px;
}
.formula-card.maximize { --formula-accent: #3fe0a3; }
.formula-card.minimize { --formula-accent: #5cadff; }
.formula-card.target { --formula-accent: #f59e0b; }
.formula-expression {
  margin-top: 10px;
  color: var(--n-text-color);
  font-family: "Outfit", "MiSans", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  font-size: 16px;
  font-weight: 760;
  font-variant-numeric: tabular-nums;
  line-height: 1.55;
}
.formula-expression.secondary {
  margin-top: 4px;
  font-size: 14px;
}
.formula-card p,
.settlement-card p {
  margin: 9px 0 0;
  color: var(--n-text-color-3);
  font-size: 12px;
  line-height: 1.55;
}
.penalty-grid,
.settlement-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.penalty-grid article {
  padding: 15px;
}
.penalty-grid b {
  color: #f59e0b;
  font-size: 14px;
  font-weight: 800;
}
.penalty-grid p {
  margin: 8px 0 0;
  color: var(--n-text-color-2);
  font-size: 12px;
  line-height: 1.6;
}
.hard-gate-card {
  padding: 17px 18px;
  border-left: 3px solid #ef4444;
  background: linear-gradient(90deg, rgba(239, 68, 68, 0.055), rgba(255, 255, 255, 0.018));
}
.hard-gate-card p {
  margin: 0;
  color: var(--n-text-color-2);
  font-size: 13px;
  font-weight: 590;
  line-height: 1.7;
}
.hard-gate-card span {
  display: block;
  margin-top: 9px;
  color: var(--n-text-color-3);
  font-size: 12px;
}
.settlement-grid {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.settlement-card {
  padding: 17px;
}
.settlement-card.cliff { --formula-accent: #ef4444; }
.settlement-card.smooth { --formula-accent: #a78bfa; }
.settlement-card b {
  display: block;
  margin-top: 5px;
  font-size: 16px;
  font-weight: 820;
}
.total-formula {
  display: grid;
  gap: 6px;
  margin-top: 11px;
  padding: 18px;
  text-align: center;
  border-color: rgba(34, 211, 238, 0.18);
  background: linear-gradient(135deg, rgba(34, 211, 238, 0.065), rgba(59, 130, 246, 0.035));
}
.total-formula { --formula-accent: #22d3ee; }
.total-formula b {
  color: var(--n-text-color);
  font-family: "Outfit", "MiSans", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif;
  font-size: 19px;
  font-weight: 850;
  font-variant-numeric: tabular-nums;
}
.total-formula span {
  color: var(--n-text-color-3);
  font-size: 11px;
  line-height: 1.55;
}

.home-theme-toggle {
  position: absolute;
  top: 32px;
  right: 40px;
  z-index: 100;
}

/* 手册与评分实验室收成轻量入口，避免占用完整内容模块 */
.manual-section,
.sandbox-section {
  display: grid;
  gap: 16px;
}
.resource-launch-card {
  --resource-accent: #22d3ee;
  appearance: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  width: 100%;
  min-height: 118px;
  padding: 20px 24px;
  overflow: hidden;
  cursor: pointer;
  text-align: left;
  color: var(--n-text-color);
  border: 1px solid rgba(148, 163, 184, 0.16);
  border-left: 3px solid var(--resource-accent);
  border-radius: 18px;
  background: rgba(255, 255, 255, 0.025);
  box-shadow: 0 14px 38px rgba(0, 0, 0, 0.14), inset 0 1px 0 rgba(255, 255, 255, 0.04);
  backdrop-filter: blur(24px) saturate(180%);
  -webkit-backdrop-filter: blur(24px) saturate(180%);
  transition: border-color 0.3s, box-shadow 0.3s, transform 0.3s;
}
.manual-launch-card {
  --resource-accent: #f59e0b;
  min-height: 92px;
}
.sandbox-launch-card {
  --resource-accent: #22d3ee;
}
.light-mode .resource-launch-card {
  background: rgba(255, 255, 255, 0.52);
}
.resource-launch-card:hover {
  border-color: color-mix(in srgb, var(--resource-accent) 36%, transparent);
  box-shadow: 0 16px 42px rgba(0, 0, 0, 0.18), 0 0 28px color-mix(in srgb, var(--resource-accent) 10%, transparent);
  transform: translateY(-2px);
}
.resource-launch-card:focus {
  outline: none;
}
.resource-launch-card:focus-visible {
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--resource-accent) 32%, transparent), 0 16px 42px rgba(0, 0, 0, 0.18);
}
.resource-launch-copy {
  display: grid;
  gap: 5px;
}
.resource-launch-copy small {
  color: var(--resource-accent);
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 1.8px;
}
.resource-launch-copy b {
  font-size: 18px;
  font-weight: 800;
}
.resource-launch-copy > span {
  color: var(--n-text-color-3);
  font-size: 14px;
}
.resource-launch-action {
  flex-shrink: 0;
  color: var(--resource-accent);
  font-size: 14px;
  font-weight: 750;
}
.sandbox-expand-enter-active,
.sandbox-expand-leave-active {
  transition: opacity 0.25s ease, transform 0.25s ease;
}
.sandbox-expand-enter-from,
.sandbox-expand-leave-to {
  opacity: 0;
  transform: translateY(-8px);
}
</style>

<style>
.acrylic-drawer-dark {
  background:
    radial-gradient(circle at 12% 10%, rgba(59, 130, 246, 0.11), transparent 34%),
    radial-gradient(circle at 92% 42%, rgba(139, 92, 246, 0.085), transparent 38%),
    radial-gradient(circle at 24% 92%, rgba(245, 158, 11, 0.055), transparent 34%),
    rgba(7, 8, 12, 0.86) !important;
  backdrop-filter: blur(30px) saturate(180%) !important;
  -webkit-backdrop-filter: blur(30px) saturate(180%) !important;
  border-right: 1px solid rgba(148, 163, 184, 0.16) !important;
  box-shadow: 26px 0 70px rgba(0, 0, 0, 0.38), inset -1px 0 0 rgba(255, 255, 255, 0.025) !important;
}
.acrylic-drawer-light {
  background:
    radial-gradient(circle at 12% 10%, rgba(59, 130, 246, 0.09), transparent 34%),
    radial-gradient(circle at 92% 42%, rgba(139, 92, 246, 0.07), transparent 38%),
    rgba(248, 249, 252, 0.87) !important;
  backdrop-filter: blur(30px) saturate(165%) !important;
  -webkit-backdrop-filter: blur(30px) saturate(165%) !important;
  border-right: 1px solid rgba(15, 23, 42, 0.08) !important;
  box-shadow: 24px 0 65px rgba(15, 23, 42, 0.14) !important;
}

.acrylic-drawer-dark .n-drawer-content,
.acrylic-drawer-light .n-drawer-content,
.acrylic-drawer-dark .n-drawer-header,
.acrylic-drawer-light .n-drawer-header,
.acrylic-drawer-dark .n-drawer-body-content-wrapper,
.acrylic-drawer-light .n-drawer-body-content-wrapper {
  background: transparent !important;
}

.manual-drawer-content .n-drawer-header {
  min-height: 78px;
  padding: 18px 22px !important;
  border-bottom: 0 !important;
  background: linear-gradient(90deg, rgba(255, 255, 255, 0.035), transparent 72%) !important;
}
.manual-drawer-content .n-drawer-body-content-wrapper {
  padding: 8px 20px 20px !important;
  overflow: hidden !important;
}
.manual-drawer-content .n-drawer-header__close {
  width: 34px;
  height: 34px;
  border: 1px solid rgba(148, 163, 184, 0.14);
  border-radius: 11px;
  background: rgba(148, 163, 184, 0.055);
  transition: border-color 0.2s ease, background 0.2s ease, transform 0.2s ease;
}
.manual-drawer-content .n-drawer-header__close:hover {
  border-color: rgba(245, 158, 11, 0.28);
  background: rgba(245, 158, 11, 0.08);
  transform: rotate(4deg);
}
.manual-tabs .n-tabs-nav {
  margin: 0 2px 2px;
}
.manual-tabs .n-tabs-rail {
  padding: 4px !important;
  border: 1px solid rgba(148, 163, 184, 0.13);
  border-radius: 14px !important;
  background: rgba(148, 163, 184, 0.045) !important;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.035);
}
.manual-tabs .n-tabs-tab {
  min-height: 38px;
  color: rgba(226, 232, 240, 0.58) !important;
  font-size: 13px;
  font-weight: 720;
  border-radius: 10px !important;
  background: transparent !important;
  transition: color 0.2s ease, background 0.2s ease, box-shadow 0.2s ease;
}
.manual-tabs .n-tabs-tab:hover {
  color: rgba(255, 255, 255, 0.88) !important;
}
.manual-tabs .n-tabs-tab.n-tabs-tab--active {
  color: #f8fafc !important;
  background: linear-gradient(135deg, rgba(245, 158, 11, 0.16), rgba(139, 92, 246, 0.1)) !important;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08), 0 8px 20px rgba(0, 0, 0, 0.13) !important;
}
.acrylic-drawer-light .manual-tabs .n-tabs-tab {
  color: rgba(15, 23, 42, 0.56) !important;
}
.acrylic-drawer-light .manual-tabs .n-tabs-tab:hover,
.acrylic-drawer-light .manual-tabs .n-tabs-tab.n-tabs-tab--active {
  color: rgba(15, 23, 42, 0.9) !important;
}
.manual-tabs .n-tabs-pane-wrapper {
  margin-top: 2px;
}
.manual-tabs .manual-scroll {
  height: calc(100vh - 190px) !important;
}
.manual-scroll .n-scrollbar-rail.n-scrollbar-rail--vertical {
  right: 0;
}
</style>
