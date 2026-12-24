<template>
  <section class="bo-guide-card" aria-label="联合优化混合 BO 策略图解">
    <!-- 顶部标题栏 -->
    <header class="guide-header">
      <div class="guide-heading">
        <span class="guide-icon-box" aria-hidden="true">
          <Workflow :size="20" :stroke-width="1.85" />
        </span>
        <div class="guide-heading-copy">
          <strong>联合优化 · 混合 BO 策略图解</strong>
          <span>通过交互示例与示意图了解各可选功能的触发条件与运行方式（均采用演示样例参数）</span>
        </div>
      </div>
      <div v-if="!embedded" class="guide-header-actions">
        <router-link :to="{ name: 'CstOpt' }" class="guide-link-btn">
          <span>前往配置</span>
          <ArrowRight :size="14" :stroke-width="1.9" aria-hidden="true" />
        </router-link>
      </div>
    </header>

    <!-- 四阶段生命周期定位条：高亮当前所选模块在整轮优化中的位置 -->
    <div class="lifecycle-strip" aria-label="混合 BO 运行阶段定位">
      <div
        v-for="(phase, idx) in lifecyclePhases"
        :key="phase.id"
        class="lifecycle-node"
        :class="{ 'is-active': currentModule.phases.includes(phase.id) }"
      >
        <span class="lifecycle-index tabular-nums">{{ idx + 1 }}</span>
        <div class="lifecycle-copy">
          <b>{{ phase.title }}</b>
          <span>{{ phase.desc }}</span>
        </div>
      </div>
    </div>

    <!-- 策略模块切换胶囊条：分两排。上面是每一轮都会走的流程，下面是搜索期可以调的模块 -->
    <nav ref="navEl" class="module-nav" role="tablist" aria-label="选择要查看的 BO 策略" @keydown="onTabKey">
      <div
        v-for="group in moduleGroups"
        :key="group.id"
        class="module-nav-row"
        role="group"
        :aria-label="group.label"
      >
        <span class="module-group-label">{{ group.label }}</span>
        <button
          v-for="mod in group.modules"
          :key="mod.id"
          type="button"
          role="tab"
          class="module-tab"
          :class="{ 'is-active': activeModuleId === mod.id }"
          :aria-selected="activeModuleId === mod.id"
          :tabindex="activeModuleId === mod.id ? 0 : -1"
          :data-module="mod.id"
          @click="activeModuleId = mod.id"
        >
          <component :is="mod.icon" :size="15" :stroke-width="1.85" aria-hidden="true" />
          <span class="module-tab-label">{{ mod.shortTitle }}</span>
          <span class="module-tab-badge" :class="`is-${mod.badgeTone}`">{{ mod.badge }}</span>
        </button>
      </div>
    </nav>

    <!-- 主内容两栏：左侧交互示意图与控制器，右侧原理解析、实时推演与对应配置项 -->
    <div class="guide-grid">
      <!-- ==================== 左侧：交互示意图区 ==================== -->
      <div class="visual-column">
        <div class="diagram-tray">
          <div class="diagram-bar">
            <div class="diagram-title-wrap">
              <h3>{{ currentModule.diagramTitle }}</h3>
              <span class="diagram-caption">{{ currentModule.diagramSubtitle }}</span>
            </div>
            <span class="state-badge" :class="`is-${liveOutcome.tone}`">
              <span class="state-dot" aria-hidden="true"></span>
              <span>{{ liveOutcome.badge }}</span>
            </span>
          </div>

          <!-- ==================== SVG 1: 全流程协作 / 单步决策树 ==================== -->
          <svg
            v-if="activeModuleId === 'overview'"
            class="strategy-svg"
            viewBox="0 0 640 396"
            role="img"
            aria-label="混合 BO 单步选点决策优先级示意图"
          >
            <defs>
              <marker id="arr-muted" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="var(--text-muted)" />
              </marker>
              <marker id="arr-active" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="var(--accent-primary)" />
              </marker>
            </defs>

            <!-- 左侧启动前体检挂钩 -->
            <g class="svg-clickable" :class="{ 'is-dim': overviewState.stage !== 'opening' }" @click="openLlmStage('precheck')">
              <rect x="18" y="18" width="136" height="54" rx="11" class="node-box is-dashed" />
              <text x="86" y="40" text-anchor="middle" class="svg-node-title">开跑前体检</text>
              <text x="86" y="58" text-anchor="middle" class="svg-node-sub">0 仿真 · 认角色+脚本查</text>
            </g>
            <line x1="154" y1="45" x2="188" y2="45" class="flow-edge" :class="{ 'is-active': overviewState.stage === 'opening' }" :marker-end="overviewState.stage === 'opening' ? 'url(#arr-active)' : 'url(#arr-muted)'" />

            <!-- 节点 1：混合开局 -->
            <g class="svg-clickable" :class="{ 'is-hit': overviewPath === 'opening', 'is-dim': overviewPath !== 'opening' }" @click="activeModuleId = 'opening'">
              <rect x="192" y="18" width="214" height="54" rx="11" class="node-box" />
              <text x="299" y="40" text-anchor="middle" class="svg-node-title">1. 混合开局设计</text>
              <text x="299" y="58" text-anchor="middle" class="svg-node-sub">基准 → 铺开 → 联合扰动 → LLM</text>
            </g>

            <!-- 从开局往下进入搜索循环 -->
            <line x1="299" y1="72" x2="299" y2="96" class="flow-edge" :class="{ 'is-active': overviewState.stage.startsWith('search') }" :marker-end="overviewState.stage.startsWith('search') ? 'url(#arr-active)' : 'url(#arr-muted)'" />

            <!-- 节点 2：名额拦截 -->
            <g class="svg-clickable" :class="{ 'is-hit': overviewPath === 'quota', 'is-dim': !overviewState.stage.startsWith('search') }" @click="openLlmStage('quota')">
              <rect x="192" y="100" width="214" height="46" rx="10" class="node-box" />
              <text x="299" y="120" text-anchor="middle" class="svg-node-title">2. 命中 LLM 名额步？</text>
              <text x="299" y="136" text-anchor="middle" class="svg-node-sub">直接仿真建议 · GP 同步裁判</text>
            </g>

            <!-- 向右：名额执行分支 -->
            <line x1="406" y1="123" x2="456" y2="123" class="flow-edge" :class="{ 'is-active': overviewPath === 'quota' }" :marker-end="overviewPath === 'quota' ? 'url(#arr-active)' : 'url(#arr-muted)'" />
            <text x="430" y="116" text-anchor="middle" class="svg-tiny" :class="{ 'is-accent': overviewPath === 'quota' }">是</text>
            <g class="svg-clickable" :class="{ 'is-hit': overviewPath === 'quota', 'is-dim': overviewPath !== 'quota' }" @click="openLlmStage('quota')">
              <rect x="460" y="100" width="162" height="46" rx="10" class="node-box is-amber" />
              <text x="541" y="120" text-anchor="middle" class="svg-node-title">执行名额点</text>
              <text x="541" y="136" text-anchor="middle" class="svg-node-sub">
                {{ overviewPath === "quota" ? "不经采集 · 不改信赖域" : "本步没走到" }}
              </text>
            </g>

            <!-- 向下：否 → 模块 1 -->
            <line x1="299" y1="146" x2="299" y2="168" class="flow-edge" :class="{ 'is-active': ['band', 'search', 'challenger'].includes(overviewPath) }" :marker-end="['band', 'search', 'challenger'].includes(overviewPath) ? 'url(#arr-active)' : 'url(#arr-muted)'" />
            <text x="311" y="161" class="svg-tiny">否</text>

            <!-- 节点 3：模块 1 进带。已经有可行点时模块 1 不参与，和锁频未激活时一样标成跳过 -->
            <g
              class="svg-clickable"
              :class="{
                'is-hit': overviewPath === 'band',
                'is-dim': ['opening', 'confirm', 'quota'].includes(overviewPath) || overviewBandSkipped,
              }"
              @click="activeModuleId = 'band'"
            >
              <rect x="192" y="172" width="214" height="46" rx="10" class="node-box" />
              <text x="299" y="192" text-anchor="middle" class="svg-node-title">
                {{ overviewBandSkipped ? "3. 已有可行点：模块 1 不参与" : "3. 尚无可行点且模块 1 命中？" }}
              </text>
              <text x="299" y="208" text-anchor="middle" class="svg-node-sub">
                {{ overviewBandSkipped ? "只在还没有可行点时出手" : "近带活点拉进带 / 死点起振修复" }}
              </text>
            </g>

            <!-- 向右：模块 1 执行分支 -->
            <line x1="406" y1="195" x2="456" y2="195" class="flow-edge" :class="{ 'is-active': overviewPath === 'band' }" :marker-end="overviewPath === 'band' ? 'url(#arr-active)' : 'url(#arr-muted)'" />
            <text x="430" y="188" text-anchor="middle" class="svg-tiny" :class="{ 'is-accent': overviewPath === 'band' }">是</text>
            <g class="svg-clickable" :class="{ 'is-hit': overviewPath === 'band', 'is-dim': overviewPath !== 'band' }" @click="activeModuleId = 'band'">
              <rect x="460" y="172" width="162" height="46" rx="10" class="node-box is-cyan" />
              <text x="541" y="192" text-anchor="middle" class="svg-node-title">执行进带步</text>
              <text x="541" y="208" text-anchor="middle" class="svg-node-sub">
                {{ overviewPath === "band" ? "最多连走 3 步 · 不改半径" : "本步没走到" }}
              </text>
            </g>

            <!-- 向下：否 → 常规搜索流水线 -->
            <line x1="299" y1="218" x2="299" y2="242" class="flow-edge" :class="{ 'is-active': ['search', 'challenger'].includes(overviewPath) }" :marker-end="['search', 'challenger'].includes(overviewPath) ? 'url(#arr-active)' : 'url(#arr-muted)'" />
            <text x="311" y="234" class="svg-tiny">否</text>

            <!-- 节点 4：常规搜索三联管线 -->
            <g :class="{ 'is-dim': !['search', 'challenger'].includes(overviewPath) }">
              <rect x="18" y="246" width="604" height="72" rx="13" class="pipeline-frame" :class="{ 'is-hit': ['search', 'challenger'].includes(overviewPath) }" />
              <text x="32" y="264" class="svg-frame-kicker">4. 常规逐点搜索管线（点击各块查看详情）</text>

              <!-- 4a 信赖域 / 挑战者：没在挑战者会话里时点了去看“常规选点” -->
              <g
                class="svg-clickable"
                :class="{ 'is-hit': overviewPath === 'challenger' }"
                @click="activeModuleId = overviewPath === 'challenger' ? 'challenger' : 'trust'"
              >
                <rect x="30" y="272" width="168" height="36" rx="8" class="sub-box" />
                <text x="114" y="294" text-anchor="middle" class="svg-sub-label">
                  {{ overviewPath === "challenger" ? "换中心会话（小方框）" : "信赖域方框 + 覆盖/方向点" }}
                </text>
              </g>
              <line x1="198" y1="290" x2="218" y2="290" class="flow-edge is-active" marker-end="url(#arr-active)" />

              <!-- 4b 锁频投影 -->
              <g class="svg-clickable" :class="{ 'is-hit': overviewHasLock }" @click="activeModuleId = 'lock'">
                <rect x="222" y="272" width="152" height="36" rx="8" class="sub-box" :class="{ 'is-muted-box': !overviewHasLock }" />
                <text x="298" y="294" text-anchor="middle" class="svg-sub-label">
                  {{ overviewHasLock ? '模块 2 · 锁频投影' : '锁频未激活（跳过）' }}
                </text>
              </g>
              <line x1="374" y1="290" x2="394" y2="290" class="flow-edge is-active" marker-end="url(#arr-active)" />

              <!-- 4c GP + 锚定 + 工作比 -->
              <g class="svg-clickable" :class="{ 'is-hit': ['search', 'challenger'].includes(overviewPath) }" @click="activeModuleId = overviewState.useAnchor ? 'anchor' : 'workingRatio'">
                <rect x="398" y="272" width="212" height="36" rx="8" class="sub-box" />
                <text x="504" y="294" text-anchor="middle" class="svg-sub-label">
                  {{ overviewScoringShort }}
                </text>
              </g>
            </g>

            <!-- 右上角：末尾复算与复盘 -->
            <g class="svg-clickable" :class="{ 'is-hit': overviewPath === 'confirm', 'is-dim': overviewPath !== 'confirm' }" @click="openLlmStage('report')">
              <rect x="460" y="18" width="162" height="54" rx="11" class="node-box is-success" />
              <text x="541" y="40" text-anchor="middle" class="svg-node-title">5. 末尾复算与复盘</text>
              <text x="541" y="58" text-anchor="middle" class="svg-node-sub">最多 3 次复算 + 机制报告</text>
            </g>
            <line x1="406" y1="45" x2="456" y2="45" class="flow-edge is-dashed-edge" :class="{ 'is-active': overviewPath === 'confirm' }" :marker-end="overviewPath === 'confirm' ? 'url(#arr-active)' : 'url(#arr-muted)'" />
            <text x="431" y="37" text-anchor="middle" class="svg-tiny">搜索结束</text>

            <!-- 整轮预算：复验 + 基准 1 + 开局设计 + 搜索 nGen + 末尾复算 3。点数字换搜索步数，点「复验」换重测点数 -->
            <text x="18" y="340" class="svg-frame-kicker">整轮仿真预算（点数字换搜索步数）</text>
            <text x="288" y="322" class="svg-tiny">同一工程改目标后重测的点数</text>
            <g
              v-for="option in REUSE_OPTIONS"
              :key="'reuse-' + option"
              class="svg-clickable"
              @click="budgetState.reuse = option"
            >
              <rect
                :x="reuseChipX(option)"
                y="326"
                width="56"
                height="20"
                rx="10"
                class="budget-opt"
                :class="{ 'is-on': budgetState.reuse === option }"
              />
              <text
                :x="reuseChipX(option) + 28"
                y="340"
                text-anchor="middle"
                class="svg-tiny tabular-nums"
                :class="{ 'is-on': budgetState.reuse === option }"
              >复验 {{ option }}</text>
            </g>
            <g
              v-for="option in BUDGET_OPTIONS"
              :key="option"
              class="svg-clickable"
              @click="budgetState.nGen = option"
            >
              <rect
                :x="budgetChipX(option)"
                y="326"
                width="48"
                height="20"
                rx="10"
                class="budget-opt"
                :class="{ 'is-on': budgetState.nGen === option }"
              />
              <text
                :x="budgetChipX(option) + 24"
                y="340"
                text-anchor="middle"
                class="svg-tiny tabular-nums"
                :class="{ 'is-on': budgetState.nGen === option }"
              >{{ option }} 步</text>
            </g>
            <g>
              <rect x="18" y="350" width="604" height="22" rx="6" class="bar-track" />
              <template v-for="key in BUDGET_KEYS" :key="key">
                <rect
                  v-if="budget.counts[key] > 0"
                  :x="budget.x[key] + 1"
                  y="352"
                  :width="Math.max(2, budget.w[key] - 2)"
                  height="18"
                  rx="3"
                  class="budget-seg"
                  :class="`is-${key}`"
                >
                  <title>{{ budget.titles[key] }}</title>
                </rect>
              </template>
              <line
                v-for="mark in budget.quotaMarks"
                :key="mark"
                :x1="mark"
                y1="355"
                :x2="mark"
                y2="367"
                class="budget-quota"
              />
            </g>
            <text v-if="budget.w.reuse > 44" :x="budget.x.reuse + budget.w.reuse / 2" y="365" text-anchor="middle" class="svg-seg-label">
              复验 {{ budget.counts.reuse }}
            </text>
            <text v-if="budget.w.opening > 96" :x="budget.x.opening + budget.w.opening / 2" y="365" text-anchor="middle" class="svg-seg-label">
              开局设计 {{ budget.counts.opening }}
            </text>
            <text v-if="budget.w.search > 60" :x="budget.x.search + budget.w.search / 2" y="365" text-anchor="middle" class="svg-seg-label">
              搜索 {{ budget.counts.search }}
            </text>
            <text v-if="budget.w.confirm > 36" :x="budget.x.confirm + budget.w.confirm / 2" y="365" text-anchor="middle" class="svg-seg-label">
              复算 {{ budget.counts.confirm }}
            </text>
            <text x="18" y="388" class="svg-tiny tabular-nums">{{ budget.legend }}</text>
          </svg>

          <!-- ==================== SVG 2: 混合开局与物理角色 ==================== -->
          <svg
            v-else-if="activeModuleId === 'opening'"
            class="strategy-svg"
            viewBox="0 0 640 320"
            role="img"
            aria-label="混合开局参数空间布点示意图"
          >
            <!-- 左：二维归一化参数空间 -->
            <rect x="64" y="28" width="320" height="236" rx="10" class="plot-bg" />
            <!-- 网格线 -->
            <g class="plot-grid">
              <line v-for="t in [0.25, 0.5, 0.75]" :key="'gx'+t" :x1="64 + t * 320" y1="28" :x2="64 + t * 320" y2="264" />
              <line v-for="t in [0.25, 0.5, 0.75]" :key="'gy'+t" x1="64" :y1="28 + t * 236" x2="384" :y2="28 + t * 236" />
            </g>
            <!-- 坐标轴文字 -->
            <text x="224" y="292" text-anchor="middle" class="svg-axis-label">物理角色 1：阴极半径 cathode_r（归一化 0 → 1）</text>
            <text x="24" y="146" text-anchor="middle" transform="rotate(-90 24 146)" class="svg-axis-label">物理角色 2：电压 Va</text>
            <text x="64" y="278" text-anchor="middle" class="svg-tick">Min</text>
            <text x="384" y="278" text-anchor="middle" class="svg-tick">Max</text>
            <text x="54" y="264" text-anchor="end" class="svg-tick">Min</text>
            <text x="54" y="34" text-anchor="end" class="svg-tick">Max</text>

            <!-- LHS 铺开点 -->
            <g v-for="(pt, idx) in openingVisual.lhsPoints" :key="'lhs'+idx">
              <circle :cx="pt.cx" :cy="pt.cy" r="5.5" class="pt-cyan" />
            </g>

            <!-- LLM 开局建议点（默认占铺开名额中的最后 N 个） -->
            <g v-for="(pt, idx) in openingVisual.llmPoints" :key="'llm'+idx">
              <polygon :points="diamondPath(pt.cx, pt.cy, 7)" class="pt-amber" />
                <text
                  v-if="idx === 0"
                  :x="pt.cx + 12"
                  :y="pt.cy - 10"
                  text-anchor="start"
                  class="svg-tiny is-amber svg-halo"
                >保险设计</text>
            </g>

            <!-- 联合扰动连线与点 -->
            <g v-for="(jp, idx) in openingVisual.jointPoints" :key="'jp'+idx">
              <line
                :x1="openingVisual.base.cx"
                :y1="openingVisual.base.cy"
                :x2="jp.cx"
                :y2="jp.cy"
                class="joint-line"
                :class="{ 'is-skipped': jp.skipped }"
              />
              <rect
                v-if="!jp.skipped"
                :x="jp.cx - 5.5"
                :y="jp.cy - 5.5"
                width="11"
                height="11"
                rx="2.5"
                class="pt-success"
              />
              <g v-else>
                <circle :cx="jp.cx" :cy="jp.cy" r="7" class="pt-danger-soft" />
                <text :x="jp.cx" :y="jp.cy + 4" text-anchor="middle" class="svg-cross">×</text>
                <text :x="jp.cx - 12" :y="jp.cy + 4" text-anchor="end" class="svg-tiny is-danger svg-halo">贴边跳过</text>
              </g>
            </g>

            <!-- 基准点 -->
            <circle :cx="openingVisual.base.cx" :cy="openingVisual.base.cy" r="10.5" class="pt-primary-halo" />
            <circle :cx="openingVisual.base.cx" :cy="openingVisual.base.cy" r="6" class="pt-primary" />
            <text
              :x="openingState.pinnedEdge ? openingVisual.base.cx - 14 : openingVisual.base.cx + 14"
              :y="openingVisual.base.cy + 4"
              :text-anchor="openingState.pinnedEdge ? 'end' : 'start'"
              class="svg-node-title is-primary svg-halo"
            >基准点 #1</text>

            <!-- 右侧：实时开局预算构成面板 -->
            <rect x="408" y="28" width="214" height="236" rx="12" class="info-box" />
            <text x="424" y="54" class="svg-node-title">本例开局构成</text>
            <text x="606" y="54" text-anchor="end" class="svg-kpi-small tabular-nums">共 {{ openingVisual.total }} 点</text>
            <line x1="424" y1="66" x2="606" y2="66" class="plot-divider" />

            <!-- 图例项 1 -->
            <circle cx="432" cy="90" r="5" class="pt-primary" />
            <text x="446" y="94" class="svg-legend-key">基准点（先实测）</text>
            <text x="606" y="94" text-anchor="end" class="svg-legend-val tabular-nums">1</text>

            <!-- 图例项 2 -->
            <polygon :points="diamondPath(432, 122, 6)" class="pt-amber" />
            <text x="446" y="126" class="svg-legend-key">LLM 开局建议</text>
            <text x="606" y="126" text-anchor="end" class="svg-legend-val tabular-nums">{{ openingVisual.llmPoints.length }}</text>

            <!-- 图例项 3 -->
            <circle cx="432" cy="154" r="5" class="pt-cyan" />
            <text x="446" y="158" class="svg-legend-key">铺开点</text>
            <text x="606" y="158" text-anchor="end" class="svg-legend-val tabular-nums">{{ openingVisual.lhsPoints.length }}</text>

            <!-- 图例项 4 -->
            <rect x="427" y="181" width="10" height="10" rx="2" class="pt-success" />
              <text x="446" y="190" class="svg-legend-key">联合扰动（量程 ±10%）</text>
            <text x="606" y="190" text-anchor="end" class="svg-legend-val tabular-nums">{{ openingVisual.jointTotal }}</text>

            <line x1="424" y1="208" x2="606" y2="208" class="plot-divider" />
            <text x="424" y="228" class="svg-tiny">配对按“物理角色”自动寻找：</text>
              <text x="424" y="246" class="svg-tiny">① 阳极腔半径 + 缝隙张角</text>
              <text x="424" y="260" class="svg-tiny">② 阴极半径 + 电压（贴边跳过）</text>
          </svg>

          <!-- ==================== SVG 3: 模块 1 · 尽快进带 ==================== -->
          <svg
            v-else-if="activeModuleId === 'band'"
            class="strategy-svg"
            viewBox="0 0 640 320"
            role="img"
            :aria-label="bandState.mode === 'pullIn' ? '活点拉进带示意图' : '死点起振修复示意图'"
          >
            <defs>
              <marker id="arr-band" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="var(--accent-primary)" />
              </marker>
              <marker id="arr-rescue" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="var(--accent-success)" />
              </marker>
            </defs>

            <!-- 支线 A：活点拉进带 -->
            <template v-if="bandState.mode === 'pullIn'">
              <rect x="74" y="28" width="528" height="232" rx="10" class="plot-bg" />

              <!-- 可拉范围带（离带不超过 reach） -->
              <rect
                x="74"
                :y="pullInVisual.reachTopY"
                width="528"
                :height="pullInVisual.reachBottomY - pullInVisual.reachTopY"
                class="zone-amber"
              />
              <!-- 目标频带 [5.72, 5.88] -->
              <rect
                x="74"
                :y="pullInVisual.bandTopY"
                width="528"
                :height="pullInVisual.bandBottomY - pullInVisual.bandTopY"
                class="zone-success"
              />
              <!-- 目标带中心 5.80 -->
              <line x1="74" :y1="pullInVisual.centerY" x2="602" :y2="pullInVisual.centerY" class="dashed-success" />
              <text x="594" :y="pullInVisual.centerY - 6" text-anchor="end" class="svg-tiny is-success">带中心 5.80 GHz</text>
              <text x="594" :y="pullInVisual.bandTopY + 13" text-anchor="end" class="svg-tiny is-success">目标频带 5.72–5.88</text>
              <text x="84" :y="pullInVisual.reachTopY + 14" class="svg-tiny is-amber">可拉区间 ±{{ bandState.reach.toFixed(2) }} GHz</text>

              <!-- Y 轴刻度 -->
              <g v-for="f in [6.05, 5.90, 5.80, 5.70, 5.55]" :key="'pf'+f">
                <text x="66" :y="pullInFreqToY(f) + 4" text-anchor="end" class="svg-tick tabular-nums">{{ f.toFixed(2) }}</text>
              </g>
              <text x="22" y="144" text-anchor="middle" transform="rotate(-90 22 144)" class="svg-axis-label">预测主峰频率 (GHz)</text>
              <text x="338" y="294" text-anchor="middle" class="svg-axis-label">单变量示例 · 阳极腔半径 anode_cavity_r (mm)</text>
              <text x="74" y="276" text-anchor="middle" class="svg-tick">26.0</text>
              <text x="338" y="276" text-anchor="middle" class="svg-tick">28.0</text>
              <text x="602" y="276" text-anchor="middle" class="svg-tick">30.0</text>

              <!-- 24 次重采样 GP 置信带 + 中位频率曲线 -->
              <path :d="pullInVisual.ribbonPath" class="gp-ribbon" />
              <path :d="pullInVisual.curvePath" class="gp-curve" />

              <!-- 当前活点 -->
              <circle :cx="pullInVisual.curX" :cy="pullInVisual.curY" r="7" :class="pullInVisual.canPull ? 'pt-amber' : (pullInVisual.inBand ? 'pt-success' : 'pt-danger')" />
              <text
                :x="pullInVisual.curX + (pullInVisual.curX > 430 ? -12 : 12)"
                :y="pullInVisual.curY - 10"
                :text-anchor="pullInVisual.curX > 430 ? 'end' : 'start'"
                class="svg-node-title"
              >活点 ({{ bandState.curFreq.toFixed(2) }} GHz)</text>

              <!-- 如果可拉：画指向带中心的拉动箭头和目标落点 -->
              <template v-if="pullInVisual.canPull">
                <!-- 箭头从活点出发、绕到频率曲线外侧再落到带中心，不和曲线叠在一起 -->
                <path :d="pullInVisual.arrowPath" class="action-arrow" marker-end="url(#arr-band)" />
                <line :x1="pullInVisual.targetX" :y1="pullInVisual.centerY" :x2="pullInVisual.targetX" y2="260" class="proj-drop" />
                <circle :cx="pullInVisual.targetX" :cy="pullInVisual.centerY" r="7.5" class="pt-primary" />
                <rect :x="pullInVisual.targetX - 58" y="232" width="116" height="22" rx="6" class="tag-pill-bg" />
                <text :x="pullInVisual.targetX" y="247" text-anchor="middle" class="svg-tiny is-primary tabular-nums">
                  新旋钮 {{ pullInVisual.targetParam.toFixed(2) }} mm
                </text>
              </template>
            </template>

            <!-- 支线 B：死点起振修复 -->
            <template v-else>
              <rect x="74" y="28" width="528" height="232" rx="10" class="plot-bg" />
              <!-- 曲线下方死区填充 -->
              <path :d="rescueVisual.deadZonePath" class="zone-danger" />
              <!-- 真实 Buneman-Hartree 门槛曲线 -->
              <path :d="rescueVisual.bhCurvePath" class="bh-curve" />
              <!-- 曲线名放在曲线右段的上方（往右曲线越来越低，字不会压线） -->
              <text x="432" :y="rescueVisual.curveLabelY" class="svg-tiny is-danger svg-halo">π 模 Buneman-Hartree 门槛</text>
              <text x="148" y="244" class="svg-tiny is-danger">低于 π 模参考电压</text>
              <text x="592" y="100" text-anchor="end" class="svg-tiny is-success">高于 π 模参考电压</text>

              <!-- 手册公式目标阴极竖线 -->
              <line :x1="rescueVisual.targetX" y1="28" :x2="rescueVisual.targetX" y2="260" class="dashed-success" />
              <!-- σ 标签放在竖线右侧、不压线；修复点在图的上半部时，标签往下挪，给修复点的名字让位 -->
              <rect :x="rescueVisual.targetX + 8" :y="rescueVisual.pillY" width="144" height="22" rx="6" class="tag-pill-bg" />
              <text :x="rescueVisual.targetX + 80" :y="rescueVisual.pillY + 15" text-anchor="middle" class="svg-tiny is-success tabular-nums">
                σ = {{ rescueVisual.sigma.toFixed(3) }} → r_c {{ rescueVisual.targetRc.toFixed(2) }} mm
              </text>

              <!-- 坐标轴刻度 -->
              <g v-for="v in [300, 450, 600, 750]" :key="'rv'+v">
                <text x="66" :y="rescueVoltToY(v) + 4" text-anchor="end" class="svg-tick tabular-nums">{{ v }}</text>
              </g>
              <text x="22" y="144" text-anchor="middle" transform="rotate(-90 22 144)" class="svg-axis-label">电压 Va (kV)</text>
              <text x="338" y="294" text-anchor="middle" class="svg-axis-label">阴极半径 cathode_r (mm) · 腔体几何保持不变（示例 r_a = 21 mm, B = 0.55 T）</text>
              <text x="74" y="276" text-anchor="middle" class="svg-tick">8.0</text>
              <text x="338" y="276" text-anchor="middle" class="svg-tick">11.5</text>
              <text x="602" y="276" text-anchor="middle" class="svg-tick">15.0</text>

              <!-- 原始近带死点 -->
              <circle :cx="rescueVisual.deadX" :cy="rescueVisual.deadY" r="7" class="pt-danger" />
              <text :x="rescueVisual.deadX + 10" :y="rescueVisual.deadY + 14" class="svg-tiny is-danger">近带低读数点 #4</text>

              <!-- 起振修复箭头与目标点；名字的位置由 rescueVisual 决定，避开 σ 标签和门槛曲线 -->
              <path :d="rescueVisual.arrowPath" class="action-arrow is-success" marker-end="url(#arr-rescue)" />
              <circle :cx="rescueVisual.targetX" :cy="rescueVisual.targetY" r="8" class="pt-success" />
              <text
                :x="rescueVisual.targetX + (rescueVisual.labelLeft ? -12 : 12)"
                :y="rescueVisual.labelY"
                :text-anchor="rescueVisual.labelLeft ? 'end' : 'start'"
                class="svg-node-title is-success tabular-nums svg-halo"
              >修复点 ({{ rescueVisual.targetV.toFixed(0) }} kV)</text>
            </template>
          </svg>

          <!-- ==================== SVG 4: 模块 2 · 进带后锁频 ==================== -->
          <svg
            v-else-if="activeModuleId === 'lock'"
            class="strategy-svg"
            viewBox="0 0 640 320"
            role="img"
            aria-label="锁频投影候选池筛选示意图"
          >
            <defs>
              <marker id="arr-proj" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="var(--accent-cyan)" />
              </marker>
            </defs>

            <rect x="74" y="28" width="528" height="232" rx="10" class="plot-bg" />

            <!-- 软限制容差带（开启时显示） -->
            <template v-if="lockState.softOn && !(lockState.isRestart && lockState.restartFree)">
              <rect x="74" :y="lockVisual.softTopY" width="528" :height="Math.max(0, lockVisual.cutTopY - lockVisual.softTopY)" class="zone-amber" />
              <rect x="74" :y="lockVisual.cutBottomY" width="528" :height="Math.max(0, lockVisual.softBottomY - lockVisual.cutBottomY)" class="zone-amber" />
            </template>

            <!-- 原始目标频带 [5.72, 5.88] -->
            <rect x="74" :y="lockFreqToY(5.88)" width="528" :height="lockFreqToY(5.72) - lockFreqToY(5.88)" class="zone-success" />

            <!-- 安全锁频内带 [5.72+margin, 5.88-margin] -->
            <template v-if="!(lockState.isRestart && lockState.restartFree)">
              <line x1="74" :y1="lockVisual.cutTopY" x2="602" :y2="lockVisual.cutTopY" class="dashed-primary" />
              <line x1="74" :y1="lockVisual.cutBottomY" x2="602" :y2="lockVisual.cutBottomY" class="dashed-primary" />
              <text x="594" :y="lockVisual.cutTopY - 5" text-anchor="end" class="svg-tiny is-primary tabular-nums">
                上砍线 {{ (5.88 - lockState.margin).toFixed(3) }} GHz
              </text>
              <text x="594" :y="lockVisual.cutBottomY + 13" text-anchor="end" class="svg-tiny is-primary tabular-nums">
                下砍线 {{ (5.72 + lockState.margin).toFixed(3) }} GHz
              </text>
            </template>
            <g v-else>
              <rect x="196" y="36" width="284" height="24" rx="12" class="tag-pill-bg" />
              <text x="338" y="52" text-anchor="middle" class="svg-tiny is-amber">重启步不锁频已生效：全域候选池全部放行</text>
            </g>

            <!-- 中心目标线 -->
            <line x1="74" :y1="lockFreqToY(5.80)" x2="602" :y2="lockFreqToY(5.80)" class="dashed-success" />

            <!-- 坐标轴 -->
            <g v-for="f in [6.04, 5.92, 5.80, 5.68, 5.56]" :key="'lf'+f">
              <text x="66" :y="lockFreqToY(f) + 4" text-anchor="end" class="svg-tick tabular-nums">{{ f.toFixed(2) }}</text>
            </g>
            <text x="22" y="144" text-anchor="middle" transform="rotate(-90 22 144)" class="svg-axis-label">GP 预测频率 (GHz)</text>
              <text x="338" y="294" text-anchor="middle" class="svg-axis-label">候选池里的 6 个候选（横轴只作排列；投影 = 改参数让预测频率回到带内）</text>

            <!-- 6 个候选点及其投影结果 -->
            <g v-for="c in lockVisual.candidates" :key="c.id">
              <template v-if="c.action === 'keep'">
                <circle :cx="c.x" :cy="c.y" r="6.5" class="pt-success" />
                <text :x="c.x" :y="c.y - 11" text-anchor="middle" class="svg-tiny is-success">{{ c.id }}</text>
              </template>
              <template v-else-if="c.action === 'soft-keep'">
                <circle :cx="c.x" :cy="c.y" r="6.5" class="pt-amber" />
                <text :x="c.x" :y="c.y - 11" text-anchor="middle" class="svg-tiny is-amber">{{ c.id }} 软放行</text>
              </template>
              <template v-else-if="c.action === 'project'">
                <circle :cx="c.x" :cy="c.y" r="5.5" class="pt-hollow" />
                <line :x1="c.x" :y1="c.y" :x2="c.px" :y2="c.py" class="proj-arrow" marker-end="url(#arr-proj)" />
                <circle :cx="c.px" :cy="c.py" r="6.5" class="pt-cyan" />
                <text :x="c.x" :y="c.y + (c.freq > 5.8 ? -10 : 17)" text-anchor="middle" class="svg-tiny">{{ c.id }}</text>
                <text :x="c.px" :y="c.py + (c.freq > 5.8 ? 16 : -10)" text-anchor="middle" class="svg-tiny is-cyan">投影</text>
              </template>
              <template v-else>
                <circle :cx="c.x" :cy="c.y" r="7" class="pt-danger-soft" />
                <text :x="c.x" :y="c.y + 4" text-anchor="middle" class="svg-cross">×</text>
                <text :x="c.x" :y="c.y - 12" text-anchor="middle" class="svg-tiny is-danger">{{ c.id }} 超 0.2 淘汰</text>
              </template>
            </g>
          </svg>

          <!-- ==================== SVG 5: 挑战者机制 ==================== -->
          <svg
            v-else-if="activeModuleId === 'challenger'"
            class="strategy-svg"
            viewBox="0 0 640 320"
            role="img"
            aria-label="挑战者机制三阶段突围示意图"
          >
            <defs>
              <marker id="arr-chal" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="var(--accent-amber)" />
              </marker>
            </defs>

            <rect x="34" y="20" width="572" height="252" rx="12" class="plot-bg" />

            <!-- 可行域与高效率区标签（置于椭圆上方空区，避免与内部框线碰撞） -->
            <text x="64" y="44" class="svg-tiny is-success">可行域（全部约束达标）</text>
            <text x="576" y="44" text-anchor="end" class="svg-tiny is-amber">高主目标区（效率 &gt; 55%）</text>

            <!-- 可行域等高区 -->
            <ellipse cx="206" cy="148" rx="154" ry="88" class="zone-success" />
            <!-- 高效率区等高区 -->
            <ellipse cx="442" cy="148" rx="146" ry="88" class="zone-amber" />

            <!-- 交集标签（底部独立行） -->
            <text x="326" y="256" text-anchor="middle" class="svg-tiny is-primary">高效率且可行的目标交集</text>

            <!-- 主中心 #14 及其信赖域框（主搜索的半径固定 0.35） -->
            <rect
              x="120"
              y="98"
              width="112"
              height="96"
              rx="10"
              class="tr-box"
              :class="{ 'is-dim': challengerState.step === 2 && challengerVisual.qualified }"
            />
            <circle cx="176" cy="146" r="7" class="pt-primary" />
            <text x="176" y="130" text-anchor="middle" class="svg-node-title is-primary">主中心 #14</text>
            <text x="176" y="169" text-anchor="middle" class="svg-tiny tabular-nums">效率 48% · 可行</text>
            <text x="176" y="212" text-anchor="middle" class="svg-tiny">4 个常规步无进展</text>

            <!-- 候选挑战者 #19 -->
            <g :class="{ 'is-dim': !challengerVisual.qualified || (challengerState.step === 3 && challengerState.outcome === 'win') }">
              <circle cx="486" cy="144" r="7.5" class="pt-amber" />
              <text x="486" y="127" text-anchor="middle" class="svg-node-title is-amber">被挡点 #19</text>
              <text x="486" y="166" text-anchor="middle" class="svg-tiny tabular-nums">效率 61% (+27.1%)</text>
              <text x="486" y="182" text-anchor="middle" class="svg-tiny">仅频率超限 1 条</text>
            </g>

            <!-- 阶段 1：检查切换条件 -->
            <template v-if="challengerState.step === 1">
              <path
                d="M 236 144 Q 354 102 474 140"
                class="action-arrow"
                :class="challengerVisual.qualified ? 'is-amber' : 'is-muted'"
                :marker-end="challengerVisual.qualified ? 'url(#arr-chal)' : undefined"
              />
              <rect x="266" y="72" width="152" height="22" rx="6" class="tag-pill-bg" />
              <text x="342" y="87" text-anchor="middle" class="svg-tiny" :class="challengerVisual.qualified ? 'is-amber' : 'is-danger'">
                {{ challengerVisual.qualified ? '达标：切中心突围' : `未达 +${challengerState.margin}% 门槛` }}
              </text>
            </template>

            <!-- 阶段 2：在 #19 周围连搜 steps 步 -->
            <template v-else-if="challengerState.step === 2 && challengerVisual.qualified">
              <rect x="358" y="88" width="194" height="112" rx="12" class="tr-box is-amber" />
              <text x="455" y="78" text-anchor="middle" class="svg-tiny is-amber tabular-nums svg-halo">
                挑战者会话：半径 0.175 · 连搜 {{ challengerState.steps }} 步
              </text>
              <g v-for="(probe, idx) in challengerVisual.probes" :key="'cp'+idx">
                <circle :cx="probe.x" :cy="probe.y" r="5" class="pt-cyan" />
                <text :x="probe.x" :y="probe.y - 8" text-anchor="middle" class="svg-tiny is-cyan svg-halo">S{{ idx + 1 }}</text>
              </g>
            </template>

            <!-- 阶段 3：两种收尾结果 -->
            <template v-else-if="challengerState.step === 3 && challengerVisual.qualified">
              <template v-if="challengerState.outcome === 'win'">
                <rect x="262" y="92" width="132" height="106" rx="14" class="tr-box is-success" />
                <circle cx="328" cy="144" r="8.5" class="pt-success" />
                <text x="328" y="126" text-anchor="middle" class="svg-node-title is-success">新冠军 #22</text>
                <text x="328" y="167" text-anchor="middle" class="svg-tiny is-success tabular-nums">效率 58% · 达标</text>
                <rect x="248" y="206" width="160" height="22" rx="6" class="tag-pill-bg" />
                <text x="328" y="221" text-anchor="middle" class="svg-tiny is-success">刷新纪录 → 会话结束</text>
              </template>
              <template v-else>
                <path d="M 474 150 Q 354 196 238 152" class="action-arrow is-muted" />
                <rect x="264" y="176" width="168" height="22" rx="6" class="tag-pill-bg" />
                <text x="348" y="191" text-anchor="middle" class="svg-tiny">没刷出 → 接着换下一个中心</text>
              </template>
            </template>

            <text x="320" y="298" text-anchor="middle" class="svg-axis-label">二维参数空间示意图（主目标与约束可行域存在错位边界）</text>
          </svg>

          <!-- ==================== SVG 6: 工作比约束 ==================== -->
          <svg
            v-else-if="activeModuleId === 'workingRatio'"
            class="strategy-svg"
            viewBox="0 0 640 320"
            role="img"
            aria-label="Buneman-Hartree 工作比窗口与得分乘子示意图"
          >
            <!-- 上半：工作比标尺（区间标签放在轨道上方，指针与圆点在轨道内，绝不重叠） -->
            <text x="42" y="30" class="svg-node-title">1. 候选点的工作比 = 电压 ÷ 门槛电压 V_BH</text>
            <text x="598" y="30" text-anchor="end" class="svg-tiny tabular-nums">
              当前 V_BH = {{ wrVisual.vbh.toFixed(1) }} kV · 工作比 = {{ wrVisual.ratio.toFixed(2) }}
            </text>

            <text :x="(42 + wrRatioToX(wrState.low)) / 2" y="56" text-anchor="middle" class="svg-tiny is-danger">低于窗口</text>
            <text :x="(wrRatioToX(wrState.low) + wrRatioToX(wrState.high)) / 2" y="56" text-anchor="middle" class="svg-tiny is-success tabular-nums">
              工作比窗口 [{{ wrState.low.toFixed(2) }}, {{ wrState.high.toFixed(2) }}]
            </text>
            <text :x="(wrRatioToX(wrState.high) + 598) / 2" y="56" text-anchor="middle" class="svg-tiny is-amber">高于窗口</text>

            <rect x="42" y="66" width="556" height="36" rx="10" class="plot-bg" />
            <!-- 左侧欠压区 -->
            <rect x="42" y="66" :width="wrRatioToX(wrState.low) - 42" height="36" rx="10" class="zone-danger" />
            <!-- 中间窗口区 -->
            <rect
              :x="wrRatioToX(wrState.low)"
              y="66"
              :width="Math.max(4, wrRatioToX(wrState.high) - wrRatioToX(wrState.low))"
              height="36"
              class="zone-success"
            />
            <!-- 右侧过压区 -->
            <rect
              :x="wrRatioToX(wrState.high)"
              y="66"
              :width="Math.max(4, 598 - wrRatioToX(wrState.high))"
              height="36"
              rx="10"
              class="zone-amber"
            />

            <!-- 标尺刻度 -->
            <g v-for="r in [0.5, 0.7, 0.9, 1.1, 1.3, 1.5, 1.7]" :key="'wrr'+r">
              <line :x1="wrRatioToX(r)" y1="102" :x2="wrRatioToX(r)" y2="108" class="plot-divider" />
              <text :x="wrRatioToX(r)" y="123" text-anchor="middle" class="svg-tick tabular-nums">{{ r.toFixed(1) }}</text>
            </g>

            <!-- 只标记示例窗口，不能由它推出起振或效率峰值。 -->
            <rect
              :x="wrRatioToX(wrState.low)"
              y="109"
              :width="wrRatioToX(wrState.high) - wrRatioToX(wrState.low)"
              height="4"
              rx="2"
              class="bar-success"
            />
            <text :x="(wrRatioToX(wrState.low) + wrRatioToX(wrState.high)) / 2" y="140" text-anchor="middle" class="svg-tiny is-success">
              经验窗口，不能判定起振
            </text>

            <!-- 当前候选点指针 -->
            <line :x1="wrVisual.needleX" y1="62" :x2="wrVisual.needleX" y2="108" class="needle-line" :class="`is-${wrVisual.tone}`" />
            <circle :cx="wrVisual.needleX" cy="84" r="6.5" :class="`pt-${wrVisual.tone}`" />

            <!-- 下半：采集分乘子对比 -->
            <text x="42" y="164" class="svg-node-title">2. 对候选分数的影响（降分，不淘汰）</text>
            <text x="598" y="164" text-anchor="end" class="svg-tiny tabular-nums">
              乘子 ×{{ wrVisual.multiplier.toFixed(1) }}
            </text>

            <rect x="42" y="182" width="556" height="106" rx="12" class="info-box" />

            <!-- 原始得分条 -->
            <text x="60" y="216" class="svg-legend-key">原始分数（预期提升 × 可行概率）</text>
            <rect x="234" y="201" width="276" height="22" rx="6" class="bar-track" />
            <rect x="234" y="201" width="220" height="22" rx="6" class="bar-primary" />
            <text x="524" y="216" class="svg-legend-val tabular-nums">0.800</text>

            <!-- 乘子后得分条 -->
            <text x="60" y="260" class="svg-legend-key">乘上工作比约束后</text>
            <rect x="234" y="245" width="276" height="22" rx="6" class="bar-track" />
            <rect
              x="234"
              y="245"
              :width="Math.max(12, 220 * wrVisual.multiplier)"
              height="22"
              rx="6"
              :class="wrVisual.multiplier < 1 ? 'bar-amber' : 'bar-success'"
            />
            <text x="524" y="260" class="svg-legend-val tabular-nums" :class="wrVisual.multiplier < 1 ? 'is-amber' : 'is-success'">
              {{ (0.8 * wrVisual.multiplier).toFixed(3) }}
            </text>
          </svg>

          <!-- ==================== SVG 7: 锚定预测 ==================== -->
          <svg
            v-else-if="activeModuleId === 'anchor'"
            class="strategy-svg"
            viewBox="0 0 640 320"
            role="img"
            aria-label="锚定预测局部纠偏频率示意图"
          >
            <defs>
              <marker id="arr-corr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="var(--accent-primary)" />
              </marker>
            </defs>

            <rect x="74" y="28" width="528" height="232" rx="10" class="plot-bg" />

            <!-- 目标频带 [5.72, 5.88] -->
            <rect x="74" :y="anchorFreqToY(5.88)" width="528" :height="anchorFreqToY(5.72) - anchorFreqToY(5.88)" class="zone-success" />
            <text x="84" :y="anchorFreqToY(5.88) + 15" text-anchor="start" class="svg-tiny is-success svg-halo">目标频带 5.72–5.88 GHz</text>

            <!-- 锚定半径区域 [0.45 - r, 0.45 + r] -->
            <rect
              :x="anchorPosToX(0.45 - anchorState.radius)"
              y="28"
              :width="anchorPosToX(0.45 + anchorState.radius) - anchorPosToX(0.45 - anchorState.radius)"
              height="232"
              class="zone-primary"
            />
            <text :x="anchorPosToX(0.45)" y="44" text-anchor="middle" class="svg-tiny is-primary tabular-nums svg-halo">
              锚定范围：离锚点不超过 {{ anchorState.radius.toFixed(2) }}
            </text>

            <!-- 原始有偏 GP 曲线（虚线） -->
            <path :d="anchorVisual.rawPath" class="gp-raw-curve" />
            <text x="588" :y="anchorVisual.rawEndY - 12" text-anchor="end" class="svg-tiny is-amber svg-halo">全局 GP 均值（含偏移）</text>

            <!-- 锚定修正曲线（半径内实线） -->
            <path :d="anchorVisual.anchoredPath" class="gp-curve" />

            <!-- 实测锚点 x0 = 0.45（标签置于曲线下方空区） -->
            <line :x1="anchorPosToX(0.45)" :y1="anchorFreqToY(5.80) + 8" :x2="anchorPosToX(0.45)" :y2="anchorFreqToY(5.70) - 6" class="proj-drop" />
            <circle :cx="anchorPosToX(0.45)" :cy="anchorFreqToY(5.80)" r="7.5" class="pt-success" />
            <text :x="anchorPosToX(0.45)" :y="anchorFreqToY(5.70) + 8" text-anchor="middle" class="svg-tiny is-success svg-halo">
              锚点实测 5.80
            </text>

            <!-- 候选点竖线 -->
            <line :x1="anchorVisual.candX" y1="28" :x2="anchorVisual.candX" y2="260" class="proj-drop" />
            <!-- 原始 GP 预测点 -->
            <circle :cx="anchorVisual.candX" :cy="anchorVisual.rawY" r="6" :class="anchorVisual.inRadius ? 'pt-hollow-amber' : 'pt-amber'" />

            <!-- 若在锚定半径内：画出纠偏箭头和锚定预测点 -->
            <template v-if="anchorVisual.inRadius">
              <line
                :x1="anchorVisual.candX"
                :y1="anchorVisual.rawY + 7"
                :x2="anchorVisual.candX"
                :y2="anchorVisual.anchoredY - 8"
                class="action-arrow"
                marker-end="url(#arr-corr)"
              />
              <circle :cx="anchorVisual.candX" :cy="anchorVisual.anchoredY" r="7.5" class="pt-primary" />
              <text
                :x="anchorVisual.candX + (anchorVisual.candX > 420 ? -12 : 12)"
                :y="anchorVisual.anchoredY + 18"
                :text-anchor="anchorVisual.candX > 420 ? 'end' : 'start'"
                class="svg-node-title is-primary tabular-nums svg-halo"
              >锚定 {{ anchorVisual.anchoredFreq.toFixed(3) }} GHz</text>
              <text
                :x="anchorVisual.candX + (anchorVisual.candX > 420 ? -12 : 12)"
                :y="anchorVisual.rawY - 12"
                :text-anchor="anchorVisual.candX > 420 ? 'end' : 'start'"
                class="svg-tiny is-amber tabular-nums svg-halo"
              >原 GP {{ anchorVisual.rawFreq.toFixed(3) }}</text>
            </template>
            <template v-else>
              <text
                :x="anchorVisual.candX + (anchorVisual.candX > 420 ? -12 : 12)"
                :y="anchorVisual.rawY - 12"
                :text-anchor="anchorVisual.candX > 420 ? 'end' : 'start'"
                class="svg-node-title is-amber tabular-nums svg-halo"
              >退回原 GP {{ anchorVisual.rawFreq.toFixed(3) }} GHz</text>
            </template>

            <!-- 坐标轴 -->
            <g v-for="f in [6.04, 5.92, 5.80, 5.68, 5.56]" :key="'af'+f">
              <text x="66" :y="anchorFreqToY(f) + 4" text-anchor="end" class="svg-tick tabular-nums">{{ f.toFixed(2) }}</text>
            </g>
            <text x="22" y="144" text-anchor="middle" transform="rotate(-90 22 144)" class="svg-axis-label">预测频率 (GHz)</text>
            <text x="338" y="294" text-anchor="middle" class="svg-axis-label">归一化参数坐标（离锚点的最大位移 = {{ anchorVisual.dist.toFixed(2) }}）</text>
          </svg>

          <!-- ==================== SVG 9: 常规选点（信赖域 + 打分） ==================== -->
          <svg
            v-else-if="activeModuleId === 'trust'"
            class="strategy-svg"
            viewBox="0 0 640 320"
            role="img"
            aria-label="固定半径的信赖域、卡住的计数与候选池示意图"
          >
            <defs>
              <clipPath id="trust-clip"><rect x="40" y="28" width="392" height="236" rx="10" /></clipPath>
            </defs>

            <!-- 左：两个参数的投影，中间的虚线框就是信赖域 -->
            <rect x="40" y="28" width="392" height="236" rx="10" class="plot-bg" />
            <g class="plot-grid">
              <line v-for="t in [0.25, 0.5, 0.75]" :key="'tx' + t" :x1="40 + t * 392" y1="28" :x2="40 + t * 392" y2="264" />
              <line v-for="t in [0.25, 0.5, 0.75]" :key="'ty' + t" x1="40" :y1="28 + t * 236" x2="432" :y2="28 + t * 236" />
            </g>
            <text x="236" y="292" text-anchor="middle" class="svg-axis-label">两个优化参数的投影（归一化 0 → 1）</text>
            <text x="26" y="146" text-anchor="middle" transform="rotate(-90 26 146)" class="svg-axis-label">参数 B</text>

            <!-- 已经仿真过的点（灰圈），这一步不再选它们 -->
            <circle v-for="(p, i) in trustVisual.evaluated" :key="'ev' + i" :cx="p.x" :cy="p.y" r="4" class="pt-hollow" />

            <g clip-path="url(#trust-clip)">
              <!-- 主搜索的信赖域框：半径固定 0.35；会话里压暗 -->
              <g :class="{ 'is-dim': trustVisual.inSession }">
                <!-- 敏感方向：过中心的两条直线；方向点落在 0.25 / 0.5 / 0.85 倍半径处 -->
                <line
                  v-for="(d, i) in trustVisual.mainLines"
                  :key="'dl' + i"
                  :x1="d.x1"
                  :y1="d.y1"
                  :x2="d.x2"
                  :y2="d.y2"
                  class="direction-line"
                />
                <rect
                  :x="trustVisual.mainBox.x"
                  :y="trustVisual.mainBox.y"
                  :width="trustVisual.mainBox.w"
                  :height="trustVisual.mainBox.h"
                  class="tr-box"
                />
              </g>

              <!-- 会话里：换一个中心，用一个更小的方框 -->
              <rect
                v-if="trustVisual.inSession"
                :x="trustVisual.box.x"
                :y="trustVisual.box.y"
                :width="trustVisual.box.w"
                :height="trustVisual.box.h"
                class="tr-box is-amber"
              />

              <!-- 覆盖点（青）和方向点（琥珀） -->
              <circle v-for="(p, i) in trustVisual.coverage" :key="'cv' + i" :cx="p.x" :cy="p.y" r="3.5" class="pt-cyan" />
              <circle v-for="(p, i) in trustVisual.directionPoints" :key="'dp' + i" :cx="p.x" :cy="p.y" r="4" class="pt-amber" />

              <!-- 本步选中的点 -->
              <circle :cx="trustVisual.picked.x" :cy="trustVisual.picked.y" r="9" class="pt-primary-halo" />
              <circle :cx="trustVisual.picked.x" :cy="trustVisual.picked.y" r="5" class="pt-primary" />
            </g>
            <!-- 字的位置：会话里的小方框太挤，字放到方框上方；平时跟着点走 -->
            <text
              v-if="trustVisual.inSession"
              :x="trustVisual.sessionCenter.x"
              :y="trustVisual.box.y - 7"
              text-anchor="middle"
              class="svg-tiny is-primary svg-halo"
            >本步选中</text>
            <text
              v-else
              :x="trustVisual.picked.x + (trustVisual.picked.x > 300 ? -12 : 12)"
              :y="trustVisual.picked.y + 4"
              :text-anchor="trustVisual.picked.x > 300 ? 'end' : 'start'"
              class="svg-tiny is-primary svg-halo"
            >本步选中</text>

            <!-- 主搜索的中心；会话里另有一个换到的中心 -->
            <circle cx="236" cy="146" r="6.5" class="pt-center" :class="{ 'is-dim': trustVisual.inSession }" />
            <circle
              v-if="trustVisual.inSession"
              :cx="trustVisual.sessionCenter.x"
              :cy="trustVisual.sessionCenter.y"
              r="6.5"
              class="pt-amber"
            />
            <text x="236" y="259" text-anchor="middle" class="svg-node-title svg-halo" :class="trustVisual.inSession ? 'is-amber' : 'is-primary'">
              {{ trustVisual.inSession ? trustVisual.sessionLabel : trustState.hasFeasible ? "中心：当前最佳可行点" : "示例中心：近可行点" }}
            </text>

            <!-- 右：半径、计数、最近几步、打分规则 -->
            <rect x="452" y="28" width="170" height="236" rx="12" class="info-box" />
            <text x="468" y="54" class="svg-node-title">信赖域半径</text>
            <text x="606" y="56" text-anchor="end" class="svg-big tabular-nums">0.35</text>
            <text x="468" y="82" class="svg-tiny">固定不变，成败都不动</text>
            <text x="468" y="100" class="svg-tiny">会话里另用 0.175 / 0.0875</text>

            <text x="468" y="132" class="svg-legend-key">连续没进步</text>
            <circle
              v-for="k in 4"
              :key="'tf' + k"
              :cx="552 + (k - 1) * 14"
              cy="128"
              r="5"
              :class="k <= trustState.failures ? 'pt-danger' : 'pt-hollow'"
            />
            <text x="468" y="157" class="svg-legend-key">没换成的会话</text>
            <circle
              v-for="k in 3"
              :key="'sf' + k"
              :cx="566 + (k - 1) * 14"
              cy="153"
              r="5"
              :class="k <= trustState.sessionsFailed ? 'pt-amber' : 'pt-hollow'"
            />

            <line x1="468" y1="167" x2="606" y2="167" class="plot-divider" />
            <text x="468" y="184" class="svg-node-title">最近几步</text>
            <text x="606" y="184" text-anchor="end" class="svg-tiny">{{ trustVisual.recent.length ? "方格悬停看详情" : "还没走" }}</text>
            <g v-for="(h, i) in trustVisual.recent" :key="'h' + i">
              <rect
                :x="468 + i * 18"
                y="190"
                width="14"
                height="12"
                rx="3"
                :class="h.inSession ? 'hist-session' : h.event === 'stuck' ? 'hist-arm' : h.improved ? 'hist-hit' : 'hist-miss'"
              />
              <title>{{ h.tip }}</title>
            </g>

            <line x1="468" y1="211" x2="606" y2="211" class="plot-divider" />
            <text x="468" y="227" class="svg-sub-label">{{ trustState.hasFeasible ? "预期提升 × 可行概率" : "只比可行概率" }}</text>
            <text x="468" y="241" class="svg-tiny">{{ trustState.hasFeasible ? "两者相乘得分数" : "先找最可能达标的点" }}</text>
            <text x="468" y="255" class="svg-tiny">平局先比可行概率</text>
          </svg>

          <!-- ==================== SVG 8: LLM 助手全流程 ==================== -->
          <svg
            v-else-if="activeModuleId === 'llm'"
            class="strategy-svg"
            viewBox="0 0 640 320"
            role="img"
            aria-label="LLM 助手在混合 BO 中的四个介入点示意图"
          >
            <defs>
              <marker id="arr-llm" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 1 1.5 L 8.5 5 L 1 8.5 z" fill="var(--accent-primary)" />
              </marker>
            </defs>

            <!-- 子模式 1：开跑前体检 -->
            <template v-if="llmState.stage === 'precheck'">
              <rect x="22" y="42" width="154" height="118" rx="12" class="node-box" />
              <text x="99" y="72" text-anchor="middle" class="svg-node-title">输入信息</text>
              <text x="99" y="96" text-anchor="middle" class="svg-node-sub">CST 建模历史树</text>
              <text x="99" y="116" text-anchor="middle" class="svg-node-sub">优化变量边界表</text>
              <text x="99" y="136" text-anchor="middle" class="svg-node-sub">目标与频率带</text>

              <line x1="176" y1="101" x2="210" y2="101" class="flow-edge is-active" marker-end="url(#arr-llm)" />

              <rect x="214" y="24" width="204" height="72" rx="12" class="node-box is-primary-tint" />
              <text x="316" y="50" text-anchor="middle" class="svg-node-title is-primary">LLM 语义识别（1 次调用）</text>
              <text x="316" y="70" text-anchor="middle" class="svg-node-sub">认出 6 个物理角色 + 规律库绑定</text>
              <text x="316" y="86" text-anchor="middle" class="svg-tiny">拿不准的留空，不硬猜</text>

              <rect x="214" y="112" width="204" height="86" rx="12" class="node-box is-cyan" />
              <text x="316" y="138" text-anchor="middle" class="svg-node-title">确定性脚本校验（3 项）</text>
              <text x="316" y="158" text-anchor="middle" class="svg-node-sub">① 半径次序 r_c &lt; r_a &lt; r_cav</text>
              <text x="316" y="176" text-anchor="middle" class="svg-node-sub">② 电压对工作比窗口覆盖率</text>
              <text x="316" y="192" text-anchor="middle" class="svg-node-sub">③ 基准值距边界 &lt; 5% 提醒</text>

              <line x1="418" y1="101" x2="452" y2="101" class="flow-edge is-active" marker-end="url(#arr-llm)" />

              <rect x="456" y="38" width="162" height="58" rx="11" class="node-box is-success" />
              <text x="537" y="63" text-anchor="middle" class="svg-node-title">无发现：直接启动</text>
              <text x="537" y="81" text-anchor="middle" class="svg-node-sub">角色回填并按工程保存</text>

              <rect x="456" y="116" width="162" height="72" rx="11" class="node-box is-amber" />
              <text x="537" y="140" text-anchor="middle" class="svg-node-title">有发现：弹窗确认</text>
              <text x="537" y="158" text-anchor="middle" class="svg-node-sub">跳过照常跑 / 回去修改</text>
              <text x="537" y="176" text-anchor="middle" class="svg-tiny">只报告，不自动改配置</text>

              <rect x="22" y="226" width="596" height="68" rx="12" class="info-box" />
              <text x="42" y="253" class="svg-node-title">零仿真代价防呆机制</text>
              <text x="42" y="275" class="svg-node-sub">点“启动”后、建任务之前执行；选“回去修改”不创建数据库记录，表单参数完整保留。</text>
            </template>

            <!-- 子模式 2：铺开与联合扰动后的开局建议 -->
            <template v-else-if="llmState.stage === 'warmStart'">
              <rect x="22" y="34" width="144" height="84" rx="12" class="node-box is-primary-tint" />
              <text x="94" y="64" text-anchor="middle" class="svg-node-title is-primary">先仿真基准点</text>
              <text x="94" y="84" text-anchor="middle" class="svg-node-sub">再铺开、联合扰动</text>
              <text x="94" y="102" text-anchor="middle" class="svg-tiny">（计入本次预算）</text>

              <line x1="166" y1="76" x2="198" y2="76" class="flow-edge is-active" marker-end="url(#arr-llm)" />

              <rect x="202" y="22" width="214" height="108" rx="12" class="node-box" />
              <text x="309" y="48" text-anchor="middle" class="svg-node-title">提供给大模型的资料</text>
              <text x="309" y="69" text-anchor="middle" class="svg-node-sub">① 管型结构与工作比窗口</text>
              <text x="309" y="88" text-anchor="middle" class="svg-node-sub">② 规律库 &amp; 归档方向表</text>
              <text x="309" y="107" text-anchor="middle" class="svg-node-sub">③ 本轮已完成的开局仿真结果</text>
              <text x="309" y="122" text-anchor="middle" class="svg-tiny">（对照时按指定清单提供）</text>

              <line x1="416" y1="76" x2="448" y2="76" class="flow-edge is-active" marker-end="url(#arr-llm)" />

              <rect x="452" y="26" width="166" height="100" rx="12" class="node-box is-amber" />
              <text x="535" y="54" text-anchor="middle" class="svg-node-title">输出 N 个开局设计</text>
              <text x="535" y="75" text-anchor="middle" class="svg-node-sub">要求含 1 个保险设计</text>
              <text x="535" y="94" text-anchor="middle" class="svg-node-sub">其余分布在不同几何区</text>
              <text x="535" y="113" text-anchor="middle" class="svg-tiny">越界/缺参自动丢弃</text>

              <rect x="22" y="160" width="596" height="130" rx="12" class="info-box" />
              <text x="42" y="188" class="svg-node-title">默认 12 个铺开名额中，最后 4 个留给 LLM（基准与联合扰动另计）</text>
              <g v-for="slot in 12" :key="'ws'+slot">
                <rect
                  :x="42 + (slot - 1) * 47"
                  y="206"
                  width="40"
                  height="42"
                  rx="8"
                  :class="slot > 8 ? 'slot-amber' : 'slot-cyan'"
                />
                <text :x="62 + (slot - 1) * 47" y="225" text-anchor="middle" class="svg-tiny tabular-nums">{{ slot }}</text>
                <text :x="62 + (slot - 1) * 47" y="241" text-anchor="middle" class="svg-tiny">
                  {{ slot > 8 ? '建议' : '铺开' }}
                </text>
              </g>
              <text x="42" y="274" class="svg-node-sub">模型不可用或建议不足时，保留相应的原铺开点，仿真预算不变。</text>
            </template>

            <!-- 子模式 3：搜索阶段留名额（互动时间轴） -->
            <template v-else-if="llmState.stage === 'quota'">
              <text x="26" y="34" class="svg-node-title">
                搜索阶段步序时间轴（每 {{ llmState.every }} 步留 1 个名额，共 {{ llmState.count }} 个）
              </text>
              <text x="614" y="34" text-anchor="end" class="svg-tiny is-success">
                {{ llmState.feasibleAt <= 30 ? `假设第 ${llmState.feasibleAt} 步首次找到可行点` : '全程尚无可行点' }}
              </text>

              <!-- 默认 30 个搜索步，两行各 15 个 -->
              <g v-for="item in quotaTimeline" :key="'q'+item.step">
                <rect
                  :x="item.x"
                  :y="item.y"
                  width="36"
                  height="46"
                  rx="8"
                  :class="item.isQuota ? `slot-quota-${item.roleKey}` : 'slot-gp'"
                />
                <text :x="item.x + 18" :y="item.y + 18" text-anchor="middle" class="svg-tiny tabular-nums">S{{ item.step }}</text>
                <text :x="item.x + 18" :y="item.y + 35" text-anchor="middle" class="svg-tiny" :class="item.isQuota ? 'is-bold' : ''">
                  {{ item.isQuota ? item.roleLabel : 'GP' }}
                </text>
                <!-- 首次可行点小标记 -->
                <circle v-if="item.step === llmState.feasibleAt" :cx="item.x + 30" :cy="item.y + 6" r="4.5" class="pt-success" />
              </g>

              <!-- 下方闭环说明：成绩单 + GP 裁判 -->
              <rect x="22" y="172" width="292" height="124" rx="12" class="info-box" />
              <text x="38" y="198" class="svg-node-title is-amber">每次让大模型做什么</text>
              <text x="38" y="220" class="svg-node-sub">• 没有可行点时：要它提“修正”</text>
              <text x="38" y="240" class="svg-node-sub">• 有了可行点：奇数个要“改进”、偶数个要“探索”</text>
              <text x="38" y="260" class="svg-node-sub">• 每次附上预期和仿真的成绩单</text>
              <text x="38" y="280" class="svg-tiny">≥3 个同向偏差时提示模型先修正系统误差</text>

              <rect x="326" y="172" width="292" height="124" rx="12" class="info-box" />
              <text x="342" y="198" class="svg-node-title is-primary">名额点直接送 CST + GP 顺手打分</text>
              <text x="342" y="220" class="svg-node-sub">• 名额点直接送 CST 仿真，不改信赖域计数</text>
              <text x="342" y="240" class="svg-node-sub">• GP 顺手记下它在候选池里的名次和可行概率</text>
              <text x="342" y="260" class="svg-node-sub">• 点开这个点的“详情”能看到</text>
              <text x="342" y="280" class="svg-tiny">超时或越界时，这一步退回常规选点并记日志</text>
            </template>

            <!-- 子模式 4：收尾复盘报告 -->
            <template v-else>
              <rect x="26" y="34" width="176" height="118" rx="12" class="node-box" />
              <text x="114" y="64" text-anchor="middle" class="svg-node-title">触发条件（全满足）</text>
              <text x="114" y="88" text-anchor="middle" class="svg-node-sub">LLM 与复盘开关均开</text>
              <text x="114" y="108" text-anchor="middle" class="svg-node-sub">已跑完开局设计阶段</text>
              <text x="114" y="128" text-anchor="middle" class="svg-node-sub">存在至少 1 个达标点</text>

              <line x1="202" y1="93" x2="234" y2="93" class="flow-edge is-active" marker-end="url(#arr-llm)" />

              <rect x="238" y="34" width="180" height="118" rx="12" class="node-box is-primary-tint" />
              <text x="328" y="64" text-anchor="middle" class="svg-node-title is-primary">后台异步分析</text>
              <text x="328" y="88" text-anchor="middle" class="svg-node-sub">汇总基准 vs 最优参数差</text>
              <text x="328" y="108" text-anchor="middle" class="svg-node-sub">提取全量灵敏度方向</text>
              <text x="328" y="128" text-anchor="middle" class="svg-node-sub">核对手册、教材与论文</text>

              <line x1="418" y1="93" x2="450" y2="93" class="flow-edge is-active" marker-end="url(#arr-llm)" />

              <rect x="454" y="34" width="160" height="118" rx="12" class="node-box is-success" />
              <text x="534" y="64" text-anchor="middle" class="svg-node-title">写入任务记录</text>
              <text x="534" y="88" text-anchor="middle" class="svg-node-sub">优化成效与物理成因</text>
              <text x="534" y="108" text-anchor="middle" class="svg-node-sub">失败模式与下轮建议</text>
              <text x="534" y="128" text-anchor="middle" class="svg-node-sub">标明出处和假设</text>

              <rect x="26" y="182" width="588" height="108" rx="12" class="info-box" />
              <text x="46" y="212" class="svg-node-title">在联合优化页顶部「任务记录」抽屉查看</text>
              <text x="46" y="236" class="svg-node-sub">复盘在任务终态之后后台生成，不阻塞主任务完成状态。抽屉打开时自动刷新目录，</text>
              <text x="46" y="258" class="svg-node-sub">体检、规律绑定、开局设计、历次名额建议和收尾复盘按时间线集中归档，支持查看回复、推理与提示词。</text>
            </template>
          </svg>
        </div>

        <!-- ==================== 交互控制器坞 ==================== -->
        <div class="control-dock">
          <!-- 控制器 1：全流程协作 -->
          <template v-if="activeModuleId === 'overview'">
            <div class="ctrl-row">
              <span class="ctrl-label">模拟当前所处阶段</span>
              <SegmentedToggle
                v-model="overviewState.stage"
                :options="OVERVIEW_STAGE_OPTIONS"
                size="small"
                aria-label="模拟当前所处阶段"
              />
            </div>
            <div v-if="overviewState.stage.startsWith('search')" class="ctrl-toggles">
              <label class="toggle-chip">
                <n-switch v-model:value="overviewState.quotaOn" size="small" />
                <span>开了 LLM 名额（每 5 步 1 个）</span>
              </label>
              <label class="toggle-chip">
                <n-switch v-model:value="overviewState.hitQuota" size="small" :disabled="!overviewState.quotaOn" />
                <span>本步命中 LLM 名额</span>
              </label>
              <label v-if="overviewState.stage === 'search_infeasible'" class="toggle-chip">
                <n-switch v-model:value="overviewState.hitBand" size="small" />
                <span>存在近带点（模块 1）</span>
              </label>
              <label v-if="overviewState.stage === 'search_feasible'" class="toggle-chip">
                <n-switch v-model:value="overviewState.hitChallenger" size="small" />
                <span>处于换中心会话</span>
              </label>
              <label v-if="overviewState.stage === 'search_feasible'" class="toggle-chip">
                <n-switch v-model:value="overviewState.useLock" size="small" />
                <span>模块 2 锁频</span>
              </label>
              <label class="toggle-chip">
                <n-switch v-model:value="overviewState.useAnchor" size="small" />
                <span>锚定预测</span>
              </label>
              <label class="toggle-chip">
                <n-switch v-model:value="overviewState.useWr" size="small" />
                <span>工作比约束</span>
              </label>
            </div>
          </template>

          <!-- 控制器 2：混合开局 -->
          <template v-else-if="activeModuleId === 'opening'">
            <div class="ctrl-grid-2">
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>铺开点数（开局设计）</span>
                  <strong class="tabular-nums">{{ openingState.hybridRandom }}</strong>
                </div>
                <n-slider v-model:value="openingState.hybridRandom" :min="4" :max="14" :step="1" />
              </div>
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>LLM 开局建议数</span>
                  <strong class="tabular-nums">{{ openingState.llmEnabled ? Math.min(openingState.warmCount, openingState.hybridRandom) : 0 }}</strong>
                </div>
                <n-slider
                  v-model:value="openingState.warmCount"
                  :min="1"
                  :max="Math.min(6, openingState.hybridRandom)"
                  :step="1"
                  :disabled="!openingState.llmEnabled"
                />
              </div>
            </div>
            <div class="ctrl-toggles">
              <label class="toggle-chip">
                <n-switch v-model:value="openingState.llmEnabled" size="small" />
                <span>开启 LLM 开局设计（占用铺开名额）</span>
              </label>
              <label class="toggle-chip">
                <n-switch v-model:value="openingState.pinnedEdge" size="small" />
                <span>模拟阴极基准值贴着上限（观察联合扰动跳过）</span>
              </label>
            </div>
          </template>

          <!-- 控制器 3：模块 1 进带 -->
          <template v-else-if="activeModuleId === 'band'">
            <div class="ctrl-row">
              <span class="ctrl-label">切换演示支线</span>
              <SegmentedToggle
                v-model="bandState.mode"
                :options="BAND_MODE_OPTIONS"
                size="small"
                aria-label="切换演示支线"
              />
            </div>
            <div v-if="bandState.mode === 'pullIn'" class="ctrl-grid-2">
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>当前活点主峰频率</span>
                  <strong class="tabular-nums">{{ bandState.curFreq.toFixed(2) }} GHz</strong>
                </div>
                <n-slider v-model:value="bandState.curFreq" :min="5.58" :max="6.04" :step="0.01" />
              </div>
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>离带多远还算近</span>
                  <strong class="tabular-nums">{{ bandState.reach.toFixed(2) }} GHz</strong>
                </div>
                <n-slider v-model:value="bandState.reach" :min="0.06" :max="0.24" :step="0.01" />
              </div>
            </div>
            <div v-else class="ctrl-grid-2">
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>起振修复：门槛电压的倍数</span>
                  <strong class="tabular-nums">{{ bandState.ratio.toFixed(2) }} × V_BH</strong>
                </div>
                <n-slider v-model:value="bandState.ratio" :min="1.0" :max="1.35" :step="0.05" />
              </div>
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>管型腔数 N（σ = 0.85 − 3.83/N）</span>
                  <strong class="tabular-nums">{{ bandState.cavities }} 腔</strong>
                </div>
                <SegmentedToggle
                  v-model="bandState.cavities"
                  :options="RESCUE_CAVITY_OPTIONS"
                  size="small"
                  aria-label="管型腔数"
                />
              </div>
            </div>
            <p class="ctrl-hint"><span>这个 σ 值的把握</span>{{ sigmaHint }}</p>
          </template>

          <!-- 控制器 4：模块 2 锁频 -->
          <template v-else-if="activeModuleId === 'lock'">
            <div class="ctrl-grid-2">
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>锁频余量（默认带宽的 1/8）</span>
                  <strong class="tabular-nums">{{ lockState.margin.toFixed(3) }} GHz</strong>
                </div>
                <n-slider v-model:value="lockState.margin" :min="0" :max="0.04" :step="0.005" />
              </div>
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>软限制：出带多远以内不砍</span>
                  <strong class="tabular-nums">{{ lockState.softOn ? `${lockState.soft.toFixed(2)} GHz` : "关闭（硬砍）" }}</strong>
                </div>
                <n-slider v-model:value="lockState.soft" :min="0.02" :max="0.10" :step="0.01" :disabled="!lockState.softOn" />
              </div>
            </div>
            <div class="ctrl-toggles">
              <label class="toggle-chip">
                <n-switch v-model:value="lockState.softOn" size="small" />
                <span>开启软限制</span>
              </label>
              <label class="toggle-chip">
                <n-switch v-model:value="lockState.isRestart" size="small" />
                <span>模拟本步为全域重启步</span>
              </label>
              <label class="toggle-chip">
                <n-switch v-model:value="lockState.restartFree" size="small" :disabled="!lockState.isRestart" />
                <span>重启步不锁频</span>
              </label>
            </div>
          </template>

          <!-- 控制器 5：挑战者 -->
          <template v-else-if="activeModuleId === 'challenger'">
            <div class="ctrl-row">
              <span class="ctrl-label">演进步骤</span>
              <SegmentedToggle
                v-model="challengerState.step"
                :options="CHALLENGER_STEP_OPTIONS"
                size="small"
                aria-label="演进步骤"
              />
            </div>
            <div class="ctrl-grid-2">
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>当挑战者的门槛</span>
                  <strong class="tabular-nums">+{{ challengerState.margin }}%</strong>
                </div>
                <n-slider v-model:value="challengerState.margin" :min="10" :max="40" :step="5" />
              </div>
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>连搜步数</span>
                  <strong class="tabular-nums">{{ challengerState.steps }} 步</strong>
                </div>
                <n-slider v-model:value="challengerState.steps" :min="1" :max="5" :step="1" />
              </div>
            </div>
            <div v-if="challengerState.step === 3" class="ctrl-row">
              <span class="ctrl-label">模拟收尾情况</span>
              <SegmentedToggle
                v-model="challengerState.outcome"
                :options="CHALLENGER_OUTCOME_OPTIONS"
                size="small"
                aria-label="模拟收尾情况"
              />
            </div>
          </template>

          <!-- 控制器 6：工作比约束 -->
          <template v-else-if="activeModuleId === 'workingRatio'">
            <div class="ctrl-row">
              <span class="ctrl-label">快捷示例点</span>
              <div class="preset-btns">
                <button type="button" class="mini-preset" @click="applyWrPreset(370, 11.0)">低于窗口</button>
                <button type="button" class="mini-preset" @click="applyWrPreset(510, 11.2)">窗口内</button>
                <button type="button" class="mini-preset" @click="applyWrPreset(620, 12.4)">高于窗口</button>
              </div>
            </div>
            <div class="ctrl-grid-2">
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>候选电压 Va</span>
                  <strong class="tabular-nums">{{ wrState.va }} kV</strong>
                </div>
                <n-slider v-model:value="wrState.va" :min="320" :max="660" :step="5" />
              </div>
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>候选阴极半径 r_c</span>
                  <strong class="tabular-nums">{{ wrState.rc.toFixed(1) }} mm</strong>
                </div>
                <n-slider v-model:value="wrState.rc" :min="9.0" :max="13.5" :step="0.1" />
              </div>
            </div>
            <div class="ctrl-toggles">
              <SegmentedToggle
                v-model="wrState.throughout"
                :options="WR_THROUGHOUT_OPTIONS"
                size="small"
                aria-label="工作比约束生效范围"
              />
              <label class="toggle-chip">
                <n-switch v-model:value="wrState.hasFeasible" size="small" />
                <span>模拟已有可行点</span>
              </label>
            </div>
          </template>

          <!-- 控制器 7：锚定预测 -->
          <template v-else-if="activeModuleId === 'anchor'">
            <div class="ctrl-grid-2">
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>候选点位置 x*（锚点在 0.45）</span>
                  <strong class="tabular-nums">{{ anchorState.candX.toFixed(2) }}</strong>
                </div>
                <n-slider v-model:value="anchorState.candX" :min="0.10" :max="0.90" :step="0.01" />
              </div>
              <div class="ctrl-slider-item">
                <div class="ctrl-slider-head">
                  <span>锚定半径（归一化）</span>
                  <strong class="tabular-nums">{{ anchorState.radius.toFixed(2) }}</strong>
                </div>
                <n-slider v-model:value="anchorState.radius" :min="0.10" :max="0.35" :step="0.05" />
              </div>
            </div>
          </template>

          <!-- 控制器 9：常规选点（信赖域） -->
          <template v-else-if="activeModuleId === 'trust'">
            <div class="ctrl-row">
              <span class="ctrl-label">模拟接下来每一步的结果</span>
              <div class="preset-btns">
                <template v-if="!trustVisual.inSession">
                  <button type="button" class="mini-preset is-success" @click="trustNext(true)">有进步</button>
                  <button type="button" class="mini-preset" @click="trustNext(false)">没进步</button>
                  <button
                    type="button"
                    class="mini-preset"
                    :disabled="trustState.log.length >= 60"
                    @click="trustRunToStall"
                  >一直没进步，直到卡住</button>
                </template>
                <template v-else>
                  <button type="button" class="mini-preset is-success" @click="trustSessionHit(true)">会话里刷出最佳</button>
                  <button type="button" class="mini-preset" @click="trustSessionHit(false)">会话步没刷出</button>
                </template>
                <button type="button" class="mini-preset" :disabled="!trustState.log.length" @click="trustUndo">撤销一步</button>
                <button type="button" class="mini-preset" :disabled="!trustState.log.length" @click="trustReset">重置</button>
              </div>
            </div>
            <div class="ctrl-toggles">
              <SegmentedToggle
                v-model="trustState.centerKind"
                :options="TRUST_CENTER_OPTIONS"
                size="small"
                aria-label="卡住后拿什么当中心"
              />
              <label class="toggle-chip">
                <n-switch v-model:value="trustState.hasFeasible" size="small" />
                <span>模拟已有可行点（看中心怎么取、分数怎么算）</span>
              </label>
            </div>
          </template>

          <!-- 控制器 8：LLM 助手 -->
          <template v-else-if="activeModuleId === 'llm'">
            <div class="ctrl-row">
              <span class="ctrl-label">查看介入点</span>
              <SegmentedToggle
                v-model="llmState.stage"
                :options="LLM_STAGE_OPTIONS"
                size="small"
                aria-label="查看介入点"
              />
            </div>
            <template v-if="llmState.stage === 'quota'">
              <div class="ctrl-grid-2">
                <div class="ctrl-slider-item">
                  <div class="ctrl-slider-head">
                    <span>共几个名额</span>
                    <strong class="tabular-nums">{{ llmState.count }} 个</strong>
                  </div>
                  <n-slider v-model:value="llmState.count" :min="1" :max="8" :step="1" />
                </div>
                <div class="ctrl-slider-item">
                  <div class="ctrl-slider-head">
                    <span>每隔几个搜索步留 1 个</span>
                    <strong class="tabular-nums">每 {{ llmState.every }} 步</strong>
                  </div>
                  <n-slider v-model:value="llmState.every" :min="2" :max="8" :step="1" />
                </div>
              </div>
              <div class="ctrl-row">
                <span class="ctrl-label">首次可行点出现时机</span>
                <SegmentedToggle
                  v-model="llmState.feasibleAt"
                  :options="LLM_FEASIBLE_AT_OPTIONS"
                  size="small"
                  aria-label="首次可行点出现时机"
                />
              </div>
            </template>
          </template>
        </div>

        <!-- ==================== 真实运行：任务记录里每一步是谁出的点（只在总览页签） ==================== -->
        <div v-if="activeModuleId === 'overview'" class="run-tray">
          <div class="run-head">
            <div class="run-title">
              <h4>真实运行里，每一步是谁出的点</h4>
              <span>从任务记录里读出来，不另存；接力任务的点号接着上一次往下编</span>
            </div>
            <n-select
              :value="realRun.id"
              :options="realRun.options"
              :loading="realRun.loadingList"
              size="small"
              class="run-select"
              placeholder="选一个优化任务"
              @update:value="loadRealRun"
            />
          </div>
          <div v-if="realRun.loading" class="tray-note">读取中</div>
          <div v-else-if="realRun.error" class="tray-note is-danger">{{ realRun.error }}</div>
          <div v-else-if="!realRun.points.length" class="tray-note">{{ realRun.note || "选一个任务，看它每一步的来源" }}</div>
          <template v-else>
            <div class="run-strip">
              <div
                v-for="p in realRun.points"
                :key="p.gen"
                class="run-cell"
                :class="[`is-${p.kind}`, `is-${p.status || 'unknown'}`, { 'is-out': p.inBand === false }]"
                :title="runTip(p)"
              >
                <span class="run-kind">{{ RUN_MARKS[p.kind] || "?" }}</span>
                <span class="run-gen tabular-nums">{{ p.gen }}</span>
              </div>
            </div>
            <p class="run-summary">{{ realRunSummary }}</p>
            <p v-if="realRun.note" class="tray-note">{{ realRun.note }}</p>
            <div class="run-legend">
              <span v-for="item in RUN_KINDS" :key="item.kind" class="run-legend-item">
                <i class="run-swatch" :class="`is-${item.kind}`"></i>{{ item.label }}
              </span>
              <span class="run-legend-item"><i class="run-swatch is-feasible"></i>可行</span>
              <span class="run-legend-item"><i class="run-swatch is-out"></i>实测出带</span>
            </div>
          </template>
        </div>
      </div>

      <!-- ==================== 右侧：解析、推演结果与配置对照 ==================== -->
      <aside class="info-column">
        <!-- 实时推演结论卡 -->
        <div class="outcome-card" :class="`is-${liveOutcome.tone}`">
          <div class="outcome-head">
            <span class="outcome-kicker">当前交互示例结论</span>
            <strong>{{ liveOutcome.title }}</strong>
          </div>
          <p>{{ liveOutcome.detail }}</p>
        </div>

        <!-- 依据：这个模块验证到哪一步 -->
        <div class="evidence-tray" :class="`is-${currentModule.evidence.level}`">
          <div class="evidence-head">
            <span class="evidence-chip">依据 · {{ EVIDENCE_LABELS[currentModule.evidence.level] }}</span>
            <span class="evidence-date">{{ EVIDENCE_DATE }}</span>
          </div>
          <p>{{ currentModule.evidence.text }}</p>
        </div>

        <!-- 原理与触发边界 -->
        <div class="info-tray">
          <h4>机制要点与触发边界</h4>
          <ul class="info-list">
            <li v-for="point in currentModule.points" :key="point">{{ point }}</li>
          </ul>
        </div>

        <!-- 术语 -->
        <div v-if="currentTerms.length" class="info-tray">
          <h4>这里用到的词</h4>
          <dl class="term-list">
            <div v-for="item in currentTerms" :key="item.term" class="term-item">
              <dt>{{ item.term }}</dt>
              <dd>{{ item.def }}</dd>
            </div>
          </dl>
        </div>

        <!-- 对应配置项：写界面上的原文和所在的位置 -->
        <div class="info-tray">
          <h4>在联合优化页的哪里</h4>
          <dl class="config-list">
            <div v-for="cfg in currentModule.configs" :key="cfg.label + cfg.where" class="config-item">
              <dt>
                <span>{{ cfg.label }}</span>
                <span class="config-where" :class="{ 'is-fixed': cfg.where === '内置' }">{{ cfg.where }}</span>
              </dt>
              <dd>{{ cfg.desc }}</dd>
            </div>
          </dl>
          <p class="tray-note">位置都在联合优化页的「算法与超参数」页签，驱动算法选混合 BO 时出现。</p>
        </div>
      </aside>
    </div>
  </section>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted, nextTick } from "vue";
import { useRoute } from "vue-router";
import SegmentedToggle from "./SegmentedToggle.vue";

const OVERVIEW_STAGE_OPTIONS = [
  { label: "开局期", value: "opening" },
  { label: "搜索 · 无可行点", value: "search_infeasible" },
  { label: "搜索 · 已有可行点", value: "search_feasible" },
  { label: "搜索结束", value: "confirm" },
];
const BAND_MODE_OPTIONS = [
  { label: "活点拉进带 (优先)", value: "pullIn" },
  { label: "死点起振修复 (其次)", value: "rescue" },
];
const CHALLENGER_STEP_OPTIONS = [
  { label: "① 连续 4 步没进步", value: 1 },
  { label: "② 切中心连搜", value: 2 },
  { label: "③ 结束结算", value: 3 },
];
const CHALLENGER_OUTCOME_OPTIONS = [
  { label: "中途刷出更优可行点", value: "win" },
  { label: "步数用完未刷出", value: "miss" },
];
const WR_THROUGHOUT_OPTIONS = [
  { label: "全程生效", value: true },
  { label: "只在有可行点之前", value: false },
];
const LLM_STAGE_OPTIONS = [
  { label: "① 体检", value: "precheck" },
  { label: "② 开局建议", value: "warmStart" },
  { label: "③ 搜索名额", value: "quota" },
  { label: "④ 收尾复盘", value: "report" },
];
const LLM_FEASIBLE_AT_OPTIONS = [
  { label: "第 3 步（早期达标）", value: 3 },
  { label: "第 8 步（中期达标）", value: 8 },
  { label: "尚未达标", value: 99 },
];
import {
  Anchor,
  ArrowRight,
  Compass,
  Crosshair,
  Gauge,
  Lock,
  Sparkles,
  Target,
  Trophy,
  Workflow,
} from "lucide-vue-next";

// ================= 相对论 Buneman-Hartree 阈值公式（与 engine/tube_describe.py 一致） =================
const M0C2_KEV = 510.999;
const C_LIGHT = 2.99792458e8;
const E_OVER_M = 1.75882e11;

const vBhKv = (fGhz, rAMm, rCMm, bT, modeN) => {
  const w = 2 * Math.PI * fGhz * 1e9;
  const rA = rAMm * 1e-3;
  const rC = rCMm * 1e-3;
  const first = (E_OVER_M / (C_LIGHT * C_LIGHT)) * bT * w * ((rA * rA - rC * rC) / (2 * modeN)) * M0C2_KEV;
  const x = (rA * w) / (C_LIGHT * modeN);
  if (!(rA > rC && rC > 0 && bT > 0 && Number.isInteger(modeN) && modeN > 0 && x > 0 && x < 1)) return NaN;
  return first - M0C2_KEV * x * x / (1 + Math.sqrt(1 - x * x));
};

const diamondPath = (cx, cy, r) =>
  `${cx},${cy - r} ${cx + r},${cy} ${cx},${cy + r} ${cx - r},${cy}`;

// ================= 生命周期四阶段 =================
const lifecyclePhases = [
  { id: "pre", title: "启动前", desc: "体检认角色" },
  { id: "open", title: "开局设计", desc: "复验·基准·铺开·扰动" },
  { id: "search", title: "逐点选点", desc: "信赖域与策略" },
  { id: "close", title: "末尾收尾", desc: "复算与复盘" },
];

// ================= 依据的四个档 =================
// 每个模块写明验证到哪一步；文字里带具体运行，过了日子要回头更新
const EVIDENCE_LABELS = { real: "仿真记录", offline: "离线回放", probe: "只有探针", mixed: "部分仿真" };
const EVIDENCE_DATE = "截至 2026-12-10";

// ================= 术语 =================
const GLOSSARY = {
  "可行点": "所有约束都达标的仿真点（频率在目标带内、模式判据达标等）。引擎从有可行点那一刻起换一种打分方式，模块 1 不再出手。",
  "活点": "算法筛选标记。非负最大化任务要求读数为正且不低于本轮最大值的 5%。最小化或出现负值时按主目标准入和错误标记筛选。",
  "死点": "未通过活点筛选的记录。判断是否起振还需检查波形、频谱等诊断。",
  "带内 / 带外": "主峰频率落在目标频带内 / 外。",
  "信赖域": "以某个设计为中心，在周围寻找候选的区域。主搜索的默认半径固定为 0.35。首次达标前可从多个近可行点出发。",
  "重启步": "旧的收缩规则里，半径缩到底之后的那一步：候选铺满整个参数范围，不带敏感方向点。12-10 起这条规则默认关，默认没有重启步。",
  "覆盖点": "用 Sobol 序列在搜索区域内铺开的候选点。",
  "敏感方向点": "沿“改哪里指标动得最猛”的方向和它的反方向，放在离中心 25%、50%、85% 半径处的候选点。",
  "可行概率": "GP 根据已有数据估计的“这个点能全部达标的把握”，0 到 1。",
  "预期提升": "GP 估计的“这个点平均比现在最好的可行点好多少”。",
  "GP": "高斯过程回归，BO 用的代理模型：对每个候选给出指标预测和不确定度。",
  "重采样": "把已有数据有放回地抽 24 次、各拟合一个 GP，用来看每个参数对频率的影响方向稳不稳。",
  "砍线": "模块 2 的边界：目标频带上下各往里收一个锁频余量。",
  "投影": "只动和频率关系最大的几个参数，把候选的预测频率挪回带中心；挪完的点代替原候选参加打分。",
  "软限制": "模块 2 的放宽方式：只出砍线一点点的候选不砍也不投影。默认关。",
  "锚点": "通过活点筛选且有频率读数的仿真点。若配置杂模比约束，还需满足该约束。",
  "切比雪夫距离": "两个点各参数位移（归一化后）里最大的那一个。",
  "名额": "搜索阶段每隔几步留出的一步：这一步不听采集函数，直接仿真大模型给的设计。",
  "成绩单": "名额建议的预期和仿真对照表，每次问大模型时附上。",
  "被挡点": "以最大化为例，主目标读数比当前最佳可行点至少高出设定比例，但有 1 至 2 条约束未达标。新建任务的门槛为 15%。",
  "会话": "卡住后换中心搜的一段：以被挡点为中心时半径 0.175，以大模型换片区的落点为中心时半径 0.0875，最多连搜 3 步。",
  "换片区": "最后一招：卡住后手头没有被挡点、进带模块也走不动时，才请大模型给一个新片区的点：离当前最佳和之前的落点都不少于量程的 20%，通过活点筛选并且在带内才围着它开会话。",
  "工作比": "这里指电压幅值与 π 模 Buneman–Hartree 参考电压之比。手册中脉冲工作比指占空比，两者定义不同。",
  "锁频余量": "模块 2 的安全内带和目标频带之间留的缓冲，默认带宽的 1/8。",
  "联合扰动": "开局时把一对可能耦合的变量往同一个方向一起挪量程的 10%，看两个一起动时指标怎么变。",
  "历史复验": "同一份工程改了目标、容差或取值范围之后，把先前任务里按当前口径重判仍可用的设计重新仿真一遍。原始读数取自旧任务，旧分数、旧预测和失败记录都不当成本次的观测。",
  "完成快照": "任务跑完时留下的断点标记（不是可续跑的断点）。有它时追加按完成时的状态精确续算；没有它只能按库里的记录继承，选点轨迹会和原来不同。",
};

// ================= 9 个说明模块 =================
// configs 里的 label 写界面上的原文（测试会去联合优化页里找），where 是它在“算法与超参数”页签的哪一栏
const strategyModules = [
  {
    id: "overview",
    shortTitle: "单步决策总览",
    badge: "全局",
    badgeTone: "neutral",
    icon: Workflow,
    phases: ["pre", "open", "search", "close"],
    diagramTitle: "单步选点调度优先级",
    diagramSubtitle: "点击图中任意环节跳到对应的交互示例；下面的长条是整轮仿真预算",
    evidence: {
      level: "mixed",
      text: "流程按引擎代码核对。真机上接力验证过模块 1、模块 2 各一次；挑战者验证过一次，当时的要求是半径缩到 0.175 以下，12-10 起改成连续 4 步没刷新最佳，新条件还没上真机。都是单个种子。",
    },
    points: [
      "简易、标准和完全模式共用一套新建策略。已保存的任务按原配置读取。开跑前体检默认开启，不占用 CST 仿真次数。随后依次进行开局设计、逐点搜索和末尾复算。",
      "「复用同一工程的历史设计」默认开启，只按当前目标和约束重新判断已有数据，复验次数为 0。只有指定重测点数时，选中的历史设计才会排在开局设计之前重测（历史复验）。",
      "搜索期每一步按先后顺序问四件事：这一步是不是 LLM 名额步（卡住后的大模型换片区也算）→ 还没有可行点、模块 1 有没有可拉的点 → 是不是挑战者会话 → 都不是才走常规选点。先问到的先执行。卡住后也是这个先后：进带模块有可拉、可救的点就先走它，走不动才请大模型换片区。",
      "常规搜索的默认半径固定为 0.35。连续 4 个常规步没有进展时尝试换中心。名额点、进带步、会话里的步和测量不完整的步不增加停滞计数。",
      "仿真预算 = 历史复验 + 基准 1 次 + 铺开与联合扰动 + 逐点搜索 + 末尾复算。默认搜索 30 步，末尾最多复算 3 次。联合扰动点数随工程变化，合计以页面的仿真计划为准。LLM 建议、进带和挑战者都占用相应阶段的名额。",
      "简易模式需填写或确认总仿真次数上限。锁定上限后，逐点搜索使用其余阶段分配后剩下的次数。跑完之后再点「追加」，逐点任务按点加、按批任务按代加，原记录不动，新点接着编号。",
      "开关缺前提时（例如没设定值频率目标、没认出电压角色），配置页会写出原因，引擎跳过这个模块照常跑。",
    ],
    terms: ["可行点", "名额", "信赖域", "历史复验", "完成快照"],
    configs: [
      { label: "驱动算法 (Optimizer)", where: "基本", desc: "选“混合 BO”时才有下面这些模块" },
      { label: "总仿真次数上限", where: "基本", desc: "整轮最多新增多少次 CST 仿真，包含开局和末尾复算。重用已有读数不占次数。" },
      { label: "逐点选点次数", where: "基本", desc: "默认 30 步，包括名额、进带和挑战者。设置总上限后自动分配。" },
      { label: "BO 主目标", where: "基本", desc: "要最大化的指标；留空时优先选名字含“效率”的" },
      { label: "末尾复算次数（0 关闭）", where: "高级设置", desc: "默认上限为 3 次，复算结果单列，不参与搜索最优排名。" },
      { label: "进带与锁频使用的频率目标", where: "基本", desc: "多个频率定值目标时可选择一个作为调频依据。留空使用第一条配置了路径的频率定值目标。" },
      { label: "复用同一工程的历史设计", where: "高级设置", desc: "默认开。改了目标、容差或取值范围后，同一工程先前任务里的原始观测按当前口径重判（不重算分数、不改旧任务），可用的点交给模型" },
      { label: "其中重测几个设计（0 = 只重判）", where: "高级设置", desc: "默认 0，上限 12；只有这一项才是新增的真实仿真，排在开局设计之前并占上面的仿真上限" },
    ],
  },
  {
    id: "opening",
    shortTitle: "混合开局与角色",
    badge: "基础",
    badgeTone: "primary",
    icon: Compass,
    phases: ["open"],
    diagramTitle: "混合开局布点与物理角色配对",
    diagramSubtitle: "默认依次仿真基准点、铺开点、联合扰动点和 LLM 开局建议",
    evidence: {
      level: "real",
      text: "开局建议在三种管型上有仿真记录。通过算法筛选不能证明物理起振，联合扰动的独立收益仍需对照试验。",
    },
    points: [
      "开局先仿真基准点。默认 12 个铺开名额中，先用 8 个覆盖参数范围，再仿真联合扰动点，最后由 LLM 参考这些结果给出 4 个设计。关闭 LLM 时，12 个名额全部用于普通铺开。",
      "联合扰动优先按物理角色配对，分别为阳极腔半径与缝隙张角、阴极半径与电压。没有匹配的角色对时，尝试前两个优化变量。每对变量一起向正、负方向移动量程的 10%，贴边时可能少点。只有一个优化变量时没有联合扰动。",
      "新建任务默认按两位小数网格取值。若某个变量的范围太小，容不下两个网格点，请在完全模式关闭此项或调整范围。",
      "物理角色表同时管联合扰动、起振修复、工作比约束和开局设计；换管子或改变量名时在「物理角色」栏核对。",
    ],
    terms: ["联合扰动"],
    configs: [
      { label: "铺开点数（开局设计）", where: "高级设置", desc: "默认 12，含 LLM 开局建议。开局总数还需加基准 1 点和联合扰动点。" },
      { label: "开局加联合扰动点", where: "高级设置", desc: "默认开。关闭后保留基准和铺开名额，搜索阶段不再使用联合扰动提供的敏感方向候选。" },
      { label: "LLM 开局设计数", where: "高级设置", desc: "默认 4，不能超过铺开点数；只在 LLM 助手打开时出现" },
      { label: "LLM 开局设计排到铺开点之后", where: "高级设置", desc: "默认开。关闭后，LLM 在基准点仿真结束后就给出建议，开局总数不变。" },
      { label: "参数按 2 位小数取值", where: "高级设置", desc: "默认开。每个优化变量的上下限之间须至少包含两个可用网格点。" },
      { label: "随机种子", where: "高级设置", desc: "默认 7；同一个种子铺开的点相同" },
      { label: "物理角色", where: "基本", desc: "阴极半径、电压、阳极内半径、轴向磁场、阳极腔半径、缝隙张角 6 项，外加腔数和自定义角色，在开关列表下方。角色对应的参数同时是管子参数的来源：固定参数取它的值，优化变量取基准值。自定义角色是自己写的参数说明，只给大模型看" },
    ],
  },
  {
    id: "trust",
    shortTitle: "常规选点",
    badge: "基础",
    badgeTone: "primary",
    icon: Crosshair,
    phases: ["search"],
    diagramTitle: "常规选点：信赖域里撒候选，打分选一个",
    diagramSubtitle: "名额、进带、换中心会话都不出手的那些步走这里",
    evidence: {
      level: "mixed",
      text: "历史 12 腔纯 BO 的三个种子共 144 个点使用了固定半径 0.35。历史数据不能说明当前多起点搜索能否更早达标。",
    },
    points: [
      "已有可行点时，以当前最好的可行点为中心。首次达标前，可同时保留接近可行的多个起点，兼顾不同的未通过项和参数区域。图中只示意其中一个区域。",
      "比较约束时，只计算超过限值的部分。双侧除以允许区间宽度，单侧除以限值绝对值，零限值用非零实测值绝对值的中位数。例如波动上限 10%、实测 12%，这一项记 (12% − 10%) ÷ 10% = 0.2。各项相加得到总超限量。达标仍按原限值判定。",
      "若主峰本身落在杂模统计窗口外，带外峰值幅度比会达到 100%。近可行排序将此项与频偏合并计分，达标判断仍分别检查。",
      "先用 Sobol 序列生成 512 个覆盖点。有多个近可行起点时，前一半覆盖主信赖域，后一半分配给最多 3 个起点。再沿敏感方向增加候选。GP 给每个候选预测指标、频率和可行概率。",
      "主目标与每个约束分别拟合 GP。α 越大，拟合越平滑。自动模式优先根据同点复测估计方差，否则用已有读数联合估计平滑程度和各变量的变化尺度。样本不足或读数相同时只做数值稳定处理。选点详情给出每项的样本数和 α 来源。",
      "打分：没有可行点时只比可行概率；有了可行点后比“预期提升 × 可行概率”。分数一样时先看可行概率，再看离已仿真点的距离，远一点的优先。",
      "半径固定 0.35，不随成败变大变小。旧规则下缩了半径的 64 个常规步只换来 2 次进步（合计 1.6 个百分点）；刷新最佳之后的下一个常规步，12 次里没有一次接着进步。",
      "首次达标前，降低历史最小总超限量可清零停滞计数。若只差一项且归一化超限量不超过 1，首次出现这种超限或刷新同一项、同一方向的最佳记录也算进展。已达标后看最佳可行点是否改善。求解失败、中断和缺少必要指标的步不增加计数。",
      "连续 4 个常规步没有进展时，开启的挑战者策略会尝试换中心。连续 3 场会话没换来更好的可行点，先恢复常规搜索。",
    ],
    terms: ["信赖域", "覆盖点", "敏感方向点", "可行概率", "预期提升", "会话", "GP"],
    configs: [
      { label: "逐点选点次数", where: "基本", desc: "默认 30 步，常规选点与名额、进带、挑战者共用。" },
      { label: "工作比约束", where: "基本", desc: "窗口外的候选分数乘 0.1" },
      { label: "锚定预测：锚定半径（归一化）", where: "高级设置", desc: "打开后候选的频率预测换成锚定值，可行概率跟着变" },
      { label: "半径和卡住的规则", where: "内置", desc: "默认半径固定 0.35，连续 4 个常规步没有进展算卡住。连续 3 场会话没换来进展就先回到常规搜索。" },
    ],
  },
  {
    id: "llm",
    shortTitle: "LLM 助手",
    badge: "默认开",
    badgeTone: "success",
    icon: Sparkles,
    phases: ["pre", "open", "search", "close"],
    diagramTitle: "LLM 助手在混合 BO 中的四个介入点",
    diagramSubtitle: "所有调用都记在「任务记录」里，不可用或失败时自动退回常规流程",
    evidence: {
      level: "real",
      text: "开局设计和搜索名额都在真机里给过本轮最佳点（三臂 C 的 1.416 GW、接力 C 的 1.975 GW，后者复算一致）；体检还没在真机上走完；复盘 12-10 拿一个跑完的任务用真实大模型试过一遍，报告写出来了，那次暴露的四处读错已经补上，补完还没再跑。",
    },
    points: [
      "① 开跑前体检（不花仿真）：点“启动”之后、建任务之前，大模型认出每个变量的物理角色并做规律绑定，脚本检查半径次序、电压够不够得着工作比窗口、基准值贴不贴边。有发现就弹窗，由你选跳过还是回去修改。",
      "② 开局设计默认在普通铺开和联合扰动完成后调用。大模型结合本轮已有仿真、管型描述和可用的归档资料提出 4 个设计，占用 12 个铺开名额中的最后 4 个。提示词要求其中有 1 个保守的保险设计，这是要求，不是保证。",
      "③ 搜索名额默认开启。每 5 个搜索步留 1 步，最多 5 个名额。没有可行点时请模型提出修正方案，已有可行点时轮流请求改进与探索。建议超时或越界时，改由常规选点。",
      "卡住后的大模型换片区也算一次名额：和周期名额撞在同一步时只问一次，间隔从它重新数。换片区成功（落点通过活点筛选并且在带内）之后的第一个名额不按轮换，按“扎根”问：以刚换到的点为出发点，在那片里找符合约束且主目标更优的设计。",
      "④ 收尾复盘报告：大模型开关和复盘开关都开、跑完了开局、并且有达标点时，任务结束后在后台写复盘，进「任务记录」。",
    ],
    terms: ["名额", "成绩单", "可行点"],
    configs: [
      { label: "LLM 助手", where: "基本", desc: "默认开。需要配置可用模型，调用可能产生费用。关闭后跳过体检、开局建议、搜索名额和复盘。" },
      { label: "开跑前体检", where: "子开关", desc: "默认开" },
      { label: "收尾复盘报告", where: "子开关", desc: "默认开" },
      { label: "搜索阶段留名额", where: "子开关", desc: "默认开，计入逐点搜索次数。" },
      { label: "名额设置", where: "子开关", desc: "共几个、每隔几个搜索步留 1 个；默认 5 个、每 5 步" },
      { label: "名额的思考强度", where: "子开关", desc: "默认高；别的档位这个项目里没验证过" },
      { label: "名额用哪个模型", where: "子开关", desc: "只管名额这一次调用" },
      { label: "对照试验（不读本管归档）", where: "高级设置", desc: "默认关。开启后，开局提示只使用明确指定的规律清单和参考管编号，不自动带入本管归档或库中规律。历史设计复用由单独的开关控制。" },
      { label: "敏感度来源（先前的敏感度分析任务）", where: "高级设置", desc: "从历史任务里选做过轴向扰动实验的任务：方向表进开局设计和名额的提示词，也给引擎的敏感方向候选用；选错了启动时会提醒" },
    ],
  },
  {
    id: "band",
    shortTitle: "模块 1 · 尽快进带",
    badge: "默认开",
    badgeTone: "success",
    icon: Target,
    phases: ["search"],
    diagramTitle: "模块 1：还没有可行点时的进带策略",
    diagramSubtitle: "拉进带和起振修复可单独选择，同时开启时优先处理可拉进带的活点",
    evidence: {
      level: "mixed",
      text: "拉进带真机生效 1 次（12-04，三臂 B 前 20 点接 12 步：一步拉进带，5.858 GHz / 1.420 GW，复算一致）。起振修复仅做过少量探索性仿真，不能估计跨管型成功率。",
    },
    points: [
      "只在还没有可行点、并且设了定值频率目标时出手。进带最多连续走 3 步。每个拉进带起点最多提交 2 个不同坐标。求解失败后可换方案，未找到新坐标时等有更多测量再考虑该起点。",
      "在靠近频带的活点中，优先修正只有频率超限的设计。离带距离默认不超过 1 个带宽，可在高级设置里改。根据调频方向的稳定性、影响大小和参数范围，尝试单独或联合调整变量。点详情列出调整后的参数和预测频率，实际是否进带看仿真结果。",
      "没有可拉的活点时才对死点做起振修复：选取靠近频带、未通过算法筛选的点，保持腔体不变，把阴极半径改成 σ × 阳极内半径（σ = 0.85 − 3.83/腔数），电压改成新阴极的 π 模门槛电压的 1.05 倍。",
      "起振修复要求阴极半径和电压都是优化变量，并且取得到阳极内半径、磁场和腔数（角色对应的参数、手填的腔数、工程结构里读到的都算）；缺了就不做，配置页会写出缺的是哪一样、为什么。",
    ],
    terms: ["可行点", "活点", "死点", "带内 / 带外", "重采样"],
    configs: [
      { label: "模块 1 · 尽快进带", where: "基本", desc: "默认开启拉进带和起振修复。需要定值频率目标，且当前还没有可行点。" },
      { label: "起振修复", where: "子开关", desc: "默认开。仅适用于满足 π 模假设的磁控管，阴极半径和电压都须可调，并能确定阳极内半径、磁场和腔数。请核对单位和物理角色。" },
      { label: "离带多远还算近（同频率目标单位）", where: "高级设置", desc: "留空 = 1 个目标带宽" },
      { label: "对频率的最小可辨影响（同频率目标单位）", where: "高级设置", desc: "留空 = 带宽的 1/3；影响比它还小的变量不当调频旋钮" },
      { label: "起振修复：门槛电压的倍数", where: "高级设置", desc: "默认 1.05" },
      { label: "起振修复用的 σ：σ = a − b / 腔数", where: "高级设置", desc: "起振修复时把阴极半径设成 σ × 阳极内半径；默认参数取自《磁控管设计手册》式 (3.3.2)，是普通磁控管经验值，换管需重验" },
    ],
  },
  {
    id: "lock",
    shortTitle: "模块 2 · 进带后锁频",
    badge: "默认开",
    badgeTone: "success",
    icon: Lock,
    phases: ["search"],
    diagramTitle: "模块 2：已有可行点后，预测出带的候选不选",
    diagramSubtitle: "出砍线的候选要么被挪回带内，要么淘汰",
    evidence: {
      level: "real",
      text: "真机接力 1 次（12-04，三臂 C 前 30 点接 13 步）：13 步里 12 步实测在带内，出带的那一步算的时候也在带内。软限制和重启步不锁频只有离线回放。",
    },
    points: [
      "已有至少 1 个可行点后生效。目标频带上下各往里收一个锁频余量（默认带宽的 1/8，最多 1/4），得到安全内带；预测频率在内带里的候选照常打分。",
      "预测频率出了砍线的候选不直接打分，而是只动和频率关系最大的几个参数，把预测频率挪回带中心（投影）；挪完的点代替原候选。",
      "有两种情况直接淘汰：有一个参数要挪超过量程的 20%（说明这里的梯度不可信），或者挪完预测还在带外。",
      "候选池全被砍光时，锁频原样放行，不会没有点可选；名额点不经过锁频。",
      "软限制（默认关）：只出砍线一点点的候选不砍也不挪，离线回放里每一档都不如硬砍。重启步不锁频（默认关）：归档 8 个重启步没有一个出可行点，离线回放里也看不出好处；12-10 起半径不再收缩，默认没有重启步。",
    ],
    terms: ["砍线", "投影", "软限制", "重启步", "锁频余量"],
    configs: [
      { label: "模块 2 · 进带后锁频", where: "基本", desc: "默认开；需要定值频率目标" },
      { label: "锁频余量（同频率目标单位）", where: "高级设置", desc: "留空 = 带宽的 1/8（最多 1/4）" },
      { label: "软限制", where: "子开关", desc: "默认关" },
      { label: "出带多远以内不砍（同频率目标单位）", where: "子开关", desc: "软限制打开后才有；留空 = 半个带宽" },
      { label: "重启步不锁频", where: "子开关", desc: "默认关" },
    ],
  },
  {
    id: "challenger",
    shortTitle: "挑战者",
    badge: "默认开",
    badgeTone: "success",
    icon: Trophy,
    phases: ["search"],
    diagramTitle: "挑战者：卡住时换个中心搜几步",
    diagramSubtitle: "连续 4 个常规步没有进展时尝试换中心。优先选被挡的高读数点，没有时先检查进带方案，再考虑请大模型换片区。",
    evidence: {
      level: "mixed",
      text: "真机接力 2 次（12-04）：三臂 B 从 1.518 GW 到 1.964 GW，三臂 C 从 1.416 GW 到 2.063 GW，复算一致。各一个种子，C 靠一步、可行点数持平。当时的要求是主半径缩到 0.175 以下；12-10 改成连续 4 步没刷新最佳、加了请大模型换片区之后只有离线推演，没有上真机。",
    },
    points: [
      "常规搜索总围着“当前最好的可行点”转，容易错过“读数高得多、只差一两条约束”的点，也容易在一片已经走到头的区域里打转。",
      "连续 4 个常规步没有进展时触发。首次达标前，接近可行的进展也能清零计数。测量不完整的步不增加计数。",
      "以最大化为例，优先选主目标比当前最佳可行点至少高 15%、且最多有两项约束未达标的历史点。在尚未尝试的点中取读数最高的作为中心，半径为 0.175。",
      "如果尚无可行点，先尝试进带。没有可用中心、进带也走不动时，可请大模型换片区。新落点与当前最佳点和先前落点的距离都须达到量程的 20%。通过活点筛选并且位于带内后，以它为中心在半径 0.0875 内搜索。",
      "会话里最多连搜 3 步（可改），还是 GP 在小方框里选。这几步不计“连续没进步”的数；围着被挡点的会话中途刷出更好的可行点就提前结束。",
      "一场会话没换来更好的可行点，就接着换下一个中心；连着 3 场没换来，计数清零，先让常规搜索走满 4 步再开下一批。主搜索的半径一直是 0.35，刷新最佳后回到新最佳附近做常规搜索。",
    ],
    terms: ["被挡点", "会话", "换片区", "可行点", "信赖域"],
    configs: [
      { label: "挑战者", where: "基本", desc: "默认开" },
      { label: "当挑战者的门槛", where: "子开关", desc: "新建任务为 15%，手动清空时引擎回退到 20%。默认最多连搜 3 步。" },
      { label: "内置的保护规则", where: "内置", desc: "连续 4 个常规步没有进展才触发、被挡不超过 2 条约束、落点离当前最佳不少于量程 20%、连着 3 场没换来就先走 4 步常规搜索" },
    ],
  },
  {
    id: "workingRatio",
    shortTitle: "工作比约束",
    badge: "默认开",
    badgeTone: "success",
    icon: Gauge,
    phases: ["search"],
    diagramTitle: "工作比窗口：窗口外的候选降分",
    diagramSubtitle: "按每个候选自己的阴极半径和电压算工作比，窗口外分数乘 0.1",
    evidence: {
      level: "offline",
      text: "两组固定几何各七点的 CST 扫压可用于比较离散读数。尚未通过独立对照分离打分乘子的收益。",
    },
    points: [
      "按候选的几何、磁场、腔数和固定参考频率估算 π 模 Buneman–Hartree 参考电压 V_BH。用外加电压幅值除以它得到名义电压比。",
      "新建任务默认对整个搜索阶段的候选打分启用工作比约束。需有参考频率（通常取定值频率目标的中心频率）、电压角色、阳极内半径、阴极半径、磁场和腔数。阴极半径和电压也可取固定值。资料不全或单位冲突时跳过此项。",
      "默认窗口 [0.9, 1.3] 内分数不变，窗口外分数乘 0.1。这个乘子只影响候选排序，不改变已有仿真点的达标判断。",
      "该窗口是可调整的经验偏好。不同管型和工作点的效率分布有差异，单凭工作比无法判断起振、跳模或最优效率。",
      "窗口外分数高的候选仍然可能被选中。默认全程生效，也可以设成只在有可行点之前生效。",
    ],
    terms: ["工作比", "可行点"],
    configs: [
      { label: "工作比约束", where: "基本", desc: "默认开。请确认磁控管 π 模假设适用，并核对参考频率、参数角色、腔数和单位。" },
      { label: "工作比窗口", where: "高级设置", desc: "默认 0.9 至 1.3；开跑前体检也用这个窗口" },
      { label: "工作比约束生效范围", where: "高级设置", desc: "全程（默认）或只在有可行点之前" },
    ],
  },
  {
    id: "anchor",
    shortTitle: "锚定预测",
    badge: "默认关 · 高级",
    badgeTone: "neutral",
    icon: Anchor,
    phases: ["search"],
    diagramTitle: "锚定预测：用附近的实测点校正频率预测",
    diagramSubtitle: "只改频率预测；离锚点远的候选照常用原 GP",
    evidence: {
      level: "offline",
      text: "离线回放：12 腔 4 条运行的平均频率误差降 14%（各 6–38%），另外 6 组数据降 4–31%。没有上真机。",
    },
    points: [
      "全局频率 GP 用所有历史点拟合，在已知好点附近可能有系统性的偏移。",
      "引擎自动从历史里挑锚点：读数不低于最大值 5%、有频率读数、频谱干净的已仿真点。",
      "候选点离最近锚点的切比雪夫距离不超过锚定半径时，预测频率改成“锚点实测频率 + GP 算的候选比锚点高多少”（重采样 24 次取中位数）。离得远的候选用原 GP。",
      "只改频率预测，功率和可行概率不碰；锁频投影也用改过的预测。离线回放里验证过，没有上真机；锚定半径留空就是关。",
    ],
    terms: ["锚点", "切比雪夫距离", "重采样", "带内 / 带外"],
    configs: [
      { label: "锚定预测：锚定半径（归一化）", where: "高级设置", desc: "留空 = 关；填 0.2 之类的数即打开" },
      { label: "前提", where: "内置", desc: "需要定值频率目标，否则不生效" },
    ],
  },
];

// 页签分两排：上面是每一轮都会走的流程，下面是搜索期可以开关的模块；顺序也是键盘左右键的顺序
const MODULE_ORDER = ["overview", "opening", "trust", "llm", "band", "lock", "challenger", "workingRatio", "anchor"];
const pickModules = (ids) => ids.map((id) => strategyModules.find((m) => m.id === id));
const moduleGroups = [
  { id: "flow", label: "整轮流程", modules: pickModules(["overview", "opening", "trust", "llm"]) },
  { id: "options", label: "搜索期可选模块", modules: pickModules(["band", "lock", "challenger", "workingRatio", "anchor"]) },
];

const activeModuleId = ref("overview");
const navEl = ref(null);
const LLM_STAGES = ["precheck", "warmStart", "quota", "report"];

const nextModuleId = (key, currentId) => {
  const index = MODULE_ORDER.indexOf(currentId);
  if (index < 0) return MODULE_ORDER[0];
  if (key === "ArrowRight" || key === "ArrowDown") return MODULE_ORDER[(index + 1) % MODULE_ORDER.length];
  if (key === "ArrowLeft" || key === "ArrowUp") return MODULE_ORDER[(index - 1 + MODULE_ORDER.length) % MODULE_ORDER.length];
  if (key === "Home") return MODULE_ORDER[0];
  if (key === "End") return MODULE_ORDER[MODULE_ORDER.length - 1];
  return null;
};

// 页签只用方向键在选中的那个之间移动，符合 tablist 的键盘惯例
const onTabKey = (event) => {
  const next = nextModuleId(event.key, activeModuleId.value);
  if (!next) return;
  event.preventDefault();
  activeModuleId.value = next;
  nextTick(() => navEl.value?.querySelector(`[data-module="${next}"]`)?.focus());
};

const currentModule = computed(
  () => strategyModules.find((m) => m.id === activeModuleId.value) || strategyModules[0],
);
const currentTerms = computed(() =>
  currentModule.value.terms.map((term) => ({ term, def: GLOSSARY[term] || "" })),
);

// ================= 各模块交互状态 =================

// 1. 全流程
const overviewState = reactive({
  stage: "search_feasible",
  hitQuota: false,
  hitBand: true,
  hitChallenger: false,
  useLock: true,
  useAnchor: false,
  useWr: true,
  quotaOn: true,
});

const overviewPath = computed(() => {
  if (overviewState.stage === "opening") return "opening";
  if (overviewState.stage === "confirm") return "confirm";
  if (overviewState.hitQuota) return "quota";
  if (overviewState.stage === "search_infeasible" && overviewState.hitBand) return "band";
  if (overviewState.stage === "search_feasible" && overviewState.hitChallenger) return "challenger";
  return "search";
});

// 已有可行点之后模块 1 不再出手：图里明说，不留一个含糊的“否”
const overviewBandSkipped = computed(() => overviewState.stage === "search_feasible");

const overviewHasLock = computed(
  () => overviewState.stage === "search_feasible" && overviewState.useLock && ["search", "challenger"].includes(overviewPath.value),
);

// 图里和结论里都用大白话，不再写 cEI、P_feas 这类记号
const scoringBase = computed(() => (overviewState.stage === "search_feasible" ? "预期提升 × 可行概率" : "可行概率"));
const overviewScoringShort = computed(() => (overviewState.useWr ? `${scoringBase.value} + 工作比` : scoringBase.value));
const overviewScoringLabel = computed(() => {
  const extras = [];
  if (overviewState.useAnchor) extras.push("频率用锚定预测");
  if (overviewState.useWr) extras.push("工作比降分");
  return extras.length ? `${scoringBase.value}（${extras.join("、")}）` : scoringBase.value;
});

// 整轮预算 = 历史复验 + 基准 1 + 开局设计 + 搜索步数 + 末尾复算最多 3，和联合优化页顶上那行算法相同
// （复验点来自「复用同一工程的历史设计」，排在开局设计之前，同 engine/bo_cold.py 的 max_calls）
const BUDGET_OPTIONS = [15, 30, 40];
const BUDGET_KEYS = ["reuse", "baseline", "opening", "search", "confirm"];
const REUSE_OPTIONS = [0, 4, 8];
const budgetChipX = (option) => 466 + BUDGET_OPTIONS.indexOf(option) * 54;
const reuseChipX = (option) => 288 + REUSE_OPTIONS.indexOf(option) * 60;
const budgetState = reactive({ nGen: 30, reuse: 0 });

const budget = computed(() => {
  const counts = {
    reuse: budgetState.reuse,
    baseline: 1,
    opening: openingState.hybridRandom + openingVisual.value.jointTotal,
    search: budgetState.nGen,
    confirm: 3,
  };
  const total = BUDGET_KEYS.reduce((sum, key) => sum + counts[key], 0);
  const x = {};
  const w = {};
  let cursor = 18;
  BUDGET_KEYS.forEach((key) => {
    x[key] = cursor;
    w[key] = (counts[key] / total) * 604;
    cursor += w[key];
  });
  const quotaMarks = [];
  if (overviewState.quotaOn) {
    for (let step = 5; step <= counts.search && quotaMarks.length < 5; step += 5) {
      quotaMarks.push(x.search + (step / counts.search) * w.search);
    }
  }
  return {
    counts,
    total,
    x,
    w,
    quotaMarks,
    titles: {
      reuse: counts.reuse
        ? `历史复验 ${counts.reuse} 次：同一工程改目标后重判仍可用的设计，排在开局设计之前重测一遍`
        : "历史复验 0 次，默认开启复用，只重判不新增仿真",
      baseline: "基准点 1 次：先实测，开局建议都以它为参照",
      opening: `开局设计 ${counts.opening} 次，含普通铺开 ${openingVisual.value.lhsPoints.length}、联合扰动 ${openingVisual.value.jointTotal} 和 LLM 建议 ${openingVisual.value.llmPoints.length}`,
      search: `逐点搜索 ${counts.search} 步：名额、进带、挑战者的步都算在里面`,
      confirm: "末尾复算，最多 3 次",
    },
    legend:
      `合计 ${total} 次仿真 = ` + (counts.reuse ? `复验 ${counts.reuse} + ` : "")
      + `基准 1 + 开局设计 ${counts.opening} + 搜索 ${counts.search} + 末尾复算最多 3`
      + (overviewState.quotaOn && quotaMarks.length ? "。竖线标记 LLM 名额步" : ""),
  };
});

// 2. 混合开局
const openingState = reactive({
  hybridRandom: 12,
  llmEnabled: true,
  warmCount: 4,
  pinnedEdge: false,
});

// 固定一组均匀分布在 [0.08, 0.92] 的演示 LHS 点（仅作示意图）
const DEMO_LHS_COORDS = [
  [0.14, 0.78], [0.84, 0.24], [0.28, 0.18], [0.72, 0.82],
  [0.12, 0.42], [0.88, 0.64], [0.36, 0.68], [0.64, 0.34],
  [0.22, 0.88], [0.78, 0.14], [0.46, 0.12], [0.58, 0.90],
  [0.90, 0.46], [0.18, 0.60],
];
const DEMO_LLM_COORDS = [
  [0.54, 0.56], // 近基准的保险设计
  [0.32, 0.74],
  [0.74, 0.42],
  [0.24, 0.34],
  [0.68, 0.76],
  [0.42, 0.26],
];
// 联合扰动一次挪量程的 10%（归一化坐标）
const JOINT_STEP = 0.10;

const openingVisual = computed(() => {
  const toX = (u) => 64 + u * 320;
  const toY = (v) => 264 - v * 236;
  const baseU = openingState.pinnedEdge ? 1.0 : 0.5;
  const baseV = 0.5;
  const warmN = openingState.llmEnabled ? Math.min(openingState.warmCount, openingState.hybridRandom) : 0;
  const llmPoints = DEMO_LLM_COORDS.slice(0, warmN).map(([u, v], idx) => ({
    cx: toX(openingState.pinnedEdge && idx === 0 ? 0.74 : u),
    cy: toY(openingState.pinnedEdge && idx === 0 ? 0.68 : v),
  }));
  const lhsPoints = DEMO_LHS_COORDS.slice(warmN, openingState.hybridRandom).map(([u, v]) => ({
    cx: toX(u),
    cy: toY(v),
  }));
  const jointPoints = [-1, 1].map((d) => {
    const nu = Math.min(1, Math.max(0, baseU + d * JOINT_STEP));
    const nv = Math.min(1, Math.max(0, baseV + d * JOINT_STEP));
    const skipped = Math.abs(nu - baseU) < 1e-6 || Math.abs(nv - baseV) < 1e-6;
    return { cx: toX(nu), cy: toY(nv), skipped };
  });
  // 另一对（腔半径+缝角）始终保留 2 点，当前二维投影展示阴极+电压这一对（2 点或贴边后 1 点）
  const jointTotal = 2 + jointPoints.filter((p) => !p.skipped).length;
  return {
    base: { cx: toX(baseU), cy: toY(baseV) },
    llmPoints,
    lhsPoints,
    jointPoints,
    jointTotal,
    total: 1 + openingState.hybridRandom + jointTotal,
  };
});

// 3. 模块 1：尽快进带
const bandState = reactive({
  mode: "pullIn",
  curFreq: 5.92,
  reach: 0.16,
  ratio: 1.05,
  cavities: 12,
});

const pullInFreqToY = (f) => 260 - ((f - 5.55) / (6.05 - 5.55)) * 232;
const pullInParamToX = (p) => 74 + ((p - 26.0) / (30.0 - 26.0)) * 528;
// 示例频率-腔半径单调下降曲线：28.0 mm 处 5.80 GHz，斜率约 -0.11 GHz/mm
const pullInCurveF = (p) => 5.8 - 0.11 * (p - 28.0) + 0.008 * Math.sin((p - 28.0) * 1.1);
const pullInParamFromF = (f) => Math.min(29.9, Math.max(26.1, 28.0 - (f - 5.8) / 0.11));

const pullInVisual = computed(() => {
  const samples = Array.from({ length: 41 }, (_, i) => 26.0 + i * 0.1);
  const pts = samples.map((p) => ({ x: pullInParamToX(p), f: pullInCurveF(p) }));
  const curvePath = pts.map((pt, i) => `${i === 0 ? "M" : "L"} ${pt.x.toFixed(1)} ${pullInFreqToY(pt.f).toFixed(1)}`).join(" ");
  const upper = pts.map((pt, i) => `${i === 0 ? "M" : "L"} ${pt.x.toFixed(1)} ${pullInFreqToY(pt.f + 0.025).toFixed(1)}`).join(" ");
  const lower = [...pts].reverse().map((pt) => `L ${pt.x.toFixed(1)} ${pullInFreqToY(pt.f - 0.025).toFixed(1)}`).join(" ");
  const curParam = pullInParamFromF(bandState.curFreq);
  const curX = pullInParamToX(curParam);
  const curY = pullInFreqToY(bandState.curFreq);
  const gap = Math.max(5.72 - bandState.curFreq, bandState.curFreq - 5.88, 0);
  const inBand = gap === 0;
  const canPull = !inBand && gap <= bandState.reach + 1e-9;
  const targetParam = 28.0;
  return {
    curvePath,
    ribbonPath: `${upper} ${lower} Z`,
    bandTopY: pullInFreqToY(5.88),
    bandBottomY: pullInFreqToY(5.72),
    centerY: pullInFreqToY(5.8),
    reachTopY: Math.max(28, pullInFreqToY(5.88 + bandState.reach)),
    reachBottomY: Math.min(260, pullInFreqToY(5.72 - bandState.reach)),
    curX,
    curY,
    curParam,
    gap,
    inBand,
    canPull,
    targetParam,
    targetX: pullInParamToX(targetParam),
    // 拉动箭头往频率曲线的外侧绕一个弧；活点在带下方时往下绕
    arrowPath: `M ${curX.toFixed(1)} ${curY.toFixed(1)} Q ${((curX + pullInParamToX(targetParam)) / 2).toFixed(1)} ${(
      curY <= pullInFreqToY(5.8) ? Math.min(curY, pullInFreqToY(5.8)) - 30 : Math.max(curY, pullInFreqToY(5.8)) + 30
    ).toFixed(1)} ${pullInParamToX(targetParam).toFixed(1)} ${pullInFreqToY(5.8).toFixed(1)}`,
  };
});

// 死点起振修复：电压轴到 860 kV，演示里 offered 的三种腔数、整段倍数滑块都落在图内
const RESCUE_CAVITIES = [10, 12, 14];
const RESCUE_CAVITY_OPTIONS = RESCUE_CAVITIES.map((n) => ({ label: `${n} 腔`, value: n }));
const RESCUE_VOLT_MAX = 860;
// 这个 σ 值在每个腔数上的把握。引擎用的是手册计算式 σ = 0.85 − 3.83/N，不是手册表里的范围
const SIGMA_HINTS = {
  10: "经验式约为 0.47，低于手册表 3.2 中 10 腔实例的 0.50–0.53。两者都需用本管仿真核验。",
  12: "经验式约为 0.53，落在手册表 3.2 中 12 腔实例的 0.50–0.58。该范围不能用作本管的效率或起振边界。",
  14: "表 3.2 没有 14 腔实例，图中只展示经验式算例。",
};
const sigmaHint = computed(() => SIGMA_HINTS[bandState.cavities] || "");

const rescueRcToX = (rc) => 74 + ((rc - 8.0) / (15.0 - 8.0)) * 528;
const rescueVoltToY = (v) => 260 - ((v - 260) / (RESCUE_VOLT_MAX - 260)) * 232;

const rescueVisual = computed(() => {
  const nMode = bandState.cavities / 2;
  const rA = 21.0;
  const bT = 0.55;
  const f0 = 5.8;
  const rcs = Array.from({ length: 36 }, (_, i) => 8.0 + i * 0.2);
  const pts = rcs.map((rc) => ({ x: rescueRcToX(rc), y: rescueVoltToY(vBhKv(f0, rA, rc, bT, nMode)) }));
  const bhCurvePath = pts.map((pt, i) => `${i === 0 ? "M" : "L"} ${pt.x.toFixed(1)} ${pt.y.toFixed(1)}`).join(" ");
  const deadZonePath = `${bhCurvePath} L 602 260 L 74 260 Z`;
  const sigma = 0.85 - 3.83 / bandState.cavities;
  const targetRc = sigma * rA;           // 算出来多少就是多少，不往图里截
  const targetBh = vBhKv(f0, rA, targetRc, bT, nMode);
  const targetV = bandState.ratio * targetBh;
  const deadX = rescueRcToX(9.4);
  const deadY = rescueVoltToY(405);
  const targetX = rescueRcToX(targetRc);
  const targetY = rescueVoltToY(targetV);
  const midX = (deadX + targetX) / 2;
  const midY = Math.min(deadY, targetY) - 24;
  const curveLabelRc = 8.0 + ((432 - 74) / 528) * 7.0;   // 曲线名放在 x = 432 那一点的上方
  // 修复点名字：点在右边时放左边，点贴着图顶时放旁边，其余放右上
  const labelLeft = targetX > 340 || targetY < 60;
  const labelY = targetY < 60 ? targetY + 4 : targetY - 10;
  return {
    bhCurvePath,
    deadZonePath,
    curvePoints: pts,
    sigma,
    targetRc,
    targetBh,
    targetV,
    deadX,
    deadY,
    targetX,
    targetY,
    labelLeft,
    labelY,
    pillY: 34,
    curveLabelY: rescueVoltToY(vBhKv(f0, rA, curveLabelRc, bT, nMode)) - 12,
    arrowPath: `M ${deadX.toFixed(1)} ${deadY.toFixed(1)} Q ${midX.toFixed(1)} ${midY.toFixed(1)} ${targetX.toFixed(1)} ${targetY.toFixed(1)}`,
  };
});

// 4. 模块 2：进带后锁频
const lockState = reactive({
  margin: 0.02,
  softOn: false,
  soft: 0.08,
  isRestart: false,
  restartFree: false,
});

const lockFreqToY = (f) => 260 - ((f - 5.54) / (6.06 - 5.54)) * 232;

const LOCK_DEMO_CANDIDATES = [
  { id: "C1", x: 126, freq: 5.81, moveNorm: 0.0 },
  { id: "C2", x: 204, freq: 5.76, moveNorm: 0.0 },
  { id: "C3", x: 292, freq: 5.89, moveNorm: 0.09 },
  { id: "C4", x: 382, freq: 5.95, moveNorm: 0.15 },
  { id: "C5", x: 468, freq: 5.66, moveNorm: 0.16 },
  { id: "C6", x: 552, freq: 6.02, moveNorm: 0.28 },
];

const lockVisual = computed(() => {
  const lowCut = 5.72 + lockState.margin;
  const highCut = 5.88 - lockState.margin;
  const soft = lockState.softOn ? lockState.soft : 0;
  const bypass = lockState.isRestart && lockState.restartFree;
  const candidates = LOCK_DEMO_CANDIDATES.map((c) => {
    const y = lockFreqToY(c.freq);
    if (bypass) return { ...c, y, px: c.x, py: y, action: "keep" };
    const inInner = c.freq >= lowCut - 1e-9 && c.freq <= highCut + 1e-9;
    if (inInner) return { ...c, y, px: c.x, py: y, action: "keep" };
    const inSoft = soft > 0 && c.freq >= lowCut - soft - 1e-9 && c.freq <= highCut + soft + 1e-9;
    if (inSoft) return { ...c, y, px: c.x, py: y, action: "soft-keep" };
    if (c.moveNorm <= 0.2) {
      return { ...c, y, px: c.x + (c.freq > 5.8 ? 16 : -16), py: lockFreqToY(5.8), action: "project" };
    }
    return { ...c, y, px: c.x, py: y, action: "drop" };
  });
  return {
    lowCut,
    highCut,
    cutTopY: lockFreqToY(highCut),
    cutBottomY: lockFreqToY(lowCut),
    softTopY: Math.max(28, lockFreqToY(highCut + soft)),
    softBottomY: Math.min(260, lockFreqToY(lowCut - soft)),
    candidates,
    kept: candidates.filter((c) => c.action === "keep").length,
    softKept: candidates.filter((c) => c.action === "soft-keep").length,
    projected: candidates.filter((c) => c.action === "project").length,
    dropped: candidates.filter((c) => c.action === "drop").length,
    bypass,
  };
});

// 5. 挑战者
const challengerState = reactive({
  step: 2,
  margin: 15,
  steps: 3,
  outcome: "win",
});

const CHALLENGER_PROBES = [
  { x: 422, y: 122 },
  { x: 404, y: 152 },
  { x: 378, y: 140 },
  { x: 416, y: 180 },
  { x: 392, y: 112 },
];

const challengerVisual = computed(() => {
  // #14 效率 48%, #19 效率 61% -> 高出 27.08%
  const gainPct = ((61 - 48) / 48) * 100;
  const qualified = gainPct >= challengerState.margin;
  return {
    gainPct,
    qualified,
    probes: CHALLENGER_PROBES.slice(0, challengerState.steps),
  };
});

// 6. 工作比约束
const wrState = reactive({
  va: 510,
  rc: 11.2,
  low: 0.9,
  high: 1.3,
  throughout: true,
  hasFeasible: false,
});

const applyWrPreset = (va, rc) => {
  wrState.va = va;
  wrState.rc = rc;
};

const wrRatioToX = (r) => 42 + ((Math.min(1.8, Math.max(0.45, r)) - 0.45) / (1.8 - 0.45)) * 556;

const wrVisual = computed(() => {
  const vbh = vBhKv(5.8, 21.0, wrState.rc, 0.55, 6);
  const ratio = wrState.va / vbh;
  const active = wrState.throughout || !wrState.hasFeasible;
  const inWindow = ratio >= wrState.low && ratio <= wrState.high;
  const multiplier = !active || inWindow ? 1.0 : 0.1;
  const logDelta = multiplier < 1 ? "−2.30" : "0.00";
  const tone = !active ? "primary" : inWindow ? "success" : ratio < wrState.low ? "danger" : "amber";
  return {
    vbh,
    ratio,
    active,
    inWindow,
    multiplier,
    logDelta,
    tone,
    needleX: wrRatioToX(ratio),
  };
});

// 7. 锚定预测
const anchorState = reactive({
  candX: 0.57,
  radius: 0.2,
});

const anchorPosToX = (u) => 74 + u * 528;
const anchorFreqToY = (f) => 260 - ((f - 5.54) / (6.06 - 5.54)) * 232;
// 真实平滑趋势在 0.45 处为 5.80 GHz，而原始 GP 受远处杂点牵拉整体偏高 +0.06 GHz
const anchorRawGpF = (u) => 5.86 + 0.34 * (u - 0.45) + 0.025 * Math.sin((u - 0.45) * 6);
const anchorAnchoredF = (u) => 5.8 + (anchorRawGpF(u) - anchorRawGpF(0.45));

const anchorVisual = computed(() => {
  const us = Array.from({ length: 41 }, (_, i) => i * 0.025);
  const rawPath = us.map((u, i) => `${i === 0 ? "M" : "L"} ${anchorPosToX(u).toFixed(1)} ${anchorFreqToY(anchorRawGpF(u)).toFixed(1)}`).join(" ");
  const lo = Math.max(0, 0.45 - anchorState.radius);
  const hi = Math.min(1, 0.45 + anchorState.radius);
  const localUs = Array.from({ length: 21 }, (_, i) => lo + ((hi - lo) * i) / 20);
  const anchoredPath = localUs.map((u, i) => `${i === 0 ? "M" : "L"} ${anchorPosToX(u).toFixed(1)} ${anchorFreqToY(anchorAnchoredF(u)).toFixed(1)}`).join(" ");
  const dist = Math.abs(anchorState.candX - 0.45);
  const inRadius = dist <= anchorState.radius + 1e-9;
  const rawFreq = anchorRawGpF(anchorState.candX);
  const anchoredFreq = anchorAnchoredF(anchorState.candX);
  return {
    rawPath,
    anchoredPath,
    rawEndY: anchorFreqToY(anchorRawGpF(1)),
    candX: anchorPosToX(anchorState.candX),
    rawY: anchorFreqToY(rawFreq),
    anchoredY: anchorFreqToY(anchoredFreq),
    dist,
    inRadius,
    rawFreq,
    anchoredFreq,
  };
});

// 9. 常规选点演示。只模拟有完整测量、挑战者开启且有可用中心的情形。
const TRUST_RULE = { radius: 0.35, stall: 4, maxFailed: 3, steps: 3, blockedRadius: 0.175, jumpRadius: 0.0875 };
const TRUST_CENTER_OPTIONS = [
  { label: "被挡点 · 半径 0.175", value: "blocked" },
  { label: "大模型落点 · 半径 0.0875", value: "llm" },
];
const trustFresh = () => ({ failures: 0, sessionsFailed: 0, session: null });
const trustSnapshot = (state) => ({ failures: state.failures, sessionsFailed: state.sessionsFailed, session: state.session && { ...state.session } });
const trustResult = (state, fields) => ({ ...fields, failures: state.failures, sessionsFailed: state.sessionsFailed, session: state.session });

// improved 包括首次达标前的约束进展和取得更好的可行点。
const trustAdvance = (state, improved) => {
  const snapshot = trustSnapshot(state);
  let event = null;
  if (improved) {
    state.failures = 0;
    state.sessionsFailed = 0;
  } else {
    state.failures += 1;
    if (state.failures >= TRUST_RULE.stall) {
      state.session = { kind: state.centerKind, left: TRUST_RULE.steps, hit: false };
      event = "stuck";
    }
  }
  return trustResult(state, { improved, event, snapshot });
};

// 会话里的一步。刷新了最佳可行点，计数从头来；围着被挡点的会话中途刷出就提前结束，以大模型落点为中心的会话走满步数
const trustInSession = (state, improved) => {
  const snapshot = trustSnapshot(state);
  let event = null;
  if (improved) {
    state.failures = 0;
    state.sessionsFailed = 0;
    state.session.hit = true;
  }
  if (improved && state.session.kind === "blocked") {
    state.session = null;
  } else {
    state.session.left -= 1;
    if (state.session.left <= 0) event = trustCloseSession(state);
  }
  return trustResult(state, { improved, event, snapshot });
};

// 一场会话走完步数：期间没换来更好的可行点就算一场没换成的。还卡着就连着换下一个中心，连着 maxFailed 场就把计数清零，
// 先让常规搜索走满 stall 步；期间刷新过最佳的，计数已经清零，直接回到常规搜索
const trustCloseSession = (state) => {
  const kind = state.session.kind;
  if (!state.session.hit) state.sessionsFailed += 1;
  state.session = null;
  if (state.failures < TRUST_RULE.stall) return null;
  if (state.sessionsFailed >= TRUST_RULE.maxFailed) {
    state.failures = 0;
    state.sessionsFailed = 0;
    return "pause";
  }
  state.session = { kind, left: TRUST_RULE.steps, hit: false };
  return "chain";
};

const trustTip = (step) => {
  if (step.event === "stuck") return `没进步 ${TRUST_RULE.stall}/${TRUST_RULE.stall}：卡住，下一步换中心开会话`;
  if (step.event === "pause") return "会话步数用完、没刷出：连着 3 场没换成，先走 4 步常规搜索";
  if (step.event === "chain") return "会话步数用完、没刷出：接着换下一个中心";
  if (step.inSession) return step.improved ? "会话里刷出最佳：计数从头来" : "会话里的一步，没刷出：不计连续没进步的数";
  return step.improved ? "有进步：卡住的计数从头来" : `没进步 ${step.failures}/${TRUST_RULE.stall}`;
};

const trustState = reactive({ ...trustFresh(), hasFeasible: true, centerKind: "blocked", log: [] });

const trustLog = (step, inSession) => {
  trustState.log.push({ ...step, inSession, tip: trustTip({ ...step, inSession }) });
};

const trustNext = (improved) => trustLog(trustAdvance(trustState, improved), false);

const trustSessionHit = (improved) => trustLog(trustInSession(trustState, improved), true);

const trustRunToStall = () => {
  while (!trustState.session && trustState.log.length < 60) trustNext(false);
};

const trustUndo = () => {
  const last = trustState.log.pop();
  if (last) Object.assign(trustState, last.snapshot);
};

const trustReset = () => {
  trustState.log = [];
  Object.assign(trustState, trustFresh());
};

const TRUST_PLOT = { x: 40, y: 28, w: 392, h: 236 };
const TRUST_EVALUATED = [
  [0.46, 0.55], [0.53, 0.47], [0.42, 0.44], [0.57, 0.56], [0.49, 0.62], [0.60, 0.50],
  [0.40, 0.57], [0.52, 0.40], [0.36, 0.49], [0.64, 0.58], [0.47, 0.35], [0.68, 0.44],
  [0.31, 0.62], [0.74, 0.52],
];
const TRUST_DIRECTIONS = [[Math.cos(0.35), Math.sin(0.35)], [Math.cos(-1.0), Math.sin(-1.0)]];
const TRUST_SCALES = [-0.85, -0.5, -0.25, 0.25, 0.5, 0.85];
const TRUST_PICKED = [0.62, -0.35];
// 会话里换到的中心在图里的位置（相对图中心的归一化偏移）
const TRUST_SESSION_CENTER = [0.30, -0.24];

// 二进制 van der Corput 序列乘黄金比：每次都一样、铺得匀，顶替引擎里的 Sobol 覆盖点
const vanDerCorput = (index) => {
  let value = 0;
  let fraction = 0.5;
  for (let i = index; i > 0; i = Math.floor(i / 2), fraction /= 2) value += fraction * (i % 2);
  return value;
};
const TRUST_COVER = Array.from({ length: 44 }, (_, i) => [
  2 * vanDerCorput(i + 1) - 1,
  2 * ((i * 0.6180339887) % 1) - 1,
]);

const trustVisual = computed(() => {
  const plot = TRUST_PLOT;
  const kind = trustState.session ? trustState.session.kind : null;
  // 常规搜索：中心在图中央、半径固定；会话里：换一个中心，用更小的方框
  const [centerA, centerB] = kind ? TRUST_SESSION_CENTER : [0, 0];
  const reach = kind ? TRUST_RULE[kind === "llm" ? "jumpRadius" : "blockedRadius"] : TRUST_RULE.radius;
  const toX = (u) => plot.x + (0.5 + u) * plot.w;
  const toY = (v) => plot.y + (1 - (0.5 + v)) * plot.h;
  const px = (a) => toX(centerA + a * reach);
  const py = (b) => toY(centerB + b * reach);
  const directions = TRUST_DIRECTIONS;
  // 小方框里少撒一些点，免得挤成一团
  const cover = kind ? TRUST_COVER.slice(0, kind === "llm" ? 12 : 24) : TRUST_COVER;
  const picked = { x: px(TRUST_PICKED[0]), y: py(TRUST_PICKED[1]) };
  const boxAt = (a, b, r) => ({ x: toX(a - r), y: toY(b + r), w: 2 * r * plot.w, h: 2 * r * plot.h });
  return {
    inSession: Boolean(kind),
    sessionLabel: kind === "llm" ? "会话中心：大模型换片区的落点" : "会话中心：被挡的高读数点",
    evaluated: TRUST_EVALUATED.map(([u, v]) => ({ x: plot.x + u * plot.w, y: plot.y + (1 - v) * plot.h })),
    mainBox: boxAt(0, 0, TRUST_RULE.radius),
    mainLines: directions.map(([da, db]) => ({
      x1: toX(-0.85 * da * TRUST_RULE.radius), y1: toY(-0.85 * db * TRUST_RULE.radius),
      x2: toX(0.85 * da * TRUST_RULE.radius), y2: toY(0.85 * db * TRUST_RULE.radius),
    })),
    box: boxAt(centerA, centerB, reach),
    sessionCenter: { x: toX(centerA), y: toY(centerB) },
    coverage: cover.map(([a, b]) => ({ x: px(a), y: py(b) })),
    directionPoints: directions.flatMap(([da, db]) => TRUST_SCALES.map((s) => ({ x: px(s * da), y: py(s * db) }))),
    picked,
    recent: trustState.log.slice(-7),
  };
});

// 8. LLM 助手
const llmState = reactive({
  stage: "quota",
  count: 5,
  every: 5,
  feasibleAt: 8,
});

// 总览图里点到 LLM 的那几个框：直接落到对应的环节
const openLlmStage = (stage) => {
  llmState.stage = stage;
  activeModuleId.value = "llm";
};

const quotaTimeline = computed(() => {
  const list = [];
  let quotaCount = 0;
  for (let step = 1; step <= 30; step++) {
    const row = step <= 15 ? 0 : 1;
    const col = (step - 1) % 15;
    const x = 22 + col * 40;
    const y = 48 + row * 56;
    const isQuota = step % llmState.every === 0 && quotaCount < llmState.count;
    let roleKey = "gp";
    let roleLabel = "GP";
    if (isQuota) {
      quotaCount += 1;
      if (step <= llmState.feasibleAt) {
        roleKey = "repair";
        roleLabel = "修正";
      } else if (quotaCount % 2 === 1) {
        roleKey = "improve";
        roleLabel = "改进";
      } else {
        roleKey = "explore";
        roleLabel = "探索";
      }
    }
    list.push({ step, x, y, isQuota, ordinal: isQuota ? quotaCount : null, roleKey, roleLabel });
  }
  return list;
});

// ================= 真实运行：每一步是谁出的点 =================
// 读任务记录里已有的东西，不另存。旧任务没存“这一步是谁出的”时只列得出点号
const RUN_KINDS = [
  { kind: "initial", label: "开局设计", mark: "开" },
  { kind: "gp", label: "常规选点", mark: "选" },
  { kind: "lock", label: "锁频投影", mark: "锁" },
  { kind: "band", label: "进带", mark: "带" },
  { kind: "quota", label: "名额", mark: "名" },
  { kind: "challenger", label: "挑战者", mark: "挑" },
  { kind: "restart", label: "重启步", mark: "启" },
  { kind: "confirm", label: "复算", mark: "复" },
];
const RUN_MARKS = Object.fromEntries([...RUN_KINDS.map((k) => [k.kind, k.mark]), ["plain", "·"]]);
const RUN_STATUS = { feasible: "可行", infeasible: "不可行", interrupted: "中断", error: "出错" };

const tasksToOptions = (tasks) => (Array.isArray(tasks) ? tasks : [])
  .filter((t) => t && t.id && t.type === "opt" && (t.currentGen || 0) > 0)
  .map((t) => ({ value: t.id, label: t.name || t.id }));

const runPointsFrom = (scatter, targets, frequencyMetric) => {
  // 仅明确配置为频谱定值目标的记录可用于判断进带情况。
  const band = (Array.isArray(targets) ? targets : []).find((t) =>
    t?.mode === "target" && t.path?.trim() && ["freq_peak", "time_fft"].includes(t.extractMethod)
    && (!frequencyMetric || t.name === frequencyMetric));
  const bounds = band?.constraints?.enable ? band.constraints : {};
  const tolerance = Math.min(band?.tolerance ?? NaN, bounds.max_diff ?? Infinity);
  const low = Math.max(band?.target_val - tolerance, bounds.min ?? -Infinity);
  const high = Math.min(band?.target_val + tolerance, bounds.max ?? Infinity);
  const hasBand = Number.isFinite(band?.target_val) && low < high && Number.isFinite(tolerance);
  return (Array.isArray(scatter) ? scatter : []).map((row) => {
    const metrics = (row && row.metrics) || {};
    const info = metrics._bo && typeof metrics._bo === "object" ? metrics._bo : {};
    const label = typeof info.label === "string" ? info.label : "";
    let kind = "plain";
    if (label || info.phase) {
      kind = info.quota ? "quota"
        : info.band ? "band"
        : info.challenger ? "challenger"
        : info.restart ? "restart"
        : label === "锁频投影" ? "lock"
        : info.phase === "search" ? "gp"
        : info.phase === "confirmation" ? "confirm"
        : "initial";
    }
    const freq = hasBand && Number.isFinite(metrics[band.name]) ? metrics[band.name] : null;
    return {
      gen: row ? row.gen : null,
      phase: info.phase || null,
      label,
      kind,
      status: info.status || null,
      freq, frequencyName: band?.name,
      inBand: freq === null ? null : freq >= low - 1e-9 && freq <= high + 1e-9,
    };
  });
};

const summarizeRun = (points) => {
  const byKind = {};
  points.forEach((p) => { byKind[p.kind] = (byKind[p.kind] || 0) + 1; });
  return {
    total: points.length,
    byKind,
    plain: byKind.plain || 0,
    feasible: points.filter((p) => p.status === "feasible").length,
    inBand: points.filter((p) => p.inBand === true).length,
    outBand: points.filter((p) => p.inBand === false).length,
    hasBand: points.some((p) => p.inBand !== null),
  };
};

const realRun = reactive({ options: [], loadingList: false, loading: false, id: null, points: [], error: "", note: "" });

let runRequest = 0;
const loadRealRun = async (id) => {
  const request = ++runRequest;
  Object.assign(realRun, { id: id || null, points: [], error: "", note: "", loading: Boolean(id) });
  if (!id) return;
  try {
    const res = await fetch(`/api/get_task_data/${encodeURIComponent(id)}?include_waveforms=false`);
    const data = await res.json();
    if (request !== runRequest) return;
    if (!res.ok || data.status !== "success") throw new Error(data.message || `HTTP ${res.status}`);
    realRun.points = runPointsFrom(data.scatter_data, data.config_json?.targetsList, data.config_json?.algo?.bo?.frequencyMetric);
    if (!realRun.points.length) realRun.note = "这个任务还没有存下的点";
    else if (summarizeRun(realRun.points).plain === realRun.points.length) {
      realRun.note = "这些历史记录没有保存点的来源";
    }
  } catch (error) {
    if (request === runRequest) realRun.error = `任务记录读取失败：${error.message}`;
  } finally {
    if (request === runRequest) realRun.loading = false;
  }
};

// 只缓存成功的任务列表，重新进入总览时可以重试失败的请求。
let runListLoaded = false;
const loadRealRunList = async () => {
  if (runListLoaded || realRun.loadingList) return;
  realRun.loadingList = true;
  realRun.error = "";
  try {
    const res = await fetch("/api/recent_tasks?task_type=opt&days=60&limit=12");
    const data = await res.json();
    if (!res.ok || data.status !== "success") throw new Error(data.message || `HTTP ${res.status}`);
    realRun.options = tasksToOptions(data.tasks);
    runListLoaded = true;
    if (!realRun.options.length) realRun.note = "没有可查看的优化任务";
    else await loadRealRun(realRun.options[0].value);
  } catch (error) {
    realRun.error = `任务列表读取失败：${error.message}`;
  } finally {
    realRun.loadingList = false;
  }
};

const runKindLabel = (kind) => (RUN_KINDS.find((k) => k.kind === kind) || { label: "没有记录" }).label;
const runTip = (point) => {
  const parts = [`第 ${point.gen} 点：${runKindLabel(point.kind)}${point.label && point.label !== "锁频投影" ? "（" + (point.label === "救活" ? "起振修复" : point.label) + "）" : ""}`];
  if (point.status) parts.push(RUN_STATUS[point.status] || point.status);
  if (point.freq !== null) parts.push(`${point.frequencyName} 实测 ${Number(point.freq.toPrecision(7))}，${point.inBand ? "带内" : "带外"}`);
  return parts.join("；");
};

const realRunSummary = computed(() => {
  const summary = summarizeRun(realRun.points);
  if (!summary.total) return "";
  if (summary.plain === summary.total) return `${summary.total} 个点，记录里没有每一步的来源。`;
  const parts = RUN_KINDS.filter((k) => summary.byKind[k.kind]).map((k) => `${k.label} ${summary.byKind[k.kind]}`);
  const text = [`${summary.total} 步：${parts.join("、")}。可行 ${summary.feasible} 个。`];
  if (summary.hasBand) text.push(`实测频率在带内 ${summary.inBand} 个、带外 ${summary.outBand} 个。`);
  return text.join("");
});

watch(activeModuleId, (id) => {
  if (id === "overview") loadRealRunList();
});

// ================= 从别的页点“图解”过来：/?guide=模块名，LLM 的四个环节写成 llm.quota =================
const route = useRoute();

const guideTargetFrom = (query) => {
  if (typeof query !== "string" || !query) return null;
  const [moduleId, stage] = query.split(".");
  if (!MODULE_ORDER.includes(moduleId)) return null;
  return { module: moduleId, stage: moduleId === "llm" && LLM_STAGES.includes(stage) ? stage : null };
};

// 从联合优化页的「图解」抽屉里打开时：embedded 不显示“前往配置”（人已经在那一页），guide 是要落到的模块
const props = defineProps({
  embedded: { type: Boolean, default: false },
  guide: { type: String, default: "" },
});

const landOnGuide = (key) => {
  const target = guideTargetFrom(key);
  if (!target) return;
  activeModuleId.value = target.module;
  if (target.stage) llmState.stage = target.stage;
};

const openGuideFromQuery = () => landOnGuide(route.query.guide);

watch(() => route.query.guide, openGuideFromQuery);
watch(() => props.guide, landOnGuide, { immediate: true });

onMounted(() => {
  openGuideFromQuery();
  loadRealRunList();
});

// ================= 右侧实时推演结论（与左侧控件严格同步） =================
const liveOutcome = computed(() => {
  if (activeModuleId.value === "overview") {
    const p = overviewPath.value;
    if (p === "opening") {
      return {
        tone: "primary",
        badge: "阶段：开局设计",
        title: "先铺开空间并拿到基准仿真",
        detail: "体检不占仿真次数。默认先仿真基准点，再做普通铺开与联合扰动，最后运行 LLM 提出的开局设计。",
      };
    }
    if (p === "confirm") {
      return {
        tone: "success",
        badge: "阶段：收尾复算",
        title: "复算最好的达标点，写复盘",
        detail: "逐点搜索结束后，有达标点时最多复算 3 次，已计入总上限。开启 LLM 和收尾复盘且满足生成条件时，报告在后台生成。",
      };
    }
    if (p === "quota") {
      return {
        tone: "amber",
        badge: "优先执行：LLM 名额",
        title: "这一步直接仿真大模型给的设计",
        detail: "名额步排在最前面，不听采集函数，也不改信赖域的成败计数；GP 顺手给它打个分，记在点详情里。",
      };
    }
    if (p === "band") {
      return {
        tone: "cyan",
        badge: "优先执行：模块 1 进带",
        title: "还没有可行点，先拉进带或起振修复死点",
        detail: "这一步没命中名额，但有离带够近的点：优先把活点拉进带，没有可拉的活点再对死点做起振修复。最多连走 3 步。",
      };
    }
    if (p === "challenger") {
      return {
        tone: "amber",
        badge: "切换中心：挑战者会话",
        title: "卡住后，临时换一个中心搜几步",
        detail: `连续 4 个常规步没有进展后，尝试以被挡的高读数点（半径 0.175）或大模型换片区的落点（半径 0.0875）为中心连搜 3 步。候选池照常经过${overviewHasLock.value ? "模块 2 锁频" : "常规筛选"}，再按「${overviewScoringLabel.value}」打分。`,
      };
    }
    return {
      tone: "primary",
      badge: "常规逐点选点",
      title: `由 GP 选出「${overviewScoringLabel.value}」最高的点`,
      detail: overviewHasLock.value
        ? "在信赖域里撒 512 个覆盖点，再加敏感方向点，先经模块 2 锁频，再打分选点。"
        : "在信赖域里生成覆盖点和敏感方向点，打分选点。首次达标前，可从多个近可行点出发。",
    };
  }

  if (activeModuleId.value === "opening") {
    const v = openingVisual.value;
    return {
      tone: openingState.pinnedEdge ? "amber" : "primary",
      badge: `开局共 ${v.total} 次仿真`,
      title: openingState.pinnedEdge ? "基准贴边，联合扰动自动少 1 点" : "开局点数与引擎预算一致",
      detail: `包含 1 个基准点、${v.lhsPoints.length} 个普通铺开点、${v.jointTotal} 个联合扰动点和 ${v.llmPoints.length} 个 LLM 开局建议。${
        openingState.pinnedEdge ? "因为阴极基准已贴在上限，往上挪 10% 会出界，引擎跳过那个点。" : "两对变量都各往正、负两个方向挪量程的 10%。"
      }`,
    };
  }

  if (activeModuleId.value === "trust") {
    const last = trustState.log[trustState.log.length - 1];
    const session = trustState.session;
    if (session) {
      return {
        tone: "amber",
        badge: `会话中 · 还剩 ${session.left} 步`,
        title: session.kind === "llm" ? "以大模型换片区的落点为中心（半径 0.0875）" : "以被挡的高读数点为中心（半径 0.175）",
        detail: `这几步还是 GP 在小方框里选，不计“连续没进步”的数。${session.kind === "llm" ? "走满步数才结束。" : "中途刷出更好的可行点就提前结束。"}没换来更好的可行点，就接着换下一个中心；主搜索的半径一直是 0.35。`,
      };
    }
    if (!last) {
      return {
        tone: "primary",
        badge: "连续没进步 0/4",
        title: trustState.hasFeasible ? "在最佳可行点周围找“预期提升 × 可行概率”最高的点" : "还没有可行点：先找最可能达标的点",
        detail: "按钮模拟有完整测量的步。首次达标前，改善超限情况也可能算进展。这里假设连续 4 个常规步没有进展时有可用的新中心。",
      };
    }
    if (last.event === "stuck") {
      return {
        tone: "amber",
        badge: "卡住：连续 4 步没进步",
        title: "下一步换中心开会话",
        detail: "手头有被挡的高读数点就围着它搜（半径 0.175）；没有的话，还没有可行点、进带模块走得动就先走进带，否则才请大模型换片区，围着落点搜（半径 0.0875）。",
      };
    }
    if (last.event === "pause") {
      return {
        tone: "neutral",
        badge: "连着 3 场会话没换成",
        title: "计数清零，先走 4 步常规搜索",
        detail: "先回到常规搜索。再连续 4 个常规步没有进展，才考虑下一批会话。",
      };
    }
    if (last.event === "chain") {
      return {
        tone: "amber",
        badge: "这场会话没换来",
        title: "接着换下一个中心",
        detail: `连着没换成的会话 ${last.sessionsFailed}/3；再没换成就把计数清零，先让常规搜索走满 4 步。`,
      };
    }
    if (last.inSession) {
      return last.improved
        ? { tone: "success", badge: "会话里刷出最佳", title: "计数从头来", detail: "刷新最佳之后的下一个常规步，归档里 12 次没有一次接着进步。" }
        : { tone: "neutral", badge: "会话里的一步，没刷出", title: `还剩 ${last.session ? last.session.left : 0} 步`, detail: "会话里的步不计“连续没进步”的数；步数用完还没换来更好的可行点，这场才算没换成。" };
    }
    return last.improved
      ? { tone: "success", badge: "有进步，计数从头来", title: "连续没进步 0/4", detail: "首次达标前的约束进展和刷新最佳可行点都能清零计数。常规搜索半径保持 0.35。" }
      : { tone: "neutral", badge: "没进步，半径不变", title: `连续没进步 ${last.failures}/4`, detail: "半径固定 0.35，连续 4 个常规步没有进展就尝试换中心。" };
  }

  if (activeModuleId.value === "band") {
    if (bandState.mode === "pullIn") {
      const v = pullInVisual.value;
      if (v.inBand) {
        return {
          tone: "success",
          badge: "已在带内",
          title: "不用拉进带，交给常规搜索调别的指标",
          detail: `当前活点主峰 ${bandState.curFreq.toFixed(2)} GHz 已落在目标带 5.72–5.88 GHz 内，模块 1 不会拉动它。`,
        };
      }
      if (v.canPull) {
        return {
          tone: "primary",
          badge: "触发：活点拉进带",
          title: `单变量示例 · 把 anode_cavity_r 改到 ${v.targetParam.toFixed(2)} mm`,
          detail: `离带 ${v.gap.toFixed(2)} GHz，不超过 ${bandState.reach.toFixed(2)} GHz。这里以单独调整阳极腔半径为例。实际搜索也可联合调整多个变量。`,
        };
      }
      return {
        tone: "danger",
        badge: "超出拉动范围",
        title: "离带太远，交给常规选点",
        detail: `离带 ${v.gap.toFixed(2)} GHz 超过 ${bandState.reach.toFixed(2)} GHz，超出当前设置的拉进带范围。`,
      };
    }
    const r = rescueVisual.value;
    return {
      tone: "success",
      badge: "触发：死点起振修复",
      title: `阴极 → ${r.targetRc.toFixed(2)} mm，电压 → ${r.targetV.toFixed(0)} kV`,
      detail: `${bandState.cavities} 腔的 σ = ${r.sigma.toFixed(3)}，乘阳极内半径 21 mm 得到新阴极；它对应的 π 模门槛电压 V_BH = ${r.targetBh.toFixed(1)} kV，再乘 ${bandState.ratio.toFixed(2)} 设电压。腔体几何保持不变。`,
    };
  }

  if (activeModuleId.value === "lock") {
    const v = lockVisual.value;
    if (v.bypass) {
      return {
        tone: "amber",
        badge: "重启步豁免",
        title: "全域候选不做砍点和投影",
        detail: "当前模拟为重启步且开了「重启步不锁频」，6 个候选点全部按原样交给 GP 打分。",
      };
    }
    return {
      tone: "primary",
      badge: `保留 ${v.kept + v.softKept} · 投影 ${v.projected} · 淘汰 ${v.dropped}`,
      title: `安全内带 [${v.lowCut.toFixed(3)}, ${v.highCut.toFixed(3)}] GHz`,
      detail: lockState.softOn
        ? `软限制开着：略出砍线的 ${v.softKept} 个候选直接放行，超出软宽的 ${v.projected} 个被挪回 5.80 GHz，要挪超过量程 20% 的 ${v.dropped} 个淘汰。`
        : `硬砍：内带外 ${v.projected} 个近候选被挪到带中心 5.80 GHz，代替原候选参加打分；${v.dropped} 个要挪太远的候选被淘汰。`,
    };
  }

  if (activeModuleId.value === "challenger") {
    const v = challengerVisual.value;
    if (!v.qualified) {
      return {
        tone: "danger",
        badge: "未满足门槛",
        title: `#19 只高出 ${v.gainPct.toFixed(1)}%，不开启挑战者`,
        detail: `门槛调到了 +${challengerState.margin}%，高于 #19 相对 #14 的增幅（+${v.gainPct.toFixed(1)}%），不拿它当中心：有别的够格的点就拿别的，没有就请大模型换片区。`,
      };
    }
    if (challengerState.step === 1) {
      return {
        tone: "amber",
        badge: "条件满足",
        title: "连续 4 个常规步没有进展，选中被挡点 #19",
        detail: `#19 的读数比最佳可行点 #14 高 +${v.gainPct.toFixed(1)}%（门槛 ${challengerState.margin}%），并且只被频率 1 条约束挡住，准备换中心。手头没有这样的点时，改成请大模型给一个换片区的落点。`,
      };
    }
    if (challengerState.step === 2) {
      return {
        tone: "primary",
        badge: `会话中 · 连搜 ${challengerState.steps} 步`,
        title: "以 #19 为中心（半径 0.175），以 61% 为参照",
        detail: `连续搜 ${challengerState.steps} 步，专找“能达标并且效率尽量不低于 61%”的设计；这几步不计连续没进步的数。`,
      };
    }
    return challengerState.outcome === "win"
      ? {
          tone: "success",
          badge: "找到更好的可行点",
          title: "新冠军 #22（58% 可行），会话结束",
          detail: "会话中途刷出更好的可行点就立刻结束，连续没进步的计数从头来，围着新最佳做常规搜索（半径 0.35）。",
        }
      : {
          tone: "neutral",
          badge: "会话结束",
          title: "没刷出新高，接着换下一个中心",
          detail: "#19 记为试过不再重复；连着 3 场会话都没换来更好的可行点，计数清零，先让常规搜索走满 4 步再开下一批。",
        };
  }

  if (activeModuleId.value === "workingRatio") {
    const v = wrVisual.value;
    if (!v.active) {
      return {
        tone: "primary",
        badge: "已自动退出",
        title: "已有可行点且只在前期生效：不再降分",
        detail: `当前工作比 ${v.ratio.toFixed(2)}。生效范围设为“只在有可行点之前”，约束已自动撤出，分数不变。`,
      };
    }
    if (v.inWindow) {
      return {
        tone: "success",
        badge: `工作比 ${v.ratio.toFixed(2)} · 窗口内`,
        title: "落在窗口 [0.90, 1.30] 内，分数不变",
        detail: `阴极半径 ${wrState.rc.toFixed(1)} mm 对应 π 模门槛电压 V_BH = ${v.vbh.toFixed(1)} kV，电压 ${wrState.va} kV 的工作比在窗口内。`,
      };
    }
    const low = v.ratio < wrState.low;
    return {
      tone: low ? "danger" : "amber",
      badge: `工作比 ${v.ratio.toFixed(2)} · 窗口外`,
      title: `${low ? "低于参考窗口" : "高于参考窗口"} → 分数乘 0.1`,
      detail: `V_BH = ${v.vbh.toFixed(1)} kV，工作比 ${v.ratio.toFixed(2)} 在窗口 [${wrState.low.toFixed(2)}, ${wrState.high.toFixed(2)}] 外，分数打一折（对数分减 2.30）。降分后仍有机会被选中。`,
    };
  }

  if (activeModuleId.value === "anchor") {
    const v = anchorVisual.value;
    if (v.inRadius) {
      return {
        tone: "primary",
        badge: `距离 ${v.dist.toFixed(2)} ≤ ${anchorState.radius.toFixed(2)}`,
        title: `用锚点校正：${v.rawFreq.toFixed(3)} → ${v.anchoredFreq.toFixed(3)} GHz`,
        detail: `用锚点的实测 5.80 GHz 加上 GP 算的局部差值，去掉了全局 GP 在这一带的 +0.06 GHz 偏移，避免把带内的好点误判成出带。`,
      };
    }
    return {
      tone: "amber",
      badge: `距离 ${v.dist.toFixed(2)} > ${anchorState.radius.toFixed(2)}`,
      title: `超出锚定半径，照常用原 GP（${v.rawFreq.toFixed(3)} GHz）`,
      detail: "离最近锚点太远时局部差值不可靠，引擎照常用原 GP 的频率预测。",
    };
  }

  // LLM 助手
  if (llmState.stage === "precheck") {
    return {
      tone: "primary",
      badge: "不花仿真",
      title: "启动前先认角色并做 3 项检查",
      detail: "大模型和脚本分工：认出的角色自动回填并按工程保存，有发现只弹窗报告，不改你的参数。",
    };
  }
  if (llmState.stage === "warmStart") {
    return {
      tone: "amber",
      badge: "默认在铺开和联合扰动后调用",
      title: "结合本轮已有仿真结果给出 4 个开局建议",
      detail: "建议占用铺开名额。对照试验默认关闭，开启时不自动读取本管归档和规律库。模型不可用时，预留名额仍用于普通铺开。",
    };
  }
  if (llmState.stage === "quota") {
    const picked = quotaTimeline.value.filter((q) => q.isQuota);
    const seq = picked.map((q) => `S${q.step}（${q.roleLabel}）`).join("、") || "无";
    return {
      tone: "amber",
      badge: `${quotaTimeline.value.length} 步里 ${picked.length} 个名额`,
      title: `名额步和角色：${seq}`,
      detail: "没有可行点时固定要「修正」；有了可行点后奇数个要「改进」、偶数个要「探索」，每次附上成绩单。",
    };
  }
  return {
    tone: "success",
    badge: "任务结束后在后台生成",
    title: "写机理分析和下一轮建议",
    detail: "在「任务记录」中区分本轮仿真、归档差分和机制假设。复盘仅在有对应出处时引用资料。",
  };
});
</script>

<style scoped>
.bo-guide-card {
  display: flex;
  flex-direction: column;
  gap: 20px;
  padding: 24px 28px 28px;
  border-radius: var(--radius-card-lg);
  background-color: var(--surface-card);
  background-image: var(--card-face-tint);
  box-shadow: var(--shadow-card);
  color: var(--text-primary);
}

/* ================= 顶部页头 ================= */
.guide-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.guide-heading {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
}

.guide-icon-box {
  display: grid;
  place-items: center;
  width: 42px;
  height: 42px;
  flex: 0 0 42px;
  border-radius: var(--radius-control);
  background-color: var(--accent-primary-soft);
  color: var(--accent-primary);
}

.guide-heading-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.guide-heading-copy strong {
  font-size: var(--fs-title);
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.3;
}

.guide-heading-copy span {
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.guide-link-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  border-radius: var(--radius-pill);
  background-color: var(--surface-raised);
  background-image: var(--ctl-key-sheen);
  box-shadow: var(--ctl-key-shadow);
  color: var(--text-primary);
  font-size: var(--fs-caption);
  font-weight: 500;
  text-decoration: none;
  white-space: nowrap;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out);
}

.guide-link-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

/* ================= 四阶段生命周期定位条 ================= */
.lifecycle-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  padding: 10px;
  border-radius: var(--radius-card);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.lifecycle-node {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: var(--radius-chip);
  color: var(--text-muted);
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out),
    box-shadow var(--dur-fast) var(--ease-out);
}

.lifecycle-node.is-active {
  background-color: var(--surface-card);
  box-shadow: var(--shadow-subtle);
  color: var(--text-primary);
}

.lifecycle-index {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  flex: 0 0 24px;
  border-radius: 50%;
  background-color: var(--track-bg);
  color: var(--text-muted);
  font-size: 13px;
  font-weight: 600;
}

.lifecycle-node.is-active .lifecycle-index {
  background-color: var(--accent-primary-soft);
  color: var(--accent-primary);
}

.lifecycle-copy {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.lifecycle-copy b {
  font-size: 14px;
  font-weight: 600;
  line-height: 1.25;
}

.lifecycle-copy span {
  font-size: 13px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* ================= 9 个页签，分两排 ================= */
.module-nav {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.module-nav-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.module-group-label {
  flex: 0 0 auto;
  min-width: 84px;
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

/* 页签的左右内边距比别处的胶囊略窄，五个模块在 1366 宽的窗口里排成一排 */
.module-nav .module-tab {
  padding: 0 12px;
}

.module-tab {
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 38px;
  padding: 0 14px;
  border: 0;
  border-radius: var(--radius-pill);
  background-color: var(--surface-raised);
  background-image: var(--ctl-key-sheen);
  box-shadow: var(--ctl-key-shadow);
  color: var(--text-secondary);
  font-family: inherit;
  font-size: var(--fs-label);
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out),
    box-shadow var(--dur-fast) var(--ease-out);
}

.module-tab:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}

.module-tab.is-active {
  background-color: var(--pill-active-bg);
  background-image: none;
  color: var(--pill-active-text);
  font-weight: 600;
}

.module-tab-badge {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 7px;
  border-radius: var(--radius-pill);
  font-size: 12px;
  font-weight: 500;
}

.module-tab-badge.is-success {
  background-color: var(--accent-success-soft);
  color: var(--accent-success);
}

.module-tab-badge.is-primary {
  background-color: var(--accent-primary-soft);
  color: var(--accent-primary);
}

.module-tab-badge.is-amber {
  background-color: var(--accent-amber-soft);
  color: var(--accent-amber);
}

.module-tab-badge.is-neutral {
  background-color: var(--track-bg);
  color: var(--text-secondary);
}

.module-tab.is-active .module-tab-badge {
  background-color: rgba(255, 255, 255, 0.16);
  color: var(--pill-active-text);
}

:global(.dark-mode) .module-tab.is-active .module-tab-badge {
  background-color: rgba(20, 22, 28, 0.14);
}

/* ================= 主体两栏 ================= */
.guide-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.32fr) minmax(0, 0.92fr);
  gap: 20px;
  align-items: start;
}

.visual-column,
.info-column {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.diagram-tray {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 18px 14px;
  border-radius: var(--radius-card);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.diagram-bar {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.diagram-title-wrap {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.diagram-title-wrap h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.diagram-caption {
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.state-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 10px;
  border-radius: var(--radius-pill);
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
}

.state-badge .state-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background-color: currentColor;
}

.state-badge.is-primary {
  background-color: var(--accent-primary-soft);
  color: var(--accent-primary);
}

.state-badge.is-success {
  background-color: var(--accent-success-soft);
  color: var(--accent-success);
}

.state-badge.is-amber {
  background-color: var(--accent-amber-soft);
  color: var(--accent-amber);
}

.state-badge.is-cyan {
  background-color: var(--accent-cyan-soft);
  color: var(--accent-cyan);
}

.state-badge.is-danger {
  background-color: var(--accent-danger-soft);
  color: var(--accent-danger);
}

.state-badge.is-neutral {
  background-color: var(--track-bg);
  color: var(--text-secondary);
}

/* ================= 交互控制器坞 ================= */
.control-dock {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px 18px;
  border-radius: var(--radius-card);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.ctrl-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.ctrl-label {
  font-size: var(--fs-label);
  font-weight: 500;
  color: var(--text-secondary);
}

.ctrl-grid-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px 20px;
}

.ctrl-slider-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.ctrl-slider-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  color: var(--text-secondary);
}

.ctrl-slider-head strong {
  color: var(--text-primary);
  font-weight: 600;
}

.ctrl-toggles {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 14px;
}

.toggle-chip {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 12px;
  border-radius: var(--radius-pill);
  background-color: var(--surface-card);
  box-shadow: var(--shadow-subtle);
  font-size: 13px;
  color: var(--text-secondary);
  cursor: pointer;
}

.preset-btns {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.mini-preset.is-success {
  color: var(--accent-success);
}

.mini-preset:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.mini-preset {
  appearance: none;
  height: 28px;
  padding: 0 11px;
  border: 0;
  border-radius: var(--radius-pill);
  background-color: var(--surface-card);
  box-shadow: var(--shadow-subtle);
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out);
}

/* ================= 右侧说明卡 ================= */
.outcome-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 16px 18px;
  border-radius: var(--radius-card);
  background-color: var(--accent-primary-soft);
}

.outcome-card.is-success {
  background-color: var(--accent-success-soft);
}

.outcome-card.is-amber {
  background-color: var(--accent-amber-soft);
}

.outcome-card.is-cyan {
  background-color: var(--accent-cyan-soft);
}

.outcome-card.is-danger {
  background-color: var(--accent-danger-soft);
}

.outcome-card.is-neutral {
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.outcome-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.outcome-kicker {
  font-size: 13px;
  color: var(--text-secondary);
}

.outcome-head strong {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.35;
}

.outcome-card p {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.info-tray {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px;
  border-radius: var(--radius-card);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.info-tray h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.info-list {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.info-list li {
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.config-list {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.config-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 9px 12px;
  border-radius: var(--radius-chip);
  background-color: var(--surface-card);
  box-shadow: var(--shadow-subtle);
}

.config-item dt {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.config-item dd {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
  color: var(--text-secondary);
}

/* ================= SVG 示意图统一主题样式（全变量驱动，深浅自适应） ================= */
.strategy-svg {
  display: block;
  width: 100%;
  height: auto;
  font-family: var(--font-sans);
  user-select: none;
}

.plot-bg,
.info-box {
  fill: var(--surface-card);
}

.plot-grid line {
  stroke: var(--table-divider);
  stroke-width: 1;
}

.plot-divider {
  stroke: var(--table-divider);
  stroke-width: 1;
}

.svg-node-title {
  fill: var(--text-primary);
  font-size: 13px;
  font-weight: 600;
}

.svg-node-title.is-primary { fill: var(--accent-primary); }
.svg-node-title.is-success { fill: var(--accent-success); }
.svg-node-title.is-amber { fill: var(--accent-amber); }

.svg-node-sub {
  fill: var(--text-secondary);
  font-size: 12px;
}

.svg-tiny {
  fill: var(--text-muted);
  font-size: 11.5px;
}

.svg-halo {
  paint-order: stroke;
  stroke: var(--surface-card);
  stroke-width: 4px;
  stroke-linejoin: round;
}

.svg-tiny.is-bold { font-weight: 600; fill: var(--text-primary); }
.svg-tiny.is-primary, .svg-tiny.is-accent { fill: var(--accent-primary); font-weight: 600; }
.svg-tiny.is-success { fill: var(--accent-success); font-weight: 600; }
.svg-tiny.is-amber { fill: var(--accent-amber); font-weight: 600; }
.svg-tiny.is-cyan { fill: var(--accent-cyan); font-weight: 600; }
.svg-tiny.is-danger { fill: var(--accent-danger); font-weight: 600; }

.svg-tick {
  fill: var(--text-muted);
  font-size: 11.5px;
  font-family: var(--font-mono);
}

.svg-axis-label {
  fill: var(--text-secondary);
  font-size: 12px;
  font-weight: 500;
}

.svg-kpi-small {
  fill: var(--accent-primary);
  font-size: 13px;
  font-weight: 700;
}

.svg-legend-key {
  fill: var(--text-secondary);
  font-size: 12px;
}

.svg-legend-val {
  fill: var(--text-primary);
  font-size: 13px;
  font-weight: 600;
}

.svg-legend-val.is-amber { fill: var(--accent-amber); }
.svg-legend-val.is-success { fill: var(--accent-success); }

/* 决策树节点与连线 */
.svg-clickable {
  cursor: pointer;
  transition: opacity var(--dur-fast) var(--ease-out);
}

/* 没走到的环节压暗，但字要还读得清：整体只压到 0.6，小字换成次级文字色 */
.is-dim {
  opacity: 0.6;
}

.is-dim .svg-node-sub,
.is-dim .svg-tiny,
.is-dim .svg-frame-kicker {
  fill: var(--text-secondary);
}

.is-dim .svg-tiny.is-accent {
  fill: var(--text-secondary);
}

.node-box {
  fill: var(--surface-card);
  stroke: var(--border-default);
  stroke-width: 1.25;
}

.node-box.is-dashed {
  stroke-dasharray: 5 4;
}

.node-box.is-primary-tint {
  fill: var(--accent-primary-soft);
  stroke: var(--accent-primary);
}

.node-box.is-amber {
  fill: var(--accent-amber-soft);
  stroke: var(--accent-amber);
}

.node-box.is-cyan {
  fill: var(--accent-cyan-soft);
  stroke: var(--accent-cyan);
}

.node-box.is-success {
  fill: var(--accent-success-soft);
  stroke: var(--accent-success);
}

.is-hit > .node-box,
.is-hit > .sub-box {
  stroke: var(--accent-primary);
  stroke-width: 2;
}

.pipeline-frame {
  fill: var(--surface-card);
  stroke: var(--border-default);
  stroke-width: 1.25;
}

.pipeline-frame.is-hit {
  stroke: var(--accent-primary);
  stroke-width: 1.8;
}

.svg-frame-kicker {
  fill: var(--text-muted);
  font-size: 11.5px;
  font-weight: 500;
}

.sub-box {
  fill: var(--tray-bg);
  stroke: var(--border-default);
  stroke-width: 1.2;
}

.sub-box.is-muted-box {
  opacity: 0.55;
  stroke-dasharray: 4 3;
}

.svg-sub-label {
  fill: var(--text-primary);
  font-size: 12px;
  font-weight: 500;
}

.flow-edge {
  stroke: var(--text-muted);
  stroke-width: 1.5;
  fill: none;
}

.flow-edge.is-active {
  stroke: var(--accent-primary);
  stroke-width: 2;
}

.flow-edge.is-dashed-edge {
  stroke-dasharray: 4 3;
}

/* 区域色块与曲线 */
.zone-success { fill: var(--accent-success-soft); }
.zone-amber { fill: var(--accent-amber-soft); }
.zone-danger { fill: var(--accent-danger-soft); }
.zone-primary { fill: var(--accent-primary-soft); }

.dashed-success {
  stroke: var(--accent-success);
  stroke-width: 1.4;
  stroke-dasharray: 5 4;
}

.dashed-primary {
  stroke: var(--accent-primary);
  stroke-width: 1.5;
  stroke-dasharray: 6 4;
}

.gp-ribbon {
  fill: var(--accent-primary-soft);
}

.gp-curve {
  fill: none;
  stroke: var(--accent-primary);
  stroke-width: 2.4;
}

.gp-raw-curve {
  fill: none;
  stroke: var(--accent-amber);
  stroke-width: 2;
  stroke-dasharray: 6 4;
}

.bh-curve {
  fill: none;
  stroke: var(--accent-danger);
  stroke-width: 2.2;
}

.action-arrow {
  fill: none;
  stroke: var(--accent-primary);
  stroke-width: 2.2;
}

.action-arrow.is-success { stroke: var(--accent-success); }
.action-arrow.is-amber { stroke: var(--accent-amber); }
.action-arrow.is-muted { stroke: var(--text-muted); stroke-dasharray: 5 4; }

.proj-arrow {
  stroke: var(--accent-cyan);
  stroke-width: 1.9;
  stroke-dasharray: 4 3;
}

.proj-drop {
  stroke: var(--border-default);
  stroke-width: 1.25;
  stroke-dasharray: 4 3;
}

.joint-line {
  stroke: var(--accent-success);
  stroke-width: 1.6;
  stroke-dasharray: 4 3;
}

.joint-line.is-skipped {
  stroke: var(--accent-danger);
}

/* 点与状态标记 */
.pt-primary { fill: var(--accent-primary); }
.pt-primary-halo { fill: var(--accent-primary-soft); }
.pt-cyan { fill: var(--accent-cyan); }
.pt-success { fill: var(--accent-success); }
.pt-amber { fill: var(--accent-amber); }
.pt-danger { fill: var(--accent-danger); }
.pt-danger-soft { fill: var(--accent-danger-soft); stroke: var(--accent-danger); stroke-width: 1.3; }
.pt-hollow { fill: var(--surface-card); stroke: var(--text-muted); stroke-width: 1.8; }
.pt-hollow-amber { fill: var(--surface-card); stroke: var(--accent-amber); stroke-width: 2; }

.svg-cross {
  fill: var(--accent-danger);
  font-size: 13px;
  font-weight: 700;
}

.tag-pill-bg {
  fill: var(--surface-card);
  stroke: var(--border-subtle);
  stroke-width: 1;
}

/* 信赖域框 */
.tr-box {
  fill: none;
  stroke: var(--accent-primary);
  stroke-width: 1.8;
  stroke-dasharray: 6 4;
}

.tr-box.is-amber { stroke: var(--accent-amber); }
.tr-box.is-success { stroke: var(--accent-success); }

/* 指针与柱条 */
.needle-line { stroke-width: 2.4; }
.needle-line.is-success { stroke: var(--accent-success); }
.needle-line.is-amber { stroke: var(--accent-amber); }
.needle-line.is-danger { stroke: var(--accent-danger); }
.needle-line.is-primary { stroke: var(--accent-primary); }

.bar-track { fill: var(--track-bg); }
.bar-primary { fill: var(--accent-primary); }
.bar-success { fill: var(--accent-success); }
.bar-amber { fill: var(--accent-amber); }

/* 开局与名额时间轴槽位 */
.slot-amber { fill: var(--accent-amber-soft); stroke: var(--accent-amber); stroke-width: 1.2; }
.slot-cyan { fill: var(--accent-cyan-soft); stroke: var(--accent-cyan); stroke-width: 1.2; }
.slot-gp { fill: var(--surface-card); stroke: var(--border-subtle); stroke-width: 1; }
.slot-quota-repair { fill: var(--accent-danger-soft); stroke: var(--accent-danger); stroke-width: 1.5; }
.slot-quota-improve { fill: var(--accent-primary-soft); stroke: var(--accent-primary); stroke-width: 1.5; }
.slot-quota-explore { fill: var(--accent-amber-soft); stroke: var(--accent-amber); stroke-width: 1.5; }
/* 常规选点：最近几步的方格（画在白色信息框里，所以空格也要有底色）；青色是在换中心会话里走的步 */
.hist-miss { fill: var(--track-bg); stroke: var(--border-default); stroke-width: 1; }
.hist-hit { fill: var(--accent-success-soft); stroke: var(--accent-success); stroke-width: 1.5; }
.hist-session { fill: var(--accent-cyan-soft); stroke: var(--accent-cyan); stroke-width: 1.5; }
.hist-arm { fill: var(--accent-amber-soft); stroke: var(--accent-amber); stroke-width: 1.5; }

/* ================= 总览图里的整轮预算条 ================= */
.budget-opt {
  fill: var(--surface-card);
  stroke: var(--border-subtle);
  stroke-width: 1;
}

.budget-opt.is-on {
  fill: var(--accent-primary-soft);
  stroke: var(--accent-primary);
}

.svg-tiny.is-on {
  fill: var(--accent-primary);
  font-weight: 600;
}

.budget-seg.is-baseline { fill: var(--text-muted); }
.budget-seg.is-opening { fill: var(--accent-amber); }
.budget-seg.is-search { fill: var(--accent-primary); }
.budget-seg.is-confirm { fill: var(--accent-success); }
.budget-seg.is-reuse { fill: var(--accent-cyan); }

.budget-quota {
  stroke: var(--surface-card);
  stroke-width: 1.5;
  stroke-dasharray: 2 3;
}

.svg-seg-label {
  fill: #fff;
  font-size: 11px;
  font-weight: 500;
}

/* ================= 常规选点示意图 ================= */
.svg-big {
  fill: var(--text-primary);
  font-size: 20px;
  font-weight: 600;
}

.svg-tick.is-amber { fill: var(--accent-amber); }

.pt-center {
  fill: var(--surface-card);
  stroke: var(--accent-primary);
  stroke-width: 2.2;
}

.direction-line {
  stroke: var(--accent-amber);
  stroke-width: 1.2;
  stroke-dasharray: 3 4;
  opacity: 0.6;
}

/* ================= 右栏：依据、术语、配置位置 ================= */
.evidence-tray {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 18px;
  border-radius: var(--radius-card);
  border-left: 3px solid var(--border-default);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.evidence-tray.is-real { border-left-color: var(--accent-success); }
.evidence-tray.is-mixed { border-left-color: var(--accent-primary); }
.evidence-tray.is-offline { border-left-color: var(--accent-amber); }
.evidence-tray.is-probe { border-left-color: var(--accent-danger); }

.evidence-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.evidence-chip {
  display: inline-flex;
  align-items: center;
  height: 22px;
  padding: 0 9px;
  border-radius: var(--radius-pill);
  background-color: var(--track-bg);
  font-size: 12px;
  font-weight: 500;
  color: var(--text-secondary);
}

.evidence-tray.is-real .evidence-chip { background-color: var(--accent-success-soft); color: var(--accent-success); }
.evidence-tray.is-mixed .evidence-chip { background-color: var(--accent-primary-soft); color: var(--accent-primary); }
.evidence-tray.is-offline .evidence-chip { background-color: var(--accent-amber-soft); color: var(--accent-amber); }
.evidence-tray.is-probe .evidence-chip { background-color: var(--accent-danger-soft); color: var(--accent-danger); }

.evidence-date {
  font-size: var(--fs-caption);
  color: var(--text-muted);
  white-space: nowrap;
}

.evidence-tray p {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.term-list {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.term-item {
  padding: 9px 12px;
  border-radius: var(--radius-chip);
  background-color: var(--surface-card);
  box-shadow: var(--shadow-subtle);
}

.term-item dt {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.term-item dd {
  margin: 2px 0 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--text-secondary);
}

.config-item dt {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.config-where {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 7px;
  border-radius: var(--radius-pill);
  background-color: var(--accent-primary-soft);
  font-size: 12px;
  font-weight: 500;
  color: var(--accent-primary);
  white-space: nowrap;
}

.config-where.is-fixed {
  background-color: var(--track-bg);
  color: var(--text-secondary);
}

.tray-note,
.ctrl-hint {
  margin: 0;
  font-size: var(--fs-caption);
  line-height: 1.6;
  color: var(--text-muted);
}

.tray-note.is-danger {
  color: var(--accent-danger);
}

/* ================= 真实运行时间线 ================= */
.run-tray {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 18px;
  border-radius: var(--radius-card);
  background-color: var(--tray-bg);
  box-shadow: var(--tray-shadow);
}

.run-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.run-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.run-title h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.run-title span {
  font-size: var(--fs-caption);
  color: var(--text-muted);
}

.run-select {
  width: 260px;
  max-width: 100%;
}

.run-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.run-cell {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  width: 40px;
  height: 40px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-chip);
  background-color: var(--surface-card);
}

.run-kind {
  font-size: 11px;
  line-height: 1.1;
  color: var(--text-secondary);
}

.run-gen {
  font-size: 12px;
  line-height: 1.2;
  color: var(--text-primary);
}

.run-cell.is-infeasible .run-gen {
  color: var(--text-muted);
}

.run-cell.is-quota,
.run-swatch.is-quota { background-color: var(--accent-primary-soft); }
.run-cell.is-band,
.run-swatch.is-band { background-color: var(--accent-cyan-soft); }
.run-cell.is-lock,
.run-swatch.is-lock { background-color: var(--accent-success-soft); }
.run-cell.is-challenger,
.run-cell.is-restart,
.run-swatch.is-challenger,
.run-swatch.is-restart { background-color: var(--accent-amber-soft); }
.run-cell.is-confirm,
.run-swatch.is-confirm { background-color: var(--track-bg); }

.run-cell.is-feasible {
  border: 1.5px solid var(--accent-success);
}

.run-cell.is-error,
.run-cell.is-interrupted {
  border-color: var(--accent-danger);
}

.run-cell.is-out {
  border-style: dashed;
  border-color: var(--accent-amber);
}

.run-summary {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.run-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
}

.run-legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-caption);
  color: var(--text-secondary);
}

.run-swatch {
  width: 12px;
  height: 12px;
  border: 1px solid var(--border-subtle);
  border-radius: 3px;
  background-color: var(--surface-card);
}

.run-swatch.is-feasible {
  border: 1.5px solid var(--accent-success);
}

.run-swatch.is-out {
  border-style: dashed;
  border-color: var(--accent-amber);
}

/* ================= Hover（仅指针设备） ================= */
@media (hover: hover) {
  .guide-link-btn:hover,
  .mini-preset:hover {
    background-color: var(--pill-active-bg);
    background-image: none;
    color: var(--pill-active-text);
  }

  .module-tab:not(.is-active):hover {
    background-color: var(--surface-subtle-hover);
    color: var(--text-primary);
  }
}

/* ================= 响应式 ================= */
@media (max-width: 1080px) {
  .guide-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 780px) {
  .bo-guide-card {
    padding: 18px 18px 22px;
  }

  .lifecycle-strip,
  .ctrl-grid-2 {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 520px) {
  .lifecycle-strip,
  .ctrl-grid-2 {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
